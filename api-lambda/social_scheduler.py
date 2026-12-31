"""Reserve project publishing slots and dispatch one worker invocation per post."""
import json
import re
from datetime import datetime, timezone
from traceback import walk_tb
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import facebook_service
import project_social_service
from app_config import config, get_publisher_enabled, is_prod
from query_dtos import ArticleStatus, UserStatus
from social_captions import caption_preview, freshness_warning, validate_caption
from social_creative import validate_creative
from social_post_urls import confirmed_social_post_url
from shared_utils import (
    DynamoDBTransactionError, NotAuthorizedError, ArticleNotFoundError,
    add_dynamodb_delete_transact, add_dynamodb_put_transact, add_dynamodb_update_transact,
    Permission, check_authorization, dynamodb_transact_write, verify_authorization,
    get_dynamodb_item, get_dynamodb_table, get_article, logger, user_from_dynamodb, utc_now,
)
from web import HTTPException

TASK = 'publish-scheduled-article'
MINUTE = 60_000
HOUR = 60 * MINUTE
RUN_TIMEOUT = 15 * MINUTE
JOB_ID = re.compile(r'PENDING#[0-9]{20}#[a-f0-9]{32}')
PUBLISHERS = ('facebook-page', 'threads', 'telegram', 'instagram', 'x', 'linkedin', 'pinterest')


def authorize_scheduler(actor, provider):
    if provider not in PUBLISHERS:
        raise HTTPException(404, 'Unknown scheduled publishing destination')
    verify_authorization(actor, Permission.UTILS)
    if provider == 'facebook-page':
        facebook_service._authorize(actor, personal=False)
    else:
        project_social_service.authorize(actor, provider)


def connection_key(provider):
    return facebook_service.SITE_KEY if provider == 'facebook-page' else project_social_service.connection_key(provider)


def connection_revision(provider):
    record = _read(connection_key(provider))
    if record.get('owner_id') and (provider != 'pinterest' or record.get('board_id')):
        return record.get('session_hash')
    return None


def _ready(provider, actor):
    if not get_publisher_enabled(provider.replace('-', '_')):
        return False
    if provider == 'facebook-page':
        return facebook_service.connection_status(actor, None)['connected']
    status = project_social_service.connection_status(provider, actor)
    return status['connected'] and status.get('ready', True)


def _account(provider):
    return ('SOCIAL_SCHEDULE#' + provider, 'META')


def _read(key):
    return get_dynamodb_item(*key, consistent_read=True) or {}


def _providers(actor):
    if actor.status != UserStatus.ACTIVE or not check_authorization(actor, Permission.UTILS):
        return []
    return [provider for provider in PUBLISHERS
            if check_authorization(actor, Permission.MANAGE_FACEBOOK_PAGE if provider == 'facebook-page'
                                   else Permission.MANAGE_PROJECT_SOCIAL)]


def _guard(writes, key, previous, *, field='revision', operation=None):
    condition = 'attribute_not_exists(#rev)'
    values = {}
    if field in previous:
        condition = '#rev = :rev'
        values[':rev'] = previous[field]
    if operation is None:
        operation = {'TableName': get_dynamodb_table().name, 'Key': dict(zip(('pk', 'sk'), key))}
        writes.append({'ConditionCheck': operation})
    operation.update(ConditionExpression=condition, ExpressionAttributeNames={'#rev': field})
    if values:
        operation['ExpressionAttributeValues'] = values


def _replace(writes, key, old, changes):
    item = {**old, **changes, 'revision': uuid4().hex}
    add_dynamodb_put_transact(writes, key, {k: v for k, v in item.items() if k not in ('pk', 'sk')})
    _guard(writes, key, old, operation=writes[-1]['Put'])
    return item


def _write(writes):
    try:
        dynamodb_transact_write(writes)
    except DynamoDBTransactionError as error:
        if error.is_conditional():
            raise HTTPException(409, 'Publishing schedules changed. Refresh and try again') from None
        raise


def _query(provider, prefix):
    table = get_dynamodb_table()
    options = {
        'KeyConditionExpression': Key('pk').eq(_account(provider)[0]) & Key('sk').begins_with(prefix),
        'ConsistentRead': True,
    }
    while True:
        page = table.query(**options)
        yield from page.get('Items', [])
        cursor = page.get('LastEvaluatedKey')
        if not cursor:
            return
        options['ExclusiveStartKey'] = cursor


def _current(job, account):
    return account.get('enabled') is True and job.get('account_generation') == account.get('generation')


def _next_slot(account):
    return max((utc_now() // MINUTE + 2) * MINUTE, int(account.get('next_slot', 0)))


def _transport():
    if not is_prod():
        return None
    if not all(config.get(key) for key in ('social_schedule_group', 'social_schedule_role', 'background_function_arn')):
        raise RuntimeError('Scheduled publishing transport is missing')
    return boto3.client('scheduler')


def _trigger_name(job_id, revision):
    return 'publish-' + job_id.rsplit('#', 1)[-1] + '-' + revision[:16]


def _arm(provider, job_id, job):
    client = _transport()
    if client is None:
        return
    when = datetime.fromtimestamp(int(job['run_at']) / 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    client.create_schedule(
        Name=_trigger_name(job_id, job['revision']), GroupName=config['social_schedule_group'],
        ScheduleExpression=f'at({when})', ScheduleExpressionTimezone='UTC', FlexibleTimeWindow={'Mode': 'OFF'},
        ActionAfterCompletion='DELETE', ClientToken=job['revision'],
        Target={'Arn': config['background_function_arn'], 'RoleArn': config['social_schedule_role'],
                'Input': json.dumps({'task': TASK, 'provider': provider, 'job_id': job_id,
                                     'revision': job['revision']}),
                'RetryPolicy': {'MaximumEventAgeInSeconds': 300, 'MaximumRetryAttempts': 2}},
    )


def _disarm(job_id, job):
    if not job.get('run_at'):
        return
    try:
        client = _transport()
        if client:
            client.delete_schedule(Name=_trigger_name(job_id, job['revision']),
                                   GroupName=config['social_schedule_group'])
    except ClientError as error:
        if error.response['Error']['Code'] != 'ResourceNotFoundException':
            logger.error('Could not remove a scheduled publishing trigger')
    except Exception:
        logger.error('Could not remove a scheduled publishing trigger')


def _arm_or_mark(provider, job_id, job):
    try:
        _arm(provider, job_id, job)
    except Exception:
        # A timed-out create may have succeeded. Invalidate its revision before allowing a retry.
        writes = []
        _replace(writes, (_account(provider)[0], job_id), job, {'state': 'setup_failed'})
        _write(writes)
        _disarm(job_id, job)
        logger.error('Could not create a scheduled publishing trigger')
        return False
    current = _read((_account(provider)[0], job_id))
    if current.get('revision') != job['revision'] or not _current(
            current, _read(_account(provider))):
        _disarm(job_id, job)
    return True


def _require_published_article(article):
    if article.status != ArticleStatus.PUBLISHED:
        raise HTTPException(409, 'Publish the article first')


def _schedule_context(provider, actor, article):
    authorize_scheduler(actor, provider)
    account = _read(_account(provider))
    _require_published_article(article)
    session = connection_revision(provider)
    if not account.get('enabled') or not (session and _ready(provider, actor)):
        raise HTTPException(409, 'Enable scheduling and connect this project account first')
    return account, session


def preview(provider, actor, article):
    account, session = _schedule_context(provider, actor, article)
    pointer = _read((_account(provider)[0], 'ARTICLE#' + article.id))
    if pointer:
        job = _read((_account(provider)[0], pointer['job_id']))
        if job:
            result = _job_status(provider, job, account)
            if job['session_hash'] != session:
                result['editable'] = False
            if result['editable']:
                creative = validate_creative(provider, pointer.get('creative'))
                result.update(caption_preview(provider, article, result['scheduled_at'],
                                              campaign=creative['campaign'] if creative else None))
                if creative:
                    result['creative'] = creative
                if 'caption' in pointer:
                    result['caption'] = pointer['caption']
                    result['freshness_warning'] = _review_warning(article, result['scheduled_at'],
                                                                  pointer['caption'], creative)
                result['caption_version'] = pointer.get('caption_version', 'unreviewed')
            return result
    slot = _next_slot(account)
    return {'scheduled_at': slot, **caption_preview(provider, article, slot)}


def _guard_destination(writes, provider, session, board):
    _guard(writes, connection_key(provider), {'session_hash': session}, field='session_hash')
    if provider == 'pinterest':
        if not board:
            raise HTTPException(409, 'Choose a public board')
        guard = writes[-1]['ConditionCheck']
        guard['ConditionExpression'] += ' AND board_id = :board'
        guard['ExpressionAttributeValues'][':board'] = board


def _review_warning(article, slot, caption, creative):
    if creative:
        quiz = creative.get('quiz', {})
        caption = ' '.join([caption, *creative.get('alt_text', []), quiz.get('question', ''),
                            *quiz.get('options', []), quiz.get('explanation', '')])
    return freshness_warning(article, slot, caption)


def _review_caption(provider, article, slot, caption, date_reviewed, creative):
    caption = validate_caption(provider, article, caption, campaign=creative['campaign'] if creative else None)
    warning = _review_warning(article, slot, caption, creative)
    if warning and date_reviewed is not True:
        raise HTTPException(422, {'freshness_warning': warning})
    return caption


def book(provider, actor, article, expected_slot, caption=None, *, date_reviewed=False, creative=None):
    account, session = _schedule_context(provider, actor, article)
    partition = _account(provider)[0]
    pointer = (partition, 'ARTICLE#' + article.id)
    if _read(pointer):
        raise HTTPException(409, 'This article already has a pending post for this account')
    job_id = f'PENDING#{utc_now():020d}#{uuid4().hex}'
    slot = _next_slot(account)
    if slot != expected_slot:
        raise HTTPException(409, 'The next available slot changed. Preview it again')
    creative = validate_creative(provider, creative)
    if creative and caption is None:
        raise HTTPException(422, 'Review the caption alongside the creative')
    if caption is None:
        caption = caption_preview(provider, article, slot)['caption']
    caption = _review_caption(provider, article, slot, caption, date_reviewed, creative)
    writes = []
    _replace(writes, _account(provider), account, {'next_slot': slot + int(account['hours']) * HOUR,
                                                  'pending': int(account.get('pending', 0)) + 1})
    board = _read(connection_key(provider)).get('board_id') if provider == 'pinterest' else None
    _guard_destination(writes, provider, session, board)
    project_social_service.add_active_guards(writes, actor.id)
    _guard(writes, (f'POST#{article.id}', 'META'), {'status': ArticleStatus.PUBLISHED}, field='status')
    job = _replace(writes, (partition, job_id), {}, {
        'article_id': article.id, 'actor_id': actor.id, 'session_hash': session, 'board_id': board,
        'reference': str(uuid4()), 'scheduled_at': slot, 'run_at': slot, 'state': 'scheduled',
        'account_generation': account['generation'],
    })
    version = uuid4().hex
    add_dynamodb_put_transact(writes, pointer, {
        'job_id': job_id, 'caption': caption, 'caption_version': version,
        **({'creative': creative} if creative else {}),
    }, new_pk_only=True)
    _write(writes)
    armed = _arm_or_mark(provider, job_id, job)
    logger.info('Project publishing scheduled', extra={'context': {
        'provider': provider, 'article_id': article.id, 'job_id': job_id,
        'scheduled_at': slot, 'state': 'scheduled' if armed else 'setup_failed',
    }})
    return {'job_id': job_id, 'scheduled_at': slot, 'state': 'scheduled' if armed else 'setup_failed',
            'editable': armed, 'caption_version': version}


def edit_caption(provider, actor, article, job_id, expected_slot, expected_version, caption, *,
                 date_reviewed=False, creative=None):
    account, session = _schedule_context(provider, actor, article)
    if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
        raise HTTPException(404, 'Scheduled post not found')
    partition = _account(provider)[0]
    job = _read((partition, job_id))
    if not job or job['article_id'] != article.id:
        raise HTTPException(404, 'Scheduled post not found')
    status = _job_status(provider, job, account)
    if not status['editable'] or status['scheduled_at'] != expected_slot or job['session_hash'] != session:
        raise HTTPException(409, 'This scheduled post changed or has already started')
    if not isinstance(expected_version, str) or not expected_version:
        raise HTTPException(422, 'Preview the scheduled caption before saving')
    pointer_key = (partition, 'ARTICLE#' + article.id)
    # A caption-only edit keeps the reviewed media and must fit its actual tracked link.
    if creative is None:
        creative = _read(pointer_key).get('creative')
    creative = validate_creative(provider, creative)
    caption = _review_caption(provider, article, expected_slot, caption, date_reviewed, creative)
    # The trigger identifies the job by revision. Edit only its article pointer, and
    # guard the job so a worker that has claimed it can never see a subsequent edit.
    writes = []
    _guard(writes, (partition, job_id), job)
    _guard(writes, _account(provider), account, field='generation')
    _guard_destination(writes, provider, session, job.get('board_id'))
    project_social_service.add_active_guards(writes, actor.id, job['actor_id'])
    _guard(writes, (f'POST#{article.id}', 'META'), {'status': ArticleStatus.PUBLISHED}, field='status')
    version = uuid4().hex
    add_dynamodb_update_transact(writes, pointer_key, {
        'caption': caption, 'caption_version': version,
        **({'creative': creative} if creative else {}),
    }, add_updated_at=False)
    update = writes[-1]['Update']
    update['ExpressionAttributeValues'][':job'] = job_id
    if expected_version == 'unreviewed':
        update['ConditionExpression'] = 'job_id = :job AND attribute_not_exists(caption_version)'
    else:
        update['ConditionExpression'] = 'job_id = :job AND caption_version = :version'
        update['ExpressionAttributeValues'][':version'] = expected_version
    _write(writes)
    return {**status, 'caption_version': version}


def _board_issue(job, connection):
    if not job.get('board_id') or job['board_id'] != connection.get('board_id'):
        # A continuation may already have reached the provider.
        return 'unconfirmed' if job.get('continuation_pending') else 'needs_rebooking'
    return None


def _job_status(provider, job, account):
    state = job['state']
    if state in ('scheduled', 'setup_failed'):
        if not _current(job, account):
            state = 'paused'
        if provider == 'pinterest':
            state = _board_issue(job, _read(connection_key(provider))) or state
    if state == 'running' and int(job.get('started_at', 0)) + RUN_TIMEOUT <= utc_now():
        state = 'unconfirmed'
    if state == 'scheduled' and int(job['run_at']) + 5 * MINUTE <= utc_now():
        state = 'overdue'
    editable = (state == 'scheduled' and not job.get('continuation_pending')
                and 'attempt_at' not in job and int(job['scheduled_at']) > utc_now())
    return {'job_id': job['sk'], 'state': state, 'scheduled_at': int(job['scheduled_at']), 'editable': editable}


def overview(actor, article=None):
    allowed = _providers(actor)
    if not allowed:
        raise HTTPException(403, 'Project publishing permission is required')
    accounts = {}
    for provider in allowed:
        key = _account(provider)
        account = _read(key)
        settings = {'enabled': account.get('enabled', False), 'hours': int(account.get('hours', 3))}
        if article:
            settings['can_schedule'] = bool(
                settings['enabled'] and _ready(provider, actor)
                and article.status == ArticleStatus.PUBLISHED
            )
            pointer = _read((key[0], 'ARTICLE#' + article.id))
            if pointer and (job := _read((key[0], pointer['job_id']))):
                settings['job'] = _job_status(provider, job, account)
        accounts[provider] = settings
    return {'accounts': accounts}


def _reconcile(provider):
    connection = _read(connection_key(provider)) if provider == 'pinterest' else None
    for previous in _query(provider, 'PENDING#'):
        if previous['state'] in ('running', 'unconfirmed', 'needs_rebooking'):
            continue
        account = _read(_account(provider))
        job_id = previous['sk']
        if connection is not None and (issue := _board_issue(previous, connection)):
            _finish_job(provider, previous, issue)
            _disarm(job_id, previous)
            continue
        if _current(previous, account) and previous['state'] == 'scheduled':
            continue
        if not account.get('enabled'):
            _disarm(job_id, previous)
            continue
        slot = _next_slot(account)
        writes = []
        _replace(writes, _account(provider), account, {'next_slot': slot + int(account['hours']) * HOUR})
        job = _replace(writes, (_account(provider)[0], job_id), previous, {
            'state': 'scheduled', 'run_at': slot,
            'scheduled_at': previous['scheduled_at'] if previous.get('continuation_pending') else slot,
            'account_generation': account['generation'],
        })
        _write(writes)
        _disarm(job_id, previous)
        if _arm_or_mark(provider, job_id, job):
            logger.info('Scheduled project publishing rescheduled', extra={'context': {
                'provider': provider, 'article_id': job['article_id'], 'job_id': job_id, 'run_at': slot,
            }})


def update_settings(actor, payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('provider'), str):
        raise HTTPException(422, 'Choose a publishing destination')
    provider = payload['provider']
    authorize_scheduler(actor, provider)
    enabled, hours = payload.get('enabled'), payload.get('hours')
    if type(enabled) is not bool:
        raise HTTPException(422, 'Select whether publishing is active')
    if type(hours) is not int or not 1 <= hours <= 168:
        raise HTTPException(422, 'Choose an interval from 1 to 168 hours')
    if enabled and not (_ready(provider, actor) and connection_revision(provider)):
        raise HTTPException(409, 'Connect the project account first')
    key = _account(provider)
    update = {'enabled': enabled, 'hours': hours}
    old = _read(key)
    if any(old.get(field) != value for field, value in update.items()):
        writes = []
        _replace(writes, key, old, {**update, 'next_slot': 0, 'generation': uuid4().hex})
        _write(writes)
    _reconcile(provider)
    logger.info('Project publishing settings updated', extra={'context': {'provider': provider, **update}})
    return update


def _finish_job(provider, job, outcome, *, post_url=None, creative=None, result=None):
    writes = []
    link = confirmed_social_post_url('facebook' if provider == 'facebook-page' else provider, post_url)
    if outcome == 'published' and creative and result and result.get('post_id'):
        # Save one immutable measurement key with the confirmed delivery and reservation cleanup.
        published = int(result.get('shared_at') or utc_now())
        post_id = str(result['post_id'])
        add_dynamodb_put_transact(writes, (f'SOCIAL_METRICS#{provider}', f'POST#{published:013d}#{post_id}'), {
            'provider': provider, 'status': 'published', 'article_id': job['article_id'], 'post_id': post_id,
            'scheduled_at': job['scheduled_at'], 'shared_at': published, 'format': creative['format'],
            'campaign_content': creative['campaign'], **({'post_url': link} if link else {}),
            **({'poll_id': str(result['poll_id'])} if result.get('poll_id') else {}),
        }, new_pk_only=True)
    if outcome in ('unconfirmed', 'needs_rebooking'):
        # Keep the article reservation until an operator checks the destination.
        _replace(writes, (job['pk'], job['sk']), job, {'state': outcome})
    else:
        add_dynamodb_delete_transact(writes, (job['pk'], job['sk']))
        _guard(writes, (job['pk'], job['sk']), job, operation=writes[-1]['Delete'])
        add_pending_job_cleanup(writes, job)
    _write(writes)
    context = {'provider': provider, 'article_id': job['article_id'], 'job_id': job['sk'],
               'scheduled_at': int(job['scheduled_at']), 'outcome': outcome}
    if link:
        context['post_url'] = link
    log = logger.debug if outcome == 'published' else logger.info
    if outcome in ('failed', 'unconfirmed'):
        log = logger.warning
    log('Scheduled project publishing finished', extra={'context': context})


def add_pending_job_cleanup(writes, job):
    add_dynamodb_update_transact(writes, (job['pk'], 'META'), {'revision': uuid4().hex},
                                 deltas={'pending': -1}, add_updated_at=False)
    add_dynamodb_delete_transact(writes, (job['pk'], 'ARTICLE#' + job['article_id']))
    writes[-1]['Delete'].update(ConditionExpression='job_id = :job', ExpressionAttributeValues={':job': job['sk']})


def manage_job(provider, job_id, actor, action):
    authorize_scheduler(actor, provider)
    if action not in ('cancel', 'retry') or not JOB_ID.fullmatch(job_id):
        raise HTTPException(404, 'Scheduled post not found')
    job = _read((_account(provider)[0], job_id))
    if not job:
        raise HTTPException(404, 'Scheduled post not found')
    if action == 'cancel':
        if job['state'] == 'running':
            if utc_now() < int(job['started_at']) + RUN_TIMEOUT:
                raise HTTPException(409, 'Publishing is already running')
            _finish_job(provider, job, 'dismissed')
        else:
            _finish_job(provider, job, 'cancelled')
        _disarm(job_id, job)
    else:
        if job['state'] not in ('scheduled', 'setup_failed') or (
                job['state'] == 'scheduled' and int(job['run_at']) + 5 * MINUTE > utc_now()):
            raise HTTPException(409, 'This post cannot be retried yet')
        if provider == 'pinterest' and _board_issue(job, _read(connection_key(provider))):
            raise HTTPException(409, 'Check the Pinterest destination before scheduling again')
        writes = []
        _replace(writes, (_account(provider)[0], job_id), job, {'state': 'setup_failed'})
        _write(writes)
        _disarm(job_id, job)
        _reconcile(provider)
        logger.info('Scheduled project publishing retried', extra={'context': {
            'provider': provider, 'article_id': job['article_id'], 'job_id': job_id,
        }})
    key = _account(provider)
    current = _read((key[0], job_id))
    return {'job': _job_status(provider, current, _read(key)) if current else None}


def run_event(event):
    provider, job_id = event.get('provider'), event.get('job_id')
    if (not isinstance(provider, str) or provider not in PUBLISHERS
            or not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id)):
        raise ValueError('Invalid scheduled publishing event')
    key = (_account(provider)[0], job_id)
    job = _read(key)
    if not job or job['state'] != 'scheduled' or job['revision'] != event.get('revision'):
        return
    account = _read(_account(provider))
    if not _current(job, account) or utc_now() < int(job['run_at']):
        return
    writes = []
    _guard(writes, _account(provider), account, field='generation')
    issue = _board_issue(job, _read(connection_key(provider))) if provider == 'pinterest' else None
    now = utc_now()
    changes = {'state': issue} if issue else {
        'state': 'running', 'started_at': now, 'attempt_at': int(job.get('attempt_at', now)),
    }
    running = _replace(writes, key, job, changes)
    try:
        _write(writes)
    except HTTPException:
        return
    if issue:
        logger.warning('Scheduled Pinterest destination changed', extra={'context': {
            'article_id': job['article_id'], 'job_id': job_id, 'outcome': issue,
        }})
        return
    running.update(pk=key[0], sk=job_id)
    logger.debug('Scheduled project publishing started', extra={'context': {
        'provider': provider, 'article_id': job['article_id'], 'job_id': job_id,
    }})
    try:
        profile = _read(('USER#' + job['actor_id'], 'META'))
        if not profile or profile.get('deletion_id') or connection_revision(provider) != job['session_hash']:
            raise HTTPException(409, 'The scheduling admin or project connection changed')
        actor = user_from_dynamodb(profile)
        authorize_scheduler(actor, provider)
        article = get_article(job['article_id'])
        _require_published_article(article)
        # Read the latest reviewed copy only after the atomic job claim.
        pointer = _read((key[0], 'ARTICLE#' + job['article_id']))
        if pointer.get('job_id') != job_id:
            raise HTTPException(409, 'The scheduled reservation changed')
        caption = pointer.get('caption')
        creative = validate_creative(provider, pointer.get('creative'))
        options = {'creative': creative} if creative else {}
        if provider == 'facebook-page':
            result = facebook_service.share_article(article, actor, None, job['reference'],
                                                    expected_session=job['session_hash'], caption=caption, **options)
        else:
            result = project_social_service.publish(provider, article, actor, None, job['reference'],
                                                    expected_session=job['session_hash'], expected_board=job.get('board_id'),
                                                    caption=caption, **options)
    except (HTTPException, NotAuthorizedError, ArticleNotFoundError) as error:
        outcome = 'unconfirmed' if getattr(error, 'status_code', 0) >= 500 else 'failed'
        if provider == 'pinterest' and getattr(error, 'status_code', 0) == 409:
            # The board may have changed between claiming the job and the guarded publish.
            outcome = _board_issue(job, _read(connection_key(provider))) or outcome
        _finish_job(provider, running, outcome)
        return
    except Exception as error:
        _finish_job(provider, running, 'unconfirmed')
        # Provider errors can contain credentials in URLs. Keep only code locations, never messages or locals.
        locations = [
            f"{frame.f_globals.get('__name__')}.{frame.f_code.co_name}:{line}"
            for frame, line in walk_tb(error.__traceback__)
        ]
        logger.error('Scheduled project publication could not be confirmed', extra={'context': {
            'provider': provider, 'article_id': job['article_id'], 'job_id': job_id,
            'error_type': type(error).__name__, 'locations': locations[-10:],
        }})
        return
    if result.get('status') == 'processing' and utc_now() - int(running['attempt_at']) < 30 * MINUTE:
        next_at = (utc_now() // MINUTE + 2) * MINUTE
        next_at = max(next_at, (utc_now() + int(result.get('retry_after', 0)) * 1000 + MINUTE - 1) // MINUTE * MINUTE)
        writes = []
        changes = {'state': 'scheduled', 'run_at': next_at, 'continuation_pending': True}
        continued = _replace(writes, key, running, changes)
        _write(writes)
        if _current(continued, _read(_account(provider))):
            _arm_or_mark(provider, job_id, continued)
        return
    outcome = 'published' if result.get('shared') is True else 'unconfirmed'
    _finish_job(provider, running, outcome, post_url=result.get('post_url') if outcome == 'published' else None,
                creative=creative, result=result)
