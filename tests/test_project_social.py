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


def test_personal_publish_is_owner_only_and_cannot_use_project_providers(manager, monkeypatch):
    article = SimpleNamespace(id='article', owner_id='another', status='published')
    advance = Mock()
    monkeypatch.setattr(service.providers, 'advance', advance)
    with pytest.raises(HTTPException) as error:
        service.publish('instagram', article, manager, None, str(uuid4()), personal=True)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        service.authorize(manager, 'telegram', personal=True)
    assert error.value.status_code == 404
    assert service.connection_key('x', manager.id) != service.connection_key('x')
    advance.assert_not_called()


@pytest.mark.parametrize('direct', [True, False])
def test_tiktok_cover_has_one_upload_and_distinct_delivery_outcomes(monkeypatch, direct):
    provider = service.providers
    monkeypatch.setattr(provider, 'get_config', lambda: {'static_base_url': 'https://static.example.com'})
    call = Mock(side_effect=[{'publish_id': 'upload-1'}, {'status': 'SEND_TO_USER_INBOX'},
                             {'status': 'PUBLISH_COMPLETE', 'publicaly_available_post_id': [123]}])
    monkeypatch.setattr(provider, 'provider_call', call)
    cover = 'https://static.example.com/cover.webp'
    state = {'media': [{'url': cover}], 'direct': direct, 'post_info': {}, 'ai_generated': False,
             'username': 'author'}
    assert provider._advance_tiktok(state, 'token') == {'retry_after': 15}
    payload = call.call_args.kwargs['payload']
    assert payload['source_info']['photo_images'] == [cover]
    assert payload['post_mode'] == ('DIRECT_POST' if direct else 'MEDIA_UPLOAD')
    result = provider._advance_tiktok(state, 'token')
    if direct:
        assert result == {'retry_after': 15}
        assert provider._advance_tiktok(state, 'token')['post_url'] == 'https://www.tiktok.com/@author/photo/123'
    else:
        assert result == {'draft_id': 'upload-1'}
    assert sum(c.args[0].endswith('/init/') for c in call.call_args_list) == 1


def test_tiktok_requires_current_visibility_and_disclosure():
    creator = {'privacy': ['SELF_ONLY'], 'comment_disabled': True}
    for settings in ({}, {'privacy': 'PUBLIC_TO_EVERYONE'}, {'privacy': 'SELF_ONLY', 'commercial': True},
                     {'privacy': 'SELF_ONLY', 'commercial': True, 'brand_content': True}):
        with pytest.raises(HTTPException):
            service.providers.tiktok_post_info(creator, settings)
    info = service.providers.tiktok_post_info(creator, {'privacy': 'SELF_ONLY', 'allow_comment': True})
    assert info['disable_comment'] is True


def test_replayed_receipt_preserves_success_without_returning_an_unsafe_link(manager, monkeypatch):
    article = SimpleNamespace(id='article', status='published', owner_id='author')
    previous = {'article_id': article.id, 'result': {
        'status': 'published', 'shared': True, 'post_url': 'https://x.com/i/status/42?token=secret',
        'shared_at': 123, 'event_marker': 'account:42',
    }}
    monkeypatch.setattr(service, 'get_article_url', lambda *args, **kwargs: 'https://example.com/article')
    monkeypatch.setattr(service, 'read', lambda _: previous)
    remember = Mock(side_effect=lambda a, p, result, **kwargs: result)
    monkeypatch.setattr(service, 'remember_article_share', remember)
    advance = Mock()
    monkeypatch.setattr(service.providers, 'advance', advance)
    result = service.publish('x', article, manager, None, str(uuid4()))
    assert result['shared'] and result['shared_at'] == 123 and result['post_url'] is None
    assert remember.call_args.kwargs['post_url'] is None
    advance.assert_not_called()
