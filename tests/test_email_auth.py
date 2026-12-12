"""Native email credentials are processed only by the Cognito client."""
import base64
import hmac
from unittest.mock import Mock

from botocore.exceptions import ClientError
import pytest

import email_auth_service as service
from web import HTTPException


@pytest.fixture
def provider(monkeypatch):
    for key, value in {'cognito_client_id': 'example-client', 'cognito_client_secret': 'example-secret',
                       'cognito_user_pool_id': 'example-pool', 'aws_region': 'us-west-2'}.items():
        monkeypatch.setitem(service.config, key, value)
    client = Mock()
    monkeypatch.setattr(service, '_client', Mock(return_value=client))
    return client


def test_password_auth_verifies_sdk_tokens_and_keeps_the_existing_identity(provider, monkeypatch):
    verification = Mock(return_value=object())
    monkeypatch.setattr(service, 'verify_email_authentication', verification)
    email = 'creator@example.com'
    assert service.run({'operation': 'sign-in', 'email': email, 'password': 'example-password'}) is verification.return_value
    secret_hash = base64.b64encode(hmac.digest(b'example-secret', b'creator@example.comexample-client', 'sha256')).decode()
    provider.initiate_auth.assert_called_once_with(
        ClientId='example-client', AuthFlow='USER_PASSWORD_AUTH',
        AuthParameters={'USERNAME': email, 'PASSWORD': 'example-password', 'SECRET_HASH': secret_hash},
    )
    verification.assert_called_once_with(provider.initiate_auth.return_value)


@pytest.mark.parametrize('action,method,details', [
    ('sign-up', 'sign_up', {'Password': 'example-password', 'UserAttributes': [{'Name': 'email', 'Value': 'creator@example.com'}]}),
    ('verify', 'confirm_sign_up', {'ConfirmationCode': '123456', 'ForceAliasCreation': False}),
    ('resend', 'resend_confirmation_code', {}),
    ('forgot-password', 'forgot_password', {}),
    ('reset-password', 'confirm_forgot_password', {'ConfirmationCode': '123456', 'Password': 'example-password'}),
])
def test_email_account_operations_do_not_create_an_application_session(provider, action, method, details):
    assert service.run({'operation': action, 'email': 'creator@example.com',
                        'password': 'example-password', 'code': '123456'}) is None
    expected = getattr(provider, method)
    expected.assert_called_once()
    assert expected.call_args.kwargs | details == expected.call_args.kwargs
    assert expected.call_args.kwargs['Username'] == 'creator@example.com'
    assert expected.call_args.kwargs['SecretHash']
    provider.initiate_auth.assert_not_called()


def test_password_recovery_hides_unknown_addresses(provider):
    provider.forgot_password.side_effect = ClientError({'Error': {'Code': 'UserNotFoundException'}}, 'ForgotPassword')
    assert service.run({'operation': 'forgot-password', 'email': 'unknown@example.com'}) is None


def test_native_sign_in_rejects_unfinished_authentication_challenges(provider):
    provider.initiate_auth.return_value = {'ChallengeName': 'SOFTWARE_TOKEN_MFA', 'Session': 'opaque'}
    with pytest.raises(HTTPException) as error:
        service.run({'operation': 'sign-in', 'email': 'creator@example.com', 'password': 'example-password'})
    assert error.value.status_code == 401
