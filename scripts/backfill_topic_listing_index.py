"""Backfill compact topic-listing metadata; production dry-run by default.

Deploy the index and all API/worker writers first. Pause catalog edits/imports
for a full --apply --activate run; activation verifies the complete GSI contents.
No article records, counters, notifications, or publication dates are changed.
"""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import sys
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / folder) for folder in ('shared', 'api-lambda')]


def print_record(record):
    print(json.dumps(record, default=str))


def relation_inventory(table):
    """Group existing keys by owner to find obsolete rows outside the expected topic partitions."""
    from rebuild_bookmark_counts import scan

    groups = defaultdict(dict)
    for row in scan(table, 'pk, sk, post_id, tag_rating_sk, created_at, category'):
        if not row['pk'].startswith('POST_TAG_COMBO#'):
            continue
        # The original key omitted the timestamp. Never infer ownership from the key alone.
        parts = row['sk'].split('#')
        article_id = parts[-1]
        if (parts[0] != 'POST' or not article_id or article_id != row.get('post_id')
                or not (len(parts) == 2 or len(parts) == 3 and parts[1].isdigit())):
            raise ValueError('Unexpected topic relation identity, refusing repair')
        groups[article_id][row['pk'], row['sk']] = row
    return groups


def snapshot_condition(item, fields):
    names, values, conditions = {}, {}, []
    for field in fields:
        alias = '#' + field
        names[alias] = field
        if field in item:
            token = ':' + field
            values[token] = item[field]
            conditions.append(f'{alias} = {token}')
        else:
            conditions.append(f'attribute_not_exists({alias})')
    return {'ConditionExpression': ' AND '.join(conditions), 'ExpressionAttributeNames': names,
            'ExpressionAttributeValues': values}


def backfill_article(table, article_id, *, apply, inventory=None, totals=None):
    from shared_utils import add_put_topic_combos_transact, dynamodb_transact_write, article_from_dynamodb

    key = {'pk': f'POST#{article_id}', 'sk': 'META'}
    item = table.get_item(Key=key, ConsistentRead=True).get('Item')
    if not item or item['status'] != 'published':
        if inventory is not None:
            raise ValueError('Publication changed during repair, retry with catalog writes paused')
        return set()
    if item['id'] != article_id:
        raise ValueError('Article identity mismatch')
    puts = []
    add_put_topic_combos_transact(puts, article_from_dynamodb(item))
    relations = [op['Put']['Item'] for op in puts]
    existing = dict(inventory or {})
    writes, changes = [], Counter()
    fields = ('post_id', 'tag_rating_sk', 'created_at', 'category')
    for operation in puts:
        put = operation['Put']
        relation = put['Item']
        pair = relation['pk'], relation['sk']
        if inventory is None:
            before = table.get_item(Key={'pk': pair[0], 'sk': pair[1]}, ConsistentRead=True).get('Item')
        else:
            before = existing.pop(pair, None)
        if before and all(before.get(k) == v for k, v in relation.items()):
            changes['current'] += 1
            continue
        if before:
            if before.get('post_id') != article_id:
                raise ValueError('Topic relation belongs to another article')
            put.update(snapshot_condition(before, fields))
            changes['update'] += 1
        else:
            put['ConditionExpression'] = 'attribute_not_exists(pk)'
            changes['create'] += 1
        writes.append(operation)
    for (pk, sk), before in existing.items():
        if before.get('post_id') != article_id:
            raise ValueError('Cannot remove a relation owned by another article')
        writes.append({'Delete': {'TableName': table.name, 'Key': {'pk': pk, 'sk': sk},
                                  **snapshot_condition(before, fields)}})
        changes['remove'] += 1
    if len(writes) > 99:
        raise ValueError('Repair exceeds one transaction, leaving article untouched')
    if writes and apply:
        writes.append({'ConditionCheck': {'TableName': table.name, 'Key': key,
                       **snapshot_condition(item, ('id', 'status', 'tags', 'rating_sk', 'category', 'created_at'))}})
        dynamodb_transact_write(writes)
    if totals is not None:
        totals.update(changes)
    print_record({'input': item, 'output': {
        'action': 'backfill-topic-listings' if writes else 'skip', 'applied': bool(apply and writes),
        'relations': relations, 'obsolete': list(existing.values()), 'counts': changes,
    }})
    return {(row['pk'], row['sk'], row['tag_rating_sk']) for row in relations}


def verify_index(table, expected):
    from article_listing_index import TOPIC_RATING_INDEX

    indexes = table.meta.client.describe_table(TableName=table.name)['Table'].get('GlobalSecondaryIndexes', [])
    if not any(index['IndexName'] == TOPIC_RATING_INDEX and index['IndexStatus'] == 'ACTIVE'
               for index in indexes):
        raise RuntimeError('Topic popularity index is not ACTIVE')
    indexed = set()
    params = {'IndexName': TOPIC_RATING_INDEX, 'ProjectionExpression': 'pk, sk, tag_rating_sk', 'Limit': 1000}
    while True:
        page = table.scan(**params)
        indexed.update((item['pk'], item['sk'], item['tag_rating_sk']) for item in page.get('Items', []))
        if not page.get('LastEvaluatedKey'):
            break
        params['ExclusiveStartKey'] = page['LastEvaluatedKey']
    if indexed != expected:
        raise RuntimeError(f'Index verification incomplete: {len(expected - indexed)} missing, '
                           f'{len(indexed - expected)} unexpected. Keep catalog edits paused and rerun; '
                           'GSI propagation may still be in progress.')


def activate(table, expected):
    from article_listing_index import TOPIC_LISTING_READY_KEY
    from shared_utils import add_dynamodb_put_transact, dynamodb_transact_write

    verify_index(table, expected)
    writes = []
    add_dynamodb_put_transact(writes, TOPIC_LISTING_READY_KEY, {'version': 1})
    dynamodb_transact_write(writes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--table-name', help='Explicit DynamoDB table, overriding DYNAMODB_TABLE')
    parser.add_argument('--production', action='store_true', help='Resolve the production table through scripts-production')
    parser.add_argument('--repair-relations', action='store_true',
                        help='Also remove obsolete topic relations for current published articles')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--activate', action='store_true', help='Verify the full index and enable indexed reads')
    parser.add_argument('--limit', type=int, help='Maximum articles to review/backfill; cannot activate a partial run')
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    if args.activate and (not args.apply or args.limit is not None):
        parser.error('--activate requires --apply and an unlimited full run')
    if args.production and args.table_name:
        parser.error('Do not override the production table')
    if args.production:
        from rebuild_bookmark_counts import bootstrap
        bootstrap(production=True)
    if args.table_name:
        os.environ['DYNAMODB_TABLE'] = args.table_name
    os.environ['TELEGRAM_LOG_LEVEL'] = 'OFF'
    try:
        from app_config import get_dynamodb_table_name
        if not get_dynamodb_table_name():
            parser.error('DYNAMODB_TABLE or --table-name is required')
        from boto3.dynamodb.conditions import Key
        from shared_utils import get_dynamodb_table

        table = get_dynamodb_table()
        params = {'IndexName': 'POSTS_BY_STATUS_CREATED_AT_2',
                  'KeyConditionExpression': Key('post_status_pk').eq('POST#published'),
                  'ProjectionExpression': 'id', 'Limit': 100}
        inventory = relation_inventory(table) if args.repair_relations else None
        totals = Counter()
        expected, seen, errors = set(), set(), 0
        while True:
            page = table.query(**params)
            for item in page.get('Items', []):
                if item['id'] in seen:
                    continue
                seen.add(item['id'])
                try:
                    rows = inventory.get(item['id'], {}) if inventory is not None else None
                    expected.update(backfill_article(table, item['id'], apply=args.apply,
                                                     inventory=rows, totals=totals))
                except Exception as error:
                    from botocore.exceptions import BotoCoreError, ClientError
                    from shared_utils import DynamoDBTransactionError
                    # Configuration/permission/provider failures must stop the run.
                    if isinstance(error, (BotoCoreError, ClientError, PermissionError)):
                        raise
                    if isinstance(error, DynamoDBTransactionError) and not error.is_conditional():
                        raise
                    errors += 1
                    print_record({'input': item, 'error': {'type': type(error).__name__, 'reason': str(error)}})
                if args.limit and len(seen) >= args.limit:
                    break
            if (args.limit and len(seen) >= args.limit) or not page.get('LastEvaluatedKey'):
                break
            params['ExclusiveStartKey'] = page['LastEvaluatedKey']
        if inventory is not None and not args.limit and inventory.keys() - seen:
            raise ValueError('Unmatched relation owners found, review before activating')
        if args.activate and not errors:
            activate(table, expected)
        print_record({'summary': {'articles': len(seen), 'relations': len(expected), 'counts': totals,
                                  'applied': args.apply, 'activated': args.activate and not errors, 'errors': errors}})
        return int(bool(errors))
    except Exception as error:
        print_record({'fatal': str(error), 'error_type': type(error).__name__})
        return 1


if __name__ == '__main__':
    sys.exit(main())
