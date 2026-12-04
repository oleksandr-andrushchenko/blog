"""Renew a publishing credential after a provider explicitly rejects it."""
from web import HTTPException


class CredentialRejected(HTTPException):
    """The provider rejected authentication before performing the operation."""


class RenewableCredential:
    def __init__(self, access_token, renew):
        self.access_token = access_token
        self.renew = renew
        self.renewed = False

    def call(self, operation, *args, **kwargs):
        try:
            return operation(*args, token=self.access_token, **kwargs)
        except CredentialRejected:
            if self.renewed:
                raise
            self.renewed = True
            self.access_token = self.renew(self.access_token)
            return operation(*args, token=self.access_token, **kwargs)


def authenticated_call(operation, *args, token, **kwargs):
    if isinstance(token, RenewableCredential):
        return token.call(operation, *args, **kwargs)
    return operation(*args, token=token, **kwargs)
