"""Regressions for stale category cursors and paginated navigation rendering."""
import os
import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from jinja2 import FileSystemLoader
from pyquery import PyQuery

project_root = Path(os.environ.get("PROJECT_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(project_root / "shared"))
from api_route_metadata import API_URL_ROUTES
from query_dtos import ArticleCommentQueryDTO, ArticleListingQueryDTO, ArticleQueryDTO, UserQueryDTO, TopicQueryDTO
from shared_utils import encode_offset, get_jinja2_env, get_url
sys.path.insert(0, str(project_root / "web-lambda"))
from account_metadata import get_account_deletion_status_page_metadata, get_bookmarks_page_metadata
from article_metadata import get_article_page_metadata, get_articles_page_metadata
from catalog_metadata import get_categories_page_metadata, get_topics_page_metadata
from page_metadata import get_index_page_metadata, get_policy_page_metadata
from query_dtos import CategoryQueryDTO
from user_metadata import get_user_page_metadata, get_users_page_metadata
from web import Application, Request, RequestValidationError, parse_dto
from web_route_metadata import WEB_URL_ROUTES


PRODUCTION_CURSOR = "eyJwayI6ICJQT1NUI2VhMWMwZmE3LTA3NWYtNDVlMi1hYTQ2LTRkZjQ1NDBjODg4NiIsICJyYXRpbmdfc2siOiAxMTc4ODA1MzI2NDIzNiwgInBvc3Rfc3RhdHVzX3BrIjogIlBPU1QjcHVibGlzaGVkIiwgInNrIjogIk1FVEEifQ=="


def test_production_popular_cursor_is_rejected_for_latest_topic_listing():
    with pytest.raises(RequestValidationError, match="offset"):
        parse_dto(ArticleListingQueryDTO, {"topics": ["web-protocols"], "offset": PRODUCTION_CURSOR})
    query = parse_dto(ArticleListingQueryDTO, {"topics": ["web-protocols"], "type": "popular",
                                              "offset": PRODUCTION_CURSOR})
    assert query.offset == PRODUCTION_CURSOR


@pytest.mark.parametrize("sort_order,sort_key", [("latest", "created_at"), ("popular", "rating_sk")])
def test_global_listing_cursor_matches_sort_and_status(sort_order, sort_key):
    offset = encode_offset({"pk": "POST#example", "sk": "META", "post_status_pk": "POST#published",
                            sort_key: 1782360470433})
    assert parse_dto(ArticleListingQueryDTO, {"type": sort_order, "offset": offset}).offset == offset
    for params in ({"type": "popular" if sort_order == "latest" else "latest"}, {"status": "unpublished"}):
        with pytest.raises(RequestValidationError, match="offset"):
            parse_dto(ArticleListingQueryDTO, {"type": sort_order, "offset": offset, **params})


def test_latest_topic_cursor_matches_topic_combination():
    offset = encode_offset({"pk": "POST_TAG_COMBO#http#web-protocols", "sk": "POST#1782360470433#example"})
    assert parse_dto(ArticleListingQueryDTO, {"topics": ["web-protocols", "http"], "offset": offset}).offset == offset
    for params in ({"topics": ["http"]}, {"topics": ["http", "web-protocols"], "type": "popular"}, {}):
        with pytest.raises(RequestValidationError, match="offset"):
            parse_dto(ArticleListingQueryDTO, {"offset": offset, **params})


@pytest.mark.parametrize("offset", ["invalid", encode_offset(["unexpected"]), encode_offset({"pk": "POST#1"})])
def test_invalid_listing_cursor_is_a_request_validation_error(offset):
    with pytest.raises(RequestValidationError, match="offset"):
        parse_dto(ArticleListingQueryDTO, {"offset": offset})


def test_user_article_cursor_remains_accepted_by_profile_query():
    offset = encode_offset({"pk": "POST#example", "sk": "META", "post_user_status_pk": "POST#user#published",
                            "created_at": 1782360470433})
    assert parse_dto(ArticleQueryDTO, {"offset": offset}).offset == offset


class Elements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.topics = {}
        self.feed(html)

    def handle_starttag(self, topic, attrs):
        self.topics.setdefault(topic, []).append(dict(attrs))


def cursor(sort_key="created_at", category="cloud-infrastructure", status="published"):
    return encode_offset({"post_category_status_pk": f"POST#{category}#{status}", "sk": "META",
                          "pk": "POST#92ae4775-5c4e-451d-b713-b4fc3c0462b0", sort_key: 1782360470433})


@pytest.mark.parametrize("sort_order,sort_key", [("latest", "created_at"), ("popular", "rating_sk")])
def test_matching_category_cursor_is_accepted(sort_order, sort_key):
    query = parse_dto(ArticleQueryDTO, {"category": "cloud-infrastructure", "type": sort_order,
                                       "offset": cursor(sort_key)})
    assert query.offset == cursor(sort_key)


@pytest.mark.parametrize("offset", [cursor(), cursor("rating_sk", "other"),
                                     cursor("rating_sk", status="unpublished"),
                                     "invalid", encode_offset(["unexpected"]), encode_offset({"pk": "POST#1"})])
def test_stale_or_invalid_category_cursors_are_request_validation_errors(offset):
    with pytest.raises(RequestValidationError, match="offset"):
        parse_dto(ArticleQueryDTO, {"category": "cloud-infrastructure", "type": "popular", "offset": offset})


@pytest.fixture
def render():
    app = Application()
    for name, path in (WEB_URL_ROUTES | API_URL_ROUTES).items():
        app.add_url_route(path, name)
    request = Request({"type": "http", "method": "GET", "path": "/articles", "root_path": "",
                       "query_string": b"", "scheme": "https", "server": ("example.com", 443),
                       "headers": [], "app": app})
    env = get_jinja2_env()
    env.loader = FileSystemLoader([str(project_root / "web-lambda/templates"),
                                  str(project_root / "shared/templates")])

    def render_template(template, metadata_only=False, **data):
        page = env.from_string('{% extends "' + template + '" %}{% block content %}{% endblock %}') \
            if metadata_only else env.get_template(template)
        return page.render(request=request, cur_user=None, **data)
    return render_template


@pytest.mark.parametrize("template,metadata,data", [
    ("articles.html", lambda d: get_articles_page_metadata(d["article_query"], d["articles"]),
     {"article_query": ArticleQueryDTO(category="cloud-infrastructure", offset=cursor()),
      "articles": [], "topic": None, "category": None,
      "article_query_topic_names": [], "article_query_topic_items": []}),
    ("users.html", lambda d: get_users_page_metadata(d["user_query"], d["users"]),
     {"user_query": UserQueryDTO(offset=encode_offset({
         "pk": "USER#example", "sk": "META", "user_status_pk": "USER#active", "created_at": 1,
     })), "users": []}),
    ("topics.html", lambda d: get_topics_page_metadata(d["topics_query"], d["topics"]),
     {"topics_query": TopicQueryDTO(offset=encode_offset({
         "pk": "POST_TAG#example", "sk": "META", "tag_type_pk": "POST_TAG", "created_at": 1,
     })), "topics": []}),
])
def test_sort_links_restart_pagination(render, template, metadata, data):
    html = render(template, page_metadata=metadata(data), **data)
    if template == "topics.html":
        links = PyQuery(html)("#topic-sort a")
        assert links.filter('[href="/topics-a-z"]').text() == "A–Z"
        sort_links = [link.attrib for link in links if link.attrib["href"] != "/topics-a-z"]
    elif template == "articles.html":
        sort_links = [link.attrib for link in PyQuery(html)('[aria-label="Sort articles"] a')]
    else:
        sort_links = [link.attrib for link in PyQuery(html)('[aria-label="Sort users"] a')]
    assert len(sort_links) == 2
    for link in sort_links:
        params = parse_qs(urlsplit(link["href"]).query)
        assert "offset" not in params
        if template == "articles.html":
            assert params["category"] == ["cloud-infrastructure"]


@pytest.mark.parametrize("status", ["published", "unpublished"])
def test_article_breadcrumbs_preserve_filter_hierarchy(render, status):
    query = ArticleQueryDTO(type="popular", category="cloud-infrastructure",
                            topics=["aws", "networking"], status=status)
    category = SimpleNamespace(name="Cloud Infrastructure", slug=query.category, description="Cloud guides",
                               image_filename=None)
    names = ["AWS", "Networking"]
    doc = PyQuery(render(
        "articles.html", article_query=query, articles=[], topic=None, category=category,
        page_metadata=get_articles_page_metadata(query, [], category=category, topic_names=names),
        article_query_topic_names=names, article_query_topic_items=[],
    ))
    schema = json.loads(doc('script[type="application/ld+json"]').text())
    crumbs = schema["breadcrumb"]["itemListElement"]
    assert [item["position"] for item in crumbs] == list(range(1, len(crumbs) + 1))
    for crumb in crumbs[3:]:
        params = parse_qs(urlsplit(crumb["item"]).query)
        assert params["category"] == [query.category]
        assert urlsplit(crumb["item"]).path.startswith("/popular/")
        assert "offset" not in params
    for link in doc(".breadcrumb a").items():
        label = link.text()
        if label in {"Cloud Infrastructure", "AWS", "Networking"}:
            assert parse_qs(urlsplit(link.attr("href")).query)["category"] == [query.category]
            assert urlsplit(link.attr("href")).path.startswith("/popular/")
    if status != "published":
        final_url = urlsplit(crumbs[-1]["item"])
        assert parse_qs(final_url.query)["status"] == [status]
        assert final_url.path == "/popular/aws/networking/articles"

    visible_labels = [item.text() for item in doc(".breadcrumb li").items()]
    assert visible_labels == [item["name"] for item in crumbs]
    assert "AWS" in doc("h1").text()
    assert "AWS" in doc("head title").text()


def test_article_breadcrumbs_keep_duplicate_display_names(render):
    query = ArticleQueryDTO(topics=["articles"])
    doc = PyQuery(render(
        "articles.html", article_query=query, articles=[], topic=None,
        page_metadata=get_articles_page_metadata(query, [], topic_names=["Articles"]),
        category=None, article_query_topic_names=["Articles"], article_query_topic_items=[],
    ))
    assert [item.text() for item in doc(".breadcrumb li").items()] == ["Home", "Articles", "Articles"]


@pytest.mark.parametrize("template,query_name,query_type,metadata,extra", [
    ("articles.html", "article_query", ArticleQueryDTO, lambda q, d: get_articles_page_metadata(q, d["articles"]),
     {"articles": [SimpleNamespace(id="example", title="Example", slug="example", user_slug="author",
                                   topics=[], status="published", created_at=1782360470433,
                                   offset=None, rating=0, comments_count=0)] * 3,
      "topic": None, "category": None, "article_query_topic_names": [], "article_query_topic_items": []}),
    ("users.html", "user_query", UserQueryDTO, lambda q, d: get_users_page_metadata(q, d["users"]),
     {"users": [SimpleNamespace(id="example", username="example", name="Example")]}),
    ("topics.html", "topics_query", TopicQueryDTO, lambda q, d: get_topics_page_metadata(q, d["topics"]),
     {"topics": [SimpleNamespace(slug="example", name="Example")]}),
    ("user.html", "article_query", ArticleQueryDTO, lambda q, d: get_user_page_metadata(d["user"], q),
     {"user": SimpleNamespace(id="author", username="author", name="Author", status="active",
                              published_articles_count=3, headline="", about="", avatar_filename=None, website=None, github_username=None)}),
])
def test_cursor_listing_pages_are_not_indexable(render, template, query_name, query_type, metadata, extra):
    # Render the real metadata without requiring full models for the page body.
    for offset, expected in ((None, "index, follow"), ("continuation", "noindex, follow")):
        if offset:
            if query_type is UserQueryDTO:
                offset = encode_offset({"pk": "USER#example", "sk": "META", "user_status_pk": "USER#active", "created_at": 1})
            elif query_type is TopicQueryDTO:
                offset = encode_offset({"pk": "POST_TAG#example", "sk": "META", "tag_type_pk": "POST_TAG", "created_at": 1})
            else:
                partition = {"post_user_status_pk": "POST#author#published"} if template == "user.html" else {"post_status_pk": "POST#published"}
                offset = encode_offset({"pk": "POST#example", "sk": "META", "created_at": 1, **partition})
        query = query_type(offset=offset)
        html = render(template, metadata_only=True, page_metadata=metadata(query, extra), **{query_name: query, **extra})
        robots = [meta["content"] for meta in Elements(html).topics["meta"] if meta.get("name") == "robots"]
        assert robots == [expected]


def render_categories(render, categories, **config):
    return render("categories.html", categories=categories,
                  page_metadata=get_categories_page_metadata(CategoryQueryDTO(), categories), **config)


def test_analytics_requires_an_enabled_production_page(render):
    config = {"app_stage": "prod", "google_analytics_id": "G-EXAMPLE"}
    html = render_categories(render, [], **config)
    page = PyQuery(html)
    assert page("#analytics-settings").text() == "Cookie preferences"
    assert page("#cookie-alert #cookie-ga")
    assert not page("#cookie-clarity, #cookie-ads, #reject-advertising")
    assert not PyQuery(html)('script[src*="googletagmanager"]')
    for page in (render("layout.html", **config),
                 render_categories(render, [], app_stage="dev", google_analytics_id="G-EXAMPLE"),
                 render_categories(render, [], app_stage="prod", google_analytics_id="")):
        assert "googletagmanager.com" not in page
        assert "analytics-settings" not in page


def test_page_integrations_follow_public_content_and_publisher_settings(render):
    config = dict(app_stage="prod", google_analytics_id="G-EXAMPLE", clarity_project_id="example",
                  google_adsense_id="ca-pub-1234567890123456", google_adsense_horizontal_slot_id="1234567890")
    category = SimpleNamespace(name="Systems", slug="systems", description="Description",
                               published_articles_count=1, image_filename=None)
    page = PyQuery(render_categories(render, [category], **config))
    assert len(page('ins[data-ad-slot="1234567890"][hidden]')) == 1
    assert page('body[data-clarity-mask="true"]')
    banner = page("#cookie-alert").text()
    assert "We measure visits by default using analytics cookies." in banner
    assert "Masked session recordings and heatmaps are on by default." in banner
    assert "Google Analytics" not in banner and "Microsoft Clarity" not in banner
    assert page("#cookie-ga") and page("#cookie-clarity") and page("#cookie-ads")
    assert page("#reject-advertising") and page("#customize-cookies")
    assert not page('meta[name="google-adsense-account"]')
    assert not PyQuery(render_categories(render, [], **config))("ins[data-ad-slot]")
    assert not PyQuery(render("fragments/categories.html", categories=[category], **config))("ins[data-ad-slot]")
    for html in (render("articles.html", metadata_only=True, article_query=ArticleQueryDTO(status="unpublished"),
                        page_metadata=get_articles_page_metadata(ArticleQueryDTO(status="unpublished"), []),
                        articles=[], category=None, article_query_topic_names=[], article_query_topic_items=[], **config),
                 render("bookmarks.html", page_metadata=get_bookmarks_page_metadata(), metadata_only=True, **config),
                 render("account-deletion-status.html", page_metadata=get_account_deletion_status_page_metadata(), metadata_only=True, **config)):
        assert "clarity.ms/tag/" not in html and "googletagmanager.com" not in html
        assert "adsbygoogle" not in html

    policy = render("policy.html", page_metadata=get_policy_page_metadata(), **config)
    assert "analyticsConsent" in policy and "advertisingConsent" in policy
    assert "Global Privacy Control" in policy
    ads_only = dict(config, google_analytics_id=None, clarity_project_id=None)
    page = PyQuery(render_categories(render, [category], **ads_only))
    assert page("#analytics-settings") and page("#cookie-ads")
    assert not page("#cookie-ga, #cookie-clarity")
    assert not PyQuery(render_categories(render, [], **ads_only))("#cookie-alert")

    config["google_adsense_horizontal_slot_id"] = None
    home = PyQuery(render("index.html", page_metadata=get_index_page_metadata(), metadata_only=True, popular_articles=[], **config))
    assert home('meta[name="google-adsense-account"]').attr("content") == config["google_adsense_id"]
    policy = render("policy.html", page_metadata=get_policy_page_metadata(), **config)
    assert "Google AdSense" in policy and "Microsoft Clarity" in policy
    assert "advertisingConsent" not in policy
    assert "clarity.ms/tag/" not in policy and "googletagmanager.com" not in policy and "adsbygoogle" not in policy
    config["google_adsense_id"] = "ca-pub-123"
    assert "google-adsense-account" not in render("index.html", page_metadata=get_index_page_metadata(), metadata_only=True, popular_articles=[], **config)


@pytest.mark.parametrize("content,highlight", [
    ("<p>Plain text</p>", False),
    ('<pre class="language-python">print(1)</pre>', True),
    ('<code class="lang-js">true</code>', True),
])
def test_article_highlighting_assets(render, content, highlight):
    article = SimpleNamespace(id="example", user_slug=None, title="An Article", topics=[], image_filename=None,
                              created_at=1000, updated_at=1000, published_at=1000, status="published",
                              content=content, comments_count=0, is_premium=False, preview="Example")
    author = SimpleNamespace(id="author", username=None, name="An Author", website=None)
    html = render("article.html", page_metadata=get_article_page_metadata(article), metadata_only=True, article=article, author=author, category=None, comments=[])
    assert ("prism-core.min.js" in html) == highlight
    assert ("prism.css" in html) == highlight


def test_category_covers_have_safe_standalone_and_listing_loading(render):
    categories = [SimpleNamespace(name=f"Category {i}", slug=f"category-{i}", description="Description",
                                  published_articles_count=0, image_filename=f"category-{i}_1200x800.jpg")
                  for i in range(3)]
    doc = PyQuery(render_categories(render, categories))
    images = [dict(image.attrib) for image in doc("main img")]
    assert [image["loading"] for image in images] == ["eager", "lazy", "lazy"]
    assert images[0]["fetchpriority"] == "high"
    preloads = doc('#categories link[rel="preload"][as="image"]')
    assert [link.attrib["media"] for link in preloads] == ["(min-width: 992px)"] * 2
    assert all(image["decoding"] == "async" for image in images)
    standalone = Elements(render("fragments/category.html", category=categories[0])).topics["img"]
    assert standalone[0]["loading"] == "lazy"


def test_default_layout_needs_no_site_artwork(render):
    defaults = json.loads((project_root / "shared/data.default.json").read_text())
    doc = PyQuery(render("layout.html", site_name="Example Site", **defaults))
    assert doc("header .navbar-brand").text() == "Example Site"
    assert not doc("header .navbar-brand img")
    assert not doc('link[rel*="icon"], link[rel="manifest"]')
    assert not doc('meta[property="og:image"], meta[name="twitter:image"]')


@pytest.mark.parametrize(("cover", "category_cover", "expected"), [
    ("article_640x320.webp", "category_640x640.webp", "article_640x320.webp"),
    (None, "category_640x640.webp", "category_640x640.webp"),
    (None, None, "site_1200x630.png?_=test1"),
])
def test_article_social_cover_follows_the_fallback_order(render, cover, category_cover, expected):
    article = SimpleNamespace(id="example", user_slug=None, title="An Article", topics=[], image_filename=cover,
                              created_at=1000, updated_at=1000, published_at=1000, status="published",
                              content="<p>Example</p>", comments_count=0, is_premium=False, preview="Example")
    author = SimpleNamespace(id="author", username=None, name="An Author", website=None)
    category = SimpleNamespace(name="Systems", image_filename=category_cover)
    doc = PyQuery(render("article.html", page_metadata=get_article_page_metadata(article), metadata_only=True, article=article, author=author,
                         category=category, comments=[], site_img_filename="site_1200x630.png",
                         site_branding={"version": "test1"}))
    assert doc('meta[property="og:image"]').attr("content").endswith("/" + expected)
    assert doc('meta[name="twitter:image"]').attr("content").endswith("/" + expected)
    if cover is None and category_cover:
        assert doc('meta[property="og:image:alt"]').attr("content") == "Category cover for Systems"


@pytest.mark.parametrize("extension", ["avif", "webp"])
def test_responsive_webp_variants(render, extension):
    filename = f"example_1280x800.{extension}"
    elements = Elements(render("fragments/image.html", filename=filename, alt="Example",
                               image_preloads=[("(min-width: 576px)", False)]))
    source = elements.topics["source"][0]
    assert source["type"] == "image/webp"
    assert "example_640x400.webp" in source["srcset"]
    assert elements.topics["img"][0]["src"].endswith(filename)
    preload = elements.topics["link"][0]
    assert preload["media"] == "(min-width: 576px)"
    assert preload["imagesrcset"] == source["srcset"]


@pytest.mark.parametrize("dto_type", [ArticleQueryDTO, UserQueryDTO, TopicQueryDTO, ArticleCommentQueryDTO])
@pytest.mark.parametrize("offset", ["756028461", "invalid", encode_offset({"unexpected": "value"}), encode_offset(["wrong"]), encode_offset({"pk": "POST#example", "sk": "META", "created_at": float("nan")})])
def test_collection_query_rejects_malformed_cursor_before_database_access(dto_type, offset):
    with pytest.raises(RequestValidationError, match="offset"):
        parse_dto(dto_type, {"offset": offset})


def test_load_more_partial_never_renders_pagination_anchors(render):
    doc = PyQuery(render("fragments/load-more-button.html", offset="opaque", limit=1,
                         url="/articles-fragment", container="#articles",
                         next_page_url="/articles?offset=opaque", first_page_url="/articles"))
    assert not doc("a")
    assert doc("button.btn-load-more").attr("data-offset") == "opaque"


@pytest.mark.parametrize("prefix,expected", [(" System  Design ", "system-design"), (" Caching ", "caching"),
                                             (" Системний Дизайн ", "системний-дизайн")])
def test_topic_prefix_is_normalized_before_cursor_validation(prefix, expected):
    offset = encode_offset({"pk": "POST_TAG#example", "sk": "META", "tag_type_pk": "POST_TAG",
                            "tag_name_sk": expected + "-example"})
    query = parse_dto(TopicQueryDTO, {"prefix": prefix, "offset": offset})
    assert query.prefix == expected
    assert query.offset == offset


@pytest.mark.parametrize("prefix", ["", "   ", "x" * 41])
def test_topic_prefix_rejects_empty_or_overlong_search(prefix):
    with pytest.raises(RequestValidationError, match="prefix"):
        parse_dto(TopicQueryDTO, {"prefix": prefix})


@pytest.mark.parametrize("has_results", [False, True])
def test_topic_search_form_and_results_preserve_pagination(render, has_results):
    query = TopicQueryDTO(prefix=" System Design ", type="popular", limit=2)
    offset = encode_offset({"pk": "POST_TAG#example", "sk": "META", "tag_type_pk": "POST_TAG",
                            "tag_name_sk": "system-design-example"})
    topic = SimpleNamespace(name="System Design", slug="system-design", image_filename=None,
                          description="Engineering concepts", articles_count=0, offset=offset)
    topics = [topic] if has_results else []
    doc = PyQuery(render("topics.html", topics_query=query, topics=topics,
                         page_metadata=get_topics_page_metadata(query, topics)))
    form = doc('form[aria-label="Filter topics"]')
    assert form.attr("action") == "/topics"
    assert form.attr("method") == "get"
    assert form.attr("data-url").endswith("/topics-fragment")
    assert form('label[for="topic-prefix"]').text() == "Filter by prefix:"
    assert form('input[name="prefix"]').val() == "system-design"
    assert form('input[name="limit"]').val() == "2"
    assert not form('input[name="offset"]')
    assert form('noscript button[type="submit"]')
    assert doc("main h1").text() == "Search Topics"
    assert doc('meta[name="robots"]').attr("content") == "noindex, follow"
    assert doc("#topics")
    assert doc("#topic-pagination")
    assert form("#topic-filter-count").text().strip() == "(1)"
    assert form("#topic-filter-fields").has_class("show")
    reset = urlsplit(form("#topic-filter-reset").attr("href"))
    assert parse_qs(reset.query) == {"type": ["popular"], "limit": ["2"]}
    assert doc("#topic-empty h2").text() == "No topics found"
    assert "No topics match this prefix" in doc("#topic-empty").text()
    assert ("d-none" in (doc("#topic-empty").attr("class") or "")) == has_results
    button = doc("#topic-pagination button.btn-load-more")
    assert bool(button) == has_results
    if has_results:
        params = parse_qs(urlsplit(button.attr("data-url")).query)
        assert params["prefix"] == ["system-design"]
        assert params["type"] == ["popular"]
        assert button.attr("data-offset") == offset


def test_named_routes_are_local_to_each_app_and_prefer_handlers():
    app = Application()
    app.add_url_route('/metadata/{slug}', 'example')
    request = Request({'type': 'http', 'app': app})
    assert get_url(request, 'example', slug='{slug}') == '/metadata/{slug}'

    @app.get('/items/{slug}', name='example')
    async def example():
        return 'example'

    assert get_url(request, 'example', slug='café photo', tags=['one', 'two'], active=False) == (
        '/items/caf%C3%A9%20photo?tags=one&tags=two&active=0'
    )
    app.add_url_route('/more', 'more')
    assert get_url(request, 'more') == '/more'
    other = Application()
    other.add_url_route('/other', 'example')
    assert get_url(Request({'type': 'http', 'app': other}), 'example') == '/other'
    with pytest.raises(LookupError, match='Unknown route'):
        get_url(request, 'unknown')


def test_mounted_handlers_preserve_root_path_without_prefixing_metadata():
    app = Application()

    @app.get('/items', name='items')
    async def items():
        return 'items'

    app.add_url_route('/external', 'external')
    request = Request({'type': 'http', 'app': app, 'root_path': '/catalog', 'path': '/catalog/items',
                       'scheme': 'https', 'server': ('example.com', 443), 'headers': [], 'query_string': b''})
    assert get_url(request, 'items') == '/catalog/items'
    assert get_url(request, 'external') == '/external'


@pytest.mark.parametrize('count,order', [(0, 'popular'), (3, 'latest'), (39, 'latest'), (40, 'latest'), (41, 'popular')])
def test_archive_canonical_preserves_scope_and_page_boundaries(render, count, order):
    from web_utils import listing_canonical_order

    query = ArticleListingQueryDTO(type='popular', topics=['networking'], category='cloud')
    cards = [SimpleNamespace(offset=None) for _ in range(min(count, query.limit))]
    if count > query.limit:
        cards[-1].offset = 'another-page'
    assert listing_canonical_order(query, cards) == order
    doc = PyQuery(render('articles.html', article_query=query, articles=[], topic=None, category=None,
                         canonical_order=order, page_metadata=get_articles_page_metadata(query, cards),
                         article_query_topic_names=['Networking'], article_query_topic_items=[]))
    canonical = urlsplit(doc('link[rel="canonical"]').attr('href'))
    assert canonical.path == ('/popular' if order == 'popular' else '') + '/networking/articles'
    assert parse_qs(canonical.query) == {'category': ['cloud']}


def test_popular_archive_lookahead_preserves_partial_or_private_pages(monkeypatch):
    import web_utils

    page = [SimpleNamespace(offset=cursor('rating_sk'))]
    query = ArticleListingQueryDTO(type='popular', category='cloud-infrastructure', limit=1)
    monkeypatch.setattr(web_utils, 'get_articles', lambda query, **kwargs: [object()])
    assert web_utils.listing_canonical_order(query, page) == 'popular'
    monkeypatch.setattr(web_utils, 'get_articles', lambda query, **kwargs: [])
    assert web_utils.listing_canonical_order(query, page) == 'latest'
    query.status = 'unpublished'
    assert web_utils.listing_canonical_order(query, page) == 'popular'
