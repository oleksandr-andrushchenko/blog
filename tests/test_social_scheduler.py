"""Scheduled project posts keep their slot, actor, and destination across deliveries."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from boto3.dynamodb.conditions import Key
import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for directory in ('shared', 'api-lambda'):
    sys.path.insert(0, str(ROOT / directory))

import social_scheduler as scheduler
from notifications import ContextFormatter, TelegramFormatter
from query_dtos import ArticleStatus, UserStatus
from shared_utils import Permission
from test_utils import dynamodb_table, recreate_dynamodb_table
from web import HTTPException


@pytest.fixture
def publishing(monkeypatch):
    try:
        dynamodb_table.load()
    except dynamodb_table.meta.client.exceptions.ResourceNotFoundException:
        recreate_dynamodb_table()
    monkeypatch.setattr(scheduler, 'get_dynamodb_table', lambda: dynamodb_table)
    monkeypatch.setattr(scheduler, 'get_dynamodb_item', lambda pk, sk, **options: dynamodb_table.get_item(
        Key={'pk': pk, 'sk': sk}, ConsistentRead=True).get('Item'))
    clock = [1_800_000_000_000]
    monkeypatch.setattr(scheduler, 'utc_now', lambda: clock[0])
    monkeypatch.setattr(scheduler, '_arm', Mock())
    monkeypatch.setattr(scheduler, '_disarm', Mock())
    monkeypatch.setattr(scheduler.project_social_service, 'publish', Mock(return_value={
        'shared': True, 'post_url': 'https://www.threads.com/@example/post/sample',
    }))
    actor = SimpleNamespace(id='scheduler-admin', status=UserStatus.ACTIVE, permissions=[Permission.ROOT])
    article = SimpleNamespace(id='sample', status=ArticleStatus.PUBLISHED, source=None, title='Sample article')
    monkeypatch.setattr(scheduler, 'user_from_dynamodb', lambda _: actor)
    monkeypatch.setattr(scheduler, 'get_article', lambda _: article)
    monkeypatch.setattr(scheduler, '_ready', lambda *_: True)
    import shared_utils
    monkeypatch.setattr(shared_utils, 'get_dynamodb_table', lambda: dynamodb_table)
    # Keep scheduler state and connection pointers isolated from other provider tests.
    before = []
    partitions = ['POST#sample', 'POST#another', *(f'POST#queued-{i}' for i in range(13)),
                  'SOCIAL_SCHEDULE#threads', 'SOCIAL_SCHEDULE#telegram', 'SOCIAL_SCHEDULE#pinterest',
                  'SITE_PUBLISHER#threads', 'SITE_PUBLISHER#telegram', 'SITE_PUBLISHER#pinterest',
                  'USER#scheduler-admin']
    for partition in partitions:
        items = dynamodb_table.query(KeyConditionExpression=Key('pk').eq(partition), ConsistentRead=True)['Items']
        before.extend(items)
        for item in items:
            dynamodb_table.delete_item(Key={'pk': item['pk'], 'sk': item['sk']})
    try:
        for provider in ('threads', 'telegram'):
            dynamodb_table.put_item(Item={'pk': 'SITE_PUBLISHER#' + provider, 'sk': 'META',
                                         'session_hash': 'test-' + provider, 'owner_id': actor.id})
        dynamodb_table.put_item(Item={'pk': 'USER#' + actor.id, 'sk': 'META'})
        for key in partitions:
            if key.startswith('POST#'):
                dynamodb_table.put_item(Item={'pk': key, 'sk': 'META', 'status': 'published'})
        yield actor, article, clock
    finally:
        for partition in partitions:
            for item in dynamodb_table.query(KeyConditionExpression=Key('pk').eq(partition), ConsistentRead=True)['Items']:
                dynamodb_table.delete_item(Key={'pk': item['pk'], 'sk': item['sk']})
        for item in before:
            dynamodb_table.put_item(Item=item)


def enable(actor):
    scheduler.update_settings(actor, {'provider': 'threads', 'enabled': True, 'hours': 3})
    scheduler.update_settings(actor, {'provider': 'telegram', 'enabled': True, 'hours': 2})


def reserve(provider, actor, article):
    slot = scheduler.preview(provider, actor, article)['scheduled_at']
    return scheduler.book(provider, actor, article, slot)


def test_disabled_by_default_and_reservations_are_per_account(publishing):
    actor, article, _ = publishing
    assert not scheduler.overview(actor)['accounts']['threads']['enabled']
    with pytest.raises(HTTPException):
        reserve('threads', actor, article)
    enable(actor)
    assert scheduler.overview(actor, article)['accounts']['threads']['can_schedule']
    first = reserve('telegram', actor, article)
    assert reserve('threads', actor, article)['scheduled_at'] == first['scheduled_at']
    with pytest.raises(HTTPException, match='already'):
        scheduler.book('threads', actor, article, first['scheduled_at'])
    article.id = 'another'
    assert reserve('threads', actor, article)['scheduled_at'] == first['scheduled_at'] + 3 * scheduler.HOUR


def test_large_queue_can_be_booked_and_reconciled_across_pages(publishing, monkeypatch):
    actor, article, _ = publishing
    enable(actor)
    jobs = set()
    for number in range(13):
        article.id = f'queued-{number}'
        jobs.add(reserve('threads', actor, article)['job_id'])

    query = dynamodb_table.query
    scheduler._arm.reset_mock()
    with monkeypatch.context() as patch:
        patch.setattr(dynamodb_table, 'query', lambda **options: query(Limit=7, **options))
        scheduler.update_settings(actor, {'provider': 'threads', 'enabled': True, 'hours': 4})
        queued = list(scheduler._query('threads', 'PENDING#'))

    assert {job['sk'] for job in queued} == jobs
    assert {call.args[1] for call in scheduler._arm.call_args_list} == jobs
    assert scheduler._arm.call_count == len(jobs)


def test_pause_invalidates_old_delivery_and_worker_publishes_once(publishing, caplog):
    actor, article, clock = publishing
    enable(actor)
    post = reserve('threads', actor, article)
    key = ('SOCIAL_SCHEDULE#threads', post['job_id'])
    event = {'task': scheduler.TASK, 'provider': 'threads', 'job_id': key[1],
             'revision': scheduler._read(key)['revision']}
    scheduler.update_settings(actor, {'provider': 'threads', 'enabled': False, 'hours': 3})
    assert scheduler.overview(actor)['accounts']['telegram']['enabled']
    clock[0] = post['scheduled_at']
    scheduler.run_event(event)
    scheduler.project_social_service.publish.assert_not_called()
    scheduler.update_settings(actor, {'provider': 'threads', 'enabled': True, 'hours': 3})
    latest = scheduler._read(key)
    assert latest['revision'] != event['revision']
    assert int(latest['run_at']) > clock[0]
    clock[0] = int(latest['run_at'])
    event['revision'] = latest['revision']
    with caplog.at_level('DEBUG', logger=scheduler.logger.name):
        scheduler.run_event(event)
    scheduler.run_event(event)
    scheduler.project_social_service.publish.assert_called_once()
    assert scheduler.project_social_service.publish.call_args.kwargs['expected_session'] == 'test-threads'
    assert 'job' not in scheduler.overview(actor, article)['accounts']['threads']
    lifecycle = [record.levelname for record in caplog.records if record.getMessage() in (
        'Scheduled project publishing started', 'Scheduled project publishing finished')]
    assert lifecycle == ['DEBUG', 'DEBUG']
    records = [record.context for record in caplog.records
               if record.getMessage() == 'Scheduled project publishing finished']
    assert len(records) == 1 and records[0]['outcome'] == 'published'
    assert records[0]['post_url'] == 'https://www.threads.com/@example/post/sample'


@pytest.mark.parametrize('case', ['unchanged', 'changed', 'missing', 'legacy', 'conflict', 'continuation', 'settings'])
def test_pinterest_delivery_keeps_jobs_with_a_changed_board_for_review(publishing, case):
    actor, article, clock = publishing
    settings = {'provider': 'pinterest', 'enabled': True, 'hours': 3}
    connection = {'pk': 'SITE_PUBLISHER#pinterest', 'sk': 'META', 'session_hash': 'session', 'owner_id': actor.id}
    dynamodb_table.put_item(Item={**connection, 'board_id': '11'})
    scheduler.update_settings(actor, settings)
    post = reserve('pinterest', actor, article)
    key = ('SOCIAL_SCHEDULE#pinterest', post['job_id'])
    job = scheduler._read(key)
    assert job['board_id'] == '11'
    publish = scheduler.project_social_service.publish

    def change_during_publish(*args, **kwargs):
        dynamodb_table.put_item(Item={**connection, 'board_id': '12'})
        raise HTTPException(409, 'The scheduled destination changed')

    if case == 'legacy':
        job.pop('board_id')
        dynamodb_table.put_item(Item=job)
    elif case == 'missing':
        dynamodb_table.put_item(Item=connection)
    elif case == 'conflict':
        publish.side_effect = change_during_publish
    elif case in ('changed', 'continuation', 'settings'):
        if case == 'continuation':
            dynamodb_table.put_item(Item={**job, 'continuation_pending': True})
        dynamodb_table.put_item(Item={**connection, 'board_id': '12'})
        if case == 'settings':
            scheduler.update_settings(actor, {**settings, 'hours': 5})
            scheduler._disarm.assert_called_once()

    held = 'unconfirmed' if case == 'continuation' else 'needs_rebooking'
    state = scheduler.overview(actor, article)['accounts']['pinterest']['job']['state']
    assert state == ('scheduled' if case in ('unchanged', 'conflict') else held)
    clock[0] = post['scheduled_at']
    event = {'provider': 'pinterest', 'job_id': key[1], 'revision': job['revision']}
    scheduler.run_event(event)
    scheduler.run_event(event)
    if case in ('unchanged', 'conflict'):
        publish.assert_called_once()
        assert publish.call_args.kwargs['expected_board'] == '11'
    else:
        publish.assert_not_called()
    if case == 'unchanged':
        assert 'job' not in scheduler.overview(actor, article)['accounts']['pinterest']
        return

    assert scheduler._read(key)['state'] == held
    dynamodb_table.put_item(Item={**connection, 'board_id': '12'})
    scheduler.update_settings(actor, {**settings, 'hours': 4})
    scheduler._arm.assert_called_once()
    assert scheduler.preview('pinterest', actor, article)['state'] == held
    with pytest.raises(HTTPException, match='cannot be retried'):
        scheduler.manage_job('pinterest', key[1], actor, 'retry')
    assert scheduler.manage_job('pinterest', key[1], actor, 'cancel') == {'job': None}
    assert reserve('pinterest', actor, article)['job_id'] != key[1]


def test_one_time_trigger_contains_only_the_worker_task_reference(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(scheduler, '_transport', lambda: transport)
    for key, value in {
        'background_function_arn': 'arn:example:worker',
        'social_schedule_role': 'arn:example:role',
        'social_schedule_group': 'publishing',
    }.items():
        monkeypatch.setitem(scheduler.config, key, value)
    job_id = f"PENDING#{0:020d}#{'a' * 32}"
    scheduler._arm('threads', job_id, {'run_at': 0, 'revision': 'b' * 32})
    request = transport.create_schedule.call_args.kwargs
    assert request['ScheduleExpression'] == 'at(1970-01-01T00:00:00)'
    assert request['ScheduleExpressionTimezone'] == 'UTC'
    assert request['ActionAfterCompletion'] == 'DELETE'
    assert request['Target']['Arn'] == 'arn:example:worker'
    assert json.loads(request['Target']['Input']) == {
        'task': scheduler.TASK, 'provider': 'threads', 'job_id': job_id, 'revision': 'b' * 32,
    }


def test_unconfirmed_job_cannot_be_automatically_rebooked(publishing, caplog):
    actor, article, clock = publishing
    enable(actor)
    post = reserve('threads', actor, article)
    key = ('SOCIAL_SCHEDULE#threads', post['job_id'])
    clock[0] = post['scheduled_at']
    publish = scheduler.project_social_service.publish
    publish.return_value = {'status': 'unconfirmed', 'shared': False}
    event = {'task': scheduler.TASK, 'provider': 'threads', 'job_id': key[1],
             'revision': scheduler._read(key)['revision']}
    scheduler.run_event(event)
    scheduler.update_settings(actor, {'provider': 'threads', 'enabled': True, 'hours': 4})
    scheduler.run_event(event)
    publish.assert_called_once()
    assert any(record.levelname == 'WARNING' and getattr(record, 'context', {}).get('outcome') == 'unconfirmed'
               for record in caplog.records if record.getMessage() == 'Scheduled project publishing finished')
    assert scheduler.preview('threads', actor, article)['state'] == 'unconfirmed'
    with pytest.raises(HTTPException):
        scheduler.manage_job('threads', key[1], actor, 'retry')
    assert scheduler.manage_job('threads', key[1], actor, 'cancel') == {'job': None}


def test_unexpected_publish_error_logs_locations_without_credentials(publishing, caplog):
    actor, article, clock = publishing
    enable(actor)
    post = reserve('telegram', actor, article)
    key = ('SOCIAL_SCHEDULE#telegram', post['job_id'])
    clock[0] = post['scheduled_at']

    def send_photo(*args, **kwargs):
        raise ConnectionError('https://api.telegram.org/bot123:private-token/sendPhoto') from ValueError(
            'Authorization: Bearer private-key')

    scheduler.project_social_service.publish.side_effect = send_photo
    scheduler.run_event({'task': scheduler.TASK, 'provider': 'telegram', 'job_id': key[1],
                         'revision': scheduler._read(key)['revision']})

    assert scheduler._read(key)['state'] == 'unconfirmed'
    [record] = [r for r in caplog.records if r.getMessage() == 'Scheduled project publication could not be confirmed']
    assert record.context['provider'] == 'telegram'
    assert record.context['article_id'] == article.id and record.context['job_id'] == key[1]
    assert record.context['error_type'] == 'ConnectionError'
    assert record.context['locations'][-1].startswith(f'{__name__}.send_photo:')
    assert record.exc_info is None
    for formatter in (ContextFormatter('%(message)s'), TelegramFormatter('%(message)s')):
        rendered = formatter.format(record)
        assert 'private-token' not in rendered and 'private-key' not in rendered
        assert 'test-telegram' not in rendered and 'api.telegram.org' not in rendered


def test_failed_scheduled_post_is_visible_in_logs(publishing, caplog):
    actor, article, clock = publishing
    enable(actor)
    post = reserve('threads', actor, article)
    key = ('SOCIAL_SCHEDULE#threads', post['job_id'])
    clock[0] = post['scheduled_at']
    scheduler.project_social_service.publish.side_effect = HTTPException(403, 'Permission denied')
    scheduler.run_event({'task': scheduler.TASK, 'provider': 'threads', 'job_id': key[1],
                         'revision': scheduler._read(key)['revision']})
    records = [r for r in caplog.records if r.getMessage() == 'Scheduled project publishing finished']
    assert len(records) == 1 and records[0].levelname == 'WARNING'
    assert records[0].context['outcome'] == 'failed' and 'post_url' not in records[0].context
