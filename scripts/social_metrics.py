"""Review the 28-day social pilot and capture comparable 72-hour observations."""
import argparse
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import chain
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from time import time_ns
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo('America/Chicago')
PILOT_START = date(2027, 1, 14)
PILOT_DAYS = 28
HOUR = 3_600_000
PROVIDERS = ('facebook-page', 'instagram', 'threads', 'telegram', 'linkedin', 'x')
FORMATS = ('standard', 'diagram', 'carousel', 'document', 'quiz')
METRICS = ('views', 'impressions', 'reactions', 'replies', 'meaningful_replies', 'shares', 'saves', 'reposts',
           'forwards', 'bookmarks', 'followers_gained', 'quiz_voters', 'quiz_correct', 'article_visits')
ENGAGEMENT = {
    'facebook-page': ('shares', 'meaningful_replies'),
    'instagram': ('saves', 'shares'),
    'threads': ('meaningful_replies', 'reposts'),
    'telegram': ('forwards', 'quiz_voters'),
    'linkedin': ('reposts', 'meaningful_replies'),
    'x': ('reposts', 'meaningful_replies', 'bookmarks'),
}
POST_FIELDS = ('provider', 'post_id', 'article_id', 'shared_at', 'scheduled_at', 'format', 'campaign_content', 'status')
OBSERVATIONS = Path(__file__).resolve().parents[1] / '.tmp' / 'social-metrics' / 'observations'


def now_ms():
    return time_ns() // 1_000_000


def pilot_arm(scheduled_at: int) -> str | None:
    """Assign from the original Chicago slot, independent of delayed publication."""
    local = datetime.fromtimestamp(scheduled_at / 1000, CHICAGO)
    day = (local.date() - PILOT_START).days
    if 0 <= day < PILOT_DAYS:
        return 'p1' if day % 2 == (local.hour >= 12) else 'standard'
    return None


def plan():
    for day in range(PILOT_DAYS):
        for offset in (0, 12):
            for provider in PROVIDERS:
                hour, minute = (8, 15) if provider == 'linkedin' else (7, 56)
                slot = datetime.combine(PILOT_START + timedelta(days=day), time(hour + offset, minute), CHICAGO)
                scheduled_at = int(slot.timestamp() * 1000)
                yield {'provider': provider, 'local': slot.isoformat(), 'scheduled_at': scheduled_at,
                       'arm': pilot_arm(scheduled_at)}


def read_rows(paths):
    for path in paths:
        with path.open(encoding='utf-8') as stream:
            for index, line in enumerate(stream, 1):
                if line.strip():
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        raise ValueError(f'Invalid JSON on line {index}') from None
                    if not isinstance(entry, dict):
                        raise ValueError(f'Expected a JSON object on line {index}')
                    yield entry


def receipts(table, since, until):
    from boto3.dynamodb.conditions import Key

    for provider in PROVIDERS:
        pk = 'SOCIAL_METRICS#' + provider
        query = {'KeyConditionExpression': Key('pk').eq(pk) &
                 Key('sk').between(f'POST#{since:013d}#', f'POST#{until:013d}'), 'ConsistentRead': True}
        while True:
            page = table.query(**query)
            for row in page['Items']:
                if row.get('provider') != provider:
                    raise ValueError('Mismatched publication provider')
                yield {key: row.get(key) for key in POST_FIELDS}
            if not page.get('LastEvaluatedKey'):
                break
            query['ExclusiveStartKey'] = page['LastEvaluatedKey']


def timestamp(value):
    if type(value) not in (int, Decimal) or value != int(value) or not 10**12 <= value < 10**13:
        raise ValueError('Expected Unix milliseconds')
    return int(value)


def post_key(row):
    provider, post_id = row.get('provider'), row.get('post_id')
    if provider not in PROVIDERS or not isinstance(post_id, str):
        raise ValueError('Invalid provider or post ID')
    pattern = {'facebook-page': r'[0-9]+_[0-9]+', 'linkedin': r'(?:urn:li:(?:share|activity|ugcPost):)?[0-9]+'}
    if not re.fullmatch(pattern.get(provider, '[0-9]+'), post_id) or len(post_id) > 100:
        raise ValueError('Expected a provider post ID')
    return provider, post_id


def native_posts(paths):
    for entry in read_rows(paths):
        if entry.get('provider') not in ('linkedin', 'x'):
            raise ValueError('Use application receipts for app-managed networks')
        yield entry


class CollectionError(Exception):
    """An unsafe or unavailable account. Stop before querying other posts."""


def confirmed_posts(rows, since, until, now):
    seen, campaigns = {}, set()
    for row in rows:
        if row.get('status') != 'published':
            raise ValueError('Only confirmed published posts may be measured')
        key = post_key(row)
        provider = key[0]
        shared_at = timestamp(row.get('shared_at'))
        if not since <= shared_at < until:
            continue
        if shared_at > now or row.get('format') not in FORMATS:
            raise ValueError('Invalid publication time or format')
        if not isinstance(row.get('article_id'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', row['article_id']):
            raise ValueError('Invalid article identifier')
        content = row.get('campaign_content')
        if content is not None and (not isinstance(content, str)
                                    or not re.fullmatch(f"{provider}-{row['format']}-[0-9a-f]{{12}}", content)):
            raise ValueError('Invalid or mismatched campaign code')
        record = {field: row.get(field) for field in POST_FIELDS}
        record.update(scheduled_at=timestamp(row.get('scheduled_at')), shared_at=shared_at)
        if key in seen:
            if record != seen[key]:
                raise ValueError('Conflicting publication records')
            continue
        if content and content in campaigns:
            raise ValueError('Duplicate campaign code')
        seen[key] = record
        if content:
            campaigns.add(content)
        yield record


def meta_counts(post):
    """Read aggregate counts only. Never refresh credentials, fetch audience lists or follow paging URLs."""
    provider, post_id = post_key(post)
    if provider == 'facebook-page':
        import facebook_service as facebook

        pointer, connection = facebook._connection()
        if not connection or post_id.split('_')[0] != connection['page_id']:
            raise CollectionError('The Facebook Page connection changed')
        token = facebook._decrypt(pointer['owner_id'], connection)
        data = facebook.facebook_call('/' + post_id, token=token, fields=(
            'id,shares,reactions.limit(0).summary(true),comments.limit(0).summary(true)'))
        counts = {'shares': (data.get('shares') or {}).get('count')}
        for field, name in (('reactions', 'reactions'), ('comments', 'replies')):
            counts[name] = ((data.get(field) or {}).get('summary') or {}).get('total_count')
    elif provider == 'instagram':
        import project_social_service as social
        from project_social_providers import _instagram_call

        connection = social._require_connection(provider)
        tokens = social._unseal(provider, connection)
        if tokens.get('expires_at', now_ms() + HOUR) <= now_ms():
            raise CollectionError('Instagram credentials expired')
        # Unified Login does not grant the Facebook Login-only shares and saves fields.
        data = _instagram_call('/' + post_id, tokens['access_token'], query={
            'fields': 'id,owner,like_count,comments_count'})
        owner = data.get('owner')
        if (owner.get('id') if isinstance(owner, dict) else owner) != connection['account_id']:
            raise CollectionError('The Instagram account changed')
        counts = {'reactions': data.get('like_count'), 'replies': data.get('comments_count')}
    else:
        raise ValueError('Unsupported automatic collection')
    if data.get('id') != post_id:
        raise CollectionError('The provider returned a different post')
    return {name: count for name, count in counts.items() if count is not None}


def observation(post, row, now):
    if post_key(post) != post_key(row) or row.get('campaign_content') != post['campaign_content']:
        raise ValueError('Observation does not match this post and campaign')
    observed_at = timestamp(row.get('observed_at'))
    age = observed_at - post['shared_at']
    if observed_at > now or not 72 * HOUR <= age < 73 * HOUR:
        raise ValueError('Observation outside the 72-hour collection window')
    counts = row.get('metrics')
    if not isinstance(counts, dict) or not counts or not counts.keys() <= set(METRICS):
        raise ValueError('Unknown or empty metric set')
    for name, value in counts.items():
        if type(value) is not int or value < 0:
            raise ValueError('Expected non-negative whole counts, omitting missing metrics')
        if name == 'article_visits' and (
                not post['campaign_content'] or row.get('ga4') != {
                    'source': post['provider'], 'medium': 'social', 'campaign': 'design_pilot'}):
            raise ValueError('Article visits require matching campaign dimensions')
        if name in ('quiz_voters', 'quiz_correct') and (post['provider'] != 'telegram' or post['format'] != 'quiz'):
            raise ValueError('Quiz counts require a Telegram quiz')
    return counts


def collect(post, *, live=False, apply=False):
    provider, post_id = post_key(post)
    path = OBSERVATIONS / provider / (post_id + '.json')
    if path.exists():
        return json.loads(path.read_text(encoding='utf-8')), 'saved'
    if not live:
        return None, 'not_collected'
    if not 72 * HOUR <= now_ms() - post['shared_at'] < 73 * HOUR:
        return None, 'outside_window'
    counts = meta_counts(post)
    if not counts:
        return None, 'unavailable'
    row = {key: post[key] for key in ('provider', 'post_id', 'campaign_content')}
    row.update(metrics=counts, observed_at=now_ms())
    observation(post, row, now_ms())
    if apply:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8') as stream:
            json.dump(row, stream)
            stream.flush()
            # Never replace an earlier observation or expose a partially written checkpoint.
            os.link(stream.name, path)
    return row, 'captured' if apply else 'preview'


def measure(post, rows, now):
    counts = dict.fromkeys(METRICS)
    for row in rows:
        for name, value in observation(post, row, now).items():
            if counts[name] not in (None, value):
                raise ValueError('Conflicting counts for one publication')
            counts[name] = value
    for part, total in (('quiz_correct', 'quiz_voters'), ('meaningful_replies', 'replies')):
        if counts[part] is not None and counts[total] is not None and counts[part] > counts[total]:
            raise ValueError(f'{part} cannot exceed {total}')
    due = post['shared_at'] + 72 * HOUR
    state = 'pending' if now < due else 'due' if now < due + HOUR else 'unavailable'
    planned = pilot_arm(post['scheduled_at'])
    arm = 'standard' if post['format'] == 'standard' else 'p1'
    return {'due_at': due, 'state': 'observed' if rows else state, 'metrics': counts,
            'rates': rates(post['provider'], [counts]),
            'arm': arm, 'planned_arm': planned, 'matches_plan': planned == arm if planned else None,
            'observed_at': sorted({row['observed_at'] for row in rows})}


def rates(provider, samples):
    """Pool only pairs measured on the same publications. Preserve zero numerators."""
    exposure = 'impressions' if provider in ('x', 'linkedin') else 'views'
    result = {}
    for name in (*ENGAGEMENT[provider], 'followers_gained', 'article_visits'):
        result[name + '_per_1000_' + exposure] = paired_rate(samples, name, exposure, 1000)
    if provider == 'telegram':
        result['quiz_correct_fraction'] = paired_rate(samples, 'quiz_correct', 'quiz_voters', 1)
    return result


def paired_rate(samples, numerator, denominator, scale):
    pairs = [(s[numerator], s[denominator]) for s in samples if s[numerator] is not None and s[denominator]]
    top = sum(a for a, _ in pairs)
    bottom = sum(b for _, b in pairs)
    return {'n': len(pairs), 'numerator': top if pairs else None, 'denominator': bottom if pairs else None,
            'value': round(scale * top / bottom, 6) if pairs else None}


def totals(provider, rows):
    result = {'published': len(rows), 'observed': sum(row['state'] == 'observed' for row in rows), 'metrics': {}}
    result['coverage'] = {state: sum(row['state'] == state for row in rows)
                          for state in ('pending', 'due', 'observed', 'unavailable')}
    result['rates'] = rates(provider, [row['metrics'] for row in rows])
    for name in METRICS:
        values = [row['metrics'][name] for row in rows if row['metrics'][name] is not None]
        result['metrics'][name] = {'n': len(values), 'mean': round(sum(values) / len(values), 3) if values else None}
    return result


def channel_counts(paths, since, until, now):
    """Keep account-level growth and profile activity separate from individual posts."""
    results = {}
    for row in read_rows(paths):
        provider = row.get('provider')
        if provider not in PROVIDERS or provider in results:
            raise ValueError('Expected one channel observation per network')
        if (row.get('since') != since.isoformat() or row.get('until') != until.isoformat()
                or until > datetime.fromtimestamp(now / 1000, CHICAGO).date()):
            raise ValueError('Channel counts must cover the complete selected Chicago date range')
        counts = {key: value for key, value in row.items() if key not in ('provider', 'since', 'until')}
        if (not counts or not counts.keys() <= {'followers_start', 'followers_end', 'profile_visits'}
                or any(type(v) is not int or v < 0 for v in counts.values())
                or ('followers_start' in counts) != ('followers_end' in counts)):
            raise ValueError('Expected aggregate profile visits or a pair of follower counts')
        if 'followers_start' in counts:
            counts['net_follower_growth'] = counts['followers_end'] - counts['followers_start']
        results[provider] = dict(since=row['since'], until=row['until'], **counts)
    return results


def compare(records, channels=None):
    for provider in PROVIDERS:
        rows, formats = [], defaultdict(list)
        for post, result in records:
            if post['provider'] == provider:
                rows.append(result)
                formats[post['format']].append(result)
        yield {'provider': provider, 'published': len(rows),
               'channel': (channels or {}).get(provider),
               'outside_pilot': sum(row['planned_arm'] is None for row in rows),
               'deviations': sum(row['matches_plan'] is False for row in rows),
               'pilot': {arm: totals(provider, [row for row in rows if row['matches_plan'] and row['arm'] == arm])
                         for arm in ('standard', 'p1')},
               'formats': {kind: totals(provider, values) for kind, values in formats.items()}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', action='store_true', help='Print proposed future slots only')
    parser.add_argument('--since', type=date.fromisoformat, default=PILOT_START, help='First Chicago date, inclusive')
    parser.add_argument('--until', type=date.fromisoformat, help='Exclusive Chicago date, default 28 days later')
    parser.add_argument('--production', action='store_true', help='Read confirmed scheduled shares from production')
    parser.add_argument('--posts', action='append', type=Path, default=[], help='Reviewed native publications JSONL')
    parser.add_argument('--metrics', action='append', type=Path, default=[], help='Reviewed count snapshots JSONL')
    parser.add_argument('--channels', action='append', type=Path, default=[], help='Reviewed channel totals JSONL')
    parser.add_argument('--collect', choices=('facebook-page', 'instagram'), action='append', default=[])
    parser.add_argument('--apply', action='store_true', help='Persist new aggregate Meta snapshots under .tmp only')
    args = parser.parse_args(argv)
    if args.plan:
        for slot in plan():
            print(json.dumps(slot))
        return
    if not (args.production or args.posts):
        parser.error('Supply --production or reviewed --posts')
    if (args.collect and not args.production) or (args.apply and not args.collect):
        parser.error('--collect requires --production and --apply requires --collect')
    end = args.until or args.since + timedelta(days=PILOT_DAYS)
    if end <= args.since:
        parser.error('--until must be later than --since')
    channels = channel_counts(args.channels, args.since, end, now_ms())
    since, until = (int(datetime.combine(day, time(), CHICAGO).timestamp() * 1000) for day in (args.since, end))
    manual = defaultdict(list)
    for row in read_rows(args.metrics):
        manual[post_key(row)].append(row)
    posted = []
    if args.production:
        from rebuild_bookmark_counts import bootstrap

        posted = receipts(bootstrap(production=True), since, until)
    published = confirmed_posts(chain(posted, native_posts(args.posts)), since, until, now_ms())
    records, errors = [], 0
    for post in published:
        key = post_key(post)
        source = 'manual' if key in manual else 'not_collected'
        rows = manual.pop(key, [])
        try:
            if args.production and post['provider'] in ('facebook-page', 'instagram'):
                row, source = collect(post, live=post['provider'] in args.collect, apply=args.apply)
                if row:
                    rows.append(row)
            output = measure(post, rows, now_ms())
            records.append((post, output))
            print(json.dumps({'input': post, 'output': {**output, 'collection': source}}))
        except Exception as error:
            errors += 1
            status = getattr(error, 'status_code', None)
            print(json.dumps({'input': post, 'output': {'error': type(error).__name__, 'status': status,
                              'reason': 'Check the reviewed observations or provider access'}}))
            if status in (401, 403, 409, 422, 429) or isinstance(error, (ImportError, KeyError, CollectionError)):
                break
    unmatched = sum(1 for rows in manual.values() for row in rows
                    if since <= timestamp(row.get('observed_at')) - 72 * HOUR < until)
    print(json.dumps({'summary': list(compare(records, channels)), 'errors': errors,
                      'unmatched_observations': unmatched}))
    if errors or unmatched:
        raise SystemExit(1)


if __name__ == '__main__':
    os.environ['TELEGRAM_LOG_LEVEL'] = 'OFF'
    try:
        main()
    except Exception as error:
        sys.exit(f'{type(error).__name__}. Check configuration and reviewed inputs.')
