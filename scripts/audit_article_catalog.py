"""Report published article metadata issues without changing any records."""
import argparse
import json
from collections import Counter

from maintenance_storage import configure_storage


def audit_catalog(limit=None):
    from query_dtos import ArticleQueryDTO, ArticleStatus
    from shared_utils import get_articles, get_categories, get_article_url

    categories = {category.slug: category.published_articles_count for category in get_categories()}
    totals = Counter()
    issues = Counter()
    checked = 0
    query = ArticleQueryDTO(status=ArticleStatus.PUBLISHED)
    while True:
        if limit:
            query.limit = min(query.limit, limit - checked)
        page = get_articles(query, cards_only=True)
        for article in page:
            checked += 1
            totals[article.category] += 1
            flags = []
            if article.category not in categories:
                flags.append("unknown_category")
            if not article.image_filename:
                flags.append("missing_cover")
            if not (article.preview or "").strip():
                flags.append("missing_preview")
            if not article.topics:
                flags.append("missing_topics")
            if len(set(article.topics)) != len(article.topics):
                flags.append("duplicate_topics")
            if flags:
                issues.update(flags)
                print(json.dumps({"article_id": article.id, "url": get_article_url(None, article, absolute=True),
                                  "issues": flags}, ensure_ascii=False))
        if not page or not page[-1].offset or checked == limit:
            break
        query.offset = page[-1].offset
    summary = {"checked": checked, "issues": issues}
    if limit is None:
        # Index lag and concurrent publication can also cause count mismatches.
        summary["category_count_differences"] = {
            slug: {"stored": count, "observed": totals[slug]}
            for slug, count in categories.items() if totals[slug] != count
        }
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="Inspect only the newest N articles and skip total comparisons")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    configure_storage()
    print(json.dumps(audit_catalog(args.limit)))
