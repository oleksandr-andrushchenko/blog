"""Materialize legacy Buy Me a Coffee links without changing profile timestamps or saved lists."""
import argparse
from dataclasses import asdict
import json

from rebuild_bookmark_counts import bootstrap, scan


def migrate_creator(table, item, *, apply=False):
    from creator_link_models import SupportLink
    from support_links import validate_support_links

    if item.get('support_links') is not None or not item.get('bmc_username') or 'deletion_id' in item:
        return False
    links = [SupportLink(id='buy-me-a-coffee', name='Buy Me a Coffee', text='Buy me a coffee',
                         url='https://buymeacoffee.com/' + item['bmc_username'])]
    if validate_support_links(links) != links:
        raise ValueError('Legacy link cannot be preserved exactly')
    if apply:
        table.update_item(
            Key={'pk': item['pk'], 'sk': 'META'},
            UpdateExpression='SET support_links = :links',
            ConditionExpression=('attribute_not_exists(deletion_id) AND bmc_username = :username AND '
                                 '(attribute_not_exists(support_links) OR support_links = :empty)'),
            ExpressionAttributeValues={':links': [asdict(link) for link in links],
                                       ':username': item['bmc_username'], ':empty': None},
        )
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    table = bootstrap(production=args.production)
    totals = {'users': 0, 'candidates': 0, 'applied': 0, 'errors': 0}
    for row in scan(table, 'pk, sk, bmc_username'):
        if not row['pk'].startswith('USER#') or row['sk'] != 'META':
            continue
        totals['users'] += 1
        if not row.get('bmc_username'):
            continue
        key = {'pk': row['pk'], 'sk': 'META'}
        item = table.get_item(Key=key, ConsistentRead=True).get('Item', {})
        try:
            if migrate_creator(table, item, apply=args.apply):
                totals['candidates'] += 1
                totals['applied'] += int(args.apply)
                print(json.dumps({'user': key['pk'], 'action': 'save-support-link', 'applied': args.apply}))
        except (ValueError, TypeError, KeyError) as error:
            totals['errors'] += 1
            print(json.dumps({'user': key['pk'], 'error': type(error).__name__, 'reason': str(error)}))
    print(json.dumps({'summary': totals}))
    return int(bool(totals['errors']))


if __name__ == '__main__':
    raise SystemExit(main())
