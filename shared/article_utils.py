from catalog_indexing import MIN_INDEXABLE_ARTICLES, has_indexable_article_count
from query_dtos import ArticleQueryDTO, ArticleQueryType, ArticleStatus


def canonical_article_order(query, count):
    """Choose an archive order for a known complete collection."""
    if (query.type == ArticleQueryType.POPULAR and query.status == ArticleStatus.PUBLISHED
            and not query.offset and 0 < count <= ArticleQueryDTO.DEFAULT_LIMIT):
        return ArticleQueryType.LATEST
    return query.type


def is_article_indexable(article):
    return article.status == ArticleStatus.PUBLISHED


def is_articles_indexable(query, result_count, *, sample_count=None):
    if query.status != ArticleStatus.PUBLISHED or query.offset or not result_count:
        return False
    count = sample_count if query.limit < MIN_INDEXABLE_ARTICLES else result_count
    return has_indexable_article_count(count)
