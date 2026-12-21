from catalog_indexing import MIN_INDEXABLE_ARTICLES, has_indexable_article_count
from query_dtos import ArticleStatus


def is_article_indexable(article):
    return article.status == ArticleStatus.PUBLISHED


def is_articles_indexable(query, result_count, *, sample_count=None):
    if query.status != ArticleStatus.PUBLISHED or query.offset or not result_count:
        return False
    count = sample_count if query.limit < MIN_INDEXABLE_ARTICLES else result_count
    return has_indexable_article_count(count)
