"""Preview or repair article category names across all publication states."""
import argparse

from rebuild_bookmark_counts import bootstrap


def repair(table, *, apply=False, resume_sync=False, category=None):
    from boto3.dynamodb.conditions import Key
    from category_snapshots import SYNC_PK, category_page, label_updates, sync_category_page
    from query_dtos import ArticleStatus
    from shared_utils import dynamodb_transact_write

    partition = SYNC_PK if resume_sync else 'CATEGORY'
    condition = Key('pk').eq(partition)
    if category:
        condition &= Key('sk').eq(category)
    params = {'KeyConditionExpression': condition, 'ConsistentRead': True}
    while True:
        result = table.query(**params)
        for item in result.get('Items', []):
            slug = item['sk']
            if resume_sync:
                print(f'Pending label refresh for {slug}')
                if apply:
                    while sync_category_page(slug):
                        pass
                continue
            changed = 0
            for phase in range(len(ArticleStatus)):
                cursor = None
                while True:
                    page = category_page(slug, phase, cursor)
                    writes = label_updates(page.get('Items', []), slug, item['name'])
                    changed += sum('Update' in write for write in writes)
                    if apply and writes:
                        dynamodb_transact_write(writes)
                    cursor = page.get('LastEvaluatedKey')
                    if not cursor:
                        break
            print(f"{slug} {'applied' if apply else 'proposed'} {changed} label changes")
        if not result.get('LastEvaluatedKey'):
            return
        params['ExclusiveStartKey'] = result['LastEvaluatedKey']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--resume-sync', action='store_true')
    parser.add_argument('--category')
    args = parser.parse_args()
    repair(bootstrap(production=args.production), apply=args.apply, resume_sync=args.resume_sync, category=args.category)
