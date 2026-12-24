"""Exercise sibling reviews against disposable local Git histories."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'scripts'))
import sibling_sync as sync


@pytest.fixture
def siblings(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, 'ROOT', tmp_path / 'sysdespro')
    monkeypatch.setattr(sync, 'SOURCES', ('alpha', 'beta'))
    monkeypatch.setattr(sync, 'STATE', sync.ROOT / '.tmp' / 'sibling-sync')
    for name in sync.SOURCES:
        repo = tmp_path / name
        repo.mkdir()
        sync.git(repo, 'init', '--template=', '-b', 'main')
    return tmp_path


def commit(repo, text, subject, days=0):
    (repo / 'example').write_text(text)
    sync.git(repo, 'add', 'example')
    date = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    subprocess.run(['git', '-C', repo, '-c', 'user.name=Example', '-c', 'user.email=test@example.com',
                    'commit', '-q', '--no-gpg-sign', '-m', subject], check=True,
                   env={**os.environ, 'GIT_AUTHOR_DATE': date, 'GIT_COMMITTER_DATE': date})
    return sync.git(repo, 'rev-parse', 'HEAD').decode().strip()


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, 'argv', ['sibling_sync.py', *args])
    sync.main()


def test_preview_groups_patches_and_preserves_distinct_changes(siblings, monkeypatch, capsys):
    for name in sync.SOURCES:
        repo = siblings / name
        commit(repo, 'base\n', 'Outside the window', days=45)
        commit(repo, 'common\n', f'Fix in {name}')
        commit(repo, f'{name}\n', 'Same title')
    run(monkeypatch)
    output = capsys.readouterr().out
    assert 'Outside the window' not in output
    assert 'Fix in alpha | Fix in beta' in output
    assert output.count('Same title') == 2
    assert not any((sync.STATE / f'{name}.json').exists() for name in sync.SOURCES)


def test_trailers_trace_origins_without_hiding_distinct_adaptations(siblings, monkeypatch, capsys):
    upstream = 'Catalog@' + 'a' * 40
    first = commit(siblings / 'alpha', 'one', f'Adapt search\n\nLocal change.\n\n'
                   f'Ported-from: Other@1234567\nPorted-from: {upstream}\nPorted-from: {upstream}')
    second = commit(siblings / 'beta', 'two', f'Adapt search\n\nPorted-from: {upstream}')
    run(monkeypatch)
    output = capsys.readouterr().out
    assert output.count('Adapt search') == 2
    assert f'alpha@{first[:12]} ported from Other@1234567, {upstream}' in output
    assert f'beta@{second[:12]} ported from {upstream}' in output
    review = json.loads((sync.STATE / 'alpha-review.json').read_text())
    assert review['changes'][0]['ported_from'] == ['Other@1234567', upstream]


def test_completion_pins_review_and_keeps_deferred_and_later_work(siblings, monkeypatch):
    repo = siblings / 'alpha'
    pending = commit(repo, 'one', 'Deferred\n\nPorted-from: Other@1234567')
    tip = commit(repo, 'two', 'Approved')
    run(monkeypatch, 'alpha')
    later = commit(repo, 'three', 'After review')
    with pytest.raises(SystemExit):
        run(monkeypatch, 'alpha', '--complete', later)
    assert not (sync.STATE / 'alpha.json').exists()
    run(monkeypatch, 'alpha', '--complete', tip, '--defer', pending)
    run(monkeypatch, 'alpha')
    review = json.loads((sync.STATE / 'alpha-review.json').read_text())
    assert review['base'] == tip
    assert [item['commit'] for item in review['changes']] == [pending, later]
    assert review['changes'][0]['ported_from'] == ['Other@1234567']
    assert not (sync.STATE / 'beta-review.json').exists()
