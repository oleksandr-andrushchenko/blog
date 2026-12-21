import asyncio
import re
from urllib.parse import urlencode

from thread_utils import to_thread
from topic_compat import legacy_topic_location

from app_config import (
    get_allowed_origins, get_config, get_indexnow_key, get_static_base_url, get_static_files_dir, is_prod,
)
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import PlainTextResponse
from starlette.routing import Match

from notifications import get_access_log, get_request_log_context
from account_metadata import (
    get_account_deletion_page_metadata, get_account_deletion_status_page_metadata, get_auth_complete_page_metadata,
    get_bookmarks_page_metadata, get_direct_conversation_page_metadata, get_direct_messages_page_metadata,
    get_email_auth_page_metadata, get_login_page_metadata, get_notification_center_page_metadata,
)
from article_metadata import (
    get_article_page_metadata, get_articles_page_metadata, get_edit_article_page_metadata, get_new_article_page_metadata,
)
from catalog_metadata import (
    get_categories_page_metadata, get_category_page_metadata, get_edit_category_page_metadata,
    get_edit_topic_page_metadata, get_topic_page_metadata, get_topics_page_metadata,
)
from page_metadata import (
    get_contacts_page_metadata, get_earn_page_metadata, get_index_page_metadata, get_policy_page_metadata,
    get_rules_page_metadata, get_terms_page_metadata, get_utils_page_metadata,
)
from user_metadata import get_edit_user_page_metadata, get_user_page_metadata, get_users_page_metadata
from bookmarks import bookmark_states, list_bookmarks
from related_articles import get_related_articles
from shared_deps import (
    get_opt_cur_user,
    validate_collection_offset,
    OptCurUserDep,
    CurUserDep,
    ArticleQueryDep,
    ArticleListingQueryDep,
    ArticleDep,
    UserQueryDep,
    UserDep,
    TopicDep,
    TopicQueryDep,
    CategoryDep,
    CategoryQueryDep,
)
from shared_utils import (
    get_html_content, template_request, get_catalog_article_page, topic_listing_index_ready,
    find_user, get_other_author_articles, find_category, find_topic,
    get_article_comments, get_latest_articles, get_popular_articles,
    find_article, find_article_by_slug_follow_redirects, find_user_by_username_follow_redirects,
    get_popular_topics, get_popular_users, get_users, get_url, get_article_url, get_user_url,
    get_user_topic_subscription_for_topics, get_user_topic_subscriptions, find_article_impression, find_user_impression,
    InvalidTokenError, InvalidCodeError, CodeExchangeFailedError, NotAuthorizedError, NotAuthenticatedError,
    ArticleByOldSlugRequestedError, TopicByOldSlugRequestedError, UserByOldSlugRequestedError, UserBannedError,
    Permission, verify_authorization, logger, jinja2_env,
    get_articles, get_articles_url, get_latest_articles_by_user, get_categories, get_static_url, get_topics,
)
from web import (
    Application,
    Request,
    HTTPException,
    HTMLResponse,
    RedirectResponse,
    RequestValidationError,
    CORSMiddleware,
    FileResponse,
)
from web import TrailingSlashMiddleware
from web_deps import (
    UserBySlugDep,
    UserQueryBySlugsDep,
    ArticleBySlugsDep,
    ArticleQueryBySlugsDep,
    get_error_response,
)
from web_utils import (
    drop_token_cookie, find_redirect, redirect_creator_link, redirect_with_query, get_redirect_url,
    optional_site_statistics, listing_indexing_sample_count, get_topics_by_slugs, get_related_topics,
    get_related_categories, get_latest_article_comments, get_user_activities,
)
from creator_integrations import creator_integration_links
from site_socials import website_social_links
from query_dtos import ArticleCommentQueryDTO, ArticleQueryDTO, ArticleStatus, TopicQueryDTO, UserQueryDTO, UserStatus

jinja2_env().globals.update(creator_integration_links=creator_integration_links, contact_socials=website_social_links())

PRIVATE_PAGE_ROUTES = {
    "bookmarks", "new-article", "edit-article", "edit-topic", "edit-category", "edit-user",
    "auth-complete", "utils", "notification-center", "direct-messages", "direct-conversation",
}


async def restrict_banned_session(request: Request, route_name: str):
    if not request.cookies.get("token"):
        return
    cur_user = await to_thread(get_opt_cur_user, request)
    if cur_user and cur_user.status == UserStatus.BANNED and (
            route_name in PRIVATE_PAGE_ROUTES or
            request.method not in {"GET", "HEAD"} and route_name not in {"user-support-link", "article-support-link"}):
        raise HTTPException(403, "This account is banned")


app = Application(request_policy=restrict_banned_session)
app.add_middleware(TrailingSlashMiddleware)


@app.get("/ads.txt", name="web-ads")
async def ads_txt():
    account = str(get_config().get("google_adsense_id") or "").strip()
    if not is_prod() or not re.fullmatch(r"ca-pub-[0-9]{16}", account):
        return PlainTextResponse("", status_code=404)
    return PlainTextResponse(f"google.com, {account.removeprefix('ca-')}, DIRECT, f08c47fec0942fa0\n")


@app.get("/robots.txt", name="web-robots")
async def robots_txt(request: Request):
    return PlainTextResponse(
        "User-agent: *\n"
        "Content-Signal: search=yes, ai-input=yes, ai-train=no\n"
        "Allow: /\n"
        "Disallow: /login\n"
        "Disallow: /logout\n"
        f"Sitemap: {get_static_url(request, 'sitemap.xml')}\n"
    )


@app.get("/sitemap.xml", name="web-sitemap")
async def sitemap_xml(request: Request):
    return RedirectResponse(
        url=get_static_url(request, "sitemap.xml"),
        status_code=301,
    )


indexnow_key = get_indexnow_key()
if indexnow_key:
    @app.get(f"/{indexnow_key}.txt", name="indexnow-key")
    async def indexnow_key_file():
        return PlainTextResponse(indexnow_key)


@app.get("/favicon.ico", name="web-favicon")
async def favicon_ico(request: Request):
    return RedirectResponse(
        url=get_static_url(request, "favicon.ico"),
        status_code=301,
    )


from api_route_metadata import API_URL_ROUTES
from web_route_metadata import WEB_AUTH_URL_ROUTES, WEB_URL_ROUTES

app.add_url_route(WEB_URL_ROUTES["static-file"], "static-file")


# Keep auth handoffs, private messages and editing forms outside compression.
PUBLIC_HTML_ROUTES = {
    "index", "articles", "articles-by-slugs", "article", "article-by-slugs",
    "categories", "category", "topics", "topic",
    "users", "users-by-slugs", "user", "user-by-slug", "contacts", "policy", "rules", "terms",
    "account-deletion", "earn",
}


class PublicPageGZip(GZipMiddleware):
    async def __call__(self, scope, receive, send):
        # Starlette's substring check also matches an explicit gzip;q=0 refusal.
        request = Request(scope)
        encoding = request.headers.get("accept-encoding", "")
        if "token" in request.cookies or re.search(r"(?:^|,)\s*gzip\s*;\s*q\s*=\s*0(?:\.0*)?\s*(?:,|$)", encoding, re.I):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


def route(method, name, **kwargs):
    if method == "get" and name in PUBLIC_HTML_ROUTES:
        kwargs["middleware"] = [Middleware(PublicPageGZip, minimum_size=1024, compresslevel=5)]
    return getattr(app, method)(WEB_URL_ROUTES[name], name=name, **kwargs)


# Templates link to API endpoints, but this Lambda does not import or
# register API handlers. Keep only their URL shape/name as metadata.
for _name, _path in API_URL_ROUTES.items():
    app.add_url_route(_path, _name)

if not is_prod():
    import os


    @app.middleware("http")
    async def serve_static(request: Request, call_next):
        path = request.url.path.lstrip("/")
        if "." in path and path not in {"ads.txt", f"{indexnow_key}.txt"}:
            static_dir = get_static_files_dir()
            file_path = os.path.join(static_dir, path)
            if os.path.isfile(file_path):
                return FileResponse(file_path)
        return await call_next(request)


@app.middleware("http")
async def redirect_legacy_static_files(request: Request, call_next):
    path = request.url.path
    static_base_url = get_static_base_url()
    if (
            static_base_url
            and request.method in {"GET", "HEAD"}
            and "." in path
            and path not in {"/robots.txt", "/ads.txt"}
            and path != f"/{indexnow_key}.txt"
    ):
        url = f"{static_base_url.rstrip('/')}{path}"
        return redirect_with_query(url, request.url.query)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def redirect_legacy_web_endpoints(request: Request, call_next):
    if location := legacy_topic_location(request):
        return RedirectResponse(url=location, status_code=308)
    path = request.url.path
    if "/posts-fragment" in path:
        return redirect_with_query(path.replace("/posts-fragment", "/articles-fragment", 1), request.url.query)

    if request.method in {"GET", "HEAD"} and not any(
            candidate_route.matches(request.scope)[0] == Match.FULL for candidate_route in app.routes):
        slugs = [part for part in path.split("/") if part]
        url = None
        if len(slugs) == 1:
            legacy_user = await to_thread(find_user_by_username_follow_redirects, slugs[0])
            if legacy_user:
                url = get_user_url(request, legacy_user)
        elif len(slugs) == 2 or (len(slugs) == 3 and slugs[1] in ("posts", slugs[0])):
            lookup = find_article if len(slugs) == 3 and slugs[1] == "posts" else find_article_by_slug_follow_redirects
            legacy_user, legacy_article = await asyncio.gather(
                to_thread(find_user_by_username_follow_redirects, slugs[0]),
                to_thread(lookup, slugs[-1]),
            )
            if legacy_user and legacy_article and legacy_article.user_slug == legacy_user.username:
                url = get_article_url(request, legacy_article)
        if url:
            return redirect_with_query(url, request.url.query)
    return await call_next(request)


@app.middleware("http")
async def inject_template_global_vars(request: Request, call_next):
    token = template_request.set(request)
    try:
        return await call_next(request)
    finally:
        template_request.reset(token)


@app.middleware("http")
async def redirect_web_pagination(request: Request, call_next):
    if request.method in {"GET", "HEAD"} and "offset" in request.query_params:
        query = urlencode([(key, value) for key, value in request.query_params.multi_items() if key != "offset"])
        return RedirectResponse(str(request.url.replace(query=query)), status_code=308)
    return await call_next(request)


@app.middleware("http")
async def add_private_page_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path.rstrip("/")
    cur_user = getattr(request.state, "cur_user", None)
    banned = cur_user and cur_user.status == UserStatus.BANNED
    route_name = request.scope.get("route_name")
    section = path.removeprefix("/").partition("/")[0]
    private_page = route_name in PRIVATE_PAGE_ROUTES or section in {"messages", "notifications", "bookmarks"}
    if path in WEB_AUTH_URL_ROUTES.values():
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Robots-Tag": "noindex, nofollow"})
    elif banned or private_page:
        response.headers.update({"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})
    elif cur_user or path.startswith(("/auth/actions", "/auth/welcome")) or path == "/presence":
        if "no-store" not in response.headers.get("Cache-Control", "").lower():
            response.headers["Cache-Control"] = "private, no-store"

    if route_name in PUBLIC_HTML_ROUTES or banned:
        vary = {value.strip().lower() for value in response.headers.get("Vary", "").split(",")}
        for header in ("Cookie", "Accept-Encoding"):
            if header.lower() not in vary:
                response.headers.add_vary_header(header)
    return response


@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        logger.log(*get_access_log(request, status), extra={"context": get_request_log_context(request)})


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and request.method in {"GET", "HEAD"} and "." not in request.url.path:
        redirect = await to_thread(find_redirect, request.url.path, request.url.query)
        if redirect:
            query = request.url.query if redirect.path == request.url.path else ""
            return redirect_with_query(redirect.redirect_to, query)
    return get_error_response(exc.status_code, exc.detail, request=request)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception):
    logger.error("Unhandled request exception", exc_info=exc,
                 extra={"context": get_request_log_context(_request)})
    return get_error_response(500, request=_request)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    details = {}
    for error in exc.errors():
        field = error["loc"][-1] if len(error["loc"]) > 1 else error["loc"][0]
        details[field] = error["msg"]
    return get_error_response(422, details, request=_request)


@app.exception_handler(NotAuthenticatedError)
async def not_authenticated_error_handler(_request: Request, _exc: NotAuthenticatedError):
    return get_error_response(401, request=_request)


@app.exception_handler(UserBannedError)
async def user_banned_error_handler(_request: Request, _exc: UserBannedError):
    raise NotAuthorizedError("BANNED")


@app.exception_handler(NotAuthorizedError)
async def not_authorized_error_handler(_request: Request, exc: NotAuthorizedError):
    return get_error_response(403, {"permission": exc.permission}, request=_request)


@app.exception_handler(ArticleByOldSlugRequestedError)
async def article_redirect_exception_handler(request: Request, exc: ArticleByOldSlugRequestedError):
    url = get_article_url(request, exc.article)
    return redirect_with_query(url, request.url.query)


@app.exception_handler(UserByOldSlugRequestedError)
async def user_redirect_exception_handler(request: Request, exc: UserByOldSlugRequestedError):
    url = get_user_url(request, exc.user)
    return redirect_with_query(url, request.url.query)


@app.exception_handler(TopicByOldSlugRequestedError)
async def topic_redirect_exception_handler(request: Request, exc: TopicByOldSlugRequestedError):
    if request.scope.get("route_name") == "edit-topic":
        url = get_url(request, "edit-topic", slug=exc.topic.slug)
        return redirect_with_query(url, request.url.query)

    # The canonical path already carries the topic and sort order.
    sort = request.path_params.get("slugs_path", "").split("/", 1)[0]
    if sort not in {"latest", "popular"}:
        sort = request.query_params.get("type", "latest")
    url = get_articles_url(request, topics=[exc.topic.slug], type=sort)
    query = urlencode([(key, value) for key, value in request.query_params.multi_items()
                       if key not in {"topics", "tags", "type"}])
    return redirect_with_query(url, query)


@route("get", "index", response_class=HTMLResponse)
async def index(cur_user: OptCurUserDep) -> str:
    latest_articles_query = ArticleQueryDTO()
    should_show_become_an_author = (cur_user and cur_user.published_articles_count == 0) or not cur_user
    (
        category_items,
        popular_topics,
        latest_articles,
        popular_articles,
        latest_article_comments,
        popular_users,
        statistics,
    ) = await asyncio.gather(
        to_thread(get_categories),
        to_thread(get_popular_topics, TopicQueryDTO(limit=9), cards_only=True),
        to_thread(get_latest_articles, latest_articles_query, cards_only=True),
        to_thread(get_popular_articles, ArticleQueryDTO(type="popular"), cards_only=True),
        to_thread(get_latest_article_comments, limit=3),
        to_thread(get_popular_users, UserQueryDTO(limit=11 if should_show_become_an_author else 12), cards_only=True),
        to_thread(optional_site_statistics),
    )
    return get_html_content("index.html", {
        "page_metadata": get_index_page_metadata(statistics.published_articles_count if statistics else None),
        "cur_user": cur_user,
        "categories": category_items,
        "popular_topics": popular_topics,
        "latest_articles_query": latest_articles_query,
        "latest_articles": latest_articles,
        "popular_articles": popular_articles,
        "latest_article_comments": latest_article_comments,
        "popular_users": popular_users,
        "statistics": statistics,
        "should_show_become_an_author": should_show_become_an_author
    })


@route('get', 'bookmarks', response_class=HTMLResponse)
async def bookmarks(request: Request, cur_user: CurUserDep) -> HTMLResponse:
    page = await to_thread(list_bookmarks, cur_user, request.query_params.get('limit', 24),
                           request.query_params.get('offset'))
    return HTMLResponse(get_html_content('bookmarks.html', {
        "page_metadata": get_bookmarks_page_metadata(),
        **page, 'cur_user': cur_user,
        'bookmark_states': {article_item.id: True for article_item in page['articles']},
    }), headers={'Cache-Control': 'private, no-store', 'X-Robots-Tag': 'noindex, nofollow'})


async def _article(article_item: ArticleDep, cur_user: OptCurUserDep, request: Request) -> HTMLResponse:
    if cur_user and cur_user.status == UserStatus.BANNED and article_item.status != ArticleStatus.PUBLISHED:
        raise HTTPException(404)

    author_read = to_thread(find_user, article_item.user_id)

    async def load_author_articles():
        author_item = await author_read
        return await to_thread(get_other_author_articles, author_item, article_item.id) if author_item else []

    (
        author,
        author_articles,
        article_impression,
        saved_bookmarks,
        related_articles,
        comments,
        article_topics,
        category_item,
    ) = await asyncio.gather(
        author_read,
        load_author_articles(),
        to_thread(find_article_impression, article_item, cur_user) if cur_user else asyncio.sleep(0, result=None),
        to_thread(bookmark_states, cur_user, [article_item.id])
        if cur_user and cur_user.status == UserStatus.ACTIVE and article_item.status == ArticleStatus.PUBLISHED
        else asyncio.sleep(0, result={}),
        get_related_articles(article_item),
        to_thread(get_article_comments, article_item, focus=request.query_params.get("comment")),
        to_thread(get_topics_by_slugs, article_item.topics),
        to_thread(find_category, article_item.category) if article_item.category else asyncio.sleep(0, result=None),
    )

    return HTMLResponse(get_html_content("article.html", {
        "page_metadata": get_article_page_metadata(article_item),
        "cur_user": cur_user,
        "article": article_item,
        "author": author,
        "author_articles": author_articles,
        "article_impression": article_impression,
        "bookmark_states": saved_bookmarks,
        "related_articles": related_articles,
        "comments": comments,
        "category": category_item,
        "article_topics": [topic_item for topic_item in article_topics if topic_item],
        "article_topic_names": {
            slug: topic_item.name for slug, topic_item in zip(article_item.topics, article_topics)
            if topic_item
        },
        "comments_query": ArticleCommentQueryDTO()
    }))


async def _articles(query_dto: ArticleQueryDTO, cur_user: OptCurUserDep) -> str:
    if cur_user and cur_user.status == UserStatus.BANNED:
        query_dto.status = ArticleStatus.PUBLISHED
    topic_slug = query_dto.topics[0] if len(query_dto.topics) == 1 else None
    unfiltered = query_dto.status == ArticleStatus.PUBLISHED and not query_dto.category and not query_dto.topics
    (
        article_items,
        category_items,
        article_query_topics,
        statistics,
        sample_count,
        subscription,
    ) = await asyncio.gather(
        to_thread(get_articles, query_dto, cur_user, cards_only=True),
        to_thread(get_categories),
        to_thread(get_topics_by_slugs, query_dto.topics),
        to_thread(optional_site_statistics) if unfiltered else asyncio.sleep(0, result=None),
        to_thread(listing_indexing_sample_count, query_dto),
        to_thread(get_user_topic_subscription_for_topics, cur_user, query_dto.topics)
        if cur_user and query_dto.topics else asyncio.sleep(0, result=None),
    )
    category_item = next((item for item in category_items if item.slug == query_dto.category), None)
    topic_item = article_query_topics[0] if topic_slug else None
    if topic_item and topic_slug and topic_item.slug != topic_slug:
        raise TopicByOldSlugRequestedError(topic_slug, topic_item)

    article_query_topic_names = [
        matched_topic.name if matched_topic else slug
        for matched_topic, slug in zip(article_query_topics, query_dto.topics)
    ]
    article_query_topic_items = [
        {"value": slug, "name": name}
        for slug, name in zip(query_dto.topics, article_query_topic_names)
    ]
    return get_html_content("articles.html", {
        "page_metadata": get_articles_page_metadata(
            query_dto, article_items, category=category_item, topic=topic_item,
            topic_names=article_query_topic_names, sample_count=sample_count,
            total_count=statistics.published_articles_count if statistics else None,
        ),
        "cur_user": cur_user,
        "article_query": query_dto,
        "article_query_topic_names": article_query_topic_names,
        "article_query_topic_items": article_query_topic_items,
        "articles": article_items,
        "topic": topic_item,
        "category": category_item,
        "categories": category_items,
        "topic_subscription": subscription,
    })


@route("get", "new-article", response_class=HTMLResponse)
async def new_article(cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.CREATE_ARTICLE)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError
    return get_html_content("new-article.html", {
        "page_metadata": get_new_article_page_metadata(),
        "cur_user": cur_user,
        "categories": await to_thread(get_categories),
    })


@route("get", "articles", response_class=HTMLResponse)
async def articles(query_dto: ArticleListingQueryDep, cur_user: OptCurUserDep) -> str:
    return await _articles(query_dto, cur_user)


@route("get", "topics", response_class=HTMLResponse)
async def topics(query_dto: TopicQueryDep, cur_user: OptCurUserDep) -> str:
    topic_items = await to_thread(get_topics, query_dto, cards_only=True)
    return get_html_content("topics.html", {
        "page_metadata": get_topics_page_metadata(query_dto, topic_items),
        "cur_user": cur_user,
        "topics": topic_items,
        "topics_query": query_dto,
    })


@route("get", "categories", response_class=HTMLResponse)
async def categories(query_dto: CategoryQueryDep, cur_user: OptCurUserDep) -> str:
    category_items = await to_thread(get_categories, query_dto)
    return get_html_content("categories.html", {
        "page_metadata": get_categories_page_metadata(query_dto, category_items),
        "cur_user": cur_user,
        "categories": category_items,
        "category_query": query_dto,
    })


@route("get", "category", response_class=HTMLResponse)
async def category(category_item: CategoryDep, cur_user: OptCurUserDep) -> str:
    scope = {"category": category_item.slug}
    query = ArticleQueryDTO(limit=8, type="popular", **scope)
    popular = await to_thread(get_catalog_article_page, query)
    return get_html_content("catalog-entry.html", {
        "cur_user": cur_user,
        "entity": category_item,
        "entity_route": "category",
        "page_metadata": get_category_page_metadata(category_item),
        "article_count": category_item.published_articles_count,
        "article_scope": scope,
        "popular_articles": popular,
        "catalog_query": query,
        "related_topics": await to_thread(get_related_topics, popular),
        "related_categories": [],
        "topic_subscription": None,
    })


@route("get", "topic", response_class=HTMLResponse)
async def topic(slug: str, request: Request, cur_user: OptCurUserDep) -> str | RedirectResponse:
    topic_item = await to_thread(find_topic, slug)
    if topic_item is None:
        raise HTTPException(404, "Topic not found")
    if topic_item.slug != slug:
        url = get_url(request, "topic", slug=topic_item.slug)
        return redirect_with_query(url, request.url.query)

    scope = {"topics": [topic_item.slug]}

    async def load_articles():
        ranked = await to_thread(topic_listing_index_ready)
        query = ArticleQueryDTO(limit=8, type="popular" if ranked else "latest", **scope)
        return query, await to_thread(get_catalog_article_page, query)

    (catalog_query, popular), subscription = await asyncio.gather(
        load_articles(),
        to_thread(get_user_topic_subscription_for_topics, cur_user, [topic_item.slug])
        if cur_user and cur_user.status == UserStatus.ACTIVE else asyncio.sleep(0, result=None),
    )
    related_topics, related_categories = await asyncio.gather(
        to_thread(get_related_topics, popular, exclude_slug=topic_item.slug),
        to_thread(get_related_categories, popular),
    )
    return get_html_content("catalog-entry.html", {
        "cur_user": cur_user,
        "entity": topic_item,
        "entity_route": "topic",
        "page_metadata": get_topic_page_metadata(topic_item),
        "article_count": topic_item.articles_count,
        "article_scope": scope,
        "popular_articles": popular,
        "catalog_query": catalog_query,
        "related_topics": related_topics,
        "related_categories": related_categories,
        "topic_subscription": subscription,
    })


@route("get", "article")
async def article(article_item: ArticleDep, cur_user: OptCurUserDep, request: Request) -> HTMLResponse | RedirectResponse:
    if article_item.user_slug:
        url = get_article_url(request, article_item)
        return redirect_with_query(url, request.url.query)
    return await _article(article_item, cur_user, request)


@route("get", "edit-article", response_class=HTMLResponse)
async def edit_article(article_item: ArticleDep, cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UPDATE_ARTICLE, article_item)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError
    return get_html_content("edit-article.html", {
        "page_metadata": get_edit_article_page_metadata(article_item),
        "cur_user": cur_user,
        "article": article_item,
        "categories": await to_thread(get_categories),
    })


@route("get", "user-by-slug", response_class=HTMLResponse)
async def user_by_slug(user_item: UserBySlugDep, articles_query_dto: ArticleQueryDep,
                       cur_user: OptCurUserDep, request: Request) -> HTMLResponse:
    return await _user(user_item, articles_query_dto, cur_user, request)


@route("get", "article-by-slugs", response_class=HTMLResponse)
async def article_by_slugs(article_item: ArticleBySlugsDep, cur_user: OptCurUserDep, request: Request) -> HTMLResponse:
    return await _article(article_item, cur_user, request)


@route("get", "articles-by-slugs", response_class=HTMLResponse)
async def articles_by_slugs(query_dto: ArticleQueryBySlugsDep, cur_user: OptCurUserDep) -> str:
    return await _articles(query_dto, cur_user)


@route("get", "legacy-posts")
@route("get", "legacy-singular-articles")
@route("get", "legacy-new-article")
@route("get", "legacy-singular-new-article")
@route("get", "legacy-article")
@route("get", "legacy-singular-article")
@route("get", "legacy-edit-article")
@route("get", "legacy-singular-edit-article")
@route("get", "legacy-posts-by-slugs")
async def legacy_articles_redirect(request: Request) -> RedirectResponse:
    path = request.url.path
    if path == "/posts" or path.startswith("/posts/"):
        path = "/articles" + path[len("/posts"):]
    elif path == "/post" or path.startswith("/post/"):
        path = "/articles" + path[len("/post"):]
    elif path.endswith("/posts"):
        path = path[:-len("/posts")] + "/articles"
    return redirect_with_query(path, request.url.query)


@route("get", "contacts", response_class=HTMLResponse)
async def contacts(cur_user: OptCurUserDep) -> str:
    return get_html_content("contacts.html", {
        "page_metadata": get_contacts_page_metadata(),
        "cur_user": cur_user
    })


@route("get", "edit-topic", response_class=HTMLResponse)
async def edit_topic(topic_item: TopicDep, cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UPDATE_TOPIC, topic_item)
    return get_html_content("edit-topic.html", {
        "page_metadata": get_edit_topic_page_metadata(topic_item),
        "cur_user": cur_user,
        "topic": topic_item,
    })


@route("get", "edit-category", response_class=HTMLResponse)
async def edit_category(category_item: CategoryDep, cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UPDATE_CATEGORY)
    return get_html_content("edit-category.html", {
        "page_metadata": get_edit_category_page_metadata(category_item),
        "cur_user": cur_user,
        "category": category_item,
    })


async def _users(query_dto: UserQueryDep, cur_user: OptCurUserDep) -> str:
    user_items = await to_thread(get_users, query_dto, cur_user, cards_only=True)
    return get_html_content("users.html", {
        "page_metadata": get_users_page_metadata(query_dto, user_items),
        "cur_user": cur_user,
        "user_query": query_dto,
        "users": user_items,
    })


@route("get", "users", response_class=HTMLResponse)
async def users(query_dto: UserQueryDep, cur_user: OptCurUserDep) -> str:
    return await _users(query_dto, cur_user)


@route("get", "users-by-slugs", response_class=HTMLResponse)
async def users_by_slugs(query_dto: UserQueryBySlugsDep, cur_user: OptCurUserDep) -> str:
    return await _users(query_dto, cur_user)


async def _user(user_item: UserDep, articles_query_dto: ArticleQueryDep, cur_user: OptCurUserDep,
                request: Request) -> HTMLResponse:
    if cur_user and cur_user.status == UserStatus.BANNED:
        articles_query_dto.status = ArticleStatus.PUBLISHED
        articles_query_dto.offset = None
    validate_collection_offset(articles_query_dto, "post_user_status_pk",
                               f"POST#{user_item.id}#{articles_query_dto.status}")
    activities_year = request.query_params.get("activities_year")
    activities_year = int(activities_year) if activities_year else None

    (
        article_items,
        user_impression,
        activities,
        topic_subscriptions,
    ) = await asyncio.gather(
        to_thread(get_latest_articles_by_user, user_item, articles_query_dto, cur_user, cards_only=True),
        to_thread(find_user_impression, user_item, cur_user) if cur_user else asyncio.sleep(0, result=None),
        to_thread(get_user_activities, user_item, activities_year),
        to_thread(get_user_topic_subscriptions, user_item),
    )

    return HTMLResponse(get_html_content("user.html", {
        "page_metadata": get_user_page_metadata(user_item, articles_query_dto),
        "cur_user": cur_user,
        "user": user_item,
        "article_query": articles_query_dto,
        "articles": article_items,
        "user_impression": user_impression,
        "activities": activities,
        "activities_year": activities_year,
        "topic_subscriptions": topic_subscriptions,
    }))


@route("get", "user")
async def user(user_item: UserDep, articles_query_dto: ArticleQueryDep, cur_user: OptCurUserDep, request: Request) -> HTMLResponse | RedirectResponse:
    if user_item.username:
        url = get_user_url(request, user_item)
        return redirect_with_query(url, request.url.query)
    return await _user(user_item, articles_query_dto, cur_user, request)


@route("get", "edit-user", response_class=HTMLResponse)
async def edit_user(user_item: UserDep, cur_user: CurUserDep) -> str:
    from login_flow import login_providers

    verify_authorization(cur_user, Permission.UPDATE_USER, user_item)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError
    return get_html_content("edit-user.html", {
        "page_metadata": get_edit_user_page_metadata(user_item),
        "cur_user": cur_user,
        "user": user_item,
        "login_providers": login_providers(),
        "categories": await to_thread(get_categories)
    })


@route("get", "login", response_class=HTMLResponse)
async def login(request: Request, cur_user: OptCurUserDep) -> HTMLResponse | RedirectResponse:
    from login_flow import authorization_url, begin_login, browser_cookie, login_providers, pending_login, validate_provider

    provider = request.query_params.get('provider')
    state = request.query_params.get('state')
    linking = request.query_params.get('link') == '1'
    if provider is not None:
        validate_provider(provider)
    if linking and (provider != 'COGNITO' or state is not None or not cur_user or cur_user.status != UserStatus.ACTIVE):
        raise HTTPException(403, 'Sign in to connect a login method')
    redirect_url = get_redirect_url(request)
    if state is not None:
        _, pending = await to_thread(pending_login, request, state=state)
        redirect_url = pending['return_url']
        if provider is not None and provider != 'COGNITO':
            callback = get_url(request, 'login-callback', absolute=True)
            return RedirectResponse(authorization_url(callback, state, pending['verifier'], provider=provider))
    if provider == 'COGNITO':
        if linking:
            redirect_url = get_url(request, 'edit-user', user_id=cur_user.id) + '#integrations'
        return HTMLResponse(get_html_content('email-auth.html', {
            "page_metadata": get_email_auth_page_metadata(linking),
            'cur_user': cur_user,
            'state': state, 'return_url': redirect_url, 'linking': linking,
        }))
    if provider is None:
        return HTMLResponse(get_html_content('login.html', {
            "page_metadata": get_login_page_metadata(),
            'cur_user': cur_user,
            'providers': login_providers(), 'state': state, 'return_url': redirect_url,
        }))

    provider_redirect_url, binding = await to_thread(begin_login, request, redirect_url, provider=provider)
    response = RedirectResponse(provider_redirect_url)
    response.set_cookie("redirect_url", redirect_url, httponly=True, secure=True)
    browser_cookie(response, binding)
    return response


@route("get", "login-callback", response_class=RedirectResponse)
async def login_callback(request: Request) -> RedirectResponse:
    from auth_session import complete_sign_in, set_token_cookie
    from cognito_auth import exchange_login_code
    from login_flow import browser_cookie, claim_login
    from web_utils import get_auth_return_url

    try:
        pending = await to_thread(claim_login, request)
        redirect_url = get_auth_return_url(request, pending['return_url'] if pending else request.cookies.get("redirect_url"))
        if request.query_params.get('error'):
            response = RedirectResponse(redirect_url, 302)
            browser_cookie(response)
            response.delete_cookie('redirect_url')
            return response

        callback_url = get_url(request, 'login-callback', absolute=True)
        identity = await to_thread(
            exchange_login_code, request.query_params.get("code"), callback_url,
            verifier=pending['verifier'] if pending else None,
            nonce=request.query_params.get('state') if pending else None,
        )
        token, destination = await to_thread(complete_sign_in, identity, request, redirect_url, pending)
        response = RedirectResponse(destination, 302)
        response.delete_cookie("redirect_url")
        browser_cookie(response)
        set_token_cookie(token, response)
        return response
    except (InvalidCodeError, CodeExchangeFailedError, InvalidTokenError) as error:
        raise HTTPException(400, str(error)) from None


@route('get', 'auth-complete', response_class=HTMLResponse)
async def auth_complete(request: Request, cur_user: CurUserDep) -> HTMLResponse:
    from login_flow import get_continuation

    pending = await to_thread(get_continuation, cur_user, request)
    return HTMLResponse(get_html_content('auth-complete.html', {
        "page_metadata": get_auth_complete_page_metadata(),
        'cur_user': cur_user,
        'return_url': pending['return_url'],
    }), headers={'Cache-Control': 'private, no-store', 'X-Robots-Tag': 'noindex, nofollow',
                 'Referrer-Policy': 'no-referrer'})


@route("get", "logout", response_class=RedirectResponse)
async def logout(request: Request, cur_user: OptCurUserDep) -> RedirectResponse:
    from web_utils import get_logout_redirect_url

    redirect_url = get_redirect_url(request)
    callback_url = get_url(request, 'logout-callback', absolute=True)
    provider_redirect_url = get_logout_redirect_url(callback_url)
    response = RedirectResponse(provider_redirect_url)
    response.set_cookie("redirect_url", redirect_url, httponly=True, secure=True)
    drop_token_cookie(response)
    request.state.cur_user = None
    if cur_user:
        logger.info('User signed out', extra={'context': {
            'url': get_user_url(request, cur_user, absolute=True),
        }})
    return response


@route("get", "logout-callback", response_class=RedirectResponse)
async def logout_callback(request: Request) -> RedirectResponse:
    from web_utils import get_auth_return_url

    response = RedirectResponse(get_auth_return_url(request, request.cookies.get("redirect_url")))
    response.delete_cookie("redirect_url")
    drop_token_cookie(response)
    return response


@route("get", "account-deletion", response_class=HTMLResponse)
async def account_deletion(cur_user: OptCurUserDep) -> str:
    return get_html_content("account-deletion.html", {
        "page_metadata": get_account_deletion_page_metadata(),
        "cur_user": cur_user,
    })


@route("get", "account-deletion-status", response_class=HTMLResponse)
async def account_deletion_status(code: str) -> HTMLResponse:
    from shared_utils import get_dynamodb_item

    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
        raise HTTPException(404)
    state = await to_thread(get_dynamodb_item, "ACCOUNT_DELETE#" + code, "META", consistent_read=True)
    seen = set()
    while state and state.get("state") == "linked":
        target = state["code"]
        if target in seen:
            raise HTTPException(500)
        seen.add(target)
        state = await to_thread(get_dynamodb_item, "ACCOUNT_DELETE#" + target, "META", consistent_read=True)
    if not state:
        raise HTTPException(404)
    return HTMLResponse(get_html_content("account-deletion-status.html", {
        "page_metadata": get_account_deletion_status_page_metadata(),
        "complete": state["state"] == "complete",
        "deletion_code": code,
    }), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                 "X-Robots-Tag": "noindex, nofollow"})


@route("get", "policy", response_class=HTMLResponse)
async def policy(cur_user: OptCurUserDep) -> str:
    return get_html_content("policy.html", {
        "page_metadata": get_policy_page_metadata(),
        "cur_user": cur_user,
    })


@route("get", "rules", response_class=HTMLResponse)
async def rules(cur_user: OptCurUserDep) -> str:
    return get_html_content("rules.html", {
        "page_metadata": get_rules_page_metadata(),
        "cur_user": cur_user,
    })


@route("get", "terms", response_class=HTMLResponse)
async def terms(cur_user: OptCurUserDep) -> str:
    return get_html_content("terms.html", {
        "page_metadata": get_terms_page_metadata(),
        "cur_user": cur_user,
    })


@route("get", "earn", response_class=HTMLResponse)
async def contribute(cur_user: OptCurUserDep) -> str:
    return get_html_content("earn.html", {
        "page_metadata": get_earn_page_metadata(),
        "cur_user": cur_user,
    })


@route("get", "utils", response_class=HTMLResponse)
async def utils(cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UTILS)
    return get_html_content("utils.html", {
        "page_metadata": get_utils_page_metadata(),
        "cur_user": cur_user,
    })


@route('post', 'user-support-link')
async def user_support_link(user_item: UserDep, link_id: str, request: Request, cur_user: OptCurUserDep):
    return redirect_creator_link(user_item, link_id, request, cur_user, kind='support')


@route('post', 'article-support-link')
async def article_support_link(article_item: ArticleDep, link_id: str, request: Request, cur_user: OptCurUserDep):
    owner = await to_thread(find_user, article_item.owner_id)
    if owner is None or owner.status != UserStatus.ACTIVE:
        raise HTTPException(404)
    return redirect_creator_link(owner, link_id, request, cur_user, article_item, kind='support')


@route("get", "notification-center", response_class=HTMLResponse)
async def notification_center(request: Request, cur_user: CurUserDep) -> HTMLResponse:
    from site_notifications import get_site_notifications

    page = await to_thread(get_site_notifications, cur_user, limit=request.query_params.get("limit", 20),
                           offset=request.query_params.get("offset"))
    return HTMLResponse(get_html_content("notification-center.html", {
        "page_metadata": get_notification_center_page_metadata(),
        **page, "cur_user": cur_user, "limit": int(request.query_params.get("limit", 20)),
    }), headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})


@route("get", "direct-messages", response_class=HTMLResponse)
async def direct_messages(request: Request, cur_user: CurUserDep) -> HTMLResponse:
    from direct_messages import get_message_inbox

    page = await get_message_inbox(cur_user, limit=request.query_params.get("limit", 20),
                                   offset=request.query_params.get("offset"))
    return HTMLResponse(get_html_content("direct-messages.html", {
        "page_metadata": get_direct_messages_page_metadata(),
        **page, "viewer": cur_user, "cur_user": cur_user, "limit": int(request.query_params.get("limit", 20)),
    }), headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})


@route("get", "direct-conversation", response_class=HTMLResponse)
async def direct_conversation(user_id: str, request: Request, cur_user: CurUserDep) -> HTMLResponse:
    from direct_messages import can_send_message, get_direct_messages, message_peer

    peer = await to_thread(message_peer, cur_user, user_id)
    page, messaging_available = await asyncio.gather(
        to_thread(get_direct_messages, cur_user, user_id, limit=request.query_params.get("limit", 30),
                  offset=request.query_params.get("offset")),
        to_thread(can_send_message, cur_user, peer),
    )
    return HTMLResponse(get_html_content("direct-conversation.html", {
        "page_metadata": get_direct_conversation_page_metadata(peer),
        **page, "peer": peer, "viewer": cur_user, "cur_user": cur_user,
        "messaging_available": messaging_available,
    }), headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})
