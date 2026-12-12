"""Password and verification operations for native Cognito user-pool accounts."""
import base64
from functools import lru_cache
import hmac

import httpx

from app_config import config
from cognito_auth import verify_email_authentication
from shared_utils import InvalidTokenError
from validation import validate_email_address
from web import HTTPException


@lru_cache(maxsize=2)
def _client(region):
    import boto3
    from botocore import UNSIGNED
    from botocore.config import Config

    return boto3.client('cognito-idp', region_name=region,
                        config=Config(signature_version=UNSIGNED, connect_timeout=3, read_timeout=8))


def _text(body, field, limit):
    value = body.get(field)
    if not isinstance(value, str) or not value or len(value) > limit:
        raise HTTPException(422, f'Enter a valid {field}')
    return value


def run(body):
    from botocore.exceptions import BotoCoreError, ClientError

    operation = body.get('operation')
    if operation not in ('sign-in', 'sign-up', 'verify', 'resend', 'forgot-password', 'reset-password'):
        raise HTTPException(422, 'Choose an email sign-in action')
    try:
        email = validate_email_address(_text(body, 'email', 254))
        email.encode('utf-8')
        if not email.isprintable():
            raise ValueError
    except ValueError:
        raise HTTPException(422, 'Enter a valid email address') from None
    password = _text(body, 'password', 256) if operation in ('sign-in', 'sign-up', 'reset-password') else None
    code = _text(body, 'code', 64).strip() if operation in ('verify', 'reset-password') else None

    client_id = config.get('cognito_client_id')
    secret = config.get('cognito_client_secret')
    region = config.get('aws_region')
    if not all((client_id, secret, region, config.get('cognito_user_pool_id'))):
        raise HTTPException(503, 'Email sign-in is unavailable in this environment')
    secret_hash = base64.b64encode(hmac.digest(secret.encode(), (email + client_id).encode(), 'sha256')).decode()
    client = _client(region)
    fields = {'ClientId': client_id, 'Username': email, 'SecretHash': secret_hash}

    try:
        if operation == 'sign-in':
            result = client.initiate_auth(ClientId=client_id, AuthFlow='USER_PASSWORD_AUTH',
                                          AuthParameters={'USERNAME': email, 'PASSWORD': password,
                                                          'SECRET_HASH': secret_hash})
            return verify_email_authentication(result)
        if operation == 'sign-up':
            client.sign_up(**fields, Password=password, UserAttributes=[{'Name': 'email', 'Value': email}])
        elif operation == 'verify':
            client.confirm_sign_up(**fields, ConfirmationCode=code, ForceAliasCreation=False)
        elif operation == 'resend':
            client.resend_confirmation_code(**fields)
        elif operation == 'forgot-password':
            client.forgot_password(**fields)
        else:
            client.confirm_forgot_password(**fields, ConfirmationCode=code, Password=password)
    except InvalidTokenError as error:
        raise HTTPException(401, str(error)) from None
    except ClientError as error:
        reason = error.response.get('Error', {}).get('Code')
        if reason in ('TooManyRequestsException', 'LimitExceededException', 'TooManyFailedAttemptsException'):
            raise HTTPException(429, 'Too many attempts. Wait a moment and try again') from None
        if operation == 'sign-in' and reason in ('NotAuthorizedException', 'UserNotFoundException',
                                                  'UserNotConfirmedException', 'PasswordResetRequiredException'):
            raise HTTPException(401, 'Check your email and password. Verify your email or reset your password if needed') from None
        if operation in ('sign-up', 'forgot-password', 'resend') and reason in (
                'UsernameExistsException', 'UserNotFoundException', 'InvalidParameterException', 'NotAuthorizedException'):
            return None
        if reason in ('InvalidPasswordException', 'PasswordHistoryPolicyViolationException'):
            raise HTTPException(422, 'Choose a password that meets the account requirements') from None
        if operation in ('verify', 'reset-password') and reason in (
                'CodeMismatchException', 'ExpiredCodeException', 'NotAuthorizedException', 'UserNotFoundException',
                'InvalidParameterException', 'AliasExistsException'):
            raise HTTPException(422, 'Check the code or request a new one') from None
        raise HTTPException(503, 'Email sign-in is temporarily unavailable') from None
    except (BotoCoreError, httpx.HTTPError):
        raise HTTPException(503, 'Email sign-in is temporarily unavailable') from None
    return None
