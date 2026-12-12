"""Stable ordering metadata for sparse published topic-listing indexes."""
TOPIC_RATING_INDEX = 'TAG_COMBOS_BY_RATING'
TOPIC_LISTING_READY_KEY = ('CATALOG_INDEX#tag-listings', 'META')


def topic_rating_key(rating, article_id):
    return f'{int(rating) + 10 ** 38:039d}#{article_id}'


def topic_listing_fields(article):
    return {'post_id': article.id, 'tag_rating_sk': topic_rating_key(article.rating, article.id),
            'created_at': int(article.created_at), 'category': article.category or 'other'}
