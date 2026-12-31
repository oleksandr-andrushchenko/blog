"""Project connections remain revision-bound and separate from personal publishing."""

import base64
import hashlib
import json
import os
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for directory in ('shared', 'api-lambda'):
    sys.path.insert(0, str(ROOT / directory))

import project_social_service as service
import shared_utils
import social_captions
import social_creative
import telegram_service
from publishing_credentials import CredentialRejected, RenewableCredential, authenticated_call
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


@pytest.fixture
def booking(manager, monkeypatch):
    article = SimpleNamespace(id='article', status='published', owner_id='author', title='A & B',
                              category=None, preview='', image_filename=None)
    connection = {'owner_id': manager.id, 'session_hash': 'session', 'account_id': '123'}
    for module in (service, social_captions, telegram_service):
        monkeypatch.setattr(module, 'get_article_url', lambda *args, **kwargs: 'https://example.test/guide')
    monkeypatch.setattr(social_creative, 'get_static_url',
                        lambda _, filename, **kwargs: 'https://static.example.test/' + filename)
    monkeypatch.setattr(service, '_require_connection', lambda *_: connection)
    monkeypatch.setattr(service, '_access_token', Mock(return_value='access'))
    monkeypatch.setattr(service, 'read', Mock(return_value=None))
    monkeypatch.setattr(service, 'write', Mock())
    monkeypatch.setattr(service, '_save_receipt', Mock())
    monkeypatch.setattr(service, 'remember_article_share', Mock(side_effect=lambda a, p, result, **kw: result))
    return article, manager, None, str(uuid4())


def _creative(provider):
    kind = social_creative.FORMATS[provider]
    count = 6 if kind == 'carousel' else 1
    return {'format': kind, 'campaign': f'{provider}-{kind}-0123456789ab',
            'images': [f'https://static.example.test/social-lessons/{i:064x}.jpg' for i in range(count)],
            'alt_text': [f'Diagram {i}' for i in range(count)]}


def test_instagram_guards_each_slide_then_publishes_one_ordered_carousel(booking, monkeypatch):
    call = Mock(side_effect=[{'id': str(i)} for i in range(1, 8)] + [
        {'status_code': 'FINISHED'}, {'id': '98'}, {'permalink': 'https://www.instagram.com/p/ABC123/'},
    ])
    monkeypatch.setattr(service.providers, '_instagram_call', call)
    creative = _creative('instagram')
    result = service.publish('instagram', *booking, expected_session='session', caption='Read this', creative=creative)
    assert result['status'] == 'processing'
    assert service.write.call_count == call.call_count == 7
    for index, request in enumerate(call.call_args_list[:6]):
        assert request.kwargs['form'] == {'image_url': creative['images'][index], 'is_carousel_item': 'true',
                                          'alt_text': creative['alt_text'][index]}
        guard = service.write.call_args_list[index + 1].args[0]
        assert guard[0]['Update']['ExpressionAttributeValues'][':previous'] == index
        assert guard[1]['ConditionCheck']['ExpressionAttributeValues'][':session'] == 'session'
    assert call.call_args.kwargs['form'] == {
        'media_type': 'CAROUSEL', 'children': '1,2,3,4,5,6',
        'caption': 'Read this\n\nhttps://example.test/guide?sdp=' + creative['campaign'],
    }
    service.read.return_value = {'article_id': booking[0].id, 'session_hash': 'session', 'step': 6,
                                 'progress': service._save_receipt.call_args.args[1]['progress'],
                                 'expires_at': service.utc_now() + 60000, 'next_at': 0}
    with pytest.raises(HTTPException):
        service.publish('instagram', *booking)
    result = service.publish('instagram', *booking, expected_session='session')
    assert [request.args[0] for request in call.call_args_list[7:]] == ['/7', '/123/media_publish', '/98']
    assert call.call_args_list[8].kwargs['form'] == {'creation_id': '7'}
    assert result['post_id'] == '98' and result['creative_format'] == 'carousel'
    assert result['campaign'] == creative['campaign'] and result['shared_at'] > 0
    assert service.remember_article_share.call_args.kwargs['article_url'] == 'https://example.test/guide'


def test_carousel_stops_when_the_destination_changes_during_preparation(booking, monkeypatch):
    call = Mock(return_value={'id': '1'})
    monkeypatch.setattr(service.providers, '_instagram_call', call)
    service.write.side_effect = [None, HTTPException(409, 'Connection changed')]
    with pytest.raises(HTTPException) as error:
        service.publish('instagram', *booking, expected_session='session', caption='Read',
                        creative=_creative('instagram'))
    assert error.value.status_code == 409
    assert call.call_count == 1 and service._save_receipt.call_args.args[1]['result']['status'] == 'failed'


def test_diagram_requires_a_scheduled_destination_and_replaces_only_the_threads_attachment(booking, monkeypatch):
    call = Mock(return_value={'id': '123'})
    monkeypatch.setattr(service.providers.threads_sharing_service, 'threads_call', call)
    creative = _creative('threads')
    booking[0].image_filename = 'https://example.test/cover.jpg'
    with pytest.raises(HTTPException) as error:
        service.publish('threads', *booking, caption='A clue', creative=creative)
    assert error.value.status_code == 422
    call.assert_not_called()
    service.publish('threads', *booking, expected_session='session', caption='A clue', creative=creative)
    assert call.call_args.kwargs['image_url'] == creative['images'][0]
    assert call.call_args.kwargs['alt_text'] == creative['alt_text'][0]
    assert call.call_args.kwargs['text'] == 'A clue\n\nhttps://example.test/guide?sdp=' + creative['campaign']
    assert booking[0].image_filename == 'https://example.test/cover.jpg'


def test_pinterest_posts_reviewed_diagram_to_the_reserved_board(booking, monkeypatch):
    call = Mock(return_value={'id': '123'})
    monkeypatch.setattr(service.providers.pinterest_service, 'pinterest_call', call)
    service._require_connection('pinterest')['board_id'] = '42'
    creative = _creative('pinterest')
    result = service.publish('pinterest', *booking, expected_session='session', expected_board='42',
                             caption='A clue', creative=creative)
    assert result['post_id'] == '123'
    payload = call.call_args.kwargs['payload']
    assert payload['board_id'] == '42' and payload['alt_text'] == creative['alt_text'][0]
    assert payload['media_source']['url'] == creative['images'][0]
    assert payload['link'] == 'https://example.test/guide?sdp=' + creative['campaign']


def test_x_attaches_alt_text_before_posting_the_diagram(booking, monkeypatch):
    call = Mock(side_effect=[{'data': {'id': '12'}}, {'data': {'id': '12'}}, {'data': {'id': '41'}}])
    monkeypatch.setattr(service.providers, 'provider_call', call)
    cover = Mock(return_value=b'jpeg')
    monkeypatch.setattr(service.providers, '_cover_bytes', cover)
    creative = _creative('x')
    for step in range(2):
        result = service.publish('x', *booking, expected_session='session', caption='A clue', creative=creative)
        assert result['status'] == 'processing'
        service.read.return_value = {'article_id': booking[0].id, 'session_hash': 'session', 'step': step,
                                     'progress': service._save_receipt.call_args.args[1]['progress'],
                                     'expires_at': service.utc_now() + 60000, 'next_at': 0}
    assert service.publish('x', *booking, expected_session='session')['post_id'] == '41'
    cover.assert_called_once_with('social-lessons/' + '0' * 64 + '.jpg', 5 * 1024 * 1024)
    assert call.call_args_list[1].args[0].endswith('/media/metadata')
    assert call.call_args_list[1].kwargs['payload'] == {'id': '12', 'metadata': {'alt_text': {'text': 'Diagram 0'}}}
    assert call.call_args.kwargs['payload'] == {
        'text': 'A clue\n\nhttps://example.test/guide?sdp=' + creative['campaign'], 'media': {'media_ids': ['12']},
    }


@pytest.mark.parametrize('poll', [{'id': '555'}, None])
def test_telegram_sends_one_anonymous_quiz_and_requires_a_poll_receipt(booking, monkeypatch, poll):
    monkeypatch.setattr(shared_utils, 'get_function_templates_dir', lambda: str(ROOT / 'api-lambda/templates'))
    environment = shared_utils.get_jinja2_env()
    monkeypatch.setattr(telegram_service, 'jinja2_env', lambda: environment)
    monkeypatch.setattr(telegram_service, '_require_configuration', Mock())
    monkeypatch.setattr(telegram_service, '_bot_id', lambda: 7)
    monkeypatch.setattr(telegram_service, '_verify_posting', Mock())
    post = Mock(return_value={'message_id': 27, 'poll': poll})
    monkeypatch.setattr(telegram_service, 'telegram_call', post)
    service._require_connection('telegram').update(channel_id=-100123, channel_title='Example', bot_id=7,
                                                    telegram_user_id=11, channel_username='demo_channel')
    creative = _creative('telegram')
    creative['quiz'] = {'question': 'Which queue is full?', 'options': ['Input', 'Output'], 'correct_index': 1,
                        'explanation': 'Reads & writes share the output.'}
    limit = telegram_service.article_caption_limit(booking[0], quiz=True)
    result = service.publish('telegram', *booking, expected_session='session', caption='A' * limit, creative=creative)
    assert service.write.call_count == 2 and post.call_count == 1 and post.call_args.args == ('sendPoll',)
    params = post.call_args.kwargs
    assert params['type'] == 'quiz' and params['is_anonymous'] and params['correct_option_ids'] == [1]
    assert params['options'] == [{'text': 'Input'}, {'text': 'Output'}]
    assert telegram_service._telegram_text_units(params['description']) == 1024
    assert 'Reads &amp; writes' in params['explanation'] and 'Reads' not in params['description']
    assert params['explanation_media'] == {'type': 'photo', 'media': creative['images'][0]} and 'media' not in params
    assert 'https://example.test/guide?sdp=' + creative['campaign'] in params['explanation']
    if poll:
        assert result['poll_id'] == '555' and result['post_id'] == '27' and result['creative_format'] == 'quiz'
    else:
        assert result['status'] == 'unconfirmed'
        service.remember_article_share.assert_not_called()
    service.read.return_value = {'article_id': booking[0].id,
                                 'result': service._save_receipt.call_args.args[1]['result']}
    assert service.publish('telegram', *booking, expected_session='session') == result
    assert post.call_count == 1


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


@pytest.fixture
def youtube_settings(monkeypatch):
    settings = {
        'youtube_client_id': 'client', 'youtube_client_secret': 'secret',
        'youtube_token_encryption_key': Fernet.generate_key().decode(),
        'youtube_channel_id': 'UC' + 'a' * 22,
        'api_base_url': 'https://api.example.com', 'web_base_url': 'https://example.com',
    }
    monkeypatch.setattr(service.providers, 'get_config', lambda: settings)
    monkeypatch.setattr(service, 'get_config', lambda: settings)
    return settings


def test_youtube_project_connection_allows_uploads_only_to_bound_channel(manager, monkeypatch, youtube_settings):
    records = {}

    def persist(writes):
        for entry in writes:
            if put := entry.get('Put'):
                item = put['Item']
                records[(item['pk'], item['sk'])] = item
            elif delete := entry.get('Delete'):
                records.pop((delete['Key']['pk'], delete['Key']['sk']))

    monkeypatch.setattr(service, 'read', records.get)
    monkeypatch.setattr(service, 'write', persist)
    records[('USER#manager', 'META')] = {'status': 'active'}
    result, binding = service.begin_connection('youtube', manager, 'cookie')
    url = urlsplit(result['connect_url'])
    query = parse_qs(url.query)
    assert url.hostname == 'accounts.google.com'
    assert set(query['scope'][0].split()) == {
        'https://www.googleapis.com/auth/youtube.readonly', 'https://www.googleapis.com/auth/youtube.upload',
    }
    assert query['access_type'] == ['offline']
    assert query['redirect_uri'] == ['https://api.example.com/integrations/project/youtube/callback']
    verifier = records[('USER#manager', 'PROJECT_OAUTH#youtube')]['verifier']
    assert query['code_challenge_method'] == ['S256']
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    assert query['code_challenge'] == [challenge]
    channel_id = youtube_settings['youtube_channel_id']
    google = Mock(side_effect=[
        {'scope': query['scope'][0], 'access_token': 'access', 'refresh_token': 'refresh', 'expires_in': 3600},
        {'items': [{'id': channel_id, 'snippet': {'title': 'Test Channel', 'customUrl': '@TestChannel'}}]},
    ])
    monkeypatch.setattr(service.providers, 'provider_call', google)
    assert service.complete_connection('youtube', manager, state=query['state'][0], binding=binding,
                                       auth_cookie='cookie', code='one-time', denied=False)
    assert google.call_args_list[0].kwargs['form']['code_verifier'] == verifier
    assert google.call_args_list[1].kwargs['query']['mine'] == 'true'
    status = service.connection_status('youtube', manager)
    assert status == {'connected': True, 'configured': True, 'reconnect_required': False,
                      'account': 'Test Channel', 'handle': '@TestChannel', 'channel_id': channel_id, 'upload_enabled': True,
                      'channel_url': 'https://www.youtube.com/channel/' + channel_id}
    assert 'refresh_token' not in records[service.connection_key('youtube')]
    youtube_settings['youtube_channel_id'] = 'UC' + 'b' * 22
    assert service.connection_status('youtube', manager)['reconnect_required']
    with pytest.raises(HTTPException):
        service.connection_status('youtube', manager, personal=True)
    with pytest.raises(HTTPException):
        service.publish('youtube', SimpleNamespace(status='published'), manager, None, str(uuid4()))
    assert service.disconnect('youtube', manager) == {'configured': True, 'connected': False}


@pytest.mark.parametrize('channels', [
    {'items': []},
    {'items': [{'id': 'UC' + 'b' * 22, 'snippet': {'title': 'Wrong channel'}}]},
    {'items': [{'id': 'UC' + 'a' * 22, 'snippet': {'title': 'Test'}}], 'nextPageToken': 'more'},
])
def test_youtube_rejects_wrong_or_ambiguous_channels(monkeypatch, youtube_settings, channels):
    google = Mock(side_effect=[
        {'scope': service.providers._scopes('youtube'), 'access_token': 'access',
         'refresh_token': 'refresh', 'expires_in': 3600}, channels,
    ])
    monkeypatch.setattr(service.providers, 'provider_call', google)
    with pytest.raises(HTTPException) as rejected:
        service.providers.exchange_code('youtube', 'code', 'https://api.example.com/callback', 'verifier')
    assert rejected.value.status_code == 409


def test_youtube_requires_both_scopes_and_retains_refresh_grant(monkeypatch, youtube_settings):
    providers = service.providers
    response = {'access_token': 'access', 'refresh_token': 'refresh', 'expires_in': 3600}
    for scope in providers._scopes('youtube').split():
        with pytest.raises(HTTPException) as rejected:
            providers._youtube_tokens({**response, 'scope': scope})
        assert rejected.value.status_code == 409
    tokens = providers._youtube_tokens({**response, 'scope': providers._scopes('youtube')})
    assert providers.should_refresh('youtube', tokens, tokens['expires_at'] - 899_000)
    monkeypatch.setattr(providers, 'provider_call', Mock(return_value={'access_token': 'new', 'expires_in': 3600}))
    renewed = providers.refresh('youtube', tokens, youtube_settings['youtube_channel_id'])
    assert renewed['upload_enabled'] and renewed['refresh_token'] == 'refresh' and renewed['access_token'] == 'new'


@pytest.mark.parametrize('media', ['media', 'media.write'])
def test_x_requests_current_media_scope_and_accepts_legacy_grants(media):
    provider = service.providers
    assert set(provider._scopes('x').split()) == {'tweet.read', 'tweet.write', 'users.read', 'media', 'offline.access'}
    provider._check_scopes('x', f'tweet.read tweet.write users.read {media} offline.access')


@pytest.mark.parametrize('missing', ['media', 'tweet.read', 'tweet.write', 'users.read', 'offline.access'])
def test_x_requires_each_publishing_scope(missing, monkeypatch):
    provider = service.providers
    log = Mock()
    monkeypatch.setattr(provider, 'logger', log)
    granted = [scope for scope in provider._scopes('x').split() if scope != missing]
    with pytest.raises(HTTPException) as denied:
        provider._check_scopes('x', granted + ['unrecognized'])
    assert denied.value.status_code == 409
    assert log.warning.call_args.kwargs['extra']['context'] == {'missing_scopes': [missing]}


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


def test_instagram_logs_only_safe_diagnostics(monkeypatch):
    provider = service.providers
    opener = Mock()
    details = {'code': 4, 'error_subcode': 2207051, 'fbtrace_id': 'safe-ABC_1',
               'message': 'caption and secret', 'error_data': {'url': 'https://example.com/?token=secret'}}
    opener.open.side_effect = HTTPError('https://example.com', 400, 'secret', {},
                                       BytesIO(json.dumps({'error': details}).encode()))
    log = Mock()
    monkeypatch.setattr(provider, 'build_opener', lambda *args: opener)
    monkeypatch.setattr(provider, 'logger', log)
    with pytest.raises(HTTPException) as exc:
        provider.provider_call(provider.IG_API + '/123/media_publish', method='POST', token='secret')
    assert exc.value.status_code == 422
    context = log.warning.call_args.kwargs['extra']['context']
    assert context['operation'] == 'media_publish' and context['fbtrace_id'] == 'safe-ABC_1'
    assert 'spam' in context['description'] and context['error_subcode'] == 2207051
    assert 'secret' not in str(log.mock_calls)
    provider._instagram_error(provider.IG_API + '/secret', {}, {'code': 2**64, 'fbtrace_id': 'secret?'}, 500)
    assert 'secret' not in str(log.mock_calls)
    assert 'code' not in log.warning.call_args.kwargs['extra']['context']


@pytest.mark.parametrize('code,status', [
    ('scope_not_authorized', 409), ('picture_size_check_failed', 422),
    ('spam_risk_too_many_pending_share', 422), ('unknown_secret', 502), (None, 502), ('ok', 502),
])
def test_tiktok_error_envelopes_do_not_leak_messages(monkeypatch, code, status):
    provider = service.providers
    opener = Mock()
    opener.open.return_value = BytesIO(json.dumps({'error': {'code': code, 'message': 'secret'}}).encode())
    log = Mock()
    monkeypatch.setattr(provider, 'build_opener', lambda *args: opener)
    monkeypatch.setattr(provider, 'logger', log)
    with pytest.raises(HTTPException) as exc:
        provider.provider_call(provider.TIKTOK + '/post/publish/content/init/', token='secret', method='POST')
    assert exc.value.status_code == status
    assert 'secret' not in str(log.mock_calls) + str(exc.value.detail)


@pytest.mark.parametrize('status', [403, 429, 500, None])
def test_no_credential_retry_for_permission_rate_limit_or_uncertain_post(monkeypatch, status):
    provider = service.providers
    opener = Mock()
    opener.open.side_effect = (HTTPError('https://example.com', status, '', {}, BytesIO(b'{"error":{"code":190}}'))
                               if status else TimeoutError())
    monkeypatch.setattr(provider, 'build_opener', lambda *args: opener)
    renew = Mock()
    with pytest.raises(HTTPException):
        authenticated_call(provider.provider_call, provider.IG_API + '/123/media_publish',
                           token=RenewableCredential('old', renew), method='POST')
    renew.assert_not_called()
    opener.open.assert_called_once()


def test_instagram_rebuilds_proof_for_only_the_rejected_operation(monkeypatch):
    provider = service.providers
    opener = Mock()
    opener.open.side_effect = [
        BytesIO(b'{"status_code":"FINISHED"}'),
        HTTPError('https://example.com', 400, '', {}, BytesIO(b'{"error":{"code":190}}')),
        BytesIO(b'{"id":"123"}'), BytesIO(b'{"permalink":"https://example.com/unsafe"}'),
    ]
    monkeypatch.setattr(provider, 'build_opener', lambda *args: opener)
    monkeypatch.setattr(provider, '_credentials', lambda _: ('client', 'secret'))
    renew = Mock(return_value='new')
    result = provider._advance_instagram({'container': '456'}, RenewableCredential('old', renew), 'account', None)
    assert result == {'post_id': '123'}
    renew.assert_called_once_with('old')
    requests = [entry.args[0] for entry in opener.open.call_args_list]
    assert [r.method for r in requests] == ['GET', 'POST', 'POST', 'GET']
    assert requests[1].data == requests[2].data and requests[1].full_url != requests[2].full_url
    assert requests[3].get_header('Authorization') == 'Bearer new'


@pytest.mark.parametrize('change', ['refresh', 'rotated', 'replaced', 'rejected-again'])
def test_project_renewal_guards_identity_and_retries_once(manager, monkeypatch, change):
    article = SimpleNamespace(id='article', status='published', owner_id='author', title='Example',
                              category='data', preview='')
    connection = {'owner_id': manager.id, 'session_hash': 'session', 'account_id': '123',
                  'app_id': 'client', 'encrypted_token': 'original'}
    current = dict(connection)
    if change == 'replaced':
        current['session_hash'] = 'new-session'
    if change == 'rotated':
        current['encrypted_token'] = 'updated'
    monkeypatch.setattr(service, '_require_connection', Mock(side_effect=[connection, current]))
    monkeypatch.setattr(service, 'get_article_url', lambda *args, **kwargs: 'https://example.com/article')
    monkeypatch.setattr(service, 'read', lambda _: None)
    monkeypatch.setattr(service, '_unseal', lambda _, row: {
        'access_token': 'new' if row['encrypted_token'] == 'updated' else 'old', 'refresh_token': 'refresh',
    })
    monkeypatch.setattr(service, '_seal', lambda *args: 'updated')
    write = Mock()
    monkeypatch.setattr(service, 'write', write)
    monkeypatch.setattr(service, 'remember_article_share', lambda a, p, result, **kwargs: result)
    provider = service.providers
    monkeypatch.setattr(provider, 'find_category', lambda _: None)
    refresh = Mock(return_value={'access_token': 'new'})
    monkeypatch.setattr(provider, 'refresh', refresh)
    rejected = CredentialRejected(409, 'Rejected')
    call = Mock(side_effect=[rejected, rejected if change == 'rejected-again' else {'data': {'id': '123'}}])
    monkeypatch.setattr(provider, 'provider_call', call)
    if change in ('replaced', 'rejected-again'):
        with pytest.raises(HTTPException) as exc:
            service.publish('x', article, manager, None, str(uuid4()))
        assert exc.value.status_code == 409
    else:
        assert service.publish('x', article, manager, None, str(uuid4()))['shared']
    tokens = [entry.kwargs['token'] for entry in call.call_args_list]
    assert tokens == (['old'] if change == 'replaced' else ['old', 'new'])
    assert refresh.call_count == int(change in ('refresh', 'rejected-again'))
    if refresh.called:
        assert 'encrypted_token = :previous' in write.call_args_list[1].args[0][0]['Update']['ConditionExpression']
        assert 'refreshing_until = :lease' in write.call_args_list[2].args[0][0]['Update']['ConditionExpression']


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
