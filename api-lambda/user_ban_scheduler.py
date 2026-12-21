"""One-time expiry triggers shared by the API and worker bundles."""
import json
import re
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

from app_config import config, is_prod
from moderation_email import deliver_local, queue_email
from query_dtos import UserStatus
from site_statistics import add_site_counts
from shared_utils import (
    DynamoDBTransactionError, add_dynamodb_delete_transact, add_dynamodb_update_transact,
    dynamodb_transact_write, get_dynamodb_item, logger, utc_now,
)

TASK = 'expire-user-ban'
MINUTE_MS = 60_000


def expiry_key(schedule_id):
    return f'USER_BAN#{schedule_id}', 'META'


def arm(schedule_id, ban_until):
    if not is_prod():
        return
    # Scheduler invokes with minute precision. Round up so it never restores access early.
    run_at = (ban_until + MINUTE_MS - 1) // MINUTE_MS * MINUTE_MS
    when = datetime.fromtimestamp(run_at // 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    boto3.client('scheduler').create_schedule(
        Name=f'ban-{schedule_id}', GroupName=config['user_ban_schedule_group'],
        ScheduleExpression=f'at({when})', ScheduleExpressionTimezone='UTC',
        FlexibleTimeWindow={'Mode': 'OFF'}, ActionAfterCompletion='DELETE', ClientToken=schedule_id,
        Target={
            'Arn': config['background_function_arn'], 'RoleArn': config['user_ban_schedule_role'],
            'Input': json.dumps({'task': TASK, 'schedule_id': schedule_id}),
            'RetryPolicy': {'MaximumEventAgeInSeconds': 3600, 'MaximumRetryAttempts': 3},
        },
    )


def disarm(schedule_id):
    if not schedule_id or not is_prod():
        return
    try:
        boto3.client('scheduler').delete_schedule(
            Name=f'ban-{schedule_id}', GroupName=config['user_ban_schedule_group'],
        )
    except ClientError as error:
        if error.response['Error']['Code'] != 'ResourceNotFoundException':
            logger.warning('Could not remove a superseded user ban trigger')
    except Exception:
        logger.warning('Could not remove a superseded user ban trigger')


def run_event(event):
    schedule_id = event.get('schedule_id')
    if not isinstance(schedule_id, str) or not re.fullmatch(r'[0-9a-f]{32}', schedule_id):
        raise ValueError('Invalid ban expiry event')
    key = expiry_key(schedule_id)
    expiry = get_dynamodb_item(*key, consistent_read=True)
    if not expiry:
        return
    now = utc_now()
    if expiry.get('ban_until', 0) > now:
        raise RuntimeError('Ban expiry was invoked before its deadline')
    user_id = expiry['user_id']
    changes = {'status': UserStatus.ACTIVE, 'user_status_pk': 'USER#active',
               'comment': None, 'ban_until': None, 'ban_schedule_id': None}
    writes = []
    add_dynamodb_update_transact(writes, (f'USER#{user_id}', 'META'), changes, add_updated_at=False)
    update = writes[-1]['Update']
    update['ConditionExpression'] = (
        'attribute_exists(pk) AND attribute_not_exists(deletion_id) AND #new_status = :banned '
        'AND #new_ban_schedule_id = :schedule_id AND #new_ban_until <= :now'
    )
    update['ExpressionAttributeValues'].update({
        ':banned': UserStatus.BANNED, ':schedule_id': schedule_id, ':now': now,
    })
    add_dynamodb_delete_transact(writes, key)
    add_site_counts(writes, users_count=1)
    email_key = queue_email(writes, user_id, 'expired')
    try:
        dynamodb_transact_write(writes)
    except DynamoDBTransactionError as error:
        if error.is_conditional():
            return
        raise
    logger.info('Temporary user ban expired', extra={'context': {'user_id': user_id}})
    deliver_local(email_key)
