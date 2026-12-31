"""Offline review guards run without the workstation's PDF or image tools."""
import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'scripts'))

import social_creatives as creatives


def article():
    return {
        'url': 'https://example.org/@author/cache', 'title': 'Cache expiry', 'topic': 'Caching',
        'slides': [[f'Read {i}.', 'Which version?', 'Follow each path.',
                    ['split', 'Read', 'Cached', 'Old price', 'Store', 'New price']] for i in range(6)],
        'captions': {key: 'Which price would you trust?' for key in creatives.CHANNELS},
        'quiz': {'question': 'Which value may be stale?', 'options': ['Cache', 'Tax', 'Unit', 'Currency'],
                 'correct_index': 0, 'explanation': 'A cached price can predate an update.'},
    }


def test_reviewed_slide_descriptions_keep_the_lesson_and_diagram():
    item = article()
    creatives.validate(item)
    label = creatives.alt(item['slides'][0])
    assert label.startswith('Read 0. Which version?')
    assert 'Cached to Old price' in label and 'Store to New price' in label
    assert label.endswith('Follow each path.')


@pytest.mark.parametrize('field,value', [
    ('correct_index', True), ('correct_index', 4), ('options', ['One', 'ONE', 'Two', 'Three']),
    ('options', 'ABCD'), ('explanation', 'a' * 149 + '😀'), ('question', 'See https://example.org'),
])
def test_unsuitable_quiz_is_rejected(field, value):
    item = article()
    item['quiz'][field] = value
    with pytest.raises(ValueError):
        creatives.validate(item)


@pytest.mark.parametrize('field,value', [
    ('pages', [1, 2, 2, 6]), ('pages', [1, 3, 2, 6]), ('pages', [0, 1, 2, 3]),
    ('slides', [[], []]), ('url', 'https://example.org/@author/cache?sdp=code'),
    ('url', 'https://user:pass@example.org/@author/cache'), ('takeaway', 'See ftp://example.org'),
])
def test_invalid_pages_and_links_are_rejected(field, value):
    with pytest.raises(ValueError):
        creatives.validate({**article(), field: value})


def test_reserve_space_for_the_publisher_link():
    item = article()
    item['captions']['threads'] = 'a' * 300
    item['url'] += 'b' * 170
    with pytest.raises(ValueError, match='Threads'):
        creatives.validate(item)
    item = article()
    item['captions']['x'] = '界' * 128
    with pytest.raises(ValueError, match='X caption'):
        creatives.validate(item)


def test_rebuild_keeps_existing_reviewed_media_and_never_exposes_a_partial_pack(tmp_path, monkeypatch):
    source, output = tmp_path / 'input.json', tmp_path / 'media'
    avatar = tmp_path / 'avatar.png'
    avatar.touch()
    monkeypatch.setattr(sys, 'argv', ['render', str(source), str(output), '--brand', 'Test', '--avatar', str(avatar)])
    monkeypatch.setattr(creatives, 'render', lambda item, directory, brand, avatar: {'url': item['url']})
    source.write_text(json.dumps([article(), article()]))
    with pytest.raises(SystemExit):
        creatives.main()
    assert not output.exists()
    source.write_text(json.dumps([article()]))
    creatives.main()
    manifest = output / 'manifest.json'
    assert json.loads(manifest.read_text()) == [{'url': article()['url']}]
    with pytest.raises(SystemExit):
        creatives.main()
    assert json.loads(manifest.read_text()) == [{'url': article()['url']}]
