"""Official provider transports for project article sharing."""

import base64
import hashlib
import hmac
import json
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from botocore.exceptions import ClientError

import linkedin_service
import pinterest_service
import threads_sharing_service
from app_config import get_config, get_static_files_dir, get_static_s3_bucket
from publishing_credentials import CredentialRejected, authenticated_call
from social_post_urls import confirmed_social_post_url
from shared_utils import find_category, logger, utc_now
from web import HTTPException

PROVIDERS = {
    'telegram': None,
    'threads': ('threads_app_id', 'threads_app_secret', 'https://www.threads.com/oauth/authorize',
                'threads_basic,threads_content_publish'),
    'pinterest': ('pinterest_app_id', 'pinterest_app_secret', 'https://www.pinterest.com/oauth/',
                  ','.join(pinterest_service.PUBLISH_SCOPES)),
    'linkedin': ('linkedin_app_id', 'linkedin_app_secret', 'https://www.linkedin.com/oauth/v2/authorization',
                 'openid profile w_member_social'),
    'instagram': ('instagram_app_id', 'instagram_app_secret', 'https://www.facebook.com/dialog/oauth',
                  'instagram_basic,instagram_content_publish'),
    'tiktok': ('tiktok_client_key', 'tiktok_client_secret', 'https://www.tiktok.com/v2/auth/authorize/',
               'user.info.basic,video.upload'),
    'x': ('x_client_id', 'x_client_secret', 'https://x.com/i/oauth2/authorize',
          'tweet.read tweet.write users.read media offline.access'),
    'youtube': ('youtube_client_id', 'youtube_client_secret', 'https://accounts.google.com/o/oauth2/v2/auth',
                'https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.upload'),
}
IG_API = 'https://graph.facebook.com/v27.0'
TIKTOK_PRIVACY = ('PUBLIC_TO_EVERYONE', 'MUTUAL_FOLLOW_FRIENDS', 'FOLLOWER_OF_CREATOR', 'SELF_ONLY')
TIKTOK = 'https://open.tiktokapis.com/v2'
X_API = 'https://api.x.com/2'
DAY_MS = 86_400_000
TIKTOK_ERRORS = {
    'url_ownership_unverified': 'Verify the article media domain in the TikTok developer app',
    'scope_not_authorized': 'Reconnect TikTok and grant the requested publishing permission',
    'access_token_invalid': 'Reconnect the TikTok account',
    'unaudited_client_can_only_post_to_private_accounts': 'TikTok restricts this app to private test posts until its audit passes',
    'privacy_level_option_mismatch': 'Choose a visibility option currently available on this TikTok account',
    'file_format_check_failed': 'TikTok rejected the cover image format',
    'picture_size_check_failed': 'TikTok rejected the photo dimensions',
    'spam_risk_too_many_pending_share': 'Finish or remove pending TikTok drafts before sending another',
}


def _credentials(provider):
    client_key, secret_key, _, _ = PROVIDERS[provider]
    config = get_config()
    return config.get(client_key), config.get(secret_key)


def oauth_settings(provider):
    config = get_config()
    client, secret = _credentials(provider)
    cipher = config.get(f'{provider}_token_encryption_key')
    if not all(isinstance(item, str) and item.strip() for item in (client, secret, cipher)):
        raise HTTPException(503, 'Project publishing is unavailable')
    for name in ('api_base_url', 'web_base_url'):
        parts = urlsplit(config.get(name) or '')
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise HTTPException(503, 'Project publishing requires HTTPS API and website origins')
    if provider == 'instagram' and not all(re.fullmatch(r'[0-9]+', value or '')
                                           for value in (client, config.get('instagram_config_id'))):
        raise HTTPException(503, 'Project Instagram publishing requires a Meta Login configuration')
    if provider == 'linkedin':
        linkedin_service._settings()
    return client, cipher


def _scopes(provider):
    if provider == 'tiktok' and get_config().get('tiktok_direct_post') is True:
        return 'user.info.basic,video.publish'
    return PROVIDERS[provider][-1]


def authorize_url(provider, redirect, state, verifier, page=False):
    client, _ = _credentials(provider)
    _, _, url, _ = PROVIDERS[provider]
    query = {'client_id': client, 'response_type': 'code', 'redirect_uri': redirect, 'state': state}
    if provider == 'instagram':
        query.update(config_id=get_config()['instagram_config_id'], override_default_response_type='true', prompt='login')
    else:
        query['scope'] = linkedin_service.PAGE_SCOPES if page else _scopes(provider)
    if provider == 'tiktok':
        query['client_key'] = query.pop('client_id')
    if provider == 'youtube':
        query.update(access_type='offline', prompt='consent select_account')
    if provider in ('x', 'youtube'):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        query.update(code_challenge=challenge, code_challenge_method='S256')
    return url + '?' + urlencode(query)


class Unconfirmed(HTTPException):
    """The provider did not establish the remote outcome."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _error_details(error):
    # A provider may echo a caption, signed URL or credential. Never log the body.
    try:
        details = json.loads(error.read(16384))
        return details.get('error', details)
    except (ValueError, TypeError, AttributeError, OSError, RecursionError):
        return None


def _instagram_error(url, query, error, status):
    endpoint = urlsplit(url).path.rsplit('/', 1)[-1]
    if endpoint in ('media', 'media_publish', 'access_token', 'debug_token', 'assigned_instagram_accounts'):
        operation = endpoint
    else:
        operation = {'status_code': 'container_status', 'permalink': 'permalink',
                     'client_business_id': 'business_lookup'}.get((query or {}).get('fields'), 'lookup')
    context = {'provider': 'instagram', 'operation': operation, 'http_status': status}
    if isinstance(error, dict):
        for key in ('code', 'error_subcode'):
            if type(error.get(key)) is int and 0 <= error[key] <= 2**31 - 1:
                context[key] = error[key]
        trace = error.get('fbtrace_id')
        if isinstance(trace, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', trace):
            context['fbtrace_id'] = trace
    code = context.get('code')
    if code == 4 and context.get('error_subcode') == 2207051:
        description = 'Instagram restricted publishing for suspected spam'
    elif code in (102, 190):
        description = 'Instagram rejected the session or access token'
    elif code in (3, 10) or code in range(200, 300):
        description = 'Instagram permission or app capability missing'
    elif code in (4, 17, 341, 613):
        description = 'Instagram request limit reached'
    elif code == 368:
        description = 'Instagram temporarily blocked this action'
    else:
        description = 'Instagram request failed'
    context['description'] = description
    logger.warning(description, extra={'context': context})
    if status == 400 and code in (102, 190):
        raise CredentialRejected(409, 'Reconnect Instagram and check publishing access') from None


def _tiktok_error(error, status=None):
    code = error.get('code') if isinstance(error, dict) else error
    if not isinstance(code, str) or code not in TIKTOK_ERRORS:
        return
    logger.warning('TikTok rejected the request', extra={'context': {'code': code, 'http_status': status}})
    if code == 'access_token_invalid' and status in (None, 401):
        raise CredentialRejected(409, TIKTOK_ERRORS[code]) from None
    if status is None or 400 <= status < 500 and status != 429:
        raise HTTPException(409 if code in ('scope_not_authorized', 'access_token_invalid') else 422,
                            TIKTOK_ERRORS[code]) from None


def provider_call(url, *, method='GET', token=None, query=None, form=None, payload=None, basic=None):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    elif basic:
        headers['Authorization'] = 'Basic ' + base64.b64encode(basic.encode()).decode()
    if query:
        url += '?' + urlencode(query)
    data = None
    if form is not None:
        data = urlencode(form).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    elif payload is not None:
        data = json.dumps(payload).encode()
        headers['Content-Type'] = 'application/json'
    try:
        with build_opener(NoRedirect).open(Request(url, data=data, headers=headers, method=method),
                                         timeout=10) as remote:
            result = json.load(remote)
    except HTTPError as error:
        if url.startswith(IG_API + '/'):
            _instagram_error(url, query, _error_details(error), error.code)
        elif url.startswith(TIKTOK + '/'):
            _tiktok_error(_error_details(error), error.code)
        else:
            logger.warning('Project publisher returned HTTP %s', error.code)
        if token and error.code == 401 and url.startswith(X_API + '/'):
            raise CredentialRejected(409, 'Reconnect X and check publishing access') from None
        if error.code in (401, 403):
            raise HTTPException(409, 'Reconnect the account and check publishing access') from None
        if error.code == 429:
            raise HTTPException(429, 'The provider rate limit was reached. Wait before trying again') from None
        if error.code in (400, 404, 413, 422):
            raise HTTPException(422, 'The provider rejected this request. Check account access and media') from None
        raise Unconfirmed(502, 'The provider did not confirm the request') from None
    except (URLError, OSError, ValueError):
        raise Unconfirmed(502, 'The provider did not confirm the request') from None
    if url.startswith(TIKTOK + '/') and isinstance(result, dict):
        error = result.get('error')
        if isinstance(error, dict) and error.get('code') == 'ok' and isinstance(result.get('data'), dict):
            return result['data']
        if not error and url.startswith(TIKTOK + '/oauth/token/') and result.get('access_token'):
            return result
        if not result.get('data'):
            _tiktok_error(error or result)
        raise Unconfirmed(502, 'TikTok did not confirm the request')
    if url.startswith(IG_API + '/') and isinstance(result, dict) and result.get('error'):
        _instagram_error(url, query, result['error'], 200)
    if not isinstance(result, dict) or result.get('error') or (result.get('errors') and not result.get('data')):
        raise Unconfirmed(502, 'The provider returned an incomplete response')
    return result


def _required_text(value, field):
    if not isinstance(value, str) or not value:
        raise Unconfirmed(502, f'The provider did not confirm the {field}')
    return value


def _account_id(value):
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or value in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9_~.-]{1,128}', value):
        raise Unconfirmed(502, 'The provider did not confirm an account or media identifier')
    return value


def _numeric_post_id(value):
    identifier = _account_id(value)
    if not identifier.isascii() or not identifier.isdecimal() or int(identifier) <= 0:
        raise Unconfirmed(502, 'The provider did not confirm a post identifier')
    return identifier


def _check_scopes(provider, granted):
    if isinstance(granted, str):
        granted = re.split(r'[ ,]+', granted)
    if provider == 'x' and isinstance(granted, list):
        # X renamed media.write to media. Older grants can still use the alias.
        granted = ['media' if scope == 'media.write' else scope for scope in granted]
    expected = set(re.split(r'[ ,]+', _scopes(provider)))
    if not isinstance(granted, list) or not expected.issubset(granted):
        if provider == 'x':
            missing = sorted(expected.difference(granted)) if isinstance(granted, list) else None
            logger.warning('X OAuth permission check failed', extra={'context': {'missing_scopes': missing}})
        raise HTTPException(409, 'Connect again and grant the requested publishing permissions')


def _instagram_call(path, token, **kwargs):
    # Build a fresh proof for the exact request if Meta rejected the first credential.
    return authenticated_call(_instagram_request, path, token=token, **kwargs)


def _instagram_request(path, *, token, query=None, **kwargs):
    _, secret = _credentials('instagram')
    proof = hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()
    return provider_call(IG_API + path, token=token, query={**(query or {}), 'appsecret_proof': proof}, **kwargs)


def _instagram_connection(code, redirect, client_id, secret):
    response = provider_call(IG_API + '/oauth/access_token', query={
        'client_id': client_id, 'client_secret': secret, 'code': code, 'redirect_uri': redirect,
    })
    return _instagram_identity(response, client_id, secret)


def _instagram_identity(response, client_id, secret):
    access = _required_text(response.get('access_token'), 'access token')
    details = provider_call(IG_API + '/debug_token', token=f'{client_id}|{secret}', query={'input_token': access}).get('data')
    if not isinstance(details, dict) or details.get('is_valid') is not True or str(details.get('app_id')) != client_id:
        raise HTTPException(409, 'Meta did not confirm the Instagram authorization. Connect again')
    scopes = details.get('scopes')
    if not isinstance(scopes, list):
        scopes = []
    _check_scopes('instagram', scopes)
    accounts = _instagram_call('/me/assigned_instagram_accounts', access, query={'fields': 'id,username', 'limit': 2})
    entries = accounts.get('data')
    if not isinstance(entries, list):
        raise Unconfirmed(502, 'Meta did not confirm the selected Instagram account')
    if len(entries) != 1 or (accounts.get('paging') or {}).get('next'):
        raise HTTPException(422, 'Connect again and select one Instagram account')
    account = entries[0]
    if not isinstance(account, dict):
        raise Unconfirmed(502, 'Meta did not confirm the selected Instagram account')
    business = _instagram_call('/me', access, query={'fields': 'client_business_id'})
    tokens = {'access_token': access, 'config_id': get_config()['instagram_config_id'],
              'business_id': _account_id(business.get('client_business_id'))}
    now = utc_now()
    expiries = [value * 1000 for value in (details.get('expires_at'), details.get('data_access_expires_at'))
                if type(value) is int and value > 0]
    lifetime = response.get('expires_in')
    if type(lifetime) is int and lifetime > 0:
        expiries.append(now + lifetime * 1000)
    if expiries:
        tokens['expires_at'] = min(expiries)
        if tokens['expires_at'] <= now:
            raise HTTPException(409, 'The Instagram authorization expired. Connect again')
    return tokens, _account_id(account.get('id')), _required_text(account.get('username'), 'account name')[:128]


def _tokens(response, *, refresh_required=True):
    access = _required_text(response.get('access_token'), 'access token')
    lifetime = response.get('expires_in')
    if type(lifetime) is not int or lifetime <= 0:
        raise Unconfirmed(502, 'The provider did not confirm token expiry')
    token = {'access_token': access, 'expires_at': utc_now() + lifetime * 1000}
    if refresh_required or response.get('refresh_token'):
        token['refresh_token'] = _required_text(response.get('refresh_token'), 'refresh token')
    refresh_lifetime = response.get('refresh_expires_in')
    if type(refresh_lifetime) is int and refresh_lifetime > 0:
        token['refresh_expires_at'] = utc_now() + refresh_lifetime * 1000
    return token


def refresh_instagram(previous, account_id):
    client_id, secret = _credentials('instagram')
    result = provider_call(IG_API + '/oauth/access_token', query={
        'grant_type': 'fb_exchange_token', 'client_id': client_id, 'client_secret': secret,
        'set_token_expires_in_60_days': 'true', 'fb_exchange_token': previous['access_token'],
    })
    tokens, renewed_account_id, _ = _instagram_identity(result, client_id, secret)
    if renewed_account_id != account_id or tokens['business_id'] != previous['business_id']:
        raise HTTPException(409, 'Meta returned a different Instagram account. Check the connection')
    return tokens


def _x_token(form):
    client, secret = _credentials('x')
    return provider_call(X_API + '/oauth2/token', method='POST',
                         basic=f'{quote(client, safe="")}:{quote(secret, safe="")}',
                         form={**form, 'client_id': client})


def _pinterest_tokens(response):
    _check_scopes('pinterest', response.get('scope'))
    saved = _tokens(response)
    deadline = response.get('refresh_token_expires_at')
    if type(deadline) is int and deadline > 0:
        saved['refresh_expires_at'] = deadline * 1000
    return saved


def _threads_token(response):
    saved = _tokens(response, refresh_required=False)
    saved['refreshed_at'] = utc_now()
    return saved


def _youtube_tokens(response, previous=None):
    scope = response.get('scope')
    required = set(_scopes('youtube').split())
    if previous is None or 'scope' in response:
        if not isinstance(scope, str) or set(scope.split()) != required:
            raise HTTPException(409, 'Connect again and allow channel access and video uploads')
    elif previous.get('upload_enabled') is not True:
        raise HTTPException(409, 'Reconnect YouTube and allow video uploads')
    tokens = {**(previous or {}), **_tokens(response, refresh_required=previous is None), 'upload_enabled': True}
    if any(not value.isascii() or not value.isprintable() or ' ' in value
           for value in (tokens['access_token'], tokens['refresh_token'])):
        raise Unconfirmed(502, 'Google returned an invalid credential')
    if 'refresh_token_expires_in' in response:
        lifetime = response['refresh_token_expires_in']
        if type(lifetime) is not int or lifetime <= 0:
            raise Unconfirmed(502, 'Google did not confirm refresh token expiry')
        tokens['refresh_expires_at'] = utc_now() + lifetime * 1000

    return tokens


def youtube_channel(token):
    result = provider_call('https://www.googleapis.com/youtube/v3/channels', token=token,
                           query={'part': 'snippet', 'mine': 'true',
                                  'fields': 'nextPageToken,pageInfo(totalResults),items(id,snippet(title,customUrl))'})
    items = result.get('items')
    page = result.get('pageInfo', {})
    if (not isinstance(items, list) or len(items) != 1 or result.get('nextPageToken')
            or not isinstance(page, dict) or page.get('totalResults', 1) != 1):
        raise HTTPException(409, 'Select one YouTube channel and connect again')
    item = items[0]
    if not isinstance(item, dict) or not isinstance(item.get('snippet'), dict):
        raise Unconfirmed(502, 'YouTube did not confirm the channel')
    channel_id = _required_text(item.get('id'), 'YouTube channel ID')
    if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}', channel_id):
        raise Unconfirmed(502, 'YouTube returned an invalid channel ID')
    expected = get_config().get('youtube_channel_id')
    if expected and channel_id != expected:
        raise HTTPException(409, 'Choose the configured project YouTube channel and connect again')
    snippet = item['snippet']
    title = _required_text(snippet.get('title'), 'YouTube channel name').strip()
    if not title or not title.isprintable():
        raise Unconfirmed(502, 'YouTube returned an invalid channel name')
    custom_url = snippet.get('customUrl', '')
    handle = custom_url if isinstance(custom_url, str) and re.fullmatch(r'@[\w.·-]{1,100}', custom_url) else ''
    return channel_id, title[:128], handle


def _youtube_connection(grant, verifier, client, secret):
    if not verifier:
        raise HTTPException(409, 'Start a new YouTube connection')
    response = provider_call('https://oauth2.googleapis.com/token', method='POST',
                             form={**grant, 'client_id': client, 'client_secret': secret, 'code_verifier': verifier})
    tokens = _youtube_tokens(response)
    channel_id, title, handle = youtube_channel(tokens['access_token'])
    tokens['handle'] = handle
    return tokens, channel_id, title


def exchange_code(provider, code, redirect, verifier):
    client, secret = _credentials(provider)
    grant = {'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect}
    if provider == 'instagram':
        return _instagram_connection(code, redirect, client, secret)
    if provider == 'youtube':
        return _youtube_connection(grant, verifier, client, secret)
    if provider == 'threads':
        call = threads_sharing_service.threads_call
        short = call('/oauth/access_token', method='POST', **grant, client_id=client, client_secret=secret)
        tokens = _threads_token(call('/access_token', access_token=_required_text(short.get('access_token'), 'access token'),
                                     grant_type='th_exchange_token', client_secret=secret))
        profile = call('/v1.0/me', token=tokens['access_token'], fields='id,username')
        account, label = profile.get('id'), profile.get('username')
        if short.get('user_id') and str(short['user_id']) != str(account):
            raise HTTPException(409, 'Threads returned a different account. Connect again')
    elif provider == 'pinterest':
        tokens = _pinterest_tokens(pinterest_service.pinterest_call('/oauth/token', method='POST', form=grant))
        profile = pinterest_service.pinterest_call('/user_account', token=tokens['access_token'])
        account, label = profile.get('id'), profile.get('username')
    elif provider == 'linkedin':
        call = linkedin_service.linkedin_call
        response = call('/oauth/v2/accessToken', form={**grant, 'client_id': client, 'client_secret': secret})
        if response.get('scope'):
            _check_scopes(provider, response['scope'])
        tokens = _tokens(response, refresh_required=False)
        profile = call('/v2/userinfo', token=tokens['access_token'])
        account, label = profile.get('sub'), profile.get('name')
    elif provider == 'tiktok':
        response = provider_call(TIKTOK + '/oauth/token/', method='POST',
                                 form={**grant, 'client_key': client, 'client_secret': secret})
        _check_scopes(provider, response.get('scope'))
        tokens = _tokens(response)
        tokens['direct_post'] = get_config().get('tiktok_direct_post') is True
        profile = provider_call(TIKTOK + '/user/info/', token=tokens['access_token'],
                                query={'fields': 'open_id,display_name'}).get('user') or {}
        account, label = profile.get('open_id'), profile.get('display_name')
        if account != response.get('open_id'):
            raise HTTPException(409, 'TikTok returned a different account. Connect again')
    else:
        response = _x_token({**grant, 'code_verifier': verifier})
        _check_scopes(provider, response.get('scope'))
        tokens = _tokens(response)
        profile = provider_call(X_API + '/users/me', token=tokens['access_token']).get('data') or {}
        account, label = profile.get('id'), profile.get('username')
    return tokens, _account_id(account), _required_text(label, 'account name')[:128]


def should_refresh(provider, tokens, now, *, rejected=False):
    expiry = tokens.get('expires_at')
    if provider == 'threads':
        return bool(expiry and now < expiry and (rejected or expiry <= now + 7 * DAY_MS)
                    and now - tokens.get('refreshed_at', now) >= DAY_MS)
    if provider == 'instagram':
        return bool(expiry and now < expiry and (rejected or expiry <= now + 3 * DAY_MS))
    margin = 900_000 if provider == 'youtube' else 60_000
    return bool((rejected or expiry and expiry <= now + margin) and tokens.get('refresh_token')
                and tokens.get('refresh_expires_at', now + 1) > now)


def refresh(provider, previous, account_id):
    if provider == 'instagram':
        return refresh_instagram(previous, account_id)
    if provider == 'threads':
        return _threads_token(threads_sharing_service.threads_call(
            '/refresh_access_token', access_token=previous['access_token'], grant_type='th_refresh_token',
        ))
    grant = {'grant_type': 'refresh_token', 'refresh_token': previous['refresh_token']}
    if provider == 'youtube':
        client, secret = _credentials(provider)
        response = provider_call('https://oauth2.googleapis.com/token', method='POST',
                                 form={**grant, 'client_id': client, 'client_secret': secret})
        return _youtube_tokens(response, previous)
    if provider == 'pinterest':
        return _pinterest_tokens(pinterest_service.pinterest_call('/oauth/token', method='POST', form=grant))
    if provider == 'linkedin':
        client, secret = _credentials(provider)
        response = linkedin_service.linkedin_call('/oauth/v2/accessToken',
                                                  form={**grant, 'client_id': client, 'client_secret': secret})
        if response.get('scope'):
            _check_scopes(provider, response['scope'])
        fresh = _tokens(response, refresh_required=False)
        fresh.setdefault('refresh_token', previous['refresh_token'])
        if previous.get('refresh_expires_at'):
            fresh['refresh_expires_at'] = min(previous['refresh_expires_at'],
                                             fresh.get('refresh_expires_at', previous['refresh_expires_at']))
        return fresh
    if provider == 'tiktok':
        client, secret = _credentials(provider)
        result = provider_call(TIKTOK + '/oauth/token/', method='POST',
                               form={**grant, 'client_key': client, 'client_secret': secret})
        if result.get('open_id') != account_id:
            raise HTTPException(409, 'Reconnect the TikTok account')
        _check_scopes(provider, result.get('scope'))
        return {**_tokens(result), 'direct_post': previous.get('direct_post', False)}
    if provider == 'x':
        return _tokens(_x_token(grant))
    raise HTTPException(404, 'Unknown article publisher')


def pinterest_boards(token, connection):
    return pinterest_service._list_owned_boards(token, {**connection, 'username': connection['label']})


def check_pinterest_board(token, connection, board_id):
    board = pinterest_service.pinterest_call('/boards/' + board_id, token=token)
    if (str(board.get('id')) != board_id or
            not pinterest_service._public_owned_board(board, {'username': connection['label']})):
        raise HTTPException(422, 'Choose a public board owned by the project Pinterest account')


def _public_cover(media):
    if not media:
        raise HTTPException(422, 'Add a public HTTPS cover image before sharing to this account')
    parts = urlsplit(media[0]['url'])
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        raise HTTPException(422, 'This publisher needs a public HTTPS cover image')
    return media[0]


def _cover_bytes(filename, max_bytes):
    if not re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9]+|social-lessons/[a-f0-9]{64}\.jpg', filename):
        raise HTTPException(422, 'Upload the cover to SysDesPro before using this publisher')
    try:
        if bucket := get_static_s3_bucket():
            from api_utils import get_s3_client

            body = get_s3_client().get_object(Bucket=bucket, Key=filename)['Body']
            try:
                data = body.read(max_bytes + 1)
            finally:
                body.close()
        else:
            with (Path(get_static_files_dir()) / filename).open('rb') as file:
                data = file.read(max_bytes + 1)
    except (ClientError, OSError):
        raise HTTPException(422, 'Could not read the uploaded article cover') from None
    if not 0 < len(data) <= max_bytes:
        raise HTTPException(422, 'The cover exceeds the image size supported by this publisher')
    return data


def _cover_jpeg(filename):
    from PIL import Image, ImageOps

    data = _cover_bytes(filename, 20 * 1024 * 1024)
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > 30_000_000 or getattr(source, 'is_animated', False):
                raise ValueError()
            image = ImageOps.exif_transpose(source).convert('RGB')
            image.thumbnail((1440, 1800))
            width = max(image.width, (image.height * 4 + 4) // 5)
            height = max(image.height, (image.width * 100 + 190) // 191)
            if (width, height) != image.size:
                canvas = Image.new('RGB', (width, height), 'white')
                canvas.paste(image, ((width - image.width) // 2, (height - image.height) // 2))
                image = canvas
            photo = BytesIO()
            image.save(photo, 'JPEG', quality=88)
            return photo.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, 'Could not prepare the article cover for publishing') from None


def _instagram_cover(media):
    item = _public_cover(media)
    jpeg = Path(urlsplit(item['url']).path).suffix.lower() in {'.jpg', '.jpeg'}
    bucket = get_config().get('media_originals_s3_bucket')
    if urlsplit(item['filename']).scheme or not bucket:
        if jpeg:
            return item['url']
        raise HTTPException(422, 'Instagram needs a public JPEG or an uploaded cover it can prepare')
    from api_utils import get_s3_client

    values = {'Bucket': bucket, 'Key': f'project-publishing/{uuid4().hex}.jpg'}
    photo = _cover_jpeg(item['filename'])
    try:
        client = get_s3_client()
        client.put_object(**values, Body=photo, ContentType='image/jpeg', CacheControl='private, no-store')
        return client.generate_presigned_url('get_object', Params=values, ExpiresIn=3600)
    except ClientError:
        raise HTTPException(503, 'Could not prepare the cover for Instagram') from None


def _caption(state, article, *, link=True):
    if 'caption' in state:
        return state['caption'] + ('\n\n' + state['link'] if link else '')
    category = find_category(article.category)
    title = state['title'] + (f' ({category.name})' if category else '')
    return '\n\n'.join(filter(None, [title, state['description'], state['link'] if link else '']))


def _x_text(caption, link):
    words = re.sub(r'https?://\S+', '', caption).strip()
    result, weight = [], 0
    for char in unicodedata.normalize('NFC', words):
        value = 1 if ord(char) <= 0x10ff else 2
        if weight + value > 251:
            result.append('…')
            break
        result.append(char)
        weight += value
    return ''.join(result).strip() + '\n\n' + link


def _advance_x(state, token, article):
    if state['media'] and 'upload' not in state:
        filename = _public_cover(state['media'])['filename']
        if not urlsplit(filename).scheme:
            image = (_cover_bytes(filename, 5 * 1024 * 1024) if 'alt_text' in state['media'][0]
                     else _cover_jpeg(filename))
            if len(image) > 5 * 1024 * 1024:
                raise HTTPException(422, 'The resized article cover exceeds the X image limit')
            uploaded = authenticated_call(provider_call, X_API + '/media/upload', method='POST', token=token, payload={
                'media': base64.b64encode(image).decode(), 'media_category': 'tweet_image', 'media_type': 'image/jpeg',
            }).get('data') or {}
            state['upload'] = _account_id(uploaded.get('id'))
            state['upload_ready'] = not uploaded.get('processing_info')
            return {'retry_after': 1}
    if state.get('upload') and not state.get('upload_ready'):
        uploaded = authenticated_call(provider_call, X_API + '/media/upload', token=token,
                                      query={'media_id': state['upload']}).get('data') or {}
        info = uploaded.get('processing_info') or {}
        if info.get('state') in ('pending', 'in_progress'):
            return {'retry_after': min(60, int(info.get('check_after_secs') or 2))}
        if info.get('state') != 'succeeded':
            raise HTTPException(422, 'X could not process the article cover')
        state['upload_ready'] = True
        return {'retry_after': 0}
    if state.get('upload') and not state.get('alt_saved') and state['media'] and 'alt_text' in state['media'][0]:
        metadata = authenticated_call(provider_call, X_API + '/media/metadata', method='POST', token=token,
                                      payload={'id': state['upload'],
                                               'metadata': {'alt_text': {'text': state['media'][0]['alt_text']}}})
        if metadata.get('errors') or (metadata.get('data') or {}).get('id') != state['upload']:
            raise Unconfirmed(502, 'X did not confirm the image description')
        state['alt_saved'] = True
        return {'retry_after': 0}
    payload = {'text': (_caption(state, article) if 'caption' in state
                        else _x_text(_caption(state, article, link=False), state['link']))}
    if state.get('upload'):
        payload['media'] = {'media_ids': [state['upload']]}
    post = authenticated_call(provider_call, X_API + '/tweets', method='POST', token=token, payload=payload).get('data') or {}
    post_id = _numeric_post_id(post.get('id'))
    return {'post_id': post_id, 'post_url': 'https://x.com/i/status/' + post_id}


def _advance_instagram(state, token, account, article, *, before_publish=None):
    if 'container' not in state:
        creative = state.get('creative') or {}
        if creative.get('format') == 'carousel':
            children = state.setdefault('children', [])
            index = len(children)
            if index < len(creative['images']):
                response = _instagram_call(f'/{account}/media', token, method='POST', form={
                    'image_url': creative['images'][index], 'alt_text': creative['alt_text'][index],
                    'is_carousel_item': 'true',
                })
                identifier = _numeric_post_id(response.get('id'))
                if identifier in children:
                    raise Unconfirmed(502, 'Instagram did not confirm a distinct slide')
                children.append(identifier)
                return {'next_container': True}
            form = {'media_type': 'CAROUSEL', 'children': ','.join(children)}
        else:
            form = {'image_url': _instagram_cover(state['media'])}
        form['caption'] = _caption(state, article)
        response = _instagram_call(f'/{account}/media', token, method='POST', form=form)
        state['container'] = (_numeric_post_id(response.get('id')) if 'children' in state
                              else _account_id(response.get('id')))
        if state['container'] in state.get('children', ()):
            raise Unconfirmed(502, 'Instagram did not confirm the carousel')
        return {'retry_after': 3}
    status = _instagram_call(f"/{state['container']}", token, query={'fields': 'status_code'}).get('status_code')
    if status == 'IN_PROGRESS':
        return {'retry_after': 20}
    if status == 'PUBLISHED':
        raise Unconfirmed(502, 'Check Instagram before sharing again')
    if status in ('ERROR', 'EXPIRED'):
        raise HTTPException(422, 'Instagram could not process the article cover')
    if status != 'FINISHED':
        raise Unconfirmed(502, 'Instagram did not confirm the cover status')
    if before_publish and 'creative' in state:
        before_publish()
    post = _instagram_call(f'/{account}/media_publish', token, method='POST',
                           form={'creation_id': state['container']})
    post_id = _numeric_post_id(post.get('id'))
    result = {'post_id': post_id}
    try:
        link = _instagram_call('/' + post_id, token, query={'fields': 'permalink'}).get('permalink')
        if confirmed_social_post_url('instagram', link):
            result['post_url'] = link
    except Exception:
        logger.warning('Could not load the confirmed Instagram permalink')
    return result


def _advance_threads(state, token, article, *, before_publish=None):
    call = threads_sharing_service.threads_call
    if 'container' in state:
        status = authenticated_call(call, '/v1.0/' + state['container'], token=token, fields='status').get('status')
        if status == 'IN_PROGRESS':
            return {'retry_after': 20}
        if status == 'PUBLISHED':
            raise Unconfirmed(502, 'Check Threads before sharing again')
        if status != 'FINISHED':
            raise HTTPException(422, 'Threads could not process the article cover')
        if before_publish and 'creative' in state:
            before_publish()
        result = authenticated_call(call, '/v1.0/me/threads_publish', method='POST', token=token,
                                    timeout=15, creation_id=state['container'])
    else:
        text = _caption(state, article, link=False)[:max(0, 498 - len(state['link']))].strip()
        params = {'text': text + '\n\n' + state['link']}
        if state['media']:
            image = _public_cover(state['media'])
            params.update(media_type='IMAGE', image_url=image['url'])
            if 'alt_text' in image:
                params['alt_text'] = image['alt_text']
        else:
            params.update(media_type='TEXT', auto_publish_text='true', link_attachment=state['link'])
        result = authenticated_call(call, '/v1.0/me/threads', method='POST', token=token, **params)
        if state['media']:
            state['container'] = _account_id(result.get('id'))
            return {'retry_after': 10}
    post_id = _numeric_post_id(result.get('id'))
    return {'post_id': post_id, 'post_url': threads_sharing_service._post_permalink(post_id, token)}


def tiktok_creator(token):
    creator = authenticated_call(provider_call, TIKTOK + '/post/publish/creator_info/query/',
                                 method='POST', token=token, payload={})
    if not isinstance(creator, dict):
        raise Unconfirmed(502, 'TikTok did not confirm the creator settings')
    privacy = creator.get('privacy_level_options')
    if not isinstance(privacy, list) or not any(value in TIKTOK_PRIVACY for value in privacy):
        raise HTTPException(422, 'This TikTok account cannot accept posts right now')
    username = creator.get('creator_username')
    return {
        'username': username if isinstance(username, str) and re.fullmatch(r'[A-Za-z0-9._]{1,64}', username) else '',
        'nickname': _required_text(creator.get('creator_nickname'), 'TikTok account name')[:128],
        'privacy': [value for value in TIKTOK_PRIVACY if value in privacy],
        'comment_disabled': creator.get('comment_disabled') is not False,
    }


def tiktok_post_info(creator, settings):
    if not isinstance(settings, dict) or settings.get('privacy') not in creator['privacy']:
        raise HTTPException(422, 'Choose who can see the TikTok post')
    brand = settings.get('brand_content') is True
    own_brand = settings.get('own_brand') is True
    if settings.get('commercial') is True and not (own_brand or brand):
        raise HTTPException(422, 'Choose what the TikTok post promotes')
    brand = brand and settings.get('commercial') is True
    own_brand = own_brand and settings.get('commercial') is True
    if brand and settings['privacy'] == 'SELF_ONLY':
        raise HTTPException(422, 'Paid partnerships need visibility beyond Only you')
    fields = [('title', 90), ('description', 4000)]
    info = {}
    for name, limit in fields:
        value = settings.get(name, '')
        if not isinstance(value, str) or len(value) > limit or len(value.encode('utf-16-le', errors='surrogatepass')) > 2 * limit:
            raise HTTPException(422, 'The TikTok caption is too long or invalid')
        if value:
            info[name] = value
    info.update(privacy_level=settings['privacy'], brand_content_toggle=brand, brand_organic_toggle=own_brand)
    info['disable_comment'] = creator['comment_disabled'] or settings.get('allow_comment') is not True
    return info


def tiktok_cover(media):
    url = _public_cover(media)['url']
    parts = urlsplit(url)
    origin = urlsplit(get_config().get('static_base_url') or '')
    if origin.scheme != 'https' or origin.netloc != parts.netloc or Path(parts.path).suffix.lower() not in {
            '.jpeg', '.jpg', '.webp'}:
        raise HTTPException(422, 'TikTok needs a JPEG or WebP cover on the verified media domain')
    return url


def _advance_tiktok(state, token):
    direct = state['direct']
    if 'upload' in state:
        result = authenticated_call(provider_call, TIKTOK + '/post/publish/status/fetch/',
                                    method='POST', token=token, payload={'publish_id': state['upload']})
        status = result.get('status')
        if direct and status == 'PUBLISH_COMPLETE':
            confirmed = {'post_id': state['upload']}
            ids = result.get('publicaly_available_post_id')
            if isinstance(ids, list) and ids and re.fullmatch('[0-9]+', str(ids[0])) and state.get('username'):
                confirmed['post_url'] = f"https://www.tiktok.com/@{state['username']}/photo/{ids[0]}"
            elif state.get('public') and state.get('checks', 0) < 4:
                state['checks'] = state.get('checks', 0) + 1
                return {'retry_after': 15}
            return confirmed
        if not direct and status in ('SEND_TO_USER_INBOX', 'PUBLISH_COMPLETE'):
            return {'draft_id': state['upload']}
        if status == 'FAILED':
            _tiktok_error(result.get('fail_reason'), 422)
            raise HTTPException(422, 'TikTok could not process the cover')
        if status not in ('PROCESSING_UPLOAD', 'PROCESSING_DOWNLOAD', 'SEND_TO_USER_INBOX'):
            raise Unconfirmed(502, 'TikTok did not confirm the post status')
    else:
        url = tiktok_cover(state['media'])
        payload = {
            'post_mode': 'DIRECT_POST' if direct else 'MEDIA_UPLOAD', 'media_type': 'PHOTO',
            'post_info': state['post_info'],
            'source_info': {'source': 'PULL_FROM_URL', 'photo_cover_index': 0, 'photo_images': [url]},
        }
        if direct:
            payload['is_aigc'] = state['ai_generated']
        result = authenticated_call(provider_call, TIKTOK + '/post/publish/content/init/',
                                    method='POST', token=token, payload=payload)
        state['upload'] = _account_id(result.get('publish_id'))
    return {'retry_after': 15}


def advance(provider, state, token, connection, article, request, *, before_telegram_post):
    account = connection['account_id']
    if provider == 'tiktok':
        return _advance_tiktok(state, token)
    if provider == 'telegram':
        from telegram_service import send_article_post

        options = {'creative': state['creative']} if 'creative' in state else {}
        result = send_article_post(article, request, connection, before_post=before_telegram_post,
                                   caption=state.get('caption'), **options)
        if result.get('shared'):
            post = {'post_id': str(result['message_id']), 'post_url': result.get('post_url')}
            if 'poll_id' in result:
                post['poll_id'] = result['poll_id']
            return post
        return {}
    if provider == 'threads':
        return _advance_threads(state, token, article, before_publish=before_telegram_post)
    if provider == 'pinterest':
        image = _public_cover(state['media'])
        result = authenticated_call(pinterest_service.pinterest_call, '/pins', method='POST', token=token, payload={
            'board_id': connection['board_id'], 'title': state['title'][:100],
            'description': state.get('caption') or state['description'][:800], 'link': state['link'],
            'media_source': {'source_type': 'image_url', 'url': image['url']},
            **({'alt_text': image['alt_text']} if 'alt_text' in image else {}),
        })
        post_id = _numeric_post_id(result.get('id'))
        return {'post_id': post_id, 'post_url': f'https://www.pinterest.com/pin/{post_id}/'}
    if provider == 'linkedin':
        result = linkedin_service.linkedin_call('/rest/posts', token=token, payload={
            'author': linkedin_service.post_author(account, connection.get('page')), 'commentary': _caption(state, article),
            'visibility': 'PUBLIC',
            'distribution': {'feedDistribution': 'MAIN_FEED', 'targetEntities': [], 'thirdPartyDistributionChannels': []},
            'content': {'article': {'source': state['link'], 'title': state['title'], 'description': state['description']}},
            'lifecycleState': 'PUBLISHED', 'isReshareDisabledByAuthor': False,
        })
        post_id = result['id']
        return {'post_id': post_id, 'post_url': f'https://www.linkedin.com/feed/update/{post_id}/'}
    if provider == 'instagram':
        return _advance_instagram(state, token, account, article, before_publish=before_telegram_post)
    if provider == 'x':
        return _advance_x(state, token, article)
    raise HTTPException(404, 'Unknown article publisher')
