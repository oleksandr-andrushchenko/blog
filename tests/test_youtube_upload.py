"""The background worker transfers only the confirmed MP4, once, to the authorized channel."""

import json
import os
import sys
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for directory in ('shared', 'api-lambda'):
    sys.path.insert(0, str(ROOT / directory))

import youtube_upload as worker

SESSION = 'https://www.googleapis.com/upload/youtube/v3/videos?upload_id=private-session'


def _response(status, data=None, **headers):
    response = Mock(status=status)
    response.getheader.side_effect = headers.get
    response.read.return_value = json.dumps(data).encode()
    return nullcontext(response)


@pytest.fixture
def upload(monkeypatch):
    event = {'upload_id': 'a' * 32, 'attempt_id': 'b' * 32}
    job = {
        **event, 'status': 'uploading', 'owner_id': 'operator', 'connection_id': 'revision',
        'channel_id': 'UC' + 'a' * 22, 'deadline': worker.utc_now() + 900_000,
        'title': 'Test', 'description': 'Example', 'privacy': 'private', 'made_for_kids': False,
        'object_key': worker.object_key(event['upload_id']), 'size': 12, 'etag': '"original"',
    }
    profile = {'id': job['owner_id'], 'name': 'Operator', 'created_at': 0,
               'permissions': ['utils', 'manage-project-social']}
    connection = {'session_hash': job['connection_id'], 'account_id': job['channel_id']}
    monkeypatch.setattr(worker.social, 'read', lambda key: profile)
    monkeypatch.setattr(worker.social, '_require_connection', lambda provider: connection)
    monkeypatch.setattr(worker.social, '_unseal', lambda *args: {'upload_enabled': True})
    monkeypatch.setattr(worker.social, '_access_token', lambda *args: 'access-token')
    monkeypatch.setattr(worker.providers, 'youtube_channel', lambda token: (job['channel_id'], 'Test', '@test'))
    table, s3, http = Mock(), Mock(), Mock()
    table.update_item.return_value = {'Attributes': job}
    monkeypatch.setattr(worker, 'get_dynamodb_table', lambda: table)
    monkeypatch.setattr(worker, 'get_config', lambda: {'media_originals_s3_bucket': 'originals'})
    monkeypatch.setattr(worker, 'get_s3_client', lambda: s3)
    monkeypatch.setattr(worker, 'CHUNK_BYTES', 8)
    s3.get_object.return_value = {'ContentLength': 12, 'ContentType': 'video/mp4', 'Body': BytesIO(b'1234ftypabcd')}
    monkeypatch.setattr(worker, 'HTTPSConnection', Mock(return_value=http))
    http.getresponse.side_effect = [
        _response(200, Location=SESSION), _response(308, Range='bytes=0-7'),
        _response(201, {'id': 'abcdefghijk', 'snippet': {'channelId': job['channel_id']}}),
    ]
    return SimpleNamespace(event=event, job=job, profile=profile, connection=connection, table=table, s3=s3, http=http)


def test_youtube_streams_reviewed_mp4_and_claims_each_attempt_once(upload):
    assert worker.run(upload.event) == {'status': 'complete'}
    upload.s3.get_object.assert_called_once_with(Bucket='originals', Key=upload.job['object_key'], IfMatch='"original"')
    start, first, last = [call.args for call in upload.http.request.call_args_list]
    assert start[0] == 'POST'
    assert json.loads(start[2])['status'] == {'privacyStatus': 'private', 'selfDeclaredMadeForKids': False}
    assert first[0] == last[0] == 'PUT'
    assert first[2] == b'1234ftyp' and last[2] == b'abcd'
    assert first[3]['Content-Range'] == 'bytes 0-7/12'
    assert last[3]['Content-Range'] == 'bytes 8-11/12'
    claim, progress, finish = [call.kwargs for call in upload.table.update_item.call_args_list]
    assert claim['ConditionExpression'] == '#s = :queued AND attempt_id = :attempt AND #deadline > :now'
    assert progress['ExpressionAttributeValues'][':new_bytes_sent'] == 8
    assert finish['ExpressionAttributeValues'][':new_video_id'] == 'abcdefghijk'
    assert 'private-session' not in str(upload.table.update_item.call_args_list)
    upload.table.update_item.side_effect = ClientError({'Error': {'Code': 'ConditionalCheckFailedException'}},
                                                       'UpdateItem')
    assert worker.run(upload.event) == {'status': 'ignored'}
    assert upload.http.request.call_count == 3


@pytest.mark.parametrize('url', [
    SESSION.replace('https:', 'http:'), SESSION.replace('googleapis.com', 'googleapis.com.example.org'),
    SESSION.replace('/upload/', '/other/'), SESSION.replace('www.', 'user@www.'),
])
def test_youtube_rejects_untrusted_upload_sessions(upload, url):
    upload.http.getresponse.side_effect = [_response(200, Location=url)]
    assert worker.run(upload.event) == {'status': 'failed'}
    assert upload.http.request.call_count == 1


@pytest.mark.parametrize('reason', ['channel', 'operator', 'grant', 'timeout'])
def test_youtube_checks_current_authority_before_creating_upload(upload, monkeypatch, reason):
    if reason == 'channel':
        monkeypatch.setattr(worker.providers, 'youtube_channel', lambda token: ('UC' + 'b' * 22, '', ''))
    if reason == 'operator':
        upload.profile['permissions'] = ['utils']
    if reason == 'grant':
        monkeypatch.setattr(worker.social, '_unseal', lambda *args: {})
    if reason == 'timeout':
        upload.job['deadline'] = worker.utc_now() + 1000
    assert worker.run(upload.event) == {'status': 'failed'}
    upload.http.request.assert_not_called()


def test_youtube_worker_stops_on_replacement_between_chunks(upload):
    def replace_connection(method, *args):
        if method == 'PUT':
            upload.connection['session_hash'] = 'replacement'

    upload.http.request.side_effect = replace_connection
    assert worker.run(upload.event) == {'status': 'unknown'}
    assert upload.http.request.call_count == 2


def test_youtube_uncertain_transfer_never_exposes_session_or_retries(upload, caplog):
    upload.http.getresponse.side_effect = [_response(200, Location=SESSION), TimeoutError(SESSION)]
    assert worker.run(upload.event) == {'status': 'unknown'}
    assert upload.http.request.call_count == 2
    assert 'private-session' not in caplog.text + str(upload.table.update_item.call_args_list)
