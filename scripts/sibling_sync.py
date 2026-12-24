"""List incoming sibling changes, or record one successfully ported source snapshot."""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]
# Each destination project lists its own sibling directory names here.
SOURCES = ('promptcatalog-2', 'examme')
STATE = ROOT / '.tmp' / 'sibling-sync'


def git(repo, *args, data=None):
    return subprocess.check_output(['git', '-C', repo, *args], input=data)


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    temporary.replace(path)


def collect(repo, base, tip):
    # First-parent diffs include the net change and conflict resolutions of each merge.
    revisions = f'{base}..{tip}' if base else tip
    args = ('log', '--first-parent', '--reverse', '--no-show-signature', revisions)
    metadata = git(repo, *args, '--format=%H%x00%s%x00%(trailers:key=Ported-from,valueonly,unfold,separator=%x00)')
    if not metadata:
        return []
    patches = git(repo, *args, '--format=commit %H', '-p', '--diff-merges=first-parent',
                  '--no-ext-diff', '--no-textconv', '--binary')
    # Keep whitespace significant, especially for Python. Never save raw patches.
    ids = git(repo, 'patch-id', '--verbatim', data=patches).decode().splitlines()
    patch_ids = {commit: patch for patch, commit in (line.split() for line in ids)}
    changes = []
    for line in metadata.splitlines():
        commit, subject, *trailers = line.decode().split('\0')
        origins = [ref for ref in trailers if re.fullmatch(r'[\w.-]+@[0-9a-fA-F]{7,64}', ref)]
        changes.append({'commit': commit, 'subject': subject, 'patch': patch_ids.get(commit),
                        'ported_from': list(dict.fromkeys(origins))})
    return changes


def sync(name, complete, deferred, now):
    repo = ROOT.parent / name
    if Path(git(repo, 'rev-parse', '--show-toplevel').decode().strip()) != repo.resolve():
        raise ValueError(f'{repo} is not a repository root')
    tip = git(repo, 'rev-parse', '--verify', 'refs/heads/main^{commit}').decode().strip()
    checkpoint = STATE / f'{name}.json'
    review = STATE / f'{name}-review.json'
    previous = json.loads(checkpoint.read_text()) if checkpoint.exists() else None
    if previous is not None:
        base = previous['through']
        if previous['source'] != name or not base:
            raise ValueError(f'{name}: invalid checkpoint')
    elif review.exists():
        # Keep the first 30-day window pinned while the proposal awaits approval.
        base = json.loads(review.read_text())['base']
    else:
        cutoff = (now - timedelta(days=30)).isoformat()
        base = git(repo, 'rev-list', '--first-parent', '-1', f'--before={cutoff}', tip).decode().strip()
    if base:
        git(repo, 'merge-base', '--is-ancestor', base, tip)

    if complete:
        snapshot = json.loads(review.read_text())
        if (snapshot['through'] != complete or snapshot['base'] != base or snapshot['source'] != name
                or snapshot['previous_sync'] != (previous and previous['synced_at'])):
            raise ValueError(f'{name}: stale or mismatched review, collect again')
        git(repo, 'merge-base', '--is-ancestor', complete, tip)
        pending = [item for item in snapshot['changes'] if item['commit'] in deferred]
        if len(pending) != len(set(deferred)):
            raise ValueError(f'{name}: use full deferred SHAs from this review')
        save(checkpoint, {'source': name, 'through': complete, 'synced_at': now.isoformat(), 'pending': pending})
        print(f'{name}: recorded {complete}')
        return []

    changes = collect(repo, base, tip)
    pending = previous['pending'] if previous else []
    print(f'{name}: {base or "start"}..{tip} ({len(changes)} new, {len(pending)} deferred)')
    changes = pending + changes
    save(review, {'source': name, 'base': base, 'through': tip, 'changes': changes,
                  'previous_sync': previous and previous['synced_at']})
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', nargs='?', choices=SOURCES, help='default: both sources')
    parser.add_argument('--complete', metavar='SHA', help='record the full reviewed SHA after a successful port')
    parser.add_argument('--defer', metavar='SHA', action='append', default=[],
                        help='carry a commit forward (repeatable)')
    args = parser.parse_args()
    if args.complete is not None and (not args.source or not args.complete):
        parser.error('--complete requires one source')
    if args.defer and not args.complete:
        parser.error('--defer requires --complete')

    sources = (args.source,) if args.source else SOURCES
    groups = {}
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / 'sync.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = datetime.now(timezone.utc)
            for name in sources:
                for change in sync(name, args.complete, args.defer, now):
                    key = change['patch'] or change['commit']
                    ref = f"{name}@{change['commit'][:12]}"
                    groups.setdefault(key, []).append((ref, change))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.error(f'{error}. Check sibling history and local state before retrying.')
    for group in groups.values():
        refs = ', '.join(ref for ref, _ in group)
        print(f"{refs}  {' | '.join(dict.fromkeys(change['subject'] for _, change in group))}")
        for ref, change in group:
            if origins := change.get('ported_from'):
                print(f"  {ref} ported from {', '.join(origins)}")


if __name__ == '__main__':
    main()
