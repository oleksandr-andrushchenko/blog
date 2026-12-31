"""Project and personal publishing destinations and article share receipts."""

import hashlib
import hmac
import json
import secrets
from uuid import UUID

from botocore.exceptions import ClientError
from cryptography.fernet import Fernet, InvalidToken

import linkedin_service
import project_social_providers as providers
from account_guard import add_account_guard
from api_route_metadata import API_URL_ROUTES
from app_config import get_config, get_dynamodb_table_name
from article_sharing import article_media, authorize_article_owner, remember_article_share
from publishing_credentials import RenewableCredential
from query_dtos import ArticleStatus, UserStatus
from social_captions import validate_caption
from social_creative import campaign_url, validate_creative
from social_post_urls import confirmed_social_post_url
from shared_utils import (
    DynamoDBTransactionError, Permission, add_dynamodb_delete_transact, add_dynamodb_put_transact,
    add_dynamodb_update_transact, dynamodb_transact_write, get_article_url, get_dynamodb_item,
    html_to_text, logger, utc_now, verify_authorization,
)
from web import HTTPException

CONNECT_MS = 600_000
SHARE_MS = 3_600_000
RECEIPT_SECONDS = 86_400
COOKIE_NAME = 'project_social_binding'


def authorize(actor, provider, *, personal=False):
    if personal:
        if provider not in {'instagram', 'x', 'tiktok'}:
            raise HTTPException(404, 'Unknown personal publisher')
    else:
        verify_authorization(actor, Permission.UTILS)
        verify_authorization(actor, Permission.MANAGE_PROJECT_SOCIAL)
    if actor.status != UserStatus.ACTIVE:
        raise HTTPException(403, 'An active account is required')
    if provider not in providers.PROVIDERS:
        raise HTTPException(404, 'Unknown project publisher')


def connection_key(provider, owner_id=None):
    if owner_id:
        return _user_key(owner_id, f'INTEGRATION#{provider}')
    return f'SITE_PUBLISHER#{provider}', 'META'


def _oauth_key(actor, provider, personal):
    prefix = 'PERSONAL_OAUTH' if personal else 'PROJECT_OAUTH'
    return _user_key(actor.id, f'{prefix}#{provider}')


def _user_key(user_id, sk):
    return f'USER#{user_id}', sk


def read(key):
    return get_dynamodb_item(*key, consistent_read=True)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def revision_guard(operation, revision):
    operation['ConditionExpression'] = 'session_hash = :session' if revision else 'attribute_not_exists(pk)'
    if revision:
        operation.setdefault('ExpressionAttributeValues', {})[':session'] = revision


def _check(writes, key, condition=None, values=None, names=None):
    operation = {'TableName': get_dynamodb_table_name(), 'Key': dict(zip(('pk', 'sk'), key))}
    if condition:
        operation['ConditionExpression'] = condition
    if values:
        operation['ExpressionAttributeValues'] = values
    if names:
        operation['ExpressionAttributeNames'] = names
    writes.append({'ConditionCheck': operation})
    return operation


def add_active_guards(writes, *ids):
    for user_id in set(ids):
        add_account_guard(writes, user_id)
        operation = writes[-1]['ConditionCheck']
        operation['ConditionExpression'] += ' AND (attribute_not_exists(#status) OR #status = :active)'
        operation['ExpressionAttributeNames'] = {'#status': 'status'}
        operation['ExpressionAttributeValues'] = {':active': UserStatus.ACTIVE}


def write(writes):
    try:
        dynamodb_transact_write(writes)
    except (DynamoDBTransactionError, ClientError) as error:
        response = (getattr(error, 'response', None) or getattr(error.__cause__, 'response', None)
                    or getattr(error.__context__, 'response', None) or {})
        reasons = {item.get('Code') for item in response.get('CancellationReasons', [])}
        if getattr(error, 'is_conditional', lambda: False)() or 'ConditionalCheckFailed' in reasons:
            raise HTTPException(409, 'The connection or article changed. Refresh and check it') from None
        raise


def _active_connection(provider, owner_id=None):
    connection = read(connection_key(provider, owner_id))
    if connection and (bool(connection.get('personal')) != bool(owner_id)
                       or owner_id and connection.get('owner_id') != owner_id):
        return None
    if connection and connection.get('owner_id'):
        owner = read(_user_key(connection['owner_id'], 'META'))
        if owner and not owner.get('deletion_id') and owner.get('status', UserStatus.ACTIVE) == UserStatus.ACTIVE:
            return connection
    return None


def _identity(provider, connection):
    identity = [provider, *(connection[field] for field in ('owner_id', 'account_id', 'app_id', 'session_hash'))]
    if connection.get('personal'):
        identity.append('personal')
    if provider == 'linkedin' and connection.get('page'):
        identity.append('organization')
    return identity


def _seal(provider, connection, tokens):
    _, cipher = _oauth_settings(provider)
    return cipher.encrypt(json.dumps({'identity': _identity(provider, connection), 'tokens': tokens}).encode()).decode()


def _unseal(provider, connection):
    client_id, cipher = _oauth_settings(provider)
    if provider == 'linkedin' and connection.get('page') and not linkedin_service.pages_enabled():
        raise HTTPException(409, 'LinkedIn Company Page publishing is unavailable')
    try:
        decoded = json.loads(cipher.decrypt(connection['encrypted_token'].encode()))
        if connection['app_id'] != client_id or decoded['identity'] != _identity(provider, connection):
            raise ValueError()
        tokens = decoded['tokens']
        if provider == 'instagram' and tokens.get('config_id') != get_config()['instagram_config_id']:
            raise ValueError()
        if provider == 'tiktok' and tokens.get('direct_post') != (get_config().get('tiktok_direct_post') is True):
            raise ValueError()
        if provider == 'youtube':
            expected = get_config().get('youtube_channel_id')
            if expected and connection['account_id'] != expected:
                raise ValueError()
        return tokens
    except (InvalidToken, ValueError, KeyError, TypeError):
        raise HTTPException(409, 'Reconnect the account') from None


def _oauth_settings(provider):
    client_id, cipher_key = providers.oauth_settings(provider)
    try:
        return client_id, Fernet(cipher_key.encode())
    except (ValueError, TypeError):
        raise HTTPException(503, 'Publishing is unavailable') from None


def callback_path(provider):
    return API_URL_ROUTES['project-social-callback'].format(provider=provider)


def _callback_url(provider):
    return get_config()['api_base_url'].rstrip('/') + callback_path(provider)


def connection_status(provider, actor, auth_cookie=None, *, personal=False):
    authorize(actor, provider, personal=personal)
    connection = _active_connection(provider, actor.id if personal else None)
    if provider == 'telegram':
        from telegram_service import project_connection_status

        return project_connection_status(actor, connection)
    try:
        _oauth_settings(provider)
    except HTTPException:
        return {'configured': False, 'connected': False}
    ready = False
    if connection:
        try:
            tokens = _unseal(provider, connection)
            now = utc_now()
            ready = tokens.get('expires_at', now + 1) > now or (
                bool(tokens.get('refresh_token')) and tokens.get('refresh_expires_at', now + 1) > now)
        except HTTPException:
            pass
    result = {'configured': True, 'connected': ready, 'reconnect_required': bool(connection and not ready)}
    if provider == 'linkedin' and linkedin_service.pages_enabled():
        pending = read(_user_key(actor.id, 'PROJECT_OAUTH#linkedin'))
        if pending and pending.get('site_revision') != (read(connection_key(provider)) or {}).get('session_hash'):
            pending = None
        result.update(linkedin_service.page_options(pending, auth_cookie))
    if ready:
        result['account'] = connection['label']
        if provider == 'pinterest':
            result.update(board_id=connection.get('board_id'), ready=bool(connection.get('board_id')))
        if provider == 'youtube':
            result.update(channel_id=connection['account_id'], handle=tokens.get('handle', ''),
                          upload_enabled=tokens.get('upload_enabled') is True,
                          channel_url='https://www.youtube.com/channel/' + connection['account_id'])
    return result


def begin_connection(provider, actor, auth_cookie, page=False, *, personal=False):
    authorize(actor, provider, personal=personal)
    if provider == 'telegram':
        from telegram_service import begin_connection as begin_telegram

        return begin_telegram(actor, actor, project=True), None
    client_id, _ = _oauth_settings(provider)
    if not auth_cookie:
        raise HTTPException(401, 'Sign in again')
    state, binding = (secrets.token_urlsafe(32) for _ in range(2))
    if personal:
        state = 'user.' + state
    verifier = secrets.token_urlsafe(32) if provider in ('x', 'youtube') else None
    now = utc_now()
    key = connection_key(provider, actor.id if personal else None)
    revision = (read(key) or {}).get('session_hash')
    pending = {'session_hash': _digest(state), 'binding_hash': _digest(binding),
               'auth_hash': _digest(auth_cookie), 'app_id': client_id,
               'expires_at': now + CONNECT_MS, 'ttl': (now + CONNECT_MS) // 1000}
    if page:
        if provider != 'linkedin' or not linkedin_service.pages_enabled():
            raise HTTPException(409, 'LinkedIn Company Page publishing is unavailable')
        pending['page'] = True
    if revision:
        pending['site_revision'] = revision
    if verifier:
        pending['verifier'] = verifier
    if provider == 'tiktok':
        pending['direct_post'] = get_config().get('tiktok_direct_post') is True
    if provider == 'instagram':
        pending['config_id'] = get_config()['instagram_config_id']
    writes = []
    add_dynamodb_put_transact(writes, _oauth_key(actor, provider, personal), pending)
    add_active_guards(writes, actor.id)
    write(writes)
    return {'connect_url': providers.authorize_url(provider, _callback_url(provider), state, verifier, page)}, binding


def complete_connection(provider, actor, *, state, binding, auth_cookie, code, denied, personal=False):
    authorize(actor, provider, personal=personal)
    if provider == 'telegram':
        raise HTTPException(404, 'This publisher uses Telegram to connect')
    client_id, _ = _oauth_settings(provider)
    if not state or not binding or not auth_cookie or len(state) > 128 or len(binding) > 128:
        raise HTTPException(409, 'Start a new connection')
    pending_key = _oauth_key(actor, provider, personal)
    key = connection_key(provider, actor.id if personal else None)
    pending = read(pending_key)
    now = utc_now()
    if (not pending or pending['expires_at'] <= now or pending.get('claimed') or pending['app_id'] != client_id
            or any(not hmac.compare_digest(pending[field], _digest(value)) for field, value in (
                ('session_hash', state), ('binding_hash', binding), ('auth_hash', auth_cookie)))
            or provider == 'tiktok' and pending.get('direct_post') != (get_config().get('tiktok_direct_post') is True)
            or provider == 'instagram' and pending.get('config_id') != get_config()['instagram_config_id']):
        raise HTTPException(409, 'Start a new connection')
    if not denied and (not code or len(code) > 4096):
        raise HTTPException(422, 'The provider did not approve the connection')
    revision = pending.get('site_revision')
    writes = []
    revision_guard(_check(writes, key), revision)
    add_dynamodb_update_transact(writes, pending_key, {'claimed': True}, add_updated_at=False)
    operation = writes[-1]['Update']
    revision_guard(operation, pending['session_hash'])
    operation['ConditionExpression'] += ' AND expires_at > :now AND attribute_not_exists(claimed)'
    operation['ExpressionAttributeValues'][':now'] = now
    add_active_guards(writes, actor.id)
    write(writes)

    if not denied and provider == 'linkedin' and pending.get('page'):
        return linkedin_service.stage_pages(actor, pending, code, _callback_url(provider), project=True)

    writes = []
    add_dynamodb_delete_transact(writes, pending_key)
    deletion = writes[-1]['Delete']
    revision_guard(deletion, pending['session_hash'])
    deletion['ConditionExpression'] += ' AND expires_at > :now AND claimed = :claimed'
    if not denied:
        tokens, account_id, label = providers.exchange_code(provider, code, _callback_url(provider), pending.get('verifier'))
        connection = {'owner_id': actor.id, 'session_hash': pending['session_hash'],
                      'account_id': account_id, 'app_id': client_id, 'label': label, 'created_at': utc_now()}
        if personal:
            connection['personal'] = True
        connection['encrypted_token'] = _seal(provider, connection, tokens)
        add_dynamodb_put_transact(writes, key, connection)
        revision_guard(writes[-1]['Put'], revision)
    deletion['ExpressionAttributeValues'].update({':now': utc_now(), ':claimed': True})
    add_active_guards(writes, actor.id)
    try:
        write(writes)
    except HTTPException:
        if provider == 'x' and not denied:
            logger.warning('X OAuth connection save failed')
        raise
    return not denied


def select_linkedin_page(actor, auth_cookie, body):
    authorize(actor, 'linkedin')
    pending_key = _user_key(actor.id, 'PROJECT_OAUTH#linkedin')
    pending = read(pending_key)
    page, token, expiry = linkedin_service.selected_page(actor, pending, auth_cookie, body, project=True)
    connection = {'owner_id': actor.id, 'session_hash': pending['session_hash'], 'page': True,
                  'account_id': page['id'], 'app_id': pending['app_id'], 'created_at': utc_now(),
                  'label': 'Company Page · ' + page['name']}
    connection['encrypted_token'] = _seal('linkedin', connection, {'access_token': token, 'expires_at': expiry})
    writes = []
    add_dynamodb_delete_transact(writes, pending_key)
    deletion = writes[-1]['Delete']
    revision_guard(deletion, pending['session_hash'])
    deletion['ConditionExpression'] += ' AND expires_at > :now AND claimed = :claimed'
    deletion['ExpressionAttributeValues'].update({':now': utc_now(), ':claimed': True})
    add_dynamodb_put_transact(writes, connection_key('linkedin'), connection)
    revision_guard(writes[-1]['Put'], pending.get('site_revision'))
    add_active_guards(writes, actor.id)
    write(writes)
    return {'connected': True}


def disconnect(provider, actor, *, personal=False):
    authorize(actor, provider, personal=personal)
    key = connection_key(provider, actor.id if personal else None)
    current = read(key)
    writes = []
    add_dynamodb_put_transact(writes, key, {'session_hash': secrets.token_hex(32)})
    revision_guard(writes[-1]['Put'], (current or {}).get('session_hash'))
    add_active_guards(writes, actor.id)
    write(writes)
    return {'connected': False, 'configured': connection_status(provider, actor, personal=personal)['configured']}


def _require_connection(provider, owner_id=None):
    connection = _active_connection(provider, owner_id)
    if not connection:
        raise HTTPException(409, 'Connect the account')
    return connection


def _update_connection(provider, actor, connection, changes, condition=None, values=None):
    writes = []
    key = connection_key(provider, actor.id if connection.get('personal') else None)
    add_dynamodb_update_transact(writes, key, changes, add_updated_at=False)
    operation = writes[-1]['Update']
    revision_guard(operation, connection['session_hash'])
    if condition:
        operation['ConditionExpression'] += ' AND ' + condition
        operation['ExpressionAttributeValues'].update(values)
    add_active_guards(writes, actor.id, connection['owner_id'])
    write(writes)


def _access_token(provider, actor, connection, *, rejected_token=None):
    tokens = _unseal(provider, connection)
    now = utc_now()
    rejected = tokens['access_token'] == rejected_token
    if not providers.should_refresh(provider, tokens, now, rejected=rejected):
        if rejected or tokens.get('expires_at', now + 1) <= now:
            raise HTTPException(409, 'Reconnect the expired account')
        return tokens['access_token']

    lease = now + (75_000 if provider == 'instagram' else 60_000)
    _update_connection(provider, actor, connection, {'refreshing_until': lease},
                       'encrypted_token = :previous AND (attribute_not_exists(refreshing_until) OR refreshing_until < :now)',
                       {':previous': connection['encrypted_token'], ':now': now})
    changes = {'refreshing_until': None}
    try:
        fresh = providers.refresh(provider, tokens, connection['account_id'])
        changes['encrypted_token'] = _seal(provider, connection, fresh)
    except HTTPException:
        _update_connection(provider, actor, connection, changes, 'refreshing_until = :lease', {':lease': lease})
        raise
    _update_connection(provider, actor, connection, changes, 'refreshing_until = :lease', {':lease': lease})
    return fresh['access_token']


def pinterest_boards(actor):
    authorize(actor, 'pinterest')
    connection = _require_connection('pinterest')
    token = _access_token('pinterest', actor, connection)
    return providers.pinterest_boards(token, connection)


def select_pinterest_board(actor, board_id):
    authorize(actor, 'pinterest')
    if not isinstance(board_id, str) or not board_id.isascii() or not board_id.isdecimal() or len(board_id) > 30:
        raise HTTPException(422, 'Choose a public Pinterest board')
    connection = _require_connection('pinterest')
    token = _access_token('pinterest', actor, connection)
    providers.check_pinterest_board(token, connection, board_id)
    _update_connection('pinterest', actor, connection, {'board_id': board_id})
    return {'saved': True, 'board_id': board_id}


def _guard_publish(writes, provider, connection, article, actor):
    guard = _check(writes, connection_key(provider, actor.id if connection.get('personal') else None))
    revision_guard(guard, connection['session_hash'])
    if provider == 'pinterest':
        guard['ConditionExpression'] += ' AND board_id = :board'
        guard['ExpressionAttributeValues'][':board'] = connection['board_id']
    _check(writes, (f'POST#{article.id}', 'META'), '#status = :published AND user_id = :owner',
           {':published': ArticleStatus.PUBLISHED, ':owner': article.owner_id}, {'#status': 'status'})
    add_active_guards(writes, actor.id, connection['owner_id'])


def _save_receipt(key, changes):
    writes = []
    add_dynamodb_update_transact(writes, key, {**changes, 'running': None}, add_updated_at=False)
    writes[-1]['Update']['ConditionExpression'] = 'attribute_exists(pk) AND running = :running'
    writes[-1]['Update']['ExpressionAttributeValues'][':running'] = True
    write(writes)


def _remember(provider, article, actor, request, link, result, personal):
    if result.get('status') == 'delivered':
        field = 'tiktok_inbox_at' if personal else 'tiktok_site_inbox_at'
        try:
            writes = []
            add_dynamodb_update_transact(writes, (f'POST#{article.id}', 'META'),
                                         {field: result['delivered_at']}, add_updated_at=False)
            operation = writes[-1]['Update']
            operation['ConditionExpression'] = ('user_id = :owner AND #status = :published AND '
                                                '(attribute_not_exists(#delivery) OR #delivery < :time)')
            operation['ExpressionAttributeNames'].update({'#delivery': field, '#status': 'status'})
            operation['ExpressionAttributeValues'].update({':time': result['delivered_at'], ':owner': article.owner_id,
                                                           ':published': ArticleStatus.PUBLISHED})
            write(writes)
        except HTTPException as error:
            if error.status_code != 409:
                logger.warning('Could not save TikTok inbox delivery')
        except Exception:
            logger.warning('Could not save TikTok inbox delivery')
        return result
    if result.get('shared'):
        return remember_article_share(
            article, provider if personal else f'{provider}_site', result, actor=actor, request=request,
            article_url=link, event_id=result['event_marker'], post_url=result.get('post_url'),
        )
    return result


def publish(provider, article, actor, request, event_id, *, personal=False, payload=None,
            expected_session=None, expected_board=None, caption=None, creative=None):
    authorize(actor, provider, personal=personal)
    if provider == 'youtube':
        raise HTTPException(404, 'YouTube does not support article publishing')
    if personal:
        authorize_article_owner(article, actor)
    if article.status != ArticleStatus.PUBLISHED:
        raise HTTPException(404, 'Only published articles can be shared')
    try:
        event_id = str(UUID(event_id))
    except (TypeError, ValueError, AttributeError):
        raise HTTPException(422, 'Invalid publishing request') from None
    link = get_article_url(request, article, absolute=True)
    prefix = 'PERSONAL_PUBLISH' if personal else 'PROJECT_PUBLISH'
    key = _user_key(actor.id, f'{prefix}#{provider}#{event_id}')
    now = utc_now()
    previous = read(key)
    if previous:
        if previous['article_id'] != article.id:
            raise HTTPException(409, 'This publishing request belongs to another article')
        if 'result' in previous:
            result = dict(previous['result'])
            if 'post_url' in result:
                result['post_url'] = confirmed_social_post_url(provider, result['post_url'])
            if result['status'] == 'failed':
                raise HTTPException(int(result['code']), result['message'])
            return _remember(provider, article, actor, request, link, result, personal)
        if previous.get('running') or previous['expires_at'] <= now:
            return {'shared': False, 'status': 'unconfirmed'}
        if previous['next_at'] > now:
            return {'shared': False, 'status': 'processing', 'retry_after': (int(previous['next_at']) - now + 999) // 1000}

    connection = _require_connection(provider, actor.id) if personal else _require_connection(provider)
    if expected_session and (connection['session_hash'] != expected_session or
                             provider == 'pinterest' and connection.get('board_id') != expected_board):
        raise HTTPException(409, 'The scheduled destination changed')
    if previous and previous['session_hash'] != connection['session_hash']:
        raise HTTPException(409, 'The connection changed. Check the destination before starting again')
    if previous and previous['progress'].get('creative') and (personal or not expected_session):
        raise HTTPException(409, 'Only the scheduler can continue this publishing request')
    if provider == 'pinterest' and (not connection.get('board_id') or
            previous and previous.get('board_id') != connection['board_id']):
        raise HTTPException(409, 'Choose a public project board in Utils and start a new publishing request')

    def check_destination():
        checks = []
        _guard_publish(checks, provider, connection, article, actor)
        write(checks)

    def renew(rejected_token):
        current = _require_connection(provider, actor.id if personal else None)
        if (_identity(provider, current) != _identity(provider, connection)
                or provider == 'pinterest' and current.get('board_id') != connection.get('board_id')):
            raise HTTPException(409, 'The publishing destination changed')
        fresh = _access_token(provider, actor, current, rejected_token=rejected_token)
        if fresh == rejected_token:
            raise HTTPException(409, 'Reconnect the account before publishing')
        check_destination()
        return fresh

    token = _access_token(provider, actor, connection) if provider != 'telegram' else None
    if provider not in ('telegram', 'linkedin'):
        token = RenewableCredential(token, renew)
    state = previous['progress'] if previous else {
        'title': article.title, 'description': html_to_text(article.preview or '')[:500],
        'link': link, 'media': article_media(article, request),
    }
    if not previous and (caption is not None or creative is not None):
        if personal or not expected_session:
            raise HTTPException(422, 'Custom captions require a scheduled project post')
        if creative is None:
            state['caption'] = validate_caption(provider, article, caption)
        else:
            creative = validate_creative(provider, creative)
            state['creative'] = creative
            state['link'] = campaign_url(link, creative['campaign'])
            state['caption'] = validate_caption(provider, article, caption, campaign=creative['campaign'])
            if creative['format'] == 'diagram':
                image = creative['images'][0]
                state['media'] = [{'format': 'image', 'url': image,
                                   'filename': 'social-lessons/' + image.rsplit('/', 1)[-1],
                                   'alt_text': creative['alt_text'][0]}]
    if provider == 'tiktok' and not previous:
        payload = payload or {}
        cover = providers.tiktok_cover(state['media'])
        direct = get_config().get('tiktok_direct_post') is True
        review_key = _digest(json.dumps([article.id, connection['session_hash'], cover, direct]))
        creator = providers.tiktok_creator(token) if direct else {'nickname': connection['label']}
        if payload.get('prepare') is True:
            return {'status': 'review', 'creator': creator, 'review_key': review_key, 'cover': cover,
                    'direct': direct, 'title': state['title'][:90], 'description': state['description']}
        if payload.get('acknowledged') is not True or payload.get('review_key') != review_key:
            raise HTTPException(422, 'Review the current cover and confirm sharing it to TikTok')
        state.update(direct=direct, post_info={})
        if direct:
            settings = payload.get('settings')
            info = providers.tiktok_post_info(creator, settings)
            state.update(post_info=info, username=creator['username'], ai_generated=settings.get('ai_generated') is True,
                         public=info['privacy_level'] == 'PUBLIC_TO_EVERYONE')
    writes = []
    if previous:
        add_dynamodb_update_transact(writes, key, {'running': True, 'step': int(previous['step']) + 1},
                                    add_updated_at=False)
        operation = writes[-1]['Update']
        operation['ConditionExpression'] = '#new_step = :previous AND attribute_not_exists(running)'
        operation['ExpressionAttributeValues'][':previous'] = previous['step']
    else:
        receipt = {'article_id': article.id, 'session_hash': connection['session_hash'], 'running': True,
                   'step': 0, 'expires_at': now + SHARE_MS, 'ttl': now // 1000 + RECEIPT_SECONDS}
        if provider == 'pinterest':
            receipt['board_id'] = connection['board_id']
        add_dynamodb_put_transact(writes, key, receipt, new_pk_only=True)
    _guard_publish(writes, provider, connection, article, actor)
    write(writes)

    try:
        result = providers.advance(provider, state, token, connection, article, request,
                                   before_telegram_post=check_destination)
        # The worker can prepare six unpublished JPEGs in one invocation. Claim each
        # successive container and recheck authorization before sending its request.
        while result.get('next_container'):
            step = len(state['children'])
            writes = []
            add_dynamodb_update_transact(writes, key, {'step': step}, add_updated_at=False)
            operation = writes[-1]['Update']
            operation['ConditionExpression'] = '#new_step = :previous AND running = :active'
            operation['ExpressionAttributeValues'].update({':previous': step - 1, ':active': True})
            _guard_publish(writes, provider, connection, article, actor)
            write(writes)
            result = providers.advance(provider, state, token, connection, article, request,
                                       before_telegram_post=check_destination)
    except HTTPException as error:
        if error.status_code < 500:
            _save_receipt(key, {'result': {'status': 'failed', 'code': error.status_code, 'message': error.detail},
                                'progress': None})
            raise
        result = {}
    if 'retry_after' in result:
        delay = result['retry_after']
        _save_receipt(key, {'progress': state, 'next_at': utc_now() + delay * 1000})
        return {'shared': False, 'status': 'processing', 'retry_after': delay}
    if 'post_url' in result:
        result['post_url'] = confirmed_social_post_url(provider, result['post_url'])
    confirmed = bool(result.get('post_id'))
    result.update(shared=confirmed, status='published' if confirmed else 'unconfirmed')
    if result.get('draft_id'):
        result.update(status='delivered', delivered_at=utc_now())
    if confirmed:
        result['event_marker'] = f"{connection['account_id']}:{result['post_id']}"
        result['shared_at'] = utc_now()
        if 'creative' in state:
            result.update(campaign=state['creative']['campaign'], creative_format=state['creative']['format'])
    try:
        _save_receipt(key, {'result': result, 'progress': None})
    except Exception:
        logger.warning('Could not save %s publishing receipt', provider)
    return _remember(provider, article, actor, request, link, result, personal)
