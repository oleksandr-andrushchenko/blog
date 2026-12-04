"""Queue and deliver transactional account moderation emails."""
from datetime import datetime, timezone
from uuid import uuid4

from botocore.exceptions import ClientError

from app_config import get_ses_from_email, is_prod
from email_service import send_email
from shared_utils import (
    DynamoDBTransactionError, add_dynamodb_put_transact, add_dynamodb_update_transact,
    dynamodb_transact_write, get_dynamodb_item, get_dynamodb_table, get_html_content,
    get_url, logger, utc_now,
)

PREFIX = 'USER_MOD_EMAIL#'
TTL_SECONDS = 7 * 24 * 3600
RETRYABLE_REJECTIONS = {'Throttling', 'ThrottlingException', 'TooManyRequestsException'}


def queue_email(writes, user_id, action, *, reason=None, ban_until=None):
    now = utc_now()
    key = (PREFIX + uuid4().hex, 'META')
    item = {'user_id': user_id, 'action': action, 'created_at': now, 'ttl': now // 1000 + TTL_SECONDS}
    if reason:
        item['reason'] = reason
    if ban_until is not None:
        item['ban_until'] = ban_until
    add_dynamodb_put_transact(writes, key, item, new_pk_only=True)
    return key


def _utc_label(instant):
    return datetime.fromtimestamp(int(instant) / 1000, timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def _content(item):
    action = item['action']
    if action in ('lifted', 'expired'):
        message = ('Your temporary ban expired and access was restored.' if action == 'expired'
                   else 'An administrator lifted your ban and restored access.')
        return 'Your account access was restored', message
    if action == 'permanent':
        return 'Your account was banned', 'An administrator banned your account. The ban has no automatic expiration.'
    deadline = _utc_label(item['ban_until'])
    if action == 'rescheduled':
        return 'Your account ban duration changed', f'An administrator changed your ban. It is scheduled to end on {deadline}.'
    return 'Your account was temporarily banned', f'Your account is scheduled to regain access on {deadline}.'


def _claim(key, user_id, address):
    writes = []
    add_dynamodb_update_transact(writes, key, {'claimed': True}, add_updated_at=False)
    writes[-1]['Update']['ConditionExpression'] = 'attribute_exists(pk) AND attribute_not_exists(#new_claimed)'
    writes.append({'ConditionCheck': {
        'TableName': get_dynamodb_table().name,
        'Key': {'pk': f'USER#{user_id}', 'sk': 'META'},
        'ConditionExpression': 'attribute_not_exists(deletion_id) AND user_email_pk = :address',
        'ExpressionAttributeValues': {':address': address},
    }})
    try:
        dynamodb_transact_write(writes)
    except DynamoDBTransactionError as error:
        if error.is_conditional():
            return False
        raise
    return True


def deliver(key):
    item = get_dynamodb_item(*key, consistent_read=True)
    if not item or item.get('claimed'):
        return
    user = get_dynamodb_item(f'USER#{item["user_id"]}', 'META', consistent_read=True)
    table = get_dynamodb_table()
    mail_key = dict(zip(('pk', 'sk'), key))
    if not user or user.get('deletion_id') or not (address := user.get('user_email_pk')):
        table.delete_item(Key=mail_key)
        return
    if is_prod() and not get_ses_from_email():
        raise RuntimeError('Moderation email sender is unavailable')

    subject, message = _content(item)
    reason = item.get('reason')
    when = _utc_label(item['created_at'])
    contact_url = get_url(None, 'contacts', absolute=True)
    text = f'{message}\n\nChange recorded on {when}.\n'
    if reason:
        text += f'\nReason for the ban\n{reason}\n'
    text += f'\nContact us if you have questions\n{contact_url}\n'
    html = get_html_content('emails/moderation-notification.html', {
        'subject': subject, 'message': message, 'reason': reason, 'when': when, 'contact_url': contact_url,
    })
    if not _claim(key, item['user_id'], address):
        current = get_dynamodb_item(*key, consistent_read=True)
        if current and not current.get('claimed'):
            raise RuntimeError('Moderation email recipient changed before delivery')
        return
    try:
        send_email(address, subject, text, html, retry_transport=False)
    except ClientError as error:
        code = error.response['Error']['Code']
        if code in RETRYABLE_REJECTIONS:
            table.update_item(Key=mail_key, UpdateExpression='REMOVE claimed',
                              ConditionExpression='attribute_exists(pk)')
            raise
        logger.warning('Moderation email failed or was rejected', extra={'context': {'code': code}})
        return
    except Exception:
        # SES might have accepted the message. Retain the claim to prevent a duplicate.
        logger.warning('Moderation email delivery could not be confirmed')
        return
    table.delete_item(Key=mail_key)


def deliver_local(key):
    if key and not is_prod():
        try:
            deliver(key)
        except Exception:
            logger.warning('Could not save a local moderation email')


def run_stream_event(event):
    for record in event['Records']:
        if record.get('eventName') != 'INSERT':
            continue
        keys = record.get('dynamodb', {}).get('Keys', {})
        pk = keys.get('pk', {}).get('S', '')
        if pk.startswith(PREFIX) and keys.get('sk', {}).get('S') == 'META':
            deliver((pk, 'META'))
