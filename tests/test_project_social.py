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


def test_project_publish_requires_project_authority_and_publication(manager, monkeypatch):
    advance = Mock()
    monkeypatch.setattr(service.providers, 'advance', advance)
    article = SimpleNamespace(id='article', status='unpublished', owner_id='someone-else')
    with pytest.raises(HTTPException) as denied:
        service.publish('x', article, manager, None, str(uuid4()))
    assert denied.value.status_code == 404
    manager.permissions = ['utils']
    article.status = 'published'
    with pytest.raises(NotAuthorizedError):
        service.publish('x', article, manager, None, str(uuid4()))
    advance.assert_not_called()


def test_project_manager_can_publish_another_authors_article(manager, monkeypatch):
    article = SimpleNamespace(id='article', status='published', owner_id='author', title='Example', preview='')
    connection = {'owner_id': manager.id, 'session_hash': 'session', 'account_id': 'channel'}
    monkeypatch.setattr(service, 'get_article_url', lambda *args, **kwargs: 'https://example.com/article')
    monkeypatch.setattr(service, '_require_connection', lambda _: connection)
    monkeypatch.setattr(service, 'read', lambda _: None)
    write = Mock()
    monkeypatch.setattr(service, 'write', write)
    monkeypatch.setattr(service.providers, 'advance', Mock(return_value={'post_id': 'post'}))
    remember = Mock(side_effect=lambda _article, _platform, result, **_kwargs: result)
    monkeypatch.setattr(service, 'remember_article_share', remember)

    assert service.publish('telegram', article, manager, None, str(uuid4()))['shared']
    guards = [entry['ConditionCheck'] for entry in write.call_args_list[0].args[0] if 'ConditionCheck' in entry]
    article_guard = next(guard for guard in guards if guard['Key']['pk'] == 'POST#article')
    assert article_guard['ExpressionAttributeValues'] == {':published': 'published', ':owner': 'author'}
    assert remember.call_args.kwargs['actor'] == manager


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


def test_project_page_selection_guards_the_prior_revision_and_pending_session(manager, monkeypatch):
    pending = {'session_hash': 'new-session', 'app_id': 'app', 'site_revision': 'old-session'}
    monkeypatch.setattr(service, 'read', lambda key: pending)
    monkeypatch.setattr(service.linkedin_service, 'selected_page',
                        lambda *args, **kwargs: ({'id': '42', 'name': 'Example Company'}, 'access', 12345))
    seal = Mock(return_value='encrypted-token')
    monkeypatch.setattr(service, '_seal', seal)
    write = Mock()
    monkeypatch.setattr(service, 'write', write)
    service.select_linkedin_page(manager, 'cookie', {})
    delete, put, guard = write.call_args.args[0]
    assert delete['Delete']['ExpressionAttributeValues'][':session'] == 'new-session'
    assert put['Put']['ExpressionAttributeValues'][':session'] == 'old-session'
    item = put['Put']['Item']
    assert item['pk'] == 'SITE_PUBLISHER#linkedin' and item['account_id'] == '42'
    assert item['page'] and item['encrypted_token'] == 'encrypted-token'
    assert service._identity('linkedin', item) != service._identity('linkedin', {**item, 'page': False})
    assert guard['ConditionCheck']['Key']['pk'] == 'USER#manager'


def test_running_project_receipt_never_republishes_after_a_lost_response(manager, monkeypatch):
    article = SimpleNamespace(id='article', status='published', owner_id=manager.id)
    event_id = str(uuid4())
    monkeypatch.setattr(service, 'get_article_url', lambda *args, **options: 'https://example.com/article')
    monkeypatch.setattr(service, 'read', lambda _: {'article_id': article.id, 'running': True})
    advance = Mock()
    monkeypatch.setattr(service.providers, 'advance', advance)
    assert service.publish('telegram', article, manager, None, event_id) == {'shared': False, 'status': 'unconfirmed'}
    advance.assert_not_called()
