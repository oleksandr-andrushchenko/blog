"""Transfer an explicitly reviewed, private MP4 to the connected project channel."""

import json
import re
from contextlib import closing
from http.client import HTTPSConnection
from urllib.parse import parse_qs, urlsplit

from botocore.exceptions import ClientError

import project_social_providers as providers
import project_social_service as social
from api_utils import get_s3_client
from app_config import get_config
from shared_utils import build_dynamodb_update_item_params, get_dynamodb_table, logger, user_from_dynamodb, utc_now
from youtube_service import MAX_VIDEO_BYTES, object_key, upload_connection, upload_key

CHUNK_BYTES = 8 * 1024 * 1024
UPLOAD_PATH = '/upload/youtube/v3/videos'


def _claim(key, attempt):
    try:
        return get_dynamodb_table().update_item(
            Key={'pk': key[0], 'sk': key[1]}, ReturnValues='ALL_NEW',
            UpdateExpression='SET #s = :uploading',
            ConditionExpression='#s = :queued AND attempt_id = :attempt AND #deadline > :now',
            ExpressionAttributeNames={'#s': 'status', '#deadline': 'deadline'},
            ExpressionAttributeValues={':queued': 'queued', ':uploading': 'uploading', ':attempt': attempt,
                                       ':now': utc_now()},
        )['Attributes']
    except ClientError as exc:
        if exc.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return None


def _save(key, attempt, **changes):
    update = build_dynamodb_update_item_params(key, changes, add_updated_at=False)['Update']
    update['ConditionExpression'] = '#s = :uploading AND attempt_id = :attempt'
    update['ExpressionAttributeNames']['#s'] = 'status'
    update['ExpressionAttributeValues'].update({':uploading': 'uploading', ':attempt': attempt})
    get_dynamodb_table().update_item(**update)


def _authorize(job, context):
    if (utc_now() + 60_000 >= job['deadline']
            or context is not None and context.get_remaining_time_in_millis() <= 60_000):
        raise TimeoutError('Upload deadline')
    profile = social.read(('USER#' + job['owner_id'], 'META'))
    if not profile or profile.get('deletion_id') or profile['id'] != job['owner_id']:
        raise ValueError('Operator unavailable')
    actor = user_from_dynamodb(profile)
    social.authorize(actor, 'youtube')
    connection = upload_connection(job['channel_id'])
    if connection['session_hash'] != job['connection_id']:
        raise ValueError('Channel connection changed')
    return actor, connection


def _session(job, token):
    body = json.dumps({
        'snippet': {'title': job['title'], 'description': job['description'], 'categoryId': '27'},
        'status': {'privacyStatus': job['privacy'], 'selfDeclaredMadeForKids': job['made_for_kids']},
    }).encode()
    headers = {
        'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json; charset=UTF-8',
        'X-Upload-Content-Type': 'video/mp4', 'X-Upload-Content-Length': str(job['size']),
    }
    with closing(HTTPSConnection('www.googleapis.com', timeout=30)) as client:
        client.request('POST', UPLOAD_PATH + '?uploadType=resumable&part=snippet,status', body, headers)
        with client.getresponse() as response:
            target = urlsplit(response.getheader('Location', ''))
            if (response.status != 200 or target.scheme != 'https' or target.fragment
                    or target.netloc not in ('www.googleapis.com', 'youtube.googleapis.com')
                    or target.path != UPLOAD_PATH or not parse_qs(target.query).get('upload_id')):
                raise ValueError('Invalid YouTube upload session')
            return target


def _send(target, token, chunk, offset, size, channel_id):
    end = offset + len(chunk)
    headers = {
        'Authorization': 'Bearer ' + token, 'Content-Type': 'video/mp4',
        'Content-Range': f'bytes {offset}-{end - 1}/{size}',
    }
    # Use the returned session only on the validated Google host, never follow redirects.
    with closing(HTTPSConnection(target.netloc, timeout=45)) as client:
        client.request('PUT', target.path + '?' + target.query, chunk, headers)
        with client.getresponse() as response:
            if end < size:
                if response.status != 308 or response.getheader('Range') != f'bytes=0-{end - 1}':
                    raise ValueError('YouTube did not confirm the chunk')
                return None
            if response.status not in (200, 201):
                raise ValueError('YouTube did not confirm the upload')
            result = json.loads(response.read(65536))
            if (not re.fullmatch(r'[A-Za-z0-9_-]{11}', result['id'])
                    or result['snippet']['channelId'] != channel_id):
                raise ValueError('Invalid YouTube video confirmation')
            return result['id']


def run(event, context=None):
    upload_id, attempt = event.get('upload_id'), event.get('attempt_id')
    if not all(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{32}', value) for value in (upload_id, attempt)):
        return {'status': 'ignored'}
    key = upload_key(upload_id)
    job = _claim(key, attempt)
    if not job:
        return {'status': 'ignored'}
    started = False
    try:
        actor, connection = _authorize(job, context)
        token = social._access_token('youtube', actor, connection)
        if providers.youtube_channel(token)[0] != job['channel_id']:
            raise ValueError('YouTube channel changed')
        size = int(job['size'])
        if not 0 < size <= MAX_VIDEO_BYTES or job['object_key'] != object_key(upload_id):
            raise ValueError('Invalid staged video')
        source = get_s3_client().get_object(Bucket=get_config()['media_originals_s3_bucket'],
                                            Key=job['object_key'], IfMatch=job['etag'])
        with closing(source['Body']) as stream:
            if source['ContentLength'] != size or source['ContentType'] != 'video/mp4':
                raise ValueError('Staged video changed')
            target = _session(job, token)
            for offset in range(0, size, CHUNK_BYTES):
                length = min(CHUNK_BYTES, size - offset)
                chunk = stream.read(length)
                if len(chunk) != length:
                    raise ValueError('Incomplete staged video')
                _authorize(job, context)
                started = True
                video_id = _send(target, token, chunk, offset, size, job['channel_id'])
                if not video_id:
                    _save(key, attempt, bytes_sent=offset + length)
        result = {'status': 'complete', 'video_id': video_id, 'bytes_sent': size}
    except Exception:
        # A session URL authorizes uploads. Never log provider exceptions or persist the URL.
        if started:
            result = {'status': 'unknown', 'error': 'Upload outcome uncertain. Check YouTube Studio before retrying.'}
        else:
            result = {'status': 'failed', 'error': 'Upload failed. Check your channel and video, then retry.'}
        logger.warning('YouTube upload ' + result['status'])
    _save(key, attempt, **result)
    return {'status': result['status']}
