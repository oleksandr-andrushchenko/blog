"""Project video preparation, confirmation and lost-response handling without real transfers."""
import os
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(ROOT / folder) for folder in ('shared', 'api-lambda')]

import api_utils
import youtube_service as service
from shared_utils import NotAuthorizedError
from web import HTTPException

CHANNEL = 'UC' + 'x' * 22
DETAILS = {'title': 'Project video', 'description': 'A demonstration', 'privacy': 'private', 'made_for_kids': False}
MP4 = b'\x00\x00\x00\x18ftypisom\x00\x00\x00\x01isommp42'


@pytest.fixture
def uploads(monkeypatch):
    actor = SimpleNamespace(id='operator', status='active', permissions=['utils', 'manage-project-social'])
    connection = {'owner_id': 'owner', 'session_hash': 'revision', 'account_id': CHANNEL}
    settings = {'aws_region': 'us-west-2', 'media_originals_s3_bucket': 'originals', 'background_function_name': 'worker'}
    monkeypatch.setattr(service, 'get_config', lambda: settings)
    monkeypatch.setattr(service.social, '_require_connection', lambda provider: connection)
    monkeypatch.setattr(service.social, '_unseal', lambda *args: {'upload_enabled': True})
    records = {}

    def write(writes):
        for operation in writes:
            if put := operation.get('Put'):
                item = put['Item']
                records[(item['pk'], item['sk'])] = item
            if update := operation.get('Update'):
                record = records[(update['Key']['pk'], update['Key']['sk'])]
                values = update['ExpressionAttributeValues']
                assert record['attempt_id'] == values[':attempt']
                assert record['status'] == values[':queued']
                record.update(status=values[':new_status'], error=values[':new_error'])

    save = Mock(side_effect=write)
    monkeypatch.setattr(service.social, 'read', records.get)
    monkeypatch.setattr(service.social, 'write', save)
    s3 = Mock()
    s3.generate_presigned_post.return_value = {'url': 'https://example.com/', 'fields': {'policy': 'signed'}}
    s3.get_object.return_value = {'ContentType': 'video/mp4', 'ContentRange': 'bytes 0-23/24',
                                  'Body': BytesIO(MP4), 'ETag': '"etag"'}
    monkeypatch.setattr(service.boto3, 'client', lambda *a, **kw: s3)
    monkeypatch.setattr(api_utils, 'get_s3_client', lambda: s3)
    dispatch = Mock()
    monkeypatch.setattr(service, '_dispatch', dispatch)
    return SimpleNamespace(actor=actor, connection=connection, records=records, s3=s3, save=save, dispatch=dispatch)


def prepare(uploads):
    result = service.stage(uploads.actor, {'channel_id': CHANNEL, 'size': len(MP4)})
    return result['upload_id']


def test_reviewed_mp4_is_bound_to_actor_channel_and_object_and_dispatched_once(uploads):
    upload_id = prepare(uploads)
    form = uploads.s3.generate_presigned_post.call_args.kwargs
    assert form['Bucket'] == 'originals' and form['Key'] == f'project-publishing/youtube/{upload_id}.mp4'
    assert form['Conditions'] == [{'Content-Type': 'video/mp4'}, ['content-length-range', len(MP4), len(MP4)]]
    assert form['ExpiresIn'] <= 900
    assert service.status(uploads.actor) == {}
    assert service.status(uploads.actor, upload_id)['status'] == 'staged'
    uploads.dispatch.assert_not_called()
    body = {**DETAILS, 'upload_id': upload_id}
    queued = service.submit(uploads.actor, body)
    operations = uploads.save.call_args.args[0]
    assert ':staged' in operations[0]['Put']['ConditionExpression']
    guards = [op['ConditionCheck'] for op in operations if 'ConditionCheck' in op]
    assert guards[0]['ExpressionAttributeValues'][':session'] == 'revision'
    assert {g['Key']['pk'] for g in guards[1:]} == {'USER#operator', 'USER#owner'}
    job = uploads.dispatch.call_args.args[0]
    assert job['etag'] == '"etag"' and job['connection_id'] == 'revision'
    assert job['privacy'] == 'private' and job['made_for_kids'] is False
    assert queued['status'] == 'queued' and not {'object_key', 'etag', 'attempt_id', 'owner_id'} & queued.keys()
    assert service.submit(uploads.actor, body) == queued == service.status(uploads.actor)
    uploads.dispatch.assert_called_once()
    uploads.s3.get_object.assert_called_once()


@pytest.mark.parametrize('change', [
    {'title': ''}, {'title': 't' * 101}, {'description': 'é' * 2501}, {'description': '<html>'},
    {'privacy': 'all'}, {'made_for_kids': 0}, {'made_for_kids': None},
])
def test_invalid_review_never_dispatches(uploads, change):
    upload_id = prepare(uploads)
    with pytest.raises(HTTPException) as exc:
        service.submit(uploads.actor, {**DETAILS, **change, 'upload_id': upload_id})
    assert exc.value.status_code == 422
    uploads.dispatch.assert_not_called()


def test_other_operator_and_reconnected_channel_cannot_reuse_staging(uploads):
    upload_id = prepare(uploads)
    uploads.actor.id = 'other'
    with pytest.raises(HTTPException) as denied:
        service.status(uploads.actor, upload_id)
    assert denied.value.status_code == 404
    uploads.actor.id = 'operator'
    uploads.connection['session_hash'] = 'replacement'
    with pytest.raises(HTTPException) as changed:
        service.submit(uploads.actor, {**DETAILS, 'upload_id': upload_id})
    assert changed.value.status_code == 409
    uploads.s3.get_object.assert_not_called()
    uploads.dispatch.assert_not_called()


def test_staging_checks_access_size_and_scope_before_signing(uploads, monkeypatch):
    with pytest.raises(HTTPException):
        service.stage(uploads.actor, {'channel_id': CHANNEL, 'size': service.MAX_VIDEO_BYTES + 1})
    monkeypatch.setattr(service.social, '_unseal', lambda *args: {})
    with pytest.raises(HTTPException) as old_scope:
        prepare(uploads)
    assert old_scope.value.status_code == 409
    uploads.actor.permissions = ['utils']
    with pytest.raises(NotAuthorizedError):
        prepare(uploads)
    uploads.s3.generate_presigned_post.assert_not_called()


@pytest.mark.parametrize('override', [
    {'Body': BytesIO(b'not an MP4')}, {'ContentType': 'application/octet-stream'}, {'ContentRange': 'bytes 0-23/800'},
])
def test_staging_is_verified_before_queueing(uploads, override):
    upload_id = prepare(uploads)
    uploads.s3.get_object.return_value.update(override)
    with pytest.raises(HTTPException) as exc:
        service.submit(uploads.actor, {**DETAILS, 'upload_id': upload_id})
    assert exc.value.status_code == 422
    uploads.dispatch.assert_not_called()


def test_lost_dispatch_response_never_causes_another_upload(uploads):
    upload_id = prepare(uploads)
    body = {**DETAILS, 'upload_id': upload_id}
    uploads.dispatch.side_effect = TimeoutError()
    assert service.submit(uploads.actor, body)['status'] == 'unknown'
    assert service.submit(uploads.actor, body)['status'] == 'unknown'
    assert service.status(uploads.actor)['status'] == 'unknown'
    uploads.dispatch.assert_called_once()
