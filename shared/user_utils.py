from catalog_indexing import has_indexable_article_count
from query_dtos import ArticleStatus, UserStatus


def is_user_indexable(user, query):
    return (user.status == UserStatus.ACTIVE and query.status == ArticleStatus.PUBLISHED
            and not query.offset and has_indexable_article_count(user.published_articles_count))


def is_users_indexable(query, users):
    return (bool(users) and query.type == query.DEFAULT_TYPE
            and query.status == UserStatus.ACTIVE and not query.offset)
