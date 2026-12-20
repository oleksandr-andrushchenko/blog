"""Preview or repair discussion cards, including comments absent from the public index."""
import argparse

from rebuild_bookmark_counts import bootstrap


def comment_pages(table, article_id, *, checkpoints=False):
    from boto3.dynamodb.conditions import Attr, Key
    from comment_snapshots import PAGE_SIZE, SYNC_KEY

    params = {'ConsistentRead': True}
    if article_id is not None:
        if not article_id.strip():
            raise ValueError("Article ID cannot be empty")
        read = table.query
        sort = Key('sk').eq(SYNC_KEY) if checkpoints else Key('sk').begins_with('COMMENT#')
        params['KeyConditionExpression'] = Key('pk').eq(f'POST#{article_id}') & sort
    else:
        read = table.scan
        sort = Attr('sk').eq(SYNC_KEY) if checkpoints else Attr('sk').begins_with('COMMENT#')
        params['FilterExpression'] = Attr('pk').begins_with('POST#') & sort
    while True:
        page = read(**params)
        rows = page.get('Items', [])
        for start in range(0, len(rows), PAGE_SIZE):
            yield rows[start:start + PAGE_SIZE]
        if not page.get('LastEvaluatedKey'):
            return
        params['ExclusiveStartKey'] = page['LastEvaluatedKey']


def resume_sync(table, *, apply=False, article_id=None):
    from comment_snapshots import sync_comment_page

    pending = 0
    for rows in comment_pages(table, article_id, checkpoints=True):
        for row in rows:
            identifier = row['pk'].removeprefix('POST#')
            pending += 1
            print(f'Pending discussion refresh for {identifier}')
            if apply:
                while sync_comment_page(identifier):
                    pass
    print(f'Found {pending} pending refreshes.')


def refresh_comments(table, *, apply=False, article_id=None):
    from comment_snapshots import plan_comment_page
    from shared_utils import DynamoDBTransactionError, dynamodb_transact_write

    scanned = proposed = applied = conflicts = 0
    for rows in comment_pages(table, article_id):
        scanned += len(rows)
        writes = plan_comment_page(rows)
        count = sum('Update' in write for write in writes)
        proposed += count
        if apply and count:
            try:
                dynamodb_transact_write(writes)
            except DynamoDBTransactionError as error:
                if not error.is_conditional():
                    raise
                conflicts += count
            else:
                applied += count
    print(f'Checked {scanned} comments, proposed {proposed} changes, applied {applied}, skipped {conflicts}.')
    if conflicts:
        raise SystemExit('Some records changed concurrently. Preview again before retrying.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--article-id', help='Restrict to a single article partition.')
    parser.add_argument('--resume-sync', action='store_true', help='Process only pending discussion checkpoints.')
    args = parser.parse_args()
    action = resume_sync if args.resume_sync else refresh_comments
    action(bootstrap(production=args.production), apply=args.apply, article_id=args.article_id)
