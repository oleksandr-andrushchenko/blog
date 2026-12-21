import asyncio
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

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
from page_metadata import render_page as get_html_content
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
    template_request, CategoryNotFoundError, find_redirect, get_catalog_article_page, topic_listing_index_ready,
    get_articles, get_articles_url, get_latest_articles_by_user, get_categories, get_static_url, get_topics,
)
from web import (
    Application,
    Request,
    HTTPException,
    HTMLResponse,
    JSONResponse,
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
    drop_token_cookie,
    ArticleQueryDTO,
    ArticleCommentQueryDTO,
    InvalidTokenError,
    InvalidCodeError,
    CodeExchangeFailedError,
    NotAuthorizedError,
    ArticleByOldSlugRequestedError,
    TopicByOldSlugRequestedError,
    UserByOldSlugRequestedError,
    logger,
    get_url,
    get_article_url,
    get_users,
    get_article_author_articles,
    get_latest_published_articles,
    get_homepage_topics,
    get_distinct_popular_articles,
    get_catalog_entries, get_catalog_related_slugs,
    get_popular_published_articles,
    find_user,
    get_homepage_members,
    Permission,
    verify_authorization,
    find_article_impression,
    find_user_impression,
    get_user_url,
    NotAuthenticatedError,
    UserStatus,
    UserBannedError,
    get_redirect_url,
    get_article_comments,
    get_latest_article_comments,
    find_topic,
    get_user_activities,
    get_user_topic_subscription_for_topics,
    get_user_topic_subscriptions,
    get_legacy_user_redirect_url,
    get_legacy_article_redirect_url,
    get_legacy_article_id_redirect_url,
)

from creator_integrations import creator_integration_links
from site_socials import website_social_links
from query_dtos import ArticleStatus
from shared_utils import find_article_comment, jinja2_env

jinja2_env().globals.update(creator_integration_links=creator_integration_links, contact_socials=website_social_links())

BANNED_PRIVATE_ROUTES = {
    "bookmarks", "new-article", "edit-article", "edit-topic", "edit-category", "edit-user",
    "auth-complete", "utils", "notification-center", "direct-messages", "direct-conversation",
}


async def restrict_banned_session(request: Request, route_name: str):
    if not request.cookies.get("token"):
        return
    user = await to_thread(get_opt_cur_user, request)
    if user and user.status == UserStatus.BANNED and (
            route_name in BANNED_PRIVATE_ROUTES or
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
        if "." in path and path != "ads.txt":  # file-like (e.g. robots.txt, sitemap.xml)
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
        if request.url.query:
            url += f"?{request.url.query}"
        return RedirectResponse(url, status_code=308)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_no_robots_to_auth_endpoints(request: Request, call_next):
    response = await call_next(request)
    if getattr(getattr(request.state, "cur_user", None), "status", None) == UserStatus.BANNED:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers.add_vary_header("Cookie")
    if request.url.path.rstrip("/") in WEB_AUTH_URL_ROUTES.values():
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.middleware("http")
async def redirect_legacy_web_endpoints(request: Request, call_next):
    if location := legacy_topic_location(request):
        return RedirectResponse(url=location, status_code=308)
    path = request.url.path
    replacements = (
        ("/posts-fragment", "/articles-fragment"),
    )
    for old, new in replacements:
        if old in path:
            path = path.replace(old, new, 1)
            url = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(url=url, status_code=308)

    if request.method in {"GET", "HEAD"} and not any(
            route.matches(request.scope)[0] == Match.FULL for route in app.routes):
        slugs = [part for part in path.split("/") if part]
        url = None
        if len(slugs) == 1:
            url = get_legacy_user_redirect_url(request, slugs[0])
        elif len(slugs) == 2:
            url = get_legacy_article_redirect_url(request, slugs[0], slugs[1])
        elif len(slugs) == 3 and slugs[1] == "posts":
            url = get_legacy_article_id_redirect_url(request, slugs[0], slugs[2])
        elif len(slugs) == 3 and slugs[0] == slugs[1]:
            url = get_legacy_article_redirect_url(request, slugs[0], slugs[2])
        if url:
            if request.url.query:
                url += f"?{request.url.query}"
            return RedirectResponse(url=url, status_code=308)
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
        return RedirectResponse(
            str(request.url.replace(query=query)), status_code=308,
            headers={"Cache-Control": "no-store"} if request.url.path.rstrip("/") in WEB_AUTH_URL_ROUTES.values() else None,
        )
    return await call_next(request)


@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        if request.scope.get("route_name") in PUBLIC_HTML_ROUTES:
            vary = {value.strip().lower() for value in response.headers.get("Vary", "").split(",")}
            for header in ("Cookie", "Accept-Encoding"):
                if header.lower() not in vary:
                    response.headers.add_vary_header(header)
        if request.url.path.startswith(('/messages', '/notifications', '/bookmarks', '/auth/actions', '/auth/complete', '/auth/welcome')) or request.url.path == '/presence':
            response.headers['Cache-Control'] = 'private, no-store'
        return response
    finally:
        logger.log(*get_access_log(request, status), extra={"context": get_request_log_context(request)})


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and request.method in {"GET", "HEAD"} and "." not in request.url.path:
        redirect = await to_thread(find_redirect, request.url.path)
        if redirect:
            parsed_url = urlsplit(redirect.redirect_to)
            query = "&".join(filter(None, (parsed_url.query, request.url.query)))
            url = urlunsplit(parsed_url._replace(query=query))
            return RedirectResponse(url=url, status_code=308)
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
    return RedirectResponse(url=url, status_code=308)


@app.exception_handler(UserByOldSlugRequestedError)
async def article_redirect_exception_handler(request: Request, exc: UserByOldSlugRequestedError):
    url = get_user_url(request, exc.user)
    return RedirectResponse(url=url, status_code=308)


@app.exception_handler(TopicByOldSlugRequestedError)
async def topic_redirect_exception_handler(request: Request, exc: TopicByOldSlugRequestedError):
    if request.scope.get("route_name") == "edit-topic":
        url = get_url(request, "edit-topic", slug=exc.topic.slug)
    else:
        url = get_articles_url(request, topics=[exc.topic.slug])
    return RedirectResponse(url=url, status_code=308)


@route("get", "index", response_class=HTMLResponse)
async def index(cur_user: OptCurUserDep) -> str:
    latest_articles_query = ArticleQueryDTO()
    popular_preview_size = latest_articles_query.limit
    should_show_become_an_author = (cur_user and cur_user.published_articles_count == 0) or not cur_user
    (
        categories,
        (popular_topics, topic_count),
        latest_articles,
        popular_articles,
        latest_article_comments,
        (popular_users, member_count),
    ) = await asyncio.gather(
        to_thread(get_categories),
        to_thread(get_homepage_topics),
        to_thread(get_latest_published_articles, limit=latest_articles_query.limit),
        to_thread(get_popular_published_articles, limit=popular_preview_size),
        to_thread(get_latest_article_comments, limit=3),
        to_thread(get_homepage_members, limit=11 if should_show_become_an_author else 12),
    )
    popular_articles = await to_thread(get_distinct_popular_articles, latest_articles, popular_articles,
                                       popular_preview_size)
    return get_html_content("index.html", {
        "cur_user": cur_user,
        "categories": categories,
        "popular_topics": popular_topics,
        "latest_articles_query": latest_articles_query,
        "latest_articles": latest_articles,
        "popular_articles": popular_articles,
        "latest_article_comments": latest_article_comments,
        "popular_users": popular_users,
        "topic_count": topic_count,
        "member_count": member_count,
        "should_show_become_an_author": should_show_become_an_author
    })


@route('get', 'bookmarks', response_class=HTMLResponse)
async def bookmarks_page(request: Request, cur_user: CurUserDep):
    from bookmarks import list_bookmarks
    page = await to_thread(list_bookmarks, cur_user, request.query_params.get('limit', 24),
                           request.query_params.get('offset'))
    return HTMLResponse(get_html_content('bookmarks.html', {
        **page, 'cur_user': cur_user,
        'bookmark_states': {article.id: True for article in page['articles']},
    }), headers={'Cache-Control': 'private, no-store', 'X-Robots-Tag': 'noindex, nofollow'})


async def _article_page(article: ArticleDep, cur_user: OptCurUserDep, request: Request) -> HTMLResponse:
    if cur_user and cur_user.status == UserStatus.BANNED and article.status != ArticleStatus.PUBLISHED:
        raise HTTPException(404)
    from bookmarks import bookmark_states
    saved_bookmarks = await to_thread(bookmark_states, cur_user, [article.id]) if cur_user and cur_user.status == UserStatus.ACTIVE else {}
    (
        (author, author_articles),
        article_impression,
        related_articles,
        comments,
        (article_topics, article_categories),
    ) = await asyncio.gather(
        to_thread(get_article_author_articles, article),
        to_thread(find_article_impression, article, cur_user) if cur_user else asyncio.sleep(0, result=None),
        get_related_articles(article),
        to_thread(get_article_comments, article),
        to_thread(get_catalog_entries, article.topics, [article.category]),
    )
    if not article_categories:
        raise CategoryNotFoundError(f"Category '{article.category}' not found")
    category = article_categories[0]

    focused_comment_id = request.query_params.get("comment", "")
    focused_comment = None
    unavailable_comment = None
    if focused_comment_id and len(focused_comment_id) <= 54 and all(item.id != focused_comment_id for item in comments):
        focused_comment = await to_thread(find_article_comment, article.id, focused_comment_id)
        if not focused_comment:
            unavailable_comment = focused_comment_id.replace("#", "-")

    html_content = get_html_content("article.html", {
        "cur_user": cur_user,
        "article": article,
        "author": author,
        "author_articles": author_articles,
        "article_impression": article_impression,
        "bookmark_states": saved_bookmarks,
        "related_articles": related_articles,
        "comments": comments,
        "focused_comment": focused_comment,
        "unavailable_comment": unavailable_comment,
        "category": category,
        "article_topics": [topic for topic in article_topics if topic],
        "article_topic_names": {
            slug: topic.name for slug, topic in zip(article.topics, article_topics)
            if topic
        },
        "comments_query": ArticleCommentQueryDTO()
    })
    return HTMLResponse(html_content, headers={"Cache-Control": "private, no-store"} if cur_user else None)


async def _articles_page(query_dto: ArticleQueryDTO, cur_user: OptCurUserDep) -> HTMLResponse:
    if cur_user and cur_user.status == UserStatus.BANNED:
        query_dto.status = ArticleStatus.PUBLISHED
    topic_slug = query_dto.topics[0] if len(query_dto.topics) == 1 else None
    articles, categories, (article_query_topics, _), subscription = await asyncio.gather(
        to_thread(get_articles, query_dto, cur_user, cards_only=True),
        to_thread(get_categories),
        to_thread(get_catalog_entries, query_dto.topics),
        to_thread(get_user_topic_subscription_for_topics, cur_user, query_dto.topics)
        if cur_user and query_dto.topics else asyncio.sleep(0, result=None),
    )
    category = next((item for item in categories if item.slug == query_dto.category), None)
    topic = article_query_topics[0] if topic_slug else None
    if topic and topic_slug and topic.slug != topic_slug:
        raise TopicByOldSlugRequestedError(topic_slug, topic)

    article_query_topic_names = [topic.name if topic else slug for topic, slug in zip(article_query_topics, query_dto.topics)]
    article_query_topic_items = [
        {"value": slug, "name": name}
        for slug, name in zip(query_dto.topics, article_query_topic_names)
    ]
    return get_html_content("articles.html", {
        "cur_user": cur_user,
        "article_query": query_dto,
        "article_query_topic_names": article_query_topic_names,
        "article_query_topic_items": article_query_topic_items,
        "articles": articles,
        "topic": topic,
        "category": category,
        "categories": categories,
        "topic_subscription": subscription,
    })


@route("get", "new-article", response_class=HTMLResponse)
async def new_article(cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.CREATE_ARTICLE)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError
    return get_html_content("new-article.html", {
        "cur_user": cur_user,
        "categories": await to_thread(get_categories),
    })


@route("get", "articles", response_class=HTMLResponse)
async def articles_page(query_dto: ArticleListingQueryDep, cur_user: OptCurUserDep):
    return await _articles_page(query_dto, cur_user)


@route("get", "topics", response_class=HTMLResponse)
async def topics_page(query_dto: TopicQueryDep, cur_user: OptCurUserDep) -> str:
    topics = await to_thread(get_topics, query_dto)
    return get_html_content("topics.html", {
        "cur_user": cur_user,
        "topics": topics,
        "topics_query": query_dto,
    })


@route("get", "categories", response_class=HTMLResponse)
async def categories_page(query_dto: CategoryQueryDep, cur_user: OptCurUserDep) -> str:
    return get_html_content("categories.html", {
        "cur_user": cur_user,
        "categories": await to_thread(get_categories, query_dto),
        "category_query": query_dto,
    })


async def _catalog_page(entity, route_name, cur_user):
    topic = route_name == "topic"
    topic_slug = entity.slug if topic else None
    scope = {"topics": [entity.slug]} if topic else {"category": entity.slug}
    ranked = not topic or await to_thread(topic_listing_index_ready)
    query = ArticleQueryDTO(limit=8, type="popular" if ranked else "latest", **scope)
    popular, subscription = await asyncio.gather(
        to_thread(get_catalog_article_page, query),
        to_thread(get_user_topic_subscription_for_topics, cur_user, [entity.slug])
        if topic and cur_user and cur_user.status == UserStatus.ACTIVE else asyncio.sleep(0, result=None),
    )
    topics, categories = get_catalog_related_slugs(popular, topic_slug=topic_slug)
    related_topics, related_categories = await to_thread(get_catalog_entries, topics, categories)
    related_topics = {topic.slug: topic for topic in related_topics if topic and topic.slug != topic_slug}
    return HTMLResponse(get_html_content("catalog-entry.html", {
        "cur_user": cur_user,
        "entity": entity,
        "entity_route": route_name,
        "article_count": entity.articles_count if topic else entity.published_articles_count,
        "article_scope": scope,
        "popular_articles": popular,
        "catalog_query": query,
        "related_topics": list(related_topics.values()),
        "related_categories": related_categories,
        "topic_subscription": subscription,
    }), headers={"Cache-Control": "private, no-store", "Vary": "Cookie"} if cur_user else {"Vary": "Cookie"})


@route("get", "category", response_class=HTMLResponse)
async def category_page(category: CategoryDep, cur_user: OptCurUserDep):
    return await _catalog_page(category, "category", cur_user)


@route("get", "topic", response_class=HTMLResponse)
async def topic_page(slug: str, request: Request, cur_user: OptCurUserDep):
    topic = await to_thread(find_topic, slug)
    if topic is None:
        raise HTTPException(404, "Topic not found")
    if topic.slug != slug:
        url = get_url(request, "topic", slug=topic.slug)
        return RedirectResponse(url + (f"?{request.url.query}" if request.url.query else ""), status_code=308)
    return await _catalog_page(topic, "topic", cur_user)


@route("get", "article")
async def article_page(article: ArticleDep, cur_user: OptCurUserDep, request: Request):
    if article.user_slug:
        url = get_article_url(request, article)
        if request.url.query:
            url += f"?{request.url.query}"
        return RedirectResponse(url, status_code=308)
    return await _article_page(article, cur_user, request)


@route("get", "edit-article", response_class=HTMLResponse)
async def edit_article(article: ArticleDep, cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UPDATE_USER, article)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError
    return get_html_content("edit-article.html", {
        "cur_user": cur_user,
        "article": article,
        "categories": await to_thread(get_categories),
    })


@route("get", "user-by-slug", response_class=HTMLResponse)
async def user_page_by_slug(user: UserBySlugDep, articles_query_dto: ArticleQueryDep,
                            cur_user: OptCurUserDep, request: Request) -> HTMLResponse:
    return await _user_page(user, articles_query_dto, cur_user, request)


@route("get", "article-by-slugs", response_class=HTMLResponse)
async def article_page_by_slugs(article: ArticleBySlugsDep, cur_user: OptCurUserDep, request: Request) -> HTMLResponse:
    return await _article_page(article, cur_user, request)


@route("get", "articles-by-slugs", response_class=HTMLResponse)
async def articles_page_by_slugs(query_dto: ArticleQueryBySlugsDep, cur_user: OptCurUserDep) -> HTMLResponse:
    return await _articles_page(query_dto, cur_user)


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
    url = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(url=url, status_code=308)


@route("get", "contacts", response_class=HTMLResponse)
async def contacts(cur_user: OptCurUserDep) -> str:
    return get_html_content("contacts.html", {
        "cur_user": cur_user
    })


@route("get", "edit-topic", response_class=HTMLResponse)
async def edit_topic(topic: TopicDep, cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UPDATE_TOPIC, topic)
    return get_html_content("edit-topic.html", {
        "cur_user": cur_user,
        "topic": topic,
    })


@route("get", "edit-category", response_class=HTMLResponse)
async def edit_category(category: CategoryDep, cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UPDATE_CATEGORY)
    return get_html_content("edit-category.html", {
        "cur_user": cur_user,
        "category": category,
    })


async def _users_page(query_dto: UserQueryDep, cur_user: OptCurUserDep) -> HTMLResponse:
    return get_html_content("users.html", {
        "cur_user": cur_user,
        "user_query": query_dto,
        "users": await to_thread(get_users, query_dto, cur_user, cards_only=True)
    })


@route("get", "users", response_class=HTMLResponse)
async def users_page(query_dto: UserQueryDep, cur_user: OptCurUserDep) -> str:
    return await _users_page(query_dto, cur_user)


@route("get", "users-by-slugs", response_class=HTMLResponse)
async def users_page_by_slugs(query_dto: UserQueryBySlugsDep, cur_user: OptCurUserDep) -> HTMLResponse:
    return await _users_page(query_dto, cur_user)


async def _user_page(user: UserDep, articles_query_dto: ArticleQueryDep, cur_user: OptCurUserDep,
                     request: Request) -> HTMLResponse:
    if cur_user and cur_user.status == UserStatus.BANNED:
        articles_query_dto.status = ArticleStatus.PUBLISHED
        articles_query_dto.offset = None
    validate_collection_offset(articles_query_dto, "post_user_status_pk", f"POST#{user.id}#{articles_query_dto.status}")
    activities_year = request.query_params.get("activities_year")
    activities_year = int(activities_year) if activities_year else None

    (
        articles,
        user_impression,
        activities,
        topic_subscriptions,
    ) = await asyncio.gather(
        to_thread(get_latest_articles_by_user, user, articles_query_dto, cur_user, cards_only=True),
        to_thread(find_user_impression, user, cur_user) if cur_user else asyncio.sleep(0, result=None),
        to_thread(get_user_activities, user, activities_year),
        to_thread(get_user_topic_subscriptions, user),
    )

    html_content = get_html_content("user.html", {
        "cur_user": cur_user,
        "user": user,
        "article_query": articles_query_dto,
        "articles": articles,
        "user_impression": user_impression,
        "activities": activities,
        "activities_year": activities_year,
        "topic_subscriptions": topic_subscriptions,
    })
    return HTMLResponse(html_content)


@route("get", "user")
async def user_page(user: UserDep, articles_query_dto: ArticleQueryDep, cur_user: OptCurUserDep, request: Request):
    if user.username:
        url = get_user_url(request, user)
        if request.url.query:
            url += f"?{request.url.query}"
        return RedirectResponse(url, status_code=308)
    return await _user_page(user, articles_query_dto, cur_user, request)


@route("get", "edit-user", response_class=HTMLResponse)
async def edit_user(user: UserDep, cur_user: CurUserDep) -> str:
    from login_flow import login_providers

    verify_authorization(cur_user, Permission.UPDATE_USER, user)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError
    return get_html_content("edit-user.html", {
        "cur_user": cur_user,
        "user": user,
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
            'cur_user': cur_user, 'meta_title': 'Connect an email login' if linking else 'Sign in with email',
            'state': state, 'return_url': redirect_url, 'linking': linking,
        }))
    if provider is None:
        return HTMLResponse(get_html_content('login.html', {
            'cur_user': cur_user, 'meta_title': 'Sign in',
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
async def auth_complete(request: Request, cur_user: CurUserDep):
    from login_flow import get_continuation

    pending = await to_thread(get_continuation, cur_user, request)
    return HTMLResponse(get_html_content('auth-complete.html', {
        'cur_user': cur_user,
        'meta_title': 'Completing Sign-In',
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
async def logout_callback(request: Request):
    from web_utils import get_auth_return_url

    response = RedirectResponse(get_auth_return_url(request, request.cookies.get("redirect_url")))
    response.delete_cookie("redirect_url")
    drop_token_cookie(response)
    return response


@route("get", "account-deletion", response_class=HTMLResponse)
async def account_deletion(cur_user: OptCurUserDep):
    return get_html_content("account-deletion.html", {"cur_user": cur_user})


@route("get", "account-deletion-status", response_class=HTMLResponse)
async def account_deletion_status(code: str):
    import re
    from shared_utils import get_dynamodb_item

    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
        raise HTTPException(404)
    state = get_dynamodb_item("ACCOUNT_DELETE#" + code, "META", consistent_read=True)
    seen = set()
    while state and state.get("state") == "linked":
        target = state["code"]
        if target in seen:
            raise HTTPException(500)
        seen.add(target)
        state = get_dynamodb_item("ACCOUNT_DELETE#" + target, "META", consistent_read=True)
    if not state:
        raise HTTPException(404)
    return HTMLResponse(get_html_content("account-deletion-status.html", {
        "complete": state["state"] == "complete",
        "deletion_code": code,
    }), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                 "X-Robots-Tag": "noindex, nofollow"})


@route("get", "policy", response_class=HTMLResponse)
async def policy(cur_user: OptCurUserDep) -> str:
    return get_html_content("policy.html", {
        "cur_user": cur_user,
    })


@route("get", "rules", response_class=HTMLResponse)
async def rules(cur_user: OptCurUserDep) -> str:
    return get_html_content("rules.html", {
        "cur_user": cur_user,
    })


@route("get", "terms", response_class=HTMLResponse)
async def terms(cur_user: OptCurUserDep) -> str:
    return get_html_content("terms.html", {
        "cur_user": cur_user,
    })


@route("get", "earn", response_class=HTMLResponse)
async def contribute(cur_user: OptCurUserDep) -> str:
    return get_html_content("earn.html", {
        "cur_user": cur_user,
    })


@route("get", "utils", response_class=HTMLResponse)
async def utils(cur_user: CurUserDep) -> str:
    verify_authorization(cur_user, Permission.UTILS)
    return get_html_content("utils.html", {
        "cur_user": cur_user,
    })


@route('post', 'user-support-link')
async def user_support_link(user: UserDep, link_id: str, request: Request, cur_user: OptCurUserDep):
    from web_utils import redirect_creator_link
    return redirect_creator_link(user, link_id, request, cur_user, kind='support')


@route('post', 'article-support-link')
async def article_support_link(article: ArticleDep, link_id: str, request: Request, cur_user: OptCurUserDep):
    from shared_utils import get_user
    from web_utils import redirect_creator_link
    return redirect_creator_link(get_user(article.owner_id), link_id, request, cur_user, article, kind='support')


@route("get", "notification-center", response_class=HTMLResponse)
async def notification_center(request: Request, cur_user: CurUserDep):
    from site_notifications import get_site_notifications

    page = await to_thread(get_site_notifications, cur_user, limit=request.query_params.get("limit", 20),
                           offset=request.query_params.get("offset"))
    context = {**page, "cur_user": cur_user, "limit": int(request.query_params.get("limit", 20))}
    return HTMLResponse(get_html_content("notification-center.html", context),
                        headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})


@route("get", "direct-messages", response_class=HTMLResponse)
async def direct_messages_page(request: Request, cur_user: CurUserDep):
    from direct_messages import get_message_inbox

    page = await to_thread(get_message_inbox, cur_user, limit=request.query_params.get("limit", 20),
                           offset=request.query_params.get("offset"))
    return HTMLResponse(get_html_content("direct-messages.html", {**page, "viewer": cur_user, "cur_user": cur_user, "limit": int(request.query_params.get("limit", 20))}),
                        headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})


@route("get", "direct-conversation", response_class=HTMLResponse)
async def direct_conversation_page(user_id: str, request: Request, cur_user: CurUserDep):
    from direct_messages import can_send_message, get_direct_messages, message_peer

    peer = await to_thread(message_peer, cur_user, user_id)
    page = await to_thread(get_direct_messages, cur_user, user_id, limit=request.query_params.get("limit", 30),
                           offset=request.query_params.get("offset"))
    return HTMLResponse(get_html_content("direct-conversation.html", {
        **page, "peer": peer, "viewer": cur_user, "cur_user": cur_user,
        "messaging_available": await to_thread(can_send_message, cur_user, peer),
    }), headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})
