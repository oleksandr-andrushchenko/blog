"""SEO regressions that do not require production services."""
import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree.ElementTree import fromstring

import pytest

from jinja2 import Environment, DictLoader

project_root = Path(os.getenv("PROJECT_ROOT", Path(__file__).parents[1]))
for directory in ("shared", "api-lambda", "web-lambda"):
    sys.path.insert(0, str(project_root / directory))

import sitemap_generation
import shared_utils
import web_utils
from query_dtos import ArticleQueryDTO


def test_site_total_only_prefixes_home_and_unfiltered_public_article_titles():
    from article_metadata import get_articles_page_metadata
    from page_metadata import get_index_page_metadata

    assert get_index_page_metadata(96)["title"].startswith("96+ System Design Articles")
    assert get_articles_page_metadata(ArticleQueryDTO(limit=1), [], total_count=96)["title"].startswith("96+ Articles")
    for query in (ArticleQueryDTO(category="data"), ArticleQueryDTO(topics=["db"]),
                  ArticleQueryDTO(status="unpublished")):
        assert not get_articles_page_metadata(query, [], total_count=96)["title"].startswith("96+")


@pytest.mark.parametrize("limit,count,sample,expected", [
    (40, 0, None, "noindex, follow"),
    (40, 2, None, "noindex, follow"),
    (40, 3, None, "index, follow"),
    (1, 1, 3, "index, follow"),
    (2, 2, 2, "noindex, follow"),
    (1, 1, None, "noindex, follow"),
])
def test_archive_robots_match_sitemap_inventory(monkeypatch, limit, count, sample, expected):
    from article_metadata import get_articles_page_metadata

    metadata = get_articles_page_metadata(ArticleQueryDTO(limit=limit), [object()] * count, sample_count=sample)
    assert metadata["robots"] == expected
    monkeypatch.setattr(sitemap_generation, "get_articles_url", lambda req, query, **kw: query.type)
    entries = list(sitemap_generation._archives(None, sample if limit < 3 else count))
    assert entries == ([("latest", None)] if expected == "index, follow" else [])


@pytest.mark.parametrize("count", [3, 39, 40, 41])
@pytest.mark.parametrize("scope", [{}, {"topic": "networking"}, {"category": "cloud"}])
def test_popular_archive_enters_sitemap_only_for_multiple_pages(count, scope):
    entries = list(sitemap_generation._archives(None, count, **scope))
    assert len(entries) == (2 if count > ArticleQueryDTO.DEFAULT_LIMIT else 1)
    assert "/popular/" not in entries[0][0]
    if len(entries) == 2:
        assert "/popular/" in entries[1][0]


def test_sitemap_escapes_urls_paginates_topics_and_uses_real_dates(monkeypatch):
    topic_cursor = shared_utils.encode_offset({"pk": "POST_TAG#cache", "sk": "META", "tag_type_pk": "POST_TAG", "created_at": 1})
    saved = []
    queries = []
    submissions = []
    topic = SimpleNamespace(slug="cache", articles_count=1, offset=topic_cursor)
    last_topic = SimpleNamespace(slug="queues", articles_count=3, offset=None)

    def topics(query):
        queries.append(query.offset)
        return [topic] if query.offset is None else [last_topic]

    monkeypatch.setattr(sitemap_generation, "verify_authorization", lambda *a: None)
    monkeypatch.setattr(sitemap_generation, "get_url", lambda req, name, absolute, slug=None, **kw:
                        f"https://example.com/{name}?type={kw['type']}" if "type" in kw else
                        f"https://example.com/{name}/{slug}" if slug else f"https://example.com/{name}?a=1&b=2")
    monkeypatch.setattr(sitemap_generation, "get_articles_url", lambda req, query, **kw:
                        f"https://example.com/{query.type}/{query.category or '/'.join(query.topics)}/articles")
    monkeypatch.setattr(sitemap_generation, "get_users_url", lambda req, **kw: "https://example.com/users")
    monkeypatch.setattr(sitemap_generation, "get_topics", topics)
    monkeypatch.setattr(sitemap_generation, "get_categories", lambda: [
        SimpleNamespace(slug="architecture", published_articles_count=3),
        SimpleNamespace(slug="empty", published_articles_count=0)])
    monkeypatch.setattr(sitemap_generation, "get_latest_articles", lambda query, *, cards_only: [
        SimpleNamespace(id=i, status="published", category="architecture", topics=["queues", "cache"] if i == 0 else ["queues"],
                        updated_at=1_700_000_000_000, published_at=1_650_000_000_000, created_at=1_600_000_000_000,
                        offset=None) for i in range(3)])
    monkeypatch.setattr(sitemap_generation, "get_article_url", lambda req, article, **kw: f"https://example.com/@author/article{article.id}")
    monkeypatch.setattr(sitemap_generation, "get_latest_users", lambda query: [])
    monkeypatch.setattr(sitemap_generation, "save_public_file", lambda dto, **kw: saved.append(dto.content) or "sitemap.xml")
    monkeypatch.setattr(sitemap_generation, "get_static_url", lambda *a, **kw: "https://static.example.com/sitemap.xml")
    monkeypatch.setattr(sitemap_generation, "is_prod", lambda: True)
    monkeypatch.setattr(sitemap_generation, "safe_execute", lambda *a: submissions.append(a))

    count, _ = sitemap_generation.generate_sitemap(None, None)

    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    entries = fromstring(saved[0]).findall("s:url", ns)
    urls = [e.findtext("s:loc", namespaces=ns) for e in entries]
    assert count == len(urls) == len(set(urls))
    assert queries == [None, topic_cursor]
    assert "https://example.com/policy?a=1&b=2" in urls
    for directory in ("topics", "categories"):
        assert f"https://example.com/{directory}?type=popular" not in urls
        assert f"https://example.com/{directory}?a=1&b=2" in urls
    assert "https://example.com/topics-a-z?a=1&b=2" in urls
    assert "https://example.com/latest/queues/articles" in urls
    assert "https://example.com/topic/queues" in urls
    assert "https://example.com/topic/cache" not in urls
    assert "https://example.com/latest/cache/articles" not in urls
    assert "https://example.com/users" not in urls
    article = entries[urls.index("https://example.com/@author/article0")]
    assert article.findtext("s:lastmod", namespaces=ns) == "2023-11-14"
    assert entries[0].find("s:lastmod", ns) is None
    assert "https://example.com/latest/architecture/articles" in urls
    assert "https://example.com/category/architecture" in urls
    assert not any("/empty/" in url for url in urls)
    assert submissions[0][2] == ["/sitemap.xml"]
    assert submissions[1][2] == "https://static.example.com/sitemap.xml"


def test_topic_archive_keeps_query_order_and_cursor_after_batch_read(monkeypatch):
    cursor = {"pk": "POST_TAG_COMBO#cache", "sk": "last"}
    client = SimpleNamespace(batch_get_item=lambda **kw: {
        "Responses": {"articles": [{"id": "older"}, {"id": "newer"}]}})
    table = SimpleNamespace(name="articles", meta=SimpleNamespace(client=client), query=lambda **kw: {
        "Items": [{"post_id": "newer"}, {"post_id": "older"}], "LastEvaluatedKey": cursor})
    monkeypatch.setattr(shared_utils, "get_dynamodb_table", lambda: table)
    monkeypatch.setattr(shared_utils, "article_from_dynamodb", lambda item: SimpleNamespace(id=item["id"], offset=None))

    articles = shared_utils.get_latest_articles_by_topics(ArticleQueryDTO(topics=["cache"]))

    assert [article.id for article in articles] == ["newer", "older"]
    assert shared_utils.decode_offset(articles[-1].offset) == cursor


def test_concurrent_web_renders_do_not_share_request_context(monkeypatch):
    env = Environment(loader=DictLoader({"page.html": "{{ request.path }}"}))
    monkeypatch.setattr(shared_utils, "jinja2_env", lambda: env)

    async def render(path):
        token = shared_utils.template_request.set(SimpleNamespace(path=path))
        try:
            await asyncio.sleep(0)
            return shared_utils.get_html_content("page.html")
        finally:
            shared_utils.template_request.reset(token)

    async def run():
        return await asyncio.gather(render("/articles"), render("/users"))

    assert asyncio.run(run()) == ["/articles", "/users"]
    assert "request" not in env.globals


def test_static_build_excludes_locally_generated_sitemap(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "generate_site_build.py"
    shutil.copyfile(project_root / "scripts/generate_site_build.py", script)
    static = tmp_path / "static"
    static.mkdir()
    (static / "sitemap.xml").write_text("http://web-lambda:5000/test-fixture")
    (static / "sitemap-1.xml").write_text("local sitemap shard")
    (static / "styles.css").write_text("body {}")

    subprocess.run([sys.executable, str(script)], check=True,
                   env={**os.environ, "STATIC_FILES_DIR": "static"}, capture_output=True)

    assert not list((tmp_path / ".site-build").glob("sitemap*.xml"))
    assert (tmp_path / ".site-build/styles.css").read_text() == "body {}"


@pytest.mark.parametrize("by_bytes", [False, True])
def test_sitemap_splits_at_url_and_byte_limits(monkeypatch, by_bytes):
    files = {}
    monkeypatch.setattr(sitemap_generation, "SITEMAP_MAX_URLS", 50_000 if by_bytes else 2)
    monkeypatch.setattr(sitemap_generation, "SITEMAP_MAX_BYTES", 900 if by_bytes else 50 * 1024 * 1024)
    monkeypatch.setattr(sitemap_generation, "save_public_file", lambda dto, **kw: files.setdefault(kw["filename"], dto.content) and kw["filename"])
    monkeypatch.setattr(sitemap_generation, "get_static_url", lambda req, filename, **kw: "https://static.example.com/" + filename)
    urls = [f'https://example.com/{i}/é"&<>' + "a" * 350 for i in range(5)]
    count, root_url, paths = sitemap_generation._save_sitemap(iter([(url, None) for url in urls] + [(urls[0], None)]), None)
    ns = {"s": sitemap_generation.SITEMAP_NAMESPACE}
    index = fromstring(files["sitemap.xml"])
    assert index.tag.endswith("sitemapindex")
    assert root_url == "https://static.example.com/sitemap.xml"
    found = []
    for node in index.findall("s:sitemap", ns):
        filename = node.findtext("s:loc", namespaces=ns).rsplit("/", 1)[1]
        content = files[filename]
        entries = fromstring(content).findall("s:url", ns)
        assert len(entries) <= sitemap_generation.SITEMAP_MAX_URLS
        assert len(content) <= sitemap_generation.SITEMAP_MAX_BYTES
        found.extend(entry.findtext("s:loc", namespaces=ns) for entry in entries)
    assert count == 5
    assert found == urls
    assert list(files)[-1] == "sitemap.xml"
    assert paths == ["/" + name for name in files]


def test_oversized_sitemap_entry_is_not_uploaded(monkeypatch):
    monkeypatch.setattr(sitemap_generation, "SITEMAP_MAX_BYTES", 200)
    uploads = []
    monkeypatch.setattr(sitemap_generation, "save_public_file", lambda *a, **kw: uploads.append(kw))
    with pytest.raises(ValueError, match="entry exceeds"):
        sitemap_generation._save_sitemap([("https://example.com/" + "a" * 300, None)], None)
    assert not uploads


@pytest.mark.parametrize("type_", ["latest", "popular"])
@pytest.mark.parametrize("empty_final_page", [False, True])
def test_category_topic_filter_fills_page_and_keeps_scanned_cursor(monkeypatch, type_, empty_final_page):
    query = ArticleQueryDTO(category="architecture", topics=["queues"], type=type_, limit=2)

    def key(identifier, rank):
        value = {"pk": "POST_TAG_COMBO#queues", "sk": f"POST#{rank}#{identifier}"}
        if type_ == "popular":
            value["tag_rating_sk"] = shared_utils.topic_rating_key(rank, identifier)
        return value

    keys = [key("first", 4), key("skip", 3), key("second", 2), key("next", 1)]
    pages = iter([
        {"Items": [{**keys[0], "post_id": "first"}], "LastEvaluatedKey": keys[0]},
        {"Items": [], "LastEvaluatedKey": keys[1]},
        {"Items": [] if empty_final_page else [{**keys[2], "post_id": "second"}, {**keys[3], "post_id": "next"}]},
    ])
    calls = []

    def fetch(**params):
        calls.append(params.get("ExclusiveStartKey"))
        return next(pages)

    def load(ids, *, cards_only):
        return [SimpleNamespace(id=i, topics=["queues"], category="architecture", status="published") for i in ids]

    monkeypatch.setattr(shared_utils, "get_dynamodb_table", lambda: SimpleNamespace(query=fetch))
    monkeypatch.setattr(shared_utils, "get_articles_by_ids", load)
    articles = shared_utils.get_articles(query)
    assert [article.id for article in articles] == (["first"] if empty_final_page else ["first", "second"])
    assert shared_utils.decode_offset(articles[-1].offset) == (None if empty_final_page else keys[2])
    assert calls == [None, keys[0], keys[1]]
    assert query.limit == 2 and query.offset is None


def test_topic_filters_share_a_sorted_unique_url(monkeypatch):
    monkeypatch.setattr(shared_utils, "get_url", lambda req, route, **kw: (route, kw))
    query = ArticleQueryDTO(topics=["queues", "cache", "queues", ""])
    assert query.topics == ["cache", "queues"]
    assert shared_utils.get_articles_url(None, topics=["queues", "cache", "queues"]) == shared_utils.get_articles_url(None, query=query)


def test_sitemap_consumes_article_and_profile_pages_with_real_fallback_dates(monkeypatch):
    article_cursor = shared_utils.encode_offset({"pk": "POST#first", "sk": "META", "post_status_pk": "POST#published", "created_at": 1})
    user_cursor = shared_utils.encode_offset({"pk": "USER#first", "sk": "META", "user_status_pk": "USER#active", "created_at": 1})
    saved = {}
    article_offsets, user_offsets = [], []
    def articles(query, *, cards_only):
        assert cards_only
        article_offsets.append(query.offset)
        return [SimpleNamespace(id="first" if query.offset is None else "second",
                                status="published", category="systems", topics=[],
                                updated_at=None, published_at=1_700_000_000_000,
                                created_at=1_600_000_000_000,
                                offset=article_cursor if query.offset is None else None)]
    def users(query):
        user_offsets.append(query.offset)
        return [SimpleNamespace(id="first" if query.offset is None else "second",
                                status="active", published_articles_count=3 if query.offset else 2,
                                updated_at=None, created_at=1_600_000_000_000,
                                offset=user_cursor if query.offset is None else None)]
    monkeypatch.setattr(sitemap_generation, "verify_authorization", lambda *a: None)
    monkeypatch.setattr(sitemap_generation, "get_url", lambda req, route, absolute, **kw: f"https://example.com/{route}")
    monkeypatch.setattr(sitemap_generation, "get_articles_url", lambda req, query, **kw: f"https://example.com/{query.type}/articles")
    monkeypatch.setattr(sitemap_generation, "get_users_url", lambda req, **kw: "https://example.com/users")
    monkeypatch.setattr(sitemap_generation, "get_article_url", lambda req, article, **kw: f"https://example.com/articles/{article.id}")
    monkeypatch.setattr(sitemap_generation, "get_user_url", lambda req, user, **kw: f"https://example.com/users/{user.id}")
    monkeypatch.setattr(sitemap_generation, "get_topics", lambda query: [])
    monkeypatch.setattr(sitemap_generation, "get_categories", lambda: [])
    monkeypatch.setattr(sitemap_generation, "get_latest_articles", articles)
    monkeypatch.setattr(sitemap_generation, "get_latest_users", users)
    monkeypatch.setattr(sitemap_generation, "save_public_file", lambda dto, **kw: saved.setdefault(kw["filename"], dto.content) and kw["filename"])
    monkeypatch.setattr(sitemap_generation, "get_static_url", lambda req, filename, **kw: "https://static.example.com/" + filename)
    monkeypatch.setattr(sitemap_generation, "is_prod", lambda: False)
    monkeypatch.setattr(sitemap_generation, "safe_execute", lambda *a: None)
    sitemap_generation.generate_sitemap(None, None)
    ns = {"s": sitemap_generation.SITEMAP_NAMESPACE}
    dates = {entry.findtext("s:loc", namespaces=ns): entry.findtext("s:lastmod", namespaces=ns)
             for entry in fromstring(saved["sitemap.xml"]).findall("s:url", ns)}
    assert article_offsets == [None, article_cursor]
    assert user_offsets == [None, user_cursor]
    assert dates["https://example.com/articles/second"] == "2023-11-14"
    assert "https://example.com/users/first" not in dates
    assert "https://example.com/latest/articles" not in dates
    assert dates["https://example.com/users/second"] == "2020-09-13"


@pytest.mark.parametrize("index_name", [None, "POSTS_BY_CATEGORY_STATUS_RATING"])
def test_query_validation_errors_are_not_reported_as_empty_results(monkeypatch, caplog, index_name):
    from botocore.exceptions import ClientError
    error = ClientError({"Error": {
        "Code": "ValidationException", "Message": "The provided starting key is invalid",
    }}, "Query")
    def query(**kwargs):
        raise error
    monkeypatch.setattr(shared_utils, "get_dynamodb_table", lambda: SimpleNamespace(query=query))
    with pytest.raises(ClientError) as caught:
        shared_utils.query_dynamodb_table(index_name=index_name)
    assert caught.value is error
    assert "The provided starting key is invalid" in caplog.text
    assert (index_name or "base table") in caplog.text


def test_topic_prefix_query_keeps_alphabetical_order_and_continuation(monkeypatch):
    from query_dtos import TopicQueryDTO
    cursor = {"pk": "POST_TAG#queues", "sk": "META", "tag_type_pk": "POST_TAG", "tag_name_sk": "queues"}
    calls = []
    def query(**kwargs):
        calls.append(kwargs)
        return {"Items": [{"tag_name_sk": "queues", "rating_sk": 1}], "LastEvaluatedKey": cursor}
    monkeypatch.setattr(shared_utils, "query_dynamodb_table", query)
    topics = shared_utils.get_topics_by_name(TopicQueryDTO(prefix="que", limit=1, offset=shared_utils.encode_offset(cursor)))
    assert calls[0]["scan_index_forward"] is True
    assert calls[0]["exclusive_start_key"] == cursor
    assert shared_utils.decode_offset(topics[-1].offset) == cursor


def test_topic_index_reads_only_names_and_keys_and_groups_by_display_name(monkeypatch):
    cursor = {"pk": "POST_TAG#a", "sk": "META", "tag_name_sk": "a", "tag_type_pk": "POST_TAG"}
    pages = iter([
        {"Items": [{"name": "Azure", "tag_name_sk": "a"}, {"name": "3D", "tag_name_sk": "3d"}],
         "LastEvaluatedKey": cursor},
        {"Items": [{"name": "api", "tag_name_sk": "old__api"}, {"tag_name_sk": "база"}]},
    ])
    requests = []

    def fetch(**kw):
        requests.append(kw)
        return next(pages)

    monkeypatch.setattr(web_utils, "query_dynamodb_table", fetch)
    groups = web_utils.get_topic_index()
    assert list(groups) == ["#", "A", "Б"]
    assert groups["A"] == [("api", "old__api"), ("Azure", "a")]
    assert groups["Б"] == [("база", "база")]
    assert [req["exclusive_start_key"] for req in requests] == [None, cursor]
    assert all(req["index_name"] == "TAGS_BY_TYPE_NAME" and req["projection_expr"] == "#name, tag_name_sk"
               and req["projection_names"] == {"#name": "name"} for req in requests)
