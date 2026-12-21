from catalog_indexing import has_indexable_article_count
from query_dtos import CategorySortType


def is_category_indexable(category):
    return has_indexable_article_count(category.published_articles_count)


def is_categories_indexable(query, categories):
    return bool(categories) and query.type == CategorySortType.ALPHABETICAL and not query.prefix
