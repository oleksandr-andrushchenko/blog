"""Scheduled copy stays reviewed, bounded and distinct from article metadata."""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(ROOT / folder) for folder in ('shared', 'api-lambda')]

import facebook_service
import project_social_providers as providers
import shared_utils
import social_captions as captions
import telegram_service
from web import HTTPException

LINK = 'https://example.test/@creator/reservations'
DATE = int(datetime(2027, 1, 1, 12, tzinfo=timezone.utc).timestamp() * 1000)


@pytest.fixture
def article(monkeypatch):
    monkeypatch.setattr(captions, 'get_article_url', lambda *args, **kwargs: LINK)
    return SimpleNamespace(title='How to prevent double booking', category=None, image_filename='cover.jpg',
                           preview='<p>Two people see an empty room. Both submit a booking.</p>')


def test_previews_use_the_public_lesson_and_check_the_slot_year(article):
    drafts = {key: captions.caption_preview(key, article, DATE)
              for key in ('threads', 'instagram', 'facebook-page', 'linkedin', 'x', 'pinterest')}
    assert len({draft['caption'] for draft in drafts.values()}) == len(drafts)
    for provider, draft in drafts.items():
        assert 'Two people see an empty room.' in draft['caption']
        assert captions.validate_caption(provider, article, draft['caption']) == draft['caption']
        assert draft['freshness_warning'] is None
    assert '2026' in captions.freshness_warning(article, DATE, 'Interview guide for 2026')
    article.preview = 'Just released today.'
    assert captions.freshness_warning(article, DATE)


@pytest.mark.parametrize('body', [None, 42, '', '  ', 'https://other.test', 'See WWW.EXAMPLE.COM',
                                  'a\x00b', 'a\ud800b', 'a\u202eb', '<a href="other">link</a>'])
def test_invalid_caption_is_never_sent(article, body):
    with pytest.raises(HTTPException) as error:
        captions.validate_caption('threads', article, body)
    assert error.value.status_code == 422


@pytest.mark.parametrize('provider,limit', [('threads', 498 - len(LINK)), ('instagram', 2198 - len(LINK)),
                                            ('linkedin', 2998 - len(LINK)), ('pinterest', 800),
                                            ('facebook-page', 4000), ('x', 255)])
def test_validation_reserves_the_article_link_and_rejects_truncation(article, provider, limit):
    char = '界' if provider == 'x' else '🌻'
    body = char + 'a' * (limit - 2)
    assert captions.validate_caption(provider, article, body) == body
    with pytest.raises(HTTPException) as error:
        captions.validate_caption(provider, article, body + 'a')
    assert error.value.status_code == 422


def test_reviewed_copy_replaces_the_automatic_caption_but_keeps_the_link(article, monkeypatch):
    body = 'x' * 255
    state = {'caption': body, 'link': LINK, 'media': [], 'description': 'Old copy', 'title': article.title}
    post = Mock(return_value={'data': {'id': '42'}})
    monkeypatch.setattr(providers, 'provider_call', post)
    providers.advance('x', state, 'test', {'account_id': '123'}, article, None, before_telegram_post=None)
    expected = body + '\n\n' + LINK
    assert post.call_args.kwargs['payload']['text'] == expected
    assert providers._caption(state, article) == expected
    assert providers._caption(state, article, link=False) == body
    assert facebook_service._caption(article, LINK, caption=body) == expected
    assert facebook_service._caption(article, caption=body) == body


def test_project_telegram_reserves_escaped_title_and_channel_footer(article, monkeypatch):
    monkeypatch.setattr(shared_utils, 'get_function_templates_dir', lambda: str(ROOT / 'api-lambda/templates'))
    environment = shared_utils.get_jinja2_env()
    monkeypatch.setattr(telegram_service, 'jinja2_env', lambda: environment)
    monkeypatch.setattr(telegram_service, '_require_configuration', Mock())
    monkeypatch.setattr(telegram_service, '_bot_id', lambda: 7)
    monkeypatch.setattr(telegram_service, '_verify_posting', Mock())
    monkeypatch.setattr(telegram_service, 'get_article_url', lambda *args, **kwargs: LINK)
    monkeypatch.setattr(telegram_service, 'article_media', lambda *_: [{'url': 'https://example.test/cover.jpg'}])
    post = Mock(return_value={'message_id': 12})
    monkeypatch.setattr(telegram_service, 'telegram_call', post)
    connection = {'account_id': '123', 'channel_id': '123', 'channel_username': 'example_channel',
                  'channel_title': 'Example', 'bot_id': 7, 'telegram_user_id': 1}
    article.title = 'A & B'
    limit = captions.caption_preview('telegram', article, DATE)['caption_limit']
    body = 'a < b & c' + 'x' * (limit - 9)
    assert captions.validate_caption('telegram', article, body) == body
    with pytest.raises(HTTPException):
        captions.validate_caption('telegram', article, body + 'x')
    telegram_service.send_article_post(article, None, connection, caption=body)
    text = post.call_args.kwargs['caption']
    assert telegram_service._telegram_text_units(text) == 1024
    assert 'New article' not in text and 'A &amp; B' in text and 'a &lt; b &amp; c' in text
    assert text.count(LINK) == 1 and 'https://t.me/example_channel' in text
