import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for directory in ('shared', 'api-lambda'):
    sys.path.insert(0, str(ROOT / directory))

import pytest

import moderation_email
import shared_utils
import user_ban_scheduler
from test_utils import dynamodb_table, recreate_dynamodb_table


def test_temporary_ban_creates_one_time_trigger_with_opaque_id(monkeypatch):
    scheduler = Mock()
    monkeypatch.setattr(user_ban_scheduler.boto3, 'client', lambda service: scheduler)
    settings = {
        'app_stage': 'prod', 'user_ban_schedule_group': 'example-bans',
        'user_ban_schedule_role': 'arn:aws:iam::123456789012:role/ban-scheduler',
        'background_function_arn': 'arn:aws:lambda:us-west-2:123456789012:function:example-background',
    }
    monkeypatch.setattr(user_ban_scheduler, 'config', settings)
    monkeypatch.setattr(user_ban_scheduler, 'is_prod', lambda: True)
    schedule_id = uuid4().hex
    user_ban_scheduler.arm(schedule_id, 1_735_689_601_000)
    trigger = scheduler.create_schedule.call_args.kwargs
    assert trigger['Name'] == f'ban-{schedule_id}'
    assert trigger['GroupName'] == 'example-bans'
    assert trigger['ScheduleExpression'] == 'at(2025-01-01T00:01:00)'
    assert trigger['ScheduleExpressionTimezone'] == 'UTC'
    assert trigger['ActionAfterCompletion'] == 'DELETE'
    assert json.loads(trigger['Target']['Input']) == {'task': 'expire-user-ban', 'schedule_id': schedule_id}


def test_expiry_only_lifts_the_current_ban_at_its_deadline(monkeypatch, request):
    try:
        dynamodb_table.load()
    except dynamodb_table.meta.client.exceptions.ResourceNotFoundException:
        recreate_dynamodb_table()
    monkeypatch.setattr(shared_utils, 'get_dynamodb_table', lambda: dynamodb_table)
    dispatch = Mock()
    monkeypatch.setattr(user_ban_scheduler, 'deliver_local', dispatch)
    user_id, old_schedule, current_schedule = (uuid4().hex for _ in range(3))
    user_key = {'pk': f'USER#{user_id}', 'sk': 'META'}
    expiry_keys = [{'pk': f'USER_BAN#{schedule}', 'sk': 'META'} for schedule in (old_schedule, current_schedule)]
    for key in (user_key, *expiry_keys):
        request.addfinalizer(lambda key=key: dynamodb_table.delete_item(Key=key))
    deadline = 1_800_000_000_000
    for key in expiry_keys:
        dynamodb_table.put_item(Item={**key, 'user_id': user_id, 'ban_until': deadline})
    dynamodb_table.put_item(Item={
        **user_key, 'status': 'banned', 'user_status_pk': 'USER#banned', 'ban_until': deadline,
        'ban_schedule_id': current_schedule, 'comment': 'Moderation reason', 'updated_at': deadline - 1000,
    })

    def load_user():
        return dynamodb_table.get_item(Key=user_key, ConsistentRead=True)['Item']

    monkeypatch.setattr(user_ban_scheduler, 'utc_now', lambda: deadline - 1)
    with pytest.raises(RuntimeError, match='before its deadline'):
        user_ban_scheduler.run_event({'schedule_id': current_schedule})
    assert load_user()['status'] == 'banned'
    monkeypatch.setattr(user_ban_scheduler, 'utc_now', lambda: deadline)
    user_ban_scheduler.run_event({'schedule_id': old_schedule})
    assert load_user()['ban_schedule_id'] == current_schedule
    user_ban_scheduler.run_event({'schedule_id': current_schedule})
    user_ban_scheduler.run_event({'schedule_id': current_schedule})
    assert load_user() == {
        **user_key, 'status': 'active', 'user_status_pk': 'USER#active', 'updated_at': deadline - 1000,
    }
    assert 'Item' not in dynamodb_table.get_item(Key=expiry_keys[1], ConsistentRead=True)
    dispatch.assert_called_once()
    email_key = dict(zip(('pk', 'sk'), dispatch.call_args.args[0]))
    request.addfinalizer(lambda: dynamodb_table.delete_item(Key=email_key))
    email = dynamodb_table.get_item(Key=email_key, ConsistentRead=True)['Item']
    assert email['user_id'] == user_id and email['action'] == 'expired'


def test_moderation_email_worker_sends_only_once_for_duplicate_delivery(monkeypatch, request):
    try:
        dynamodb_table.load()
    except dynamodb_table.meta.client.exceptions.ResourceNotFoundException:
        recreate_dynamodb_table()
    monkeypatch.setattr(shared_utils, 'get_dynamodb_table', lambda: dynamodb_table)
    monkeypatch.setattr(moderation_email, 'is_prod', lambda: False)
    monkeypatch.setattr(moderation_email, 'get_dynamodb_table', lambda: dynamodb_table)
    send = Mock()
    monkeypatch.setattr(moderation_email, 'send_email', send)
    monkeypatch.setattr(moderation_email, 'get_html_content', lambda template, context: context['message'])
    monkeypatch.setattr(moderation_email, 'get_url', lambda *args, **kwargs: 'https://catalog.example/contacts')
    user_id = uuid4().hex
    user_key = {'pk': f'USER#{user_id}', 'sk': 'META'}
    dynamodb_table.put_item(Item={**user_key, 'status': 'banned', 'user_email_pk': 'creator@example.com'})
    request.addfinalizer(lambda: dynamodb_table.delete_item(Key=user_key))

    writes = []
    pk, sk = moderation_email.queue_email(writes, user_id, 'permanent', reason='Moderation reason')
    shared_utils.dynamodb_transact_write(writes)
    request.addfinalizer(lambda: dynamodb_table.delete_item(Key={'pk': pk, 'sk': sk}))
    event = {'Records': [{
        'eventName': 'INSERT', 'dynamodb': {'Keys': {'pk': {'S': pk}, 'sk': {'S': sk}}},
    }]}
    moderation_email.run_stream_event(event)
    moderation_email.run_stream_event(event)
    send.assert_called_once()
    recipient, subject, text, _ = send.call_args.args
    assert recipient == 'creator@example.com'
    assert subject == 'Your account was banned'
    assert 'Moderation reason' in text and 'no automatic expiration' in text
