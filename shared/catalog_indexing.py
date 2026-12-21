"""Public inventory requirements shared by page rendering and sitemap generation."""

MIN_INDEXABLE_ARTICLES = 3


def has_indexable_article_count(count):
    try:
        return (not isinstance(count, (bool, str)) and int(count) == count
                and count >= MIN_INDEXABLE_ARTICLES)
    except (TypeError, ValueError, ArithmeticError):
        return False
