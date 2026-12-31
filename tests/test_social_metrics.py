"""A 72-hour snapshot is evidence for exactly one confirmed social post."""
from collections import Counter
from datetime import date
from decimal import Decimal
import json
from unittest.mock import Mock
import sys

import pytest

import social_metrics as metrics


def example(**changes):
    slot = next(metrics.plan())['scheduled_at']
    return {'provider': 'facebook-page', 'post_id': '123_456', 'article_id': 'dns', 'status': 'published',
            'shared_at': slot + 5000, 'scheduled_at': slot, 'format': 'diagram',
            'campaign_content': 'facebook-page-diagram-0123456789ab', **changes}


def sample(post, **counts):
    return {'provider': post['provider'], 'post_id': post['post_id'], 'campaign_content': post['campaign_content'],
            'observed_at': post['shared_at'] + 72 * metrics.HOUR, 'metrics': counts}


def test_plan_alternates_arms_by_period_for_each_provider_and_stops_after_day_28():
    slots = list(metrics.plan())
    assert len(slots) == 6 * 56
    assert slots[0]['local'] == '2027-01-14T07:56:00-06:00'
    assert slots[0]['arm'] == slots[18]['arm'] == 'p1'
    assert slots[6]['arm'] == slots[12]['arm'] == 'standard'
    assert slots[-1]['local'] == '2027-02-10T19:56:00-06:00'
    for provider in metrics.PROVIDERS:
        posts = [slot for slot in slots if slot['provider'] == provider]
        assert len({slot['scheduled_at'] for slot in posts}) == 56
        assert Counter(row['arm'] for row in posts[::2]) == {'p1': 14, 'standard': 14}
        assert Counter(row['arm'] for row in posts[1::2]) == {'p1': 14, 'standard': 14}
        assert posts[0]['local'][11:16] == ('08:15' if provider == 'linkedin' else '07:56')
        assert metrics.pilot_arm(posts[0]['scheduled_at'] - 12 * metrics.HOUR) is None
        assert metrics.pilot_arm(posts[-1]['scheduled_at'] + 12 * metrics.HOUR) is None


def test_receipts_handle_pagination_boundaries_and_repeat_imports():
    post = example()
    at = post['shared_at']
    table = Mock()
    page = {'Items': [{**post, 'shared_at': Decimal(at), 'scheduled_at': Decimal(post['scheduled_at']),
                       'private_field': 'never print'}]}
    table.query.side_effect = [{'Items': [], 'LastEvaluatedKey': {'pk': 'cursor'}}, page] + [{'Items': []}] * 5
    rows = list(metrics.receipts(table, at, at + 1))
    assert table.query.call_args_list[1].kwargs['ExclusiveStartKey'] == {'pk': 'cursor'}
    assert list(metrics.confirmed_posts(rows + [post], at, at + 1, at)) == [post]
    assert list(metrics.confirmed_posts(rows, at - 1, at, at)) == []
    for invalid in [example(status='unconfirmed'), example(campaign_content='x-diagram-0123456789ab'),
                    example(post_id='123_789'), example(shared_at=at + 1)]:
        with pytest.raises(ValueError):
            list(metrics.confirmed_posts([post, invalid], at, at + 2, at))


def test_measure_uses_actual_publication_and_matches_aggregate_exports():
    post = example()
    snapshot = sample(post, shares=0, reactions=2)
    due = snapshot['observed_at']
    assert metrics.measure(post, [], due - 1)['state'] == 'pending'
    assert metrics.measure(post, [], due)['state'] == 'due'
    assert metrics.measure(post, [], due + metrics.HOUR)['state'] == 'unavailable'
    visits = sample(post, article_visits=3)
    visits['ga4'] = {'source': 'facebook-page', 'medium': 'social', 'campaign': 'design_pilot'}
    first = metrics.measure(post, [snapshot, visits], due)
    assert first['metrics']['article_visits'] == 3
    assert first['metrics']['saves'] is None
    assert first['metrics']['shares'] == 0
    for invalid in [{**snapshot, 'post_id': '123_789'}, {**snapshot, 'campaign_content': None},
                    {**snapshot, 'observed_at': due - 1}, {**snapshot, 'observed_at': due + metrics.HOUR},
                    sample(post, shares=True), sample(post, shares=-1), sample(post, quiz_voters=3),
                    sample(post, article_visits=3), {**visits, 'ga4': {**visits['ga4'], 'source': 'instagram'}},
                    sample(post, raw_user_id=1)]:
        with pytest.raises(ValueError):
            metrics.measure(post, [invalid], due + metrics.HOUR)
    with pytest.raises(ValueError):
        metrics.measure(post, [snapshot, sample(post, shares=1)], due)
    untagged = example(campaign_content=None)
    with pytest.raises(ValueError):
        metrics.measure(untagged, [sample(untagged, article_visits=1)], due)


def test_pilot_separates_prelaunch_and_wrong_arms_from_eligible_comparisons():
    post = example()
    due = post['shared_at'] + 72 * metrics.HOUR
    earlier = example(scheduled_at=post['scheduled_at'] - 24 * metrics.HOUR)
    deviation = example(scheduled_at=post['scheduled_at'] + 12 * metrics.HOUR)
    records = [(row, metrics.measure(row, [sample(row, shares=count)], due))
               for row, count in [(earlier, 8), (post, 0), (deviation, 1)]]
    summary = next(metrics.compare(records))
    assert summary['deviations'] == summary['outside_pilot'] == 1
    assert summary['formats']['diagram']['metrics']['shares'] == {'mean': 3, 'n': 3}
    assert summary['pilot']['p1']['metrics']['shares'] == {'mean': 0, 'n': 1}
    assert summary['pilot']['standard']['metrics']['shares'] == {'mean': None, 'n': 0}


def test_meta_snapshot_is_read_only_until_apply_and_never_refetched(monkeypatch, tmp_path):
    post = example()
    observed = sample(post, replies=0, shares=5)
    monkeypatch.setattr(metrics, 'OBSERVATIONS', tmp_path)
    monkeypatch.setattr(metrics, 'now_ms', lambda: observed['observed_at'])
    facebook = Mock()
    facebook._connection.return_value = ({'owner_id': 'user'}, {'page_id': '123'})
    facebook.facebook_call.return_value = {'id': '123_456', 'shares': {'count': 5},
                                           'comments': {'summary': {'total_count': 0}}}
    monkeypatch.setitem(sys.modules, 'facebook_service', facebook)
    assert metrics.collect(post) == (None, 'not_collected')
    assert metrics.collect(post, live=True) == (observed, 'preview')
    assert not list(tmp_path.iterdir())
    assert metrics.collect(post, live=True, apply=True) == (observed, 'captured')
    assert metrics.collect(post, live=True, apply=True) == (observed, 'saved')
    assert facebook.facebook_call.call_count == 2
    assert 'limit(0)' in facebook.facebook_call.call_args.kwargs['fields']
    with pytest.raises(metrics.CollectionError):
        metrics.meta_counts(example(post_id='789_111'))
    assert facebook.facebook_call.call_count == 2


def test_instagram_counts_require_the_current_account(monkeypatch):
    social, transport = Mock(), Mock()
    social._require_connection.return_value = {'account_id': '11'}
    social._unseal.return_value = {'access_token': 'test'}
    transport._instagram_call.return_value = {'id': '123', 'owner': {'id': '11'}, 'like_count': 2, 'comments_count': 0}
    monkeypatch.setitem(sys.modules, 'project_social_service', social)
    monkeypatch.setitem(sys.modules, 'project_social_providers', transport)
    post = example(provider='instagram', post_id='123')
    assert metrics.meta_counts(post) == {'reactions': 2, 'replies': 0}
    assert transport._instagram_call.call_args.kwargs['query']['fields'] == 'id,owner,like_count,comments_count'
    transport._instagram_call.return_value['owner']['id'] = '22'
    with pytest.raises(metrics.CollectionError):
        metrics.meta_counts(post)


def test_native_jsonl_and_unmatched_metrics_have_no_database_dependency(monkeypatch, tmp_path, capsys):
    post = example(provider='linkedin', post_id='urn:li:share:123', format='document',
                   campaign_content='linkedin-document-0123456789ab', extra_private_field='private')
    snapshot = sample(post, saves=2)
    monkeypatch.setattr(metrics, 'now_ms', lambda: snapshot['observed_at'])
    posts, counts = tmp_path / 'posts.jsonl', tmp_path / 'counts.jsonl'
    posts.write_text(json.dumps(post))
    counts.write_text(json.dumps(snapshot))
    args = ['--posts', str(posts), '--metrics', str(counts)]
    metrics.main(args)
    output = capsys.readouterr().out
    assert 'private' not in output
    assert json.loads(output.splitlines()[0])['output']['metrics']['saves'] == 2
    counts.write_text(json.dumps({**snapshot, 'post_id': 'urn:li:share:777'}))
    with pytest.raises(SystemExit) as stopped:
        metrics.main(args)
    assert stopped.value.code == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])['unmatched_observations'] == 1


@pytest.mark.parametrize('provider,metric,base', [
    ('facebook-page', 'shares', 'views'), ('instagram', 'saves', 'views'),
    ('threads', 'meaningful_replies', 'views'), ('telegram', 'forwards', 'views'),
    ('linkedin', 'reposts', 'impressions'), ('x', 'reposts', 'impressions'), ('x', 'bookmarks', 'impressions'),
])
def test_rates_use_only_paired_samples_including_confirmed_zeros(provider, metric, base):
    post = example(provider=provider, post_id='123_456' if provider == 'facebook-page' else '123')
    now = post['shared_at'] + 72 * metrics.HOUR
    rows = [metrics.measure(post, [sample(post, **values)], now) for values in (
        {metric: 2, base: 100}, {metric: 0, base: 300}, {base: 800}, {metric: 10}, {metric: 7, base: 0})]
    rows.append(metrics.measure(post, [], now))
    report = metrics.totals(provider, rows)
    key = f'{metric}_per_1000_{base}'
    assert report['rates'][key] == {'n': 2, 'numerator': 2, 'denominator': 400, 'value': 5}
    assert report['coverage'] == {'observed': 5, 'due': 1, 'pending': 0, 'unavailable': 0}
    assert rows[0]['rates'][key]['value'] == 20
    assert rows[4]['rates'][key]['value'] is None


def test_telegram_quiz_follows_vote_and_correct_answer_denominators():
    post = example(provider='telegram', post_id='123', format='quiz', campaign_content='telegram-quiz-0123456789ab')
    now = post['shared_at'] + 72 * metrics.HOUR
    rates = metrics.measure(post, [sample(post, views=100, quiz_voters=8, quiz_correct=6)], now)['rates']
    assert rates['quiz_voters_per_1000_views']['value'] == 80
    assert rates['quiz_correct_fraction']['value'] == 0.75
    assert rates['forwards_per_1000_views']['value'] is None
    no_votes = metrics.measure(post, [sample(post, views=100, quiz_voters=0, quiz_correct=0)], now)
    assert no_votes['rates']['quiz_correct_fraction']['value'] is None
    with pytest.raises(ValueError):
        metrics.measure(post, [sample(post, quiz_voters=1), sample(post, quiz_correct=2)], now)


def test_channel_growth_is_signed_and_never_allocated_to_either_arm(tmp_path):
    source = tmp_path / 'channel.jsonl'
    raw = {'provider': 'instagram', 'since': '2027-01-14', 'until': '2027-01-15',
           'followers_start': 120, 'followers_end': 118, 'profile_visits': 0}
    args = ([source], date(2027, 1, 14), date(2027, 1, 15), example()['shared_at'] + 72 * metrics.HOUR)
    source.write_text(json.dumps(raw))
    channel = metrics.channel_counts(*args)
    report = list(metrics.compare([], channel))[1]
    assert report['channel']['net_follower_growth'] == -2
    assert report['channel']['profile_visits'] == 0
    assert report['pilot']['p1']['metrics']['followers_gained']['mean'] is None
    for change in [{'since': '2027-01-13'}, {'followers_end': None}, {'username': 'private'}]:
        source.write_text(json.dumps({**raw, **change}))
        with pytest.raises(ValueError):
            metrics.channel_counts(*args)
