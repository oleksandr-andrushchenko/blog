"""Stage an operator's reviewed MP4 privately and dispatch a single project upload."""
import json
import re
import secrets
from contextlib import closing

import boto3
import filetype
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import project_social_service as social
from app_config import get_config
from shared_utils import add_dynamodb_put_transact, add_dynamodb_update_transact, logger, utc_now
from web import HTTPException

MAX_VIDEO_BYTES = 512 * 1024 * 1024
STAGE_SECONDS = 900
RUN_MS = 900_000
RECEIPT_SECONDS = 86_400


def upload_key(upload_id):
    return f'YOUTUBE_UPLOAD#{upload_id}', 'META'


def object_key(upload_id):
    return f'project-publishing/youtube/{upload_id}.mp4'


def _latest(actor):
    return f'USER#{actor.id}', 'YOUTUBE_UPLOAD#LATEST'


def upload_connection(channel_id):
    record = social._require_connection('youtube')
    if record['account_id'] != channel_id:
        raise HTTPException(409, 'The YouTube channel changed. Refresh and review the destination')
    if social._unseal('youtube', record).get('upload_enabled') is not True:
        raise HTTPException(409, 'Reconnect YouTube and allow video uploads')
    return record


def _guard(writes, actor, connection):
    social.revision_guard(social._check(writes, social.connection_key('youtube')), connection['session_hash'])
    social.add_active_guards(writes, actor.id, connection['owner_id'])


def stage(actor, body):
    social.authorize(actor, 'youtube')
    size = body.get('size')
    if type(size) is not int or not 16 <= size <= MAX_VIDEO_BYTES:
        raise HTTPException(422, 'Choose an MP4 video up to 512 MiB')
    connection = upload_connection(body.get('channel_id'))
    config = get_config()
    bucket = config.get('media_originals_s3_bucket')
    if not bucket or not config.get('background_function_name'):
        raise HTTPException(503, 'Video uploads are unavailable')
    upload_id = secrets.token_hex(16)
    expires_at = utc_now() + STAGE_SECONDS * 1000
    job = {'upload_id': upload_id, 'owner_id': actor.id, 'connection_id': connection['session_hash'],
           'channel_id': connection['account_id'], 'status': 'staged', 'size': size,
           'object_key': object_key(upload_id), 'expires_at': expires_at, 'ttl': expires_at // 1000}
    # A regional endpoint avoids a cross-origin redirect on browser POSTs.
    region = config['aws_region']
    client = boto3.client('s3', region_name=region, endpoint_url=f'https://s3.{region}.amazonaws.com',
                          config=Config(signature_version='s3v4', s3={'addressing_style': 'virtual'}))
    form = client.generate_presigned_post(
        Bucket=bucket, Key=job['object_key'], ExpiresIn=STAGE_SECONDS,
        Fields={'Content-Type': 'video/mp4'},
        Conditions=[{'Content-Type': 'video/mp4'}, ['content-length-range', size, size]],
    )
    writes = []
    add_dynamodb_put_transact(writes, upload_key(upload_id), job, new_pk_only=True)
    _guard(writes, actor, connection)
    social.write(writes)
    return {'upload_id': upload_id, **form}


def _read(actor, upload_id):
    if not isinstance(upload_id, str) or not re.fullmatch(r'[a-f0-9]{32}', upload_id):
        raise HTTPException(422, 'Invalid video upload ID')
    job = social.read(upload_key(upload_id))
    if not job or job['owner_id'] != actor.id or int(job['ttl']) <= utc_now() // 1000:
        raise HTTPException(404, 'Video upload not found')
    return job


def _response(job):
    result = {key: job[key] for key in ('upload_id', 'status', 'title', 'privacy', 'size', 'video_id', 'error')
              if key in job}
    result['bytes_sent'] = int(job.get('bytes_sent', 0))
    if job['status'] in {'queued', 'uploading'} and int(job['deadline']) <= utc_now():
        result.update(status='unknown', error='Check YouTube Studio before trying another upload')
    return result


def status(actor, upload_id=None):
    social.authorize(actor, 'youtube')
    if upload_id is None:
        latest = social.read(_latest(actor))
        if not latest or int(latest['ttl']) <= utc_now() // 1000:
            return {}
        upload_id = latest['upload_id']
    return _response(_read(actor, upload_id))


def _metadata(body):
    title, description = body.get('title'), body.get('description')
    privacy, kids = body.get('privacy'), body.get('made_for_kids')
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 100
            or not isinstance(description, str) or len(description) > 5000
            or re.search(r'[<>\x00\ud800-\udfff]', title + description) or len(description.encode()) > 5000
            or privacy not in ('private', 'unlisted', 'public') or not isinstance(kids, bool)):
        raise HTTPException(422, 'Review the title, description, visibility and audience')
    return {'title': title.strip(), 'description': description, 'privacy': privacy, 'made_for_kids': kids}


def _video_etag(job):
    from api_utils import get_s3_client

    try:
        result = get_s3_client().get_object(Bucket=get_config()['media_originals_s3_bucket'],
                                            Key=job['object_key'], Range='bytes=0-1023')
        with closing(result['Body']) as stream:
            header = stream.read(1024)
    except (BotoCoreError, ClientError, OSError):
        raise HTTPException(409, 'Could not read the staged video. Check the transfer and try again') from None
    if (result.get('ContentType') != 'video/mp4' or not result.get('ETag')
            or result.get('ContentRange', '').partition('/')[2] != str(job['size'])
            or filetype.guess_mime(header) != 'video/mp4'):
        raise HTTPException(422, 'Choose a valid MP4 video and upload it again')
    return result['ETag']


def _dispatch(job):
    event = {'task': 'youtube-upload', 'upload_id': job['upload_id'], 'attempt_id': job['attempt_id']}
    client = boto3.client('lambda', config=Config(connect_timeout=2, read_timeout=5, retries={'total_max_attempts': 1}))
    response = client.invoke(FunctionName=get_config()['background_function_name'], InvocationType='Event',
                             Payload=json.dumps(event).encode())
    if response['StatusCode'] != 202:
        raise HTTPException(503, 'Video worker did not accept the request')


def _uncertain(job):
    # A lost dispatch response may race a worker that already claimed the job.
    writes = []
    add_dynamodb_update_transact(writes, upload_key(job['upload_id']), {
        'status': 'unknown', 'error': 'Upload dispatch is uncertain. Check YouTube Studio before trying again',
    })
    update = writes[-1]['Update']
    update['ConditionExpression'] = '#status = :queued AND attempt_id = :attempt'
    update['ExpressionAttributeNames']['#status'] = 'status'
    update['ExpressionAttributeValues'].update({':queued': 'queued', ':attempt': job['attempt_id']})
    try:
        social.write(writes)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise


def submit(actor, body):
    social.authorize(actor, 'youtube')
    staged = _read(actor, body.get('upload_id'))
    if staged['status'] != 'staged':
        return _response(staged)
    metadata = _metadata(body)
    connection = upload_connection(staged['channel_id'])
    if connection['session_hash'] != staged['connection_id']:
        raise HTTPException(409, 'The YouTube connection changed. Review the destination and upload again')
    etag = _video_etag(staged)
    now = utc_now()
    job = {**staged, **metadata, 'status': 'queued', 'attempt_id': secrets.token_hex(16),
           'etag': etag, 'deadline': now + RUN_MS, 'ttl': now // 1000 + RECEIPT_SECONDS}
    writes = []
    add_dynamodb_put_transact(writes, upload_key(job['upload_id']), job)
    writes[-1]['Put'].update(
        ConditionExpression='#status = :staged AND owner_id = :owner AND connection_id = :session AND expires_at > :now',
        ExpressionAttributeNames={'#status': 'status'},
        ExpressionAttributeValues={':staged': 'staged', ':owner': actor.id, ':session': job['connection_id'], ':now': now},
    )
    add_dynamodb_put_transact(writes, _latest(actor), {'upload_id': job['upload_id'], 'ttl': job['ttl']})
    _guard(writes, actor, connection)
    try:
        social.write(writes)
    except HTTPException as exc:
        if exc.status_code == 409:
            existing = _read(actor, job['upload_id'])
            if existing['status'] != 'staged':
                return _response(existing)
        raise
    try:
        _dispatch(job)
    except Exception:
        logger.warning('YouTube upload dispatch outcome is uncertain')
        _uncertain(job)
        return status(actor, job['upload_id'])
    return _response(job)
