"""Build canonical sitemap entries from public inventory without per-listing queries."""
from collections import Counter
from datetime import datetime, timezone
from xml.etree.ElementTree import Element, SubElement, tostring

from api_utils import _drop_cdn_cache, safe_execute, save_public_file
from app_config import is_prod
from article_utils import canonical_article_order, is_article_indexable, is_articles_indexable
from basic_dtos import FileDTO
from category_utils import is_categories_indexable, is_category_indexable
from query_dtos import ArticleQueryDTO, ArticleQueryType, CategoryQueryDTO, TopicQueryDTO, UserQueryDTO
from search_engine_submissions import submit_sitemap_to_search_engines
from shared_utils import (
    Permission, get_article_url, get_articles_url, get_categories, get_latest_articles, get_latest_users,
    get_static_url, get_topics, get_url, get_user_url, get_users_url, verify_authorization,
)
from static_pages import (
    is_account_deletion_indexable, is_contacts_indexable, is_earn_indexable, is_homepage_indexable,
    is_policy_indexable, is_rules_indexable, is_terms_indexable,
)
from topic_utils import is_topic_indexable, is_topics_indexable
from user_utils import is_user_indexable, is_users_indexable


SITEMAP_MAX_URLS = 50_000
SITEMAP_MAX_BYTES = 50 * 1024 * 1024
SITEMAP_INDEX_MAX_SITEMAPS = 50_000
SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def _save_sitemap(entries, req):
    """Serialize bounded URL sets; publish the index after all its parts exist."""
    header = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="{SITEMAP_NAMESPACE}">'.encode()
    footer = b"</urlset>"
    parts, filenames, seen = [], [], set()
    size = len(header) + len(footer)
    count = 0

    def save_part(filename):
        return save_public_file(FileDTO(content=header + b"".join(parts) + footer,
                                        filename=filename), filename=filename)

    for loc, modified in entries:
        if loc in seen:
            continue
        seen.add(loc)
        node = Element("url")
        SubElement(node, "loc").text = loc
        if modified:
            SubElement(node, "lastmod").text = modified
        entry = tostring(node, encoding="utf-8")
        if len(header) + len(entry) + len(footer) > SITEMAP_MAX_BYTES:
            raise ValueError("A sitemap entry exceeds the byte limit")
        if parts and (len(parts) >= SITEMAP_MAX_URLS or size + len(entry) > SITEMAP_MAX_BYTES):
            filenames.append(save_part(f"sitemap-{len(filenames) + 1}.xml"))
            parts = []
            size = len(header) + len(footer)
        parts.append(entry)
        size += len(entry)
        count += 1

    if not filenames:
        filename = save_part("sitemap.xml")
    else:
        if parts:
            filenames.append(save_part(f"sitemap-{len(filenames) + 1}.xml"))
        index = Element("sitemapindex", xmlns=SITEMAP_NAMESPACE)
        for filename in filenames:
            node = SubElement(index, "sitemap")
            SubElement(node, "loc").text = get_static_url(req, filename, absolute=True)
        content = tostring(index, encoding="utf-8", xml_declaration=True)
        if len(filenames) > SITEMAP_INDEX_MAX_SITEMAPS or len(content) > SITEMAP_MAX_BYTES:
            raise ValueError("Sitemap index exceeds protocol limits")
        filename = save_public_file(FileDTO(content=content, filename="sitemap.xml"), filename="sitemap.xml")
    return count, get_static_url(req, filename, absolute=True), ["/" + name for name in [*filenames, filename]]


def _lastmod(timestamp):
    if timestamp:
        return datetime.fromtimestamp(float(timestamp) / 1000, tz=timezone.utc).date().isoformat()


def _archives(req, count, *, topic=None, category=None):
    for order in ArticleQueryType:
        query = ArticleQueryDTO(type=order, topics=[topic] if topic else [], category=category)
        if is_articles_indexable(query, count) and canonical_article_order(query, count) == order:
            yield get_articles_url(req, query=query, absolute=True), None


def sitemap_entries(req):
    if is_homepage_indexable():
        yield get_url(req, "index", True), None
    if is_contacts_indexable():
        yield get_url(req, "contacts", True), None
    if is_policy_indexable():
        yield get_url(req, "policy", True), None
    if is_rules_indexable():
        yield get_url(req, "rules", True), None
    if is_terms_indexable():
        yield get_url(req, "terms", True), None
    if is_earn_indexable():
        yield get_url(req, "earn", True), None
    if is_account_deletion_indexable():
        yield get_url(req, "account-deletion", True), None

    # Count actual public cards in the existing pass, including each article once per topic.
    published = 0
    category_counts, topic_counts = Counter(), Counter()
    offset = None
    while articles := get_latest_articles(ArticleQueryDTO(limit=1000, offset=offset), cards_only=True):
        for article in articles:
            if not is_article_indexable(article):
                continue
            published += 1
            category_counts[article.category] += 1
            topic_counts.update(set(article.topics))
            modified = _lastmod(article.updated_at or article.published_at or article.created_at)
            yield get_article_url(req, article, absolute=True), modified
        offset = articles[-1].offset
        if not offset:
            break
    yield from _archives(req, published)

    categories = get_categories()
    if is_categories_indexable(CategoryQueryDTO(), categories):
        yield get_url(req, "categories", True), None
    for category in categories:
        if is_category_indexable(category):
            yield get_url(req, "category", True, slug=category.slug), None
        yield from _archives(req, category_counts[category.slug], category=category.slug)

    offset = None
    while topics := get_topics(TopicQueryDTO(limit=1000, offset=offset)):
        if not offset and is_topics_indexable(TopicQueryDTO(), topics):
            yield get_url(req, "topics", True), None
            yield get_url(req, "topics-a-z", True), None
        for topic in topics:
            if is_topic_indexable(topic):
                yield get_url(req, "topic", True, slug=topic.slug), None
            yield from _archives(req, topic_counts[topic.slug], topic=topic.slug)
        offset = topics[-1].offset
        if not offset:
            break

    profile_query = ArticleQueryDTO()
    offset = None
    while users := get_latest_users(UserQueryDTO(limit=1000, offset=offset)):
        if not offset and is_users_indexable(UserQueryDTO(), users):
            yield get_users_url(req, absolute=True), None
        for user in users:
            if is_user_indexable(user, profile_query):
                yield get_user_url(req, user, absolute=True), _lastmod(user.updated_at or user.created_at)
        offset = users[-1].offset
        if not offset:
            break


def generate_sitemap(user, req) -> tuple[int, str]:
    verify_authorization(user, Permission.GENERATE_SITEMAP)
    count, sitemap_url, paths = _save_sitemap(sitemap_entries(req), req)
    if is_prod():
        safe_execute("CF invalidation", _drop_cdn_cache, paths)
    safe_execute("Sitemap submission", submit_sitemap_to_search_engines, sitemap_url)
    return count, sitemap_url
