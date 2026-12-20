"""Propagate category display names to article cards without editing article timestamps."""
import time
from uuid import uuid4

from boto3.dynamodb.conditions import Key

from comment_snapshots import guard_snapshot
from query_dtos import ArticleStatus
from shared_utils import (
    DynamoDBTransactionError, add_dynamodb_delete_transact, add_dynamodb_put_transact,
    add_dynamodb_update_transact, dynamodb_transact_write, get_dynamodb_item, query_dynamodb_table,
)

SYNC_PK = 'CATEGORY_SYNC'


def guard_category(writes, slug, name):
    key = {'pk': 'CATEGORY', 'sk': slug}
    operation = next((w['Update'] for w in writes if w.get('Update', {}).get('Key') == key), None)
    if operation is None:
        operation = {'TableName': next(iter(writes[0].values()))['TableName'], 'Key': key}
        writes.append({'ConditionCheck': operation})
    guard_snapshot(operation, {'name': name}, ('name',))


def queue_category(writes, slug):
    add_dynamodb_put_transact(writes, (SYNC_PK, slug), {'version': uuid4().hex, 'phase': 0})


def label_updates(rows, slug, name):
    writes = []
    for row in rows:
        if row.get('category') != slug or row.get('category_name') == name:
            continue
        add_dynamodb_update_transact(writes, (row['pk'], row['sk']), {'category_name': name}, add_updated_at=False)
        guard_snapshot(writes[-1]['Update'], row, ('category', 'category_name'))
    if writes:
        guard_category(writes, slug, name)
    return writes


def category_page(slug, phase, cursor):
    return query_dynamodb_table(
        index_name='POSTS_BY_CATEGORY_STATUS_CREATED_AT',
        key_condition_expr=Key('post_category_status_pk').eq(f'POST#{slug}#{list(ArticleStatus)[phase]}'),
        projection_expr='pk, sk, #category, category_name', projection_names={'#category': 'category'},
        limit=90, exclusive_start_key=cursor,
    )


def sync_category_page(slug):
    key = (SYNC_PK, slug)
    state = get_dynamodb_item(*key, consistent_read=True)
    if not state:
        return False
    category = get_dynamodb_item('CATEGORY', slug, consistent_read=True)
    phase = int(state['phase'])
    page = category_page(slug, phase, state.get('cursor'))
    writes = label_updates(page.get('Items', []), slug, category['name'])
    cursor = page.get('LastEvaluatedKey')
    if not cursor:
        phase += 1
    if phase < len(ArticleStatus):
        checkpoint = {'version': uuid4().hex, 'phase': phase}
        if cursor:
            checkpoint['cursor'] = cursor
        add_dynamodb_put_transact(writes, key, checkpoint)
        guard = writes[-1]['Put']
    else:
        add_dynamodb_delete_transact(writes, key)
        guard = writes[-1]['Delete']
    guard_snapshot(guard, state, ('version',))
    dynamodb_transact_write(writes)
    return phase < len(ArticleStatus)


def run_category_sync_event(event, *, budget_seconds=600):
    from profile_sync_service import dispatch_sync

    deadline = time.monotonic() + budget_seconds
    while time.monotonic() < deadline:
        try:
            if not sync_category_page(event['payload']['slug']):
                return
        except DynamoDBTransactionError as error:
            if not error.is_conditional():
                raise
            time.sleep(0.1)
    dispatch_sync(event)
