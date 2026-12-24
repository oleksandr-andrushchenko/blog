"""Confirmed share history changes independently of article content and discovery."""
import logging
import os
from pathlib import Path
import sys
from unittest.mock import Mock
from types import SimpleNamespace

import uuid

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for directory in ('shared', 'api-lambda'):
    sys.path.insert(0, str(ROOT / directory))

import engagement_service
import article_sharing
import shared_utils
from shared_utils import article_from_dynamodb
from notifications import TelegramFormatter

PROMPT_URL = 'https://example.com/@owner/example-article'
POST_URLS = {'telegram': 'https://t.me/example_channel/42',
             'threads': 'https://www.threads.com/@example_creator/post/example',
             'linkedin': 'https://www.linkedin.com/feed/update/urn:li:share:123'}


@pytest.fixture
def stored_article(monkeypatch):
    from test_utils import dynamodb_table, recreate_dynamodb_table

    try:
        dynamodb_table.load()
    except dynamodb_table.meta.client.exceptions.ResourceNotFoundException:
        recreate_dynamodb_table()
    monkeypatch.setattr(shared_utils, 'get_dynamodb_table', lambda: dynamodb_table)
    monkeypatch.setattr(shared_utils, 'get_dynamodb_table_name', lambda: dynamodb_table.name)
    identifier = 'share-state-' + str(uuid.uuid4())
    item = {
        'pk': 'POST#' + identifier, 'sk': 'META', 'id': identifier, 'user_id': identifier + '-owner',
        'title': 'Example article', 'post_slug': 'example-article', 'status': 'published',
        'content': 'An article body', 'rating_sk': 3,
        'created_at': 1, 'updated_at': 2, 'published_at': 2, 'likes_count': 3, 'copies_count': 4,
    }
    dynamodb_table.put_item(Item=item)
    owner_key = {'pk': 'USER#' + item['user_id'], 'sk': 'META'}
    dynamodb_table.put_item(Item={**owner_key, 'id': item['user_id'], 'name': 'Example Owner', 'created_at': 1})
    yield dynamodb_table, item, article_from_dynamodb(item)
    dynamodb_table.delete_item(Key={'pk': item['pk'], 'sk': item['sk']})
    dynamodb_table.delete_item(Key=owner_key)
    from boto3.dynamodb.conditions import Key
    for event in dynamodb_table.query(KeyConditionExpression=Key('pk').eq('POST_SHARE#' + identifier))['Items']:
        dynamodb_table.delete_item(Key={'pk': event['pk'], 'sk': event['sk']})


def test_legacy_medium_attributes_do_not_prevent_loading_records(stored_article):
    table, item, _ = stored_article
    article = article_from_dynamodb({**item, 'medium_shared_at': 1000,
                                    'shares_counts': {'medium_publish': 2}})
    owner = table.get_item(Key={'pk': 'USER#' + item['user_id'], 'sk': 'META'})['Item']
    user = shared_utils.user_from_dynamodb({**owner, 'has_medium_integration': True})
    assert article.id == item['id']
    assert article.shares_counts == {'medium_publish': 2}
    assert user.id == item['user_id']


@pytest.mark.parametrize('platform', ['telegram', 'threads', 'linkedin'])
def test_successful_shares_and_reshares_persist_without_changing_article_content(stored_article, monkeypatch, platform):
    table, before, article = stored_article
    assert article.telegram_shared_at is None and article.threads_shared_at is None
    times = iter((1000, 2000))
    monkeypatch.setattr(article_sharing, 'utc_now', lambda: next(times))
    result = {'shared': True, 'message_id': 'remote-post', 'access_token': 'must-not-be-logged'}
    log = Mock()
    monkeypatch.setattr(engagement_service, 'logger', log)
    for timestamp in (1000, 2000):
        result['message_id'] = str(timestamp)
        assert article_sharing.remember_article_share(article, platform, result, actor=SimpleNamespace(id=article.owner_id, status='active'), request=None, article_url=PROMPT_URL, post_url=POST_URLS[platform] + str(timestamp)) is result
        saved = table.get_item(Key={'pk': before['pk'], 'sk': before['sk']}, ConsistentRead=True)['Item']
        expected = {**before, f'{platform}_shared_at': timestamp,
                    'shares_counts': {platform + '_publish': 1 if timestamp == 1000 else 2}}
        if platform != 'telegram':
            expected['personal_shares'] = {platform: {'owner_id': article.owner_id, 'shared_at': timestamp,
                                                      'post_url': POST_URLS[platform] + str(timestamp)}}
        assert saved == expected
        assert getattr(article_from_dynamodb(saved), f'{platform}_shared_at') == timestamp
        assert log.info.call_count == (1 if timestamp == 1000 else 2)
        context = log.info.call_args.kwargs['extra']['context']
        assert context['article_url'] == PROMPT_URL
        assert context['post_url'] == POST_URLS[platform] + str(timestamp)
        assert context['article_id'] == article.id and context['owner_id'] == article.owner_id
        assert context['reshare'] == (timestamp == 2000)
        assert 'access_token' not in context
        record = logging.LogRecord('app', logging.INFO, __file__, 1,
                                   log.info.call_args.args[0], log.info.call_args.args[1:], None)
        record.context = context
        notification = TelegramFormatter('%(levelname)s %(message)s').format(record)
        assert PROMPT_URL in notification and POST_URLS[platform] in notification
        assert 'must-not-be-logged' not in notification


@pytest.mark.parametrize('status', ['processing', 'unconfirmed'])
def test_incomplete_shares_do_not_mark_article_as_shared(stored_article, monkeypatch, status):
    _, _, article = stored_article
    write = Mock()
    monkeypatch.setattr(article_sharing, 'record_article_share', write)
    result = {'shared': False, 'status': status}
    log = Mock()
    monkeypatch.setattr(engagement_service, 'logger', log)
    assert article_sharing.remember_article_share(article, 'threads', result, actor=SimpleNamespace(id=article.owner_id, status='active'), request=None, article_url=PROMPT_URL) is result
    write.assert_not_called()
    log.info.assert_not_called()
    assert article.threads_shared_at is None


def test_remote_success_remains_success_if_share_history_cannot_be_saved(stored_article, monkeypatch):
    _, _, article = stored_article
    monkeypatch.setattr(article_sharing, 'record_article_share', Mock(side_effect=RuntimeError('Unavailable')))
    result = {'shared': True}
    assert article_sharing.remember_article_share(article, 'telegram', result, actor=SimpleNamespace(id=article.owner_id, status='active'), request=None, article_url=PROMPT_URL) is result
    assert article.telegram_shared_at is None


def test_share_history_cannot_recreate_a_deleted_article(stored_article):
    table, before, article = stored_article
    key = {'pk': before['pk'], 'sk': before['sk']}
    table.delete_item(Key=key)
    assert article_sharing.remember_article_share(article, 'telegram', {'shared': True}, actor=SimpleNamespace(id=article.owner_id, status='active'), request=None, article_url=PROMPT_URL)['shared']
    assert 'Item' not in table.get_item(Key=key, ConsistentRead=True)


@pytest.mark.parametrize('provider,url', [
    *POST_URLS.items(),
    ('facebook', 'https://www.facebook.com/123_456'),
    ('instagram', 'https://www.instagram.com/p/example-123/'),
    ('pinterest', 'https://www.pinterest.com/pin/123/'),
    ('x', 'https://x.com/i/status/123'),
    ('tiktok', 'https://www.tiktok.com/@example/photo/123'),
])
def test_confirmed_links_are_specific_to_the_provider_and_post(provider, url):
    from social_post_urls import confirmed_social_post_url

    assert confirmed_social_post_url(provider, url) == url
    for invalid in (url + '?token=secret', url + '#fragment', url.replace('https:', 'http:'),
                    url.replace('https://', 'https://evil.example/'), url + '/extra', 42, None):
        assert confirmed_social_post_url(provider, invalid) is None
    assert confirmed_social_post_url('x' if provider != 'x' else 'threads', url) is None


def test_unsafe_history_keeps_confirmation_and_filters_previous_owners(stored_article, monkeypatch):
    table, item, article = stored_article
    unsafe = 'https://www.threads.com/@example/post/123?token=secret'
    actor = SimpleNamespace(id=article.owner_id, status='active')
    log = Mock()
    monkeypatch.setattr(engagement_service, 'logger', log)
    engagement_service.record_article_share(article, actor, 'threads_site_publish', 'event',
                                            article_url=PROMPT_URL, post_url=unsafe, published_at=123)
    saved = table.get_item(Key={'pk': item['pk'], 'sk': 'META'}, ConsistentRead=True)['Item']
    assert saved['project_shares']['threads'] == {'shared_at': 123, 'post_url': None}
    assert 'secret' not in str(log.mock_calls)
    legacy = {'post_url': unsafe, 'shared_at': 123}
    loaded = article_from_dynamodb({**item, 'project_shares': {'threads': legacy}, 'personal_shares': {
        'threads': {**legacy, 'owner_id': article.owner_id}, 'x': {**legacy, 'owner_id': 'other'},
    }})
    assert loaded.project_shares['threads'] == {'shared_at': 123, 'post_url': None}
    assert list(loaded.personal_shares) == ['threads']
    assert loaded.personal_shares['threads']['post_url'] is None


@pytest.mark.parametrize('channel,destination', [
    ('facebook_publish', 'SysDesPro Facebook Page'), ('threads_site_publish', 'SysDesPro Threads account'),
    ('tiktok_site_publish', 'SysDesPro TikTok account'), ('linkedin_site_publish', 'SysDesPro LinkedIn account'),
    ('linkedin_publish', 'Alice shared'), ('linkedin_share_click', 'Alice opened'),
])
def test_share_email_identifies_project_and_keeps_site_attribution(monkeypatch, channel, destination):
    import api_utils
    import site_notification_service

    owner = SimpleNamespace(id='owner', name='Bob', status='active', email='bob@example.com', notify_article_shares=True)
    monkeypatch.setattr(engagement_service, 'get_config', lambda: {'site_name': 'SysDesPro'})
    monkeypatch.setattr(engagement_service, 'get_user', lambda _: owner)
    notify = Mock(return_value={'email': True})
    monkeypatch.setattr(site_notification_service, 'create_site_notification', notify)
    send = Mock()
    monkeypatch.setattr(api_utils, 'send_email', send)
    monkeypatch.setattr(api_utils, 'get_html_content', lambda template, context: context['message'])
    args = (owner.id, SimpleNamespace(name='Alice'), SimpleNamespace(title='A guide'), channel, None, PROMPT_URL)
    engagement_service._notify_share(*args)
    assert 'Alice' in notify.call_args.args[3]
    assert destination in send.call_args.args[2] and destination in send.call_args.args[3]
    notify.return_value = {'email': False}
    engagement_service._notify_share(*args)
    owner.notify_article_shares = False
    engagement_service._notify_share(*args)
    assert notify.call_count == 2
    send.assert_called_once()
