"""Application session cookies shared by the web and API sign-in flows."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from jose import jwt

from app_config import get_auth_cookie_domain, get_auth_jwt_secret, get_auth_token_max_age, is_prod
from login_flow import save_continuation
from shared_utils import get_url, get_user_url, logger, upsert_user_by_user_token


def create_auth_jwt_token(token):
    now = datetime.now(timezone.utc)
    return jwt.encode({
        'sub': token.sub, 'iss': 'internal_auth', 'origin_iss': token.iss, 'sid': uuid4().hex,
        'email': token.email, 'name': token.name, 'username': token.username,
        'iat': int(now.timestamp()), 'exp': int((now + timedelta(seconds=get_auth_token_max_age())).timestamp()),
        'type': 'auth_token', 'aud': 'blog', 'origin_aud': token.aud,
    }, get_auth_jwt_secret(), algorithm='HS256')


def set_token_cookie(token, response):
    response.delete_cookie('token')
    response.set_cookie('token', token, httponly=True, secure=is_prod(), domain=get_auth_cookie_domain(),
                        samesite='lax', max_age=get_auth_token_max_age())


def complete_sign_in(identity, request, destination, pending):
    user = upsert_user_by_user_token(identity, req=request)
    token = create_auth_jwt_token(identity)
    if pending and (pending.get('intent') or user.welcome_state in {'pending', 'ready'} and not user.welcome_seen_at):
        save_continuation(user, token, pending)
        destination = get_url(request, 'auth-complete')
    logger.info('User signed in', extra={'context': {'url': get_user_url(request, user, absolute=True)}})
    return token, destination
