"""Maintain public discussion cards without modifying comment content or edit times."""
import time
from uuid import uuid4

from boto3.dynamodb.conditions import Key

from query_dtos import ArticleStatus
from shared_utils import (
    DynamoDBTransactionError, add_dynamodb_delete_transact, add_dynamodb_put_transact,
    add_dynamodb_update_transact, batch_read_items, dynamodb_transact_write, get_dynamodb_item,
    get_dynamodb_table, logger,
)

# At most one comment, one article and two different profiles per row, plus a cursor.
PAGE_SIZE = 20
ARTICLE_FIELDS = ('user_id', 'status', 'title', 'post_slug')
PROFILE_FIELDS = ('deletion_id', 'username', 'name', 'avatar_filename')
SYNC_KEY = 'COMMENT_SYNC'


def guard_snapshot(operation, snapshot, fields):
    conditions = [operation.get('ConditionExpression') or 'attribute_exists(pk)']
    for index, field in enumerate(fields):
        alias, token = f'#snapshot_old{index}', f':snapshot_old{index}'
        operation.setdefault('ExpressionAttributeNames', {})[alias] = field
        if field in snapshot:
            operation.setdefault('ExpressionAttributeValues', {})[token] = snapshot[field]
            conditions.append(f'{alias} = {token}')
        else:
            conditions.append(f'attribute_not_exists({alias})')
    operation['ConditionExpression'] = ' AND '.join(conditions)


def parent_snapshot(owner_id, username, title, slug, status):
    return {
        'post_user_id': owner_id, 'post_user_slug': username,
        'post_title': title, 'comment_post_slug': slug,
        'post_comment_pk': 'POST_COMMENT' if status == ArticleStatus.PUBLISHED else None,
    }


def guard_comment_profiles(writes, owner, author):
    """Reject a stale identity even if the profile worker already passed this article."""
    profiles = {f'USER#{owner.id}': {'username': owner.username},
                f'USER#{author.id}': {'username': author.username, 'name': author.name,
                                      'avatar_filename': author.avatar_filename}}
    for write in writes:
        operation = write.get('Update', {})
        key = operation.get('Key', {})
        fields = profiles.get(key.get('pk'))
        if not fields or key['sk'] != 'META':
            continue
        for field, value in fields.items():
            alias = f'#card_{field}'
            operation['ExpressionAttributeNames'][alias] = field
            values = operation['ExpressionAttributeValues']
            if value is None:
                condition = f'attribute_not_exists({alias}) OR attribute_type({alias}, :card_null)'
                values[':card_null'] = 'NULL'
            else:
                condition = f'{alias} = :card_{field}'
                values[f':card_{field}'] = value
            prior = operation.get('ConditionExpression', 'attribute_exists(pk) AND attribute_not_exists(deletion_id)')
            operation['ConditionExpression'] = f'{prior} AND ({condition})'


def _sources(keys, fields):
    names = {f'#field{i}': field for i, field in enumerate(fields)}
    projection = {'ProjectionExpression': 'pk, sk, ' + ', '.join(names), 'ExpressionAttributeNames': names}
    items = batch_read_items([{'pk': pk, 'sk': sk} for pk, sk in dict.fromkeys(keys)], projection=projection)
    return {(item['pk'], item['sk']): item for item in items}


def _present(profile):
    return profile and not profile.get('deletion_id')


def snapshot_changes(comment, article, owner, author):
    desired = {'post_comment_pk': None}
    if article and _present(owner) and article.get('title') and article.get('post_slug'):
        desired.update(parent_snapshot(article['user_id'], owner.get('username'), article['title'],
                                       article['post_slug'], article.get('status')))
    if _present(author):
        desired.update(user_name=author.get('name'), user_username=author.get('username'),
                       user_avatar_filename=author.get('avatar_filename'))
    else:
        desired['post_comment_pk'] = None
    return {key: value for key, value in desired.items() if comment.get(key) != value}


def plan_comment_page(comments):
    """Batch-read current sources. Guard both missing records and concurrent edits."""
    if len(comments) > PAGE_SIZE:
        raise ValueError('Comment snapshot page too large')
    articles = _sources([(row['pk'], 'META') for row in comments], ARTICLE_FIELDS)
    profiles = _sources([(f"USER#{row['user_id']}", 'META') for row in [*comments, *articles.values()]],
                        PROFILE_FIELDS)
    writes, guards = [], {}
    for row in comments:
        article_key = (row['pk'], 'META')
        article = articles.get(article_key)
        owner_key = (f"USER#{article['user_id']}", 'META') if article else None
        author_key = (f"USER#{row['user_id']}", 'META')
        changes = snapshot_changes(row, article, profiles.get(owner_key), profiles.get(author_key))
        if not changes:
            continue
        add_dynamodb_update_transact(writes, (row['pk'], row['sk']), changes, add_updated_at=False)
        guard_snapshot(writes[-1]['Update'], row, ('post_id', 'user_id', *changes))
        guards[article_key] = (article, ARTICLE_FIELDS)
        if owner_key:
            guards[owner_key] = (profiles.get(owner_key), PROFILE_FIELDS)
        guards[author_key] = (profiles.get(author_key), PROFILE_FIELDS)
    for (pk, sk), (source, fields) in guards.items():
        operation = {'TableName': writes[0]['Update']['TableName'], 'Key': {'pk': pk, 'sk': sk}}
        if source:
            guard_snapshot(operation, source, fields)
        else:
            operation['ConditionExpression'] = 'attribute_not_exists(pk)'
        writes.append({'ConditionCheck': operation})
    return writes


def _page(article_id, cursor=None, limit=PAGE_SIZE):
    return get_dynamodb_table().query(
        KeyConditionExpression=Key('pk').eq(f'POST#{article_id}') & Key('sk').begins_with('COMMENT#'),
        ScanIndexForward=False, ConsistentRead=True, Limit=limit,
        **({'ExclusiveStartKey': cursor} if cursor else {}),
    )


def queue_comments(writes, article_id):
    add_dynamodb_put_transact(writes, (f'POST#{article_id}', SYNC_KEY), {'version': uuid4().hex})


def add_comment_sync(writes, article, *, hide=False):
    if not article.comments_count or hide:
        # A new comment racing this edit must use the new snapshot or invalidate the edit.
        key = {'pk': f'POST#{article.id}', 'sk': 'META'}
        update = next(w['Update'] for w in writes if w.get('Update', {}).get('Key') == key)
        condition = 'comments_count = :feed_count'
        if not article.comments_count:
            condition = f'attribute_not_exists(comments_count) OR {condition}'
        prior = update.get('ConditionExpression', 'attribute_exists(pk)')
        update['ConditionExpression'] = f'{prior} AND ({condition})'
        update['ExpressionAttributeValues'][':feed_count'] = article.comments_count or 0
    if not article.comments_count:
        return False
    queue_comments(writes, article.id)
    if hide and len(writes) < 100:
        # Suppress the newest cards in the same transaction as unpublishing.
        for row in _page(article.id, limit=min(PAGE_SIZE, 100 - len(writes))).get('Items', []):
            add_dynamodb_update_transact(writes, (row['pk'], row['sk']), {'post_comment_pk': None},
                                         add_updated_at=False)
            guard_snapshot(writes[-1]['Update'], row, ('post_id',))
    return True


def sync_comment_page(article_id, *, retry_conflicts=False):
    key = (f'POST#{article_id}', SYNC_KEY)
    state = get_dynamodb_item(*key, consistent_read=True)
    if not state:
        return False
    page = _page(article_id, state.get('cursor'))
    cursor = page.get('LastEvaluatedKey')
    writes = plan_comment_page(page.get('Items', []))
    if cursor:
        add_dynamodb_put_transact(writes, key, {'version': uuid4().hex, 'cursor': cursor})
        checkpoint = writes[-1]['Put']
    else:
        add_dynamodb_delete_transact(writes, key)
        checkpoint = writes[-1]['Delete']
    guard_snapshot(checkpoint, state, ('version',))
    try:
        dynamodb_transact_write(writes)
    except DynamoDBTransactionError as error:
        if not retry_conflicts or not error.is_conditional():
            raise
        time.sleep(0.1)
        return True  # Reload the current checkpoint after a concurrent change.
    return bool(cursor)


def refresh_comments(article_id):
    from profile_sync_service import dispatch_sync

    try:
        if not sync_comment_page(article_id, retry_conflicts=True):
            return
    except Exception:
        logger.exception('Immediate discussion refresh failed for article %s', article_id)
    dispatch_sync({'task': 'sync-comments', 'payload': {'article_id': article_id}})


def run_comment_sync_event(event, *, budget_seconds=600):
    from profile_sync_service import dispatch_sync

    article_id = event['payload']['article_id']
    deadline = time.monotonic() + budget_seconds
    while time.monotonic() < deadline:
        if not sync_comment_page(article_id, retry_conflicts=True):
            return
    dispatch_sync(event)
