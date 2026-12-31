"""Preview or apply reviewed article media through the project scheduler."""
import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import sys

import boto3
from botocore.exceptions import ClientError
from PIL import Image
import requests


class ReviewError(ValueError):
    """Safe operator-facing failure without third-party response bodies."""


def require(condition, message):
    if not condition:
        raise ReviewError(message)


def prepare(provider, entry, root, campaign):
    from shared_utils import get_static_url
    from social_creative import FORMATS, validate_creative

    require(provider in ('facebook-page', 'threads', 'instagram', 'telegram'), 'Unsupported project queue')
    kind = 'standard' if campaign.startswith(provider + '-standard-') else FORMATS[provider]
    creative = {'campaign': campaign, 'format': kind}
    assets = {}
    if kind != 'standard':
        images = entry['slides'] if kind == 'carousel' else [entry['image']]
        creative.update(images=[], alt_text=[])
        for image in images:
            path = (root / image['file']).resolve(strict=True)
            require(path.is_relative_to(root.resolve()) and path.is_file() and path.stat().st_size <= 5_000_000,
                    'Choose a reviewed image in the pack directory')
            content = path.read_bytes()
            with Image.open(BytesIO(content)) as photo:
                require(photo.format == 'JPEG' and photo.size == (1080, 1350) and photo.mode == 'RGB',
                        'Expected a 1080 by 1350 RGB JPEG')
                photo.load()
            key = 'social-lessons/' + sha256(content).hexdigest() + '.jpg'
            assets[key] = content
            creative['images'].append(get_static_url(None, key, absolute=True))
            creative['alt_text'].append(image['alt'])
        if kind == 'quiz':
            creative['quiz'] = entry['quiz']
    return validate_creative(provider, creative), assets


def publish_assets(assets, verified, s3, http):
    from app_config import get_static_s3_bucket
    from shared_utils import get_static_url

    for key, content in assets.items():
        if key in verified:
            continue
        require(key == 'social-lessons/' + sha256(content).hexdigest() + '.jpg', 'Image changed')
        try:
            s3.put_object(Bucket=get_static_s3_bucket(), Key=key, Body=content, ContentType='image/jpeg',
                          CacheControl='public,max-age=31536000,immutable', ContentDisposition='inline',
                          IfNoneMatch='*')
        except ClientError as error:
            if error.response['Error']['Code'] not in ('PreconditionFailed', '412'):
                raise
        url = get_static_url(None, key, absolute=True)
        response = http.get(url, allow_redirects=False, timeout=15)
        require(response.status_code == 200 and response.headers.get('Content-Type', '').split(';')[0] == 'image/jpeg'
                and response.content == content, 'Public image does not match the reviewed JPEG')
        verified.add(key)


def assign(row, entry, root, actor, *, apply, verified, s3, http):
    import social_scheduler as scheduler
    from shared_utils import get_article, get_article_url, utc_now

    provider, slot, campaign = row['provider'], row['scheduled_at'], row['campaign']
    article = get_article(row['article_id'])
    require(article.title == entry['title'] and get_article_url(None, article, absolute=True) == entry['url'],
            'The article or its canonical URL changed')
    creative, assets = prepare(provider, entry, root, campaign)
    caption = entry['captions'][provider]
    review = row.get('date_reviewed') is True
    require(scheduler._review_caption(provider, article, slot, caption, review, creative) == caption,
            'Review the normalized caption')
    preview = scheduler.preview(provider, actor, article)
    require(preview['scheduled_at'] == slot and slot > utc_now(), 'The scheduled time changed or passed')
    job_id = row['job_id']
    if job_id is not None:
        require(preview.get('job_id') == job_id and preview.get('editable'), 'The booking changed or started')
    same = preview.get('creative') == creative and preview.get('caption') == caption
    if not same:
        if job_id is None:
            require('job_id' not in preview, 'This article already has a booking')
        else:
            require(row['caption_version'] == preview['caption_version'], 'The reviewed caption changed')
    output = {'action': 'skip' if same else 'book' if job_id is None else 'edit_caption',
              'provider': provider, 'article_id': article.id, 'scheduled_at': slot, 'job_id': job_id,
              'caption_version': row.get('caption_version'), 'date_reviewed': review, 'caption': caption,
              'creative': creative, 'url': entry['url'], 'title': article.title, 'actor_id': actor.id}
    digest = sha256(json.dumps(output, sort_keys=True).encode()).hexdigest()
    if not apply:
        print(json.dumps({'input': {'assignment': row, 'entry': entry}, 'output': {**output, 'review_sha256': digest}}))
    elif not same:
        require(row.get('review_sha256') == digest, 'Review the dry run for this exact booking and media first')
        publish_assets(assets, verified, s3, http)
        options = {'date_reviewed': review, 'creative': creative}
        if job_id is None:
            saved = scheduler.book(provider, actor, article, slot, caption, **options)
        else:
            saved = scheduler.edit_caption(provider, actor, article, job_id, slot, row['caption_version'],
                                           caption, **options)
        current = scheduler.preview(provider, actor, article)
        require(current.get('creative') == creative and current['caption'] == caption and current['editable']
                and current['job_id'] == saved['job_id'] and current['scheduled_at'] == slot
                and current['caption_version'] == saved['caption_version'], 'Check the saved booking before retrying')
    return output['action']


def bootstrap():
    # Resolve the same public origins and scheduling transport as the deployed worker before importing app_config.
    os.environ['TELEGRAM_LOG_LEVEL'] = 'OFF'
    stack = os.environ['AWS_STACK']
    cf = boto3.client('cloudformation')
    function = cf.describe_stack_resource(StackName=stack, LogicalResourceId='BackgroundFunction')
    name = function['StackResourceDetail']['PhysicalResourceId']
    worker = boto3.client('lambda').get_function_configuration(FunctionName=name)
    env = worker['Environment']['Variables']
    require(worker['State'] == 'Active' and worker['LastUpdateStatus'] == 'Successful'
            and env['BACKGROUND_FUNCTION_ARN'] == worker['FunctionArn'], 'Check the deployed background worker')
    for key in ('WEB_BASE_URL', 'API_BASE_URL', 'STATIC_BASE_URL', 'SOCIAL_SCHEDULE_GROUP',
                'SOCIAL_SCHEDULE_ROLE', 'BACKGROUND_FUNCTION_ARN'):
        os.environ[key] = env[key]
    from maintenance_storage import configure_storage
    from app_config import is_prod

    require(is_prod(), 'Use scripts-production')
    configure_storage(static_bucket=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('assignments', type=Path)
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    bootstrap()
    from api_utils import get_s3_client
    from shared_utils import get_dynamodb_item, user_from_dynamodb

    actor = user_from_dynamodb(get_dynamodb_item('USER#' + args.user_id, 'META', consistent_read=True))
    entries = json.loads(args.manifest.read_text(encoding='utf-8'))
    by_url = {r['url']: r for r in entries}
    rows = json.loads(args.assignments.read_text(encoding='utf-8'))
    require(len(by_url) == len(entries) and rows and len({r['campaign'] for r in rows}) == len(rows),
            'Expected distinct articles and unique campaign codes')
    s3, verified, totals = get_s3_client(), set(), Counter()
    with requests.Session() as http:
        for row in rows:
            try:
                action = assign(row, by_url[row['url']], args.manifest.parent, actor, apply=args.apply,
                                verified=verified, s3=s3, http=http)
                totals[action] += 1
                if args.apply:
                    print(json.dumps({'campaign': row['campaign'], 'action': action}), flush=True)
            except Exception as error:
                totals['errors'] += 1
                code = getattr(error, 'status_code', None)
                reason = str(error) if isinstance(error, ReviewError) else 'Check the assignment and provider access'
                print(json.dumps({'campaign': row['campaign'], 'error': type(error).__name__,
                                  'status': code, 'reason': reason}), file=sys.stderr)
                if code in (401, 403, 429) or isinstance(error, (ClientError, ImportError, RuntimeError)):
                    break
    print(json.dumps({'apply': args.apply, 'images_verified': len(verified), **totals}), file=sys.stderr)
    return int(bool(totals['errors']))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        sys.exit(f'Could not start social assignments ({type(error).__name__})')
