"""Private bookmark reads shared by web pages and resource API responses."""
import re

from query_dtos import decode_query_offset as decode_cursor
from shared_utils import (
    Key, encode_offset, batch_read_items, get_public_article_cards, query_dynamodb_table,
)
from web import HTTPException


def require_bookmark_user(user):
    if user.status != 'active':
        raise HTTPException(403, 'An active account is required to use bookmarks')


def bookmark_article_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise HTTPException(422, 'Invalid article ID')
    return value


def bookmark_order_key(created_at, article_id):
    return f'BOOKMARK_AT#{int(created_at):020d}#{article_id}'


def bookmark_states(user, article_ids):
    require_bookmark_user(user)
    if not isinstance(article_ids, list) or len(article_ids) > 100:
        raise HTTPException(422, 'Supply up to 100 article IDs')
    ids = list(dict.fromkeys(bookmark_article_id(value) for value in article_ids))
    items = batch_read_items([{'pk': f'USER#{user.id}', 'sk': f'BOOKMARK#{value}'} for value in ids],
                             projection={'ProjectionExpression': 'sk'})
    saved = {item['sk'].removeprefix('BOOKMARK#') for item in items}
    return {value: value in saved for value in ids}


def get_bookmark_ids(pk, limit, cursor):
    page = query_dynamodb_table(key_condition_expr=Key('pk').eq(pk) & Key('sk').begins_with('BOOKMARK_AT#'),
                                scan_index_forward=False, limit=limit, exclusive_start_key=cursor,
                                consistent_read=True, projection_expr="sk")
    return [item['sk'].rsplit('#', 1)[1] for item in page.get('Items', [])], page.get('LastEvaluatedKey')


def list_bookmarks(user, limit=24, offset=None):
    require_bookmark_user(user)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise HTTPException(422, 'Invalid bookmark page size') from None
    if not 1 <= limit <= 40:
        raise HTTPException(422, 'Bookmark page size must be between 1 and 40')
    pk = f'USER#{user.id}'
    cursor = None
    if offset:
        if len(offset) > 2048:
            raise HTTPException(422, 'Invalid bookmark cursor')
        try:
            cursor = decode_cursor(offset)
        except ValueError:
            raise HTTPException(422, 'Invalid bookmark cursor') from None
        if (set(cursor) != {'pk', 'sk'} or cursor['pk'] != pk
                or not isinstance(cursor['sk'], str)
                or not re.fullmatch(r'BOOKMARK_AT#\d{20}#[A-Za-z0-9_-]{1,128}', cursor['sk'])):
            raise HTTPException(422, 'Bookmark cursor does not belong to this account')
    matches = []
    while len(matches) < limit:
        ids, cursor = get_bookmark_ids(pk, limit - len(matches), cursor)
        matches.extend(get_public_article_cards(ids))
        if not cursor:
            break
    return {'articles': matches, 'offset': encode_offset(cursor)}
