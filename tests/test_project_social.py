"""Project connections remain revision-bound and separate from personal publishing."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for directory in ('shared', 'api-lambda'):
    sys.path.insert(0, str(ROOT / directory))

import project_social_service as service
from shared_utils import NotAuthorizedError
from web import HTTPException


@pytest.fixture
def manager():
    return SimpleNamespace(id='manager', status='active', permissions=['utils', 'manage-project-social'])


def test_project_publish_requires_both_project_authority_and_ownership(manager, monkeypatch):
    advance = Mock()
    monkeypatch.setattr(service.providers, 'advance', advance)
    article = SimpleNamespace(id='article', status='published', owner_id='someone-else')
    with pytest.raises(HTTPException) as denied:
        service.publish('x', article, manager, None, str(uuid4()))
    assert denied.value.status_code == 403
    manager.permissions = ['utils']
    article.owner_id = manager.id
    with pytest.raises(NotAuthorizedError):
        service.publish('x', article, manager, None, str(uuid4()))
    advance.assert_not_called()


def test_oauth_claim_rejects_a_different_authenticated_session(manager, monkeypatch):
    monkeypatch.setattr(service, '_oauth_settings', lambda _: ('client', None))
    monkeypatch.setattr(service, '_callback_url', lambda _: 'https://api.example.com/project/x/callback')
    monkeypatch.setattr(service.providers, 'authorize_url', lambda *args: args[2])
    records = {}

    def persist(writes):
        for entry in writes:
            if put := entry.get('Put'):
                item = put['Item']
                records[(item['pk'], item['sk'])] = item

    monkeypatch.setattr(service, 'read', records.get)
    monkeypatch.setattr(service, 'write', persist)
    exchange = Mock()
    monkeypatch.setattr(service.providers, 'exchange_code', exchange)
    result, binding = service.begin_connection('x', manager, 'first-cookie')
    with pytest.raises(HTTPException) as denied:
        service.complete_connection('x', manager, state=result['connect_url'], binding=binding,
                                    auth_cookie='different-cookie', code='one-time', denied=False)
    assert denied.value.status_code == 409
    exchange.assert_not_called()


def test_running_project_receipt_never_republishes_after_a_lost_response(manager, monkeypatch):
    article = SimpleNamespace(id='article', status='published', owner_id=manager.id)
    event_id = str(uuid4())
    monkeypatch.setattr(service, 'get_article_url', lambda *args, **options: 'https://example.com/article')
    monkeypatch.setattr(service, 'read', lambda _: {'article_id': article.id, 'running': True})
    advance = Mock()
    monkeypatch.setattr(service.providers, 'advance', advance)
    assert service.publish('telegram', article, manager, None, event_id) == {'shared': False, 'status': 'unconfirmed'}
    advance.assert_not_called()
