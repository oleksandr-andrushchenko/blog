import facebook_service
import pinterest_service
from web import json_response, read_json_body
import asyncio
import json
from dataclasses import replace
from urllib.parse import urlencode

from thread_utils import to_thread

import login_link_service
import linkedin_service

import telegram_service
import threads_sharing_service

from app_config import get_allowed_origins, get_auth_cookie_domain, is_prod
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import PlainTextResponse, Response

from api_deps import (
    get_error_response,
)
from api_utils import (
    create_article,
    create_contact_message,
    update_article_status,
    get_all_articles,
    get_all_article_hrefs,
    update_user,
    update_article,
    update_article_impression,
    update_user_impression,
    update_user_status,
    create_article_comment,
    update_article_comment,
    create_catalog_guide,
    update_topic,
    update_category,
    create_topic_subscription,
    delete_topic_subscription,
    upsert_redirect,
)
from article_dtos import ArticleCommentDTO, ArticleDTO
from basic_dtos import ContactMessageDTO
from deps import (
    ImageFileDTODep,
    SharePayloadDep,
    ArticleCommentQueryDep,
    UpdateUserDTODep,
    UpdateArticleDTODep,
    UpdateArticleStatusDTODep,
    UpdateArticleImpressionDTODep,
    UpdateUserImpressionDTODep,
    UpdateUserStatusDTODep,
    ArticleCommentDep,
    UpdateArticleCommentDTODep,
    UpdateTopicDTODep,
    UpdateCategoryDTODep,
    TopicSubscriptionDTODep,
    DropCDNCacheDTODep,
    UpsertRedirectDTODep,
    RelatedArticleQueryDep,
)
from notifications import get_request_log_context, log_request
from query_dtos import ArticleStatus, UserStatus
from related_articles import get_related_articles
from shared_deps import (
    get_opt_cur_user,
    validate_collection_offset,
    OptCurUserDep,
    CurUserDep,
    ArticleQueryDep,
    ArticleListingQueryDep,
    ArticleDep,
    TopicQueryDep,
    UserQueryDep,
    UserDep,
    TopicDep,
    CategoryDep,
    CategoryQueryDep,
)
from shared_utils import (
    CodeExchangeFailedError, InvalidCodeError, InvalidTokenError, inject_template_global_vars,
    find_topic,
    get_catalog_article_page, get_other_author_articles,
    get_categories,
    get_article_url,
    get_topics, Topic, SlugDuplicationError, NotAuthorizedError, TopicByOldSlugRequestedError, UserNotFoundError,
    logger, get_html_content, get_url, get_users, get_latest_articles_by_user, get_articles, find_user,
    find_article_impression, find_user_impression, get_user_url, NotAuthenticatedError,
    find_article, get_article_comments, get_article_comment_url, get_topic_url, get_user_topic_subscriptions,
)
from web import Application, Request, HTTPException, HTMLResponse, JSONResponse, RedirectResponse, \
    RequestValidationError, CORSMiddleware
from web import TrailingSlashMiddleware, register_legacy_routes

BANNED_PUBLIC_READS = {
    "api-articles", "article-hrefs", "articles-fragment", "related-articles-fragment",
    "article-comments-fragment", "api-topics", "get-categories", "categories-fragment", "topics-fragment",
    "users-fragment", "user-articles-fragment",
}
BANNED_ALLOWED_ACTIONS = {
    "delete-account", "retry-account-deletion", "provider-data-deletion",
    "create-contact-message", "telegram-webhook",
}


async def restrict_banned_session(request: Request, route_name: str):
    if not request.cookies.get("token") or route_name in BANNED_ALLOWED_ACTIONS:
        return
    user = await to_thread(get_opt_cur_user, request)
    if not user or user.status != UserStatus.BANNED:
        return
    if request.method in {"GET", "HEAD"} and route_name in BANNED_PUBLIC_READS:
        request.state.banned_session = True
        request.state.cur_user = None
        return
    raise HTTPException(403, {"account_status": "banned", "message": "This account is banned"})


app = Application(request_policy=restrict_banned_session)
app.add_middleware(TrailingSlashMiddleware)
register_legacy_routes(app)


@app.get("/robots.txt", name="api-robots")
async def robots_txt():
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


from api_route_metadata import API_URL_ROUTES


def route(method, name, **kwargs):
    return getattr(app, method)(API_URL_ROUTES[name], name=name, **kwargs)


from web_route_metadata import WEB_URL_ROUTES

for _name, _path in WEB_URL_ROUTES.items():
    app.add_url_route(_path, _name)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_api_response_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if (getattr(request.state, "banned_session", False) or
            getattr(getattr(request.state, "cur_user", None), "status", None) == UserStatus.BANNED):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers.add_vary_header("Cookie")
    path = request.url.path.rstrip("/")
    if (path.removeprefix("/").partition("/")[0] in {"messages", "notifications", "bookmarks"} or
            path in {API_URL_ROUTES["begin-auth-action"], API_URL_ROUTES["complete-auth-action"],
                     API_URL_ROUTES["welcome-seen"], API_URL_ROUTES["record-presence"]} or
            path.startswith(("/integrations/facebook-page", "/integrations/project/", "/integrations/personal/",
                             "/integrations/personal-facebook-page")) or
            path.endswith("/share/facebook-page") or "/share/project/" in path or "/share/personal" in path):
        response.headers["Cache-Control"] = "private, no-store"
    if path in {API_URL_ROUTES["facebook-page-callback"], API_URL_ROUTES["pinterest-callback"],
                API_URL_ROUTES["threads-callback"], API_URL_ROUTES["login-link-callback"],
                API_URL_ROUTES["linkedin-callback"]}:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    if path == API_URL_ROUTES["email-auth"]:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    if path.startswith("/users/") and path.endswith("/login-methods"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.middleware("http")(inject_template_global_vars)


@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    return await log_request(request, call_next, logger)


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(_request: Request, exc: StarletteHTTPException):
    return get_error_response(exc.status_code, exc.detail)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception):
    logger.error("Unhandled request exception", exc_info=exc,
                 extra={"context": get_request_log_context(_request)})
    return get_error_response(500)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    return get_error_response(422, exc.details)


@app.exception_handler(NotAuthenticatedError)
async def not_authenticated_error_handler(_request: Request, _exc: NotAuthenticatedError):
    return get_error_response(401)


@app.exception_handler(NotAuthorizedError)
async def not_authorized_error_handler(_request: Request, exc: NotAuthorizedError):
    return get_error_response(403, {"permission": exc.permission})


@app.exception_handler(TopicByOldSlugRequestedError)
async def topic_redirect_exception_handler(request: Request, exc: TopicByOldSlugRequestedError):
    if request.url.path.startswith("/topics/"):
        url = get_url(request, "edit-topic", slug=exc.topic.slug)
    else:
        url = get_topic_url(request, exc.topic)
    return RedirectResponse(url=url, status_code=308)


@route("post", "upload-public-file", response_class=JSONResponse)
async def upload_public_file(image_file_dto: ImageFileDTODep) -> str:
    from api_utils import resize_public_image, save_public_file

    return save_public_file(resize_public_image(image_file_dto))


@route("post", "upload-article-image", response_class=JSONResponse)
async def upload_article_image(image_file_dto: ImageFileDTODep, cur_user: CurUserDep) -> str:
    from shared_utils import Permission, verify_authorization
    verify_authorization(cur_user, Permission.CREATE_ARTICLE)
    if cur_user.status != UserStatus.ACTIVE:
        raise HTTPException(403, "An active account is required")
    from article_image_service import save_article_image

    return save_article_image(image_file_dto, resize_unmarked=True)


@route("post", "create-article", response_class=JSONResponse)
async def _create_article(article_dto: ArticleDTO, cur_user: CurUserDep, request: Request) -> str:
    try:
        article = await to_thread(create_article, article_dto, cur_user)
        logger.info("New article created", extra={"context": get_article_url(request, article, absolute=True)})
        if request.query_params.get("return_to") == "edit":
            return get_url(request, "edit-article", article_id=article.id)
        return get_article_url(request, article)
    except SlugDuplicationError as e:
        raise HTTPException(status_code=409, detail=e.to_dict())


@route("get", "articles-fragment", response_class=HTMLResponse)
async def articles_fragment(query_dto: ArticleListingQueryDep, cur_user: OptCurUserDep, catalog: str = "") -> str:
    if catalog == "1":
        try:
            articles = await to_thread(get_catalog_article_page, query_dto)
        except ValueError as exc:
            raise RequestValidationError({"catalog": str(exc)}) from exc
        return get_html_content("fragments/catalog-articles.html", {"articles": articles})
    return get_html_content("fragments/articles.html", {
        "articles": await to_thread(get_articles, query_dto, cur_user, cards_only=True)
    })


@route("get", "api-articles", response_class=JSONResponse)
async def _articles(cur_user: OptCurUserDep, request: Request) -> dict[str, str]:
    articles = await to_thread(get_all_articles, cur_user)
    return {get_article_url(request, article): article.title for article in articles}


@route("get", "related-articles-fragment", response_class=HTMLResponse)
async def related_articles_fragment(article: ArticleDep, query_dto: RelatedArticleQueryDep) -> str:
    try:
        articles = await get_related_articles(article, query_dto.limit, query_dto.offset)
    except ValueError as exc:
        raise RequestValidationError({"offset": str(exc)}) from exc
    return get_html_content("fragments/related-articles.html", {"articles": articles})


@route("get", "article-hrefs", response_class=JSONResponse)
async def _article_hrefs(cur_user: OptCurUserDep) -> dict[str, list[str]]:
    return await to_thread(get_all_article_hrefs, cur_user)


@route("get", "article-comments-fragment", response_class=HTMLResponse)
async def article_comments_fragment(article: ArticleDep, query_dto: ArticleCommentQueryDep,
                                    cur_user: OptCurUserDep) -> HTMLResponse:
    validate_collection_offset(query_dto, "pk", f"POST#{article.id}")
    return HTMLResponse(get_html_content("fragments/article-comments.html", {
        "article": article, "comments": await to_thread(get_article_comments, article, query_dto), "cur_user": cur_user,
    }), headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})


@route("patch", "update-article", response_class=JSONResponse)
async def _update_article(article: ArticleDep, update_article_dto: UpdateArticleDTODep, cur_user: CurUserDep,
                          request: Request) -> str:
    try:
        await to_thread(update_article, article, update_article_dto, cur_user, request)
        return get_article_url(request, article)
    except SlugDuplicationError as e:
        raise HTTPException(status_code=409, detail=e.to_dict())


@route("post", "update-article-status", response_class=JSONResponse)
async def _update_article_status(article: ArticleDep, update_article_status_dto: UpdateArticleStatusDTODep,
                                 cur_user: CurUserDep, request: Request) -> str:
    await to_thread(update_article_status, article, update_article_status_dto, cur_user, request, manual=True)
    return get_article_url(request, article)


@route("post", "update-article-impression", response_class=HTMLResponse)
async def _update_article_impression(article: ArticleDep, update_article_impression_dto: UpdateArticleImpressionDTODep,
                                     cur_user: CurUserDep, request: Request) -> str:
    update_article_impression(article, update_article_impression_dto, cur_user, request)
    (
        article,
        article_impression,
    ) = await asyncio.gather(
        to_thread(find_article, article.id),
        to_thread(find_article_impression, article, cur_user),
    )
    return get_html_content("fragments/article-impressions.html", {
        "article": article,
        "article_impression": article_impression,
        "cur_user": cur_user,
    })


@route("post", "create-article-comment", response_class=JSONResponse)
async def _create_article_comment(article: ArticleDep, article_comment_dto: ArticleCommentDTO, cur_user: CurUserDep,
                                  request: Request) -> str:
    article_comment = create_article_comment(article, article_comment_dto, cur_user, request)
    return get_article_comment_url(request, article, article_comment, focus=bool(article_comment.reply_to_id))


@route("patch", "update-article-comment",
       response_class=JSONResponse)
async def _update_article_comment(article: ArticleDep, article_comment: ArticleCommentDep,
                                  update_article_comment_dto: UpdateArticleCommentDTODep, cur_user: CurUserDep,
                                  request: Request) -> str:
    update_article_comment(article, article_comment, update_article_comment_dto, cur_user, request)
    return get_article_comment_url(request, article, article_comment)


@route("post", "create-contact-message", status_code=204)
async def _create_contact_message(message_dto: ContactMessageDTO, cur_user: OptCurUserDep, request: Request) -> None:
    create_contact_message(message_dto, cur_user, req=request)


@route("post", "report-article", status_code=204)
async def _report_article(article: ArticleDep, message_dto: ContactMessageDTO, cur_user: OptCurUserDep,
                         request: Request) -> None:
    create_contact_message(message_dto, cur_user, req=request, report_target=article)


@route("post", "report-user", status_code=204)
async def _report_user(user: UserDep, message_dto: ContactMessageDTO, cur_user: OptCurUserDep,
                      request: Request) -> None:
    create_contact_message(message_dto, cur_user, req=request, report_target=user)


@route("get", "topic-subscriptions", response_class=JSONResponse)
async def _get_topic_subscriptions(cur_user: CurUserDep):
    return get_user_topic_subscriptions(cur_user)


@route("post", "create-topic-subscription", response_class=HTMLResponse)
async def _create_topic_subscription(dto: TopicSubscriptionDTODep, cur_user: CurUserDep, request: Request):
    try:
        async def get_topic():
            if len(dto.topics) == 1:
                return await to_thread(find_topic, dto.topics[0])
            return None

        (
            topic,
            topic_subscription,
        ) = await asyncio.gather(
            get_topic(),
            to_thread(create_topic_subscription, dto, cur_user, req=request),
        )
        return get_html_content("fragments/topic-subscription.html", {
            "cur_user": cur_user,
            "topic": topic,
            "topics": topic_subscription.topics,
            "topic_subscription": topic_subscription,
        })
    except SlugDuplicationError as exc:
        raise HTTPException(status_code=409, detail=exc.to_dict())


@route("delete", "delete-topic-subscription",
       response_class=HTMLResponse)
async def _delete_topic_subscription(topic_subscription_id: str, cur_user: CurUserDep):
    try:
        topic_subscription = delete_topic_subscription(topic_subscription_id, cur_user)
        topic = find_topic(topic_subscription.topics[0]) if len(topic_subscription.topics) == 1 else None
        return get_html_content("fragments/topic-subscription.html", {
            "cur_user": cur_user,
            "topic": topic,
            "topics": topic_subscription.topics,
            "topic_subscription": None,
        })
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@route("post", "create-topic", response_class=JSONResponse)
async def _create_topic(dto: UpdateTopicDTODep, cur_user: CurUserDep, request: Request) -> str:
    slug = await to_thread(create_catalog_guide, dto, cur_user, request)
    return get_url(request, "edit-topic", True, slug=slug)


@route("patch", "update-topic", response_class=JSONResponse)
async def _update_topic(update_topic_dto: UpdateTopicDTODep, topic: TopicDep,
                      cur_user: CurUserDep,
                      request: Request) -> str:
    update_topic(topic, update_topic_dto, cur_user, request)
    return get_topic_url(request, topic)


def _get_nonempty_topic_suggestions(query_dto):
    page_query = replace(query_dto)
    matches = []
    while len(matches) < query_dto.limit:
        page_query.limit = query_dto.limit - len(matches)
        page = get_topics(page_query)
        if not page:
            break
        matches.extend(topic for topic in page if topic.articles_count > 0)
        next_offset = page[-1].offset
        if not next_offset or next_offset == page_query.offset:
            break
        page_query.offset = next_offset
    return matches


@route("get", "api-topics", response_class=JSONResponse)
async def _get_topics(query_dto: TopicQueryDep, published_only: bool = False) -> list[Topic]:
    if published_only:
        return await to_thread(_get_nonempty_topic_suggestions, query_dto)
    return await to_thread(get_topics, query_dto)


@route("get", "get-categories", response_class=JSONResponse)
async def _get_categories():
    return await to_thread(get_categories)


@route("get", "categories-fragment", response_class=HTMLResponse)
async def categories_fragment(query_dto: CategoryQueryDep, cur_user: OptCurUserDep) -> HTMLResponse:
    categories = await to_thread(get_categories, query_dto)
    return HTMLResponse(get_html_content("fragments/categories.html", {
        "categories": categories,
        "cur_user": cur_user,
    }), headers={"Cache-Control": "private, no-store"})


@route("post", "create-category", response_class=JSONResponse)
async def _create_category(dto: UpdateCategoryDTODep, cur_user: CurUserDep, request: Request) -> str:
    slug = await to_thread(create_catalog_guide, dto, cur_user, request)
    return get_url(request, "edit-category", True, slug=slug)


@route("patch", "update-category", response_class=JSONResponse)
async def _update_category(update_category_dto: UpdateCategoryDTODep,
                           category: CategoryDep, cur_user: CurUserDep,
                           request: Request) -> str:
    update_category(category, update_category_dto, cur_user)
    return get_url(request, "categories", True)


@route("get", "topics-fragment", response_class=HTMLResponse)
async def topics_fragment(query_dto: TopicQueryDep, cur_user: OptCurUserDep) -> HTMLResponse:
    return HTMLResponse(get_html_content("fragments/topics.html", {
        "topics": await to_thread(get_topics, query_dto, cards_only=True),
        "cur_user": cur_user,
    }), headers={"Cache-Control": "private, no-store"})


@route("get", "users-fragment", response_class=HTMLResponse)
async def users_fragment(query_dto: UserQueryDep, cur_user: OptCurUserDep) -> str:
    return get_html_content("fragments/users.html", {
        "users": await to_thread(get_users, query_dto, cur_user, cards_only=True),
        "h_tag_size": 2,
        "cur_user": cur_user,
    })


@route("post", "update-user-status", response_class=JSONResponse)
async def _update_user_status(user: UserDep, update_user_status_dto: UpdateUserStatusDTODep,
                              cur_user: CurUserDep, request: Request) -> str:
    await to_thread(update_user_status, user, update_user_status_dto, cur_user, request)
    return get_user_url(request, user)


@route("post", "update-user-impression", response_class=HTMLResponse)
async def _update_user_impression(user: UserDep, update_user_impression_dto: UpdateUserImpressionDTODep,
                                  cur_user: CurUserDep, request: Request) -> str:
    update_user_impression(user, update_user_impression_dto, cur_user, request)
    (
        user,
        user_impression,
    ) = await asyncio.gather(
        to_thread(find_user, user.id),
        to_thread(find_user_impression, user, cur_user),
    )
    return get_html_content("fragments/user-impressions.html", {
        "user": user,
        "user_impression": user_impression,
        "cur_user": cur_user,
    })


@route("patch", "update-user", response_class=JSONResponse)
async def _update_user(update_user_dto: UpdateUserDTODep, user: UserDep, cur_user: CurUserDep, request: Request) -> str:
    update_user(user, update_user_dto, cur_user, request)
    return get_user_url(request, user)


@route("get", "user-articles-fragment", response_class=HTMLResponse)
async def user_articles_fragment(user: UserDep, query_dto: ArticleQueryDep, cur_user: OptCurUserDep,
                                 exclude_article: str = "") -> str:
    validate_collection_offset(query_dto, "post_user_status_pk", f"POST#{user.id}#{query_dto.status}")
    if exclude_article:
        if query_dto.status != ArticleStatus.PUBLISHED:
            raise RequestValidationError({"status": "Author recommendations require published articles"})
        articles = await to_thread(get_other_author_articles, user, exclude_article, query_dto.offset)
        return get_html_content("fragments/related-articles.html", {"articles": articles})
    return get_html_content("fragments/catalog-articles.html", {
        "query": query_dto,
        "articles": await to_thread(get_latest_articles_by_user, user, query_dto, cur_user, cards_only=True),
        "cur_user": cur_user,
    })


@route("post", "generate-sitemap")
async def _generate_sitemap(cur_user: CurUserDep, request: Request) -> JSONResponse:
    from sitemap_service import submit_sitemap

    return JSONResponse(submit_sitemap(cur_user, request), status_code=202,
                        headers={"Cache-Control": "no-store"})


@route("post", "drop-cdn-cache")
async def _drop_cdn_cache(cur_user: CurUserDep, drop_cache_dto: DropCDNCacheDTODep) -> dict:
    from api_utils import drop_cdn_cache

    success, items_count = drop_cdn_cache(cur_user, drop_cache_dto.paths)
    return {"success": success, "items_count": items_count}


@route("post", "upsert-redirect")
async def _upsert_redirect(cur_user: CurUserDep, redirect_dto: UpsertRedirectDTODep):
    return upsert_redirect(redirect_dto, cur_user)


@route('get', 'bookmarks-list')
async def bookmarks_list(request: Request, cur_user: CurUserDep):
    from bookmarks import list_bookmarks

    page = await to_thread(list_bookmarks, cur_user, request.query_params.get('limit', 24),
                           request.query_params.get('offset'))
    return JSONResponse({'articles': [{'id': p.id, 'title': p.title, 'url': get_article_url(request, p)}
                                     for p in page['articles']], 'offset': page['offset']},
                        headers={'Cache-Control': 'private, no-store', 'X-Robots-Tag': 'noindex, nofollow'})


@route('post', 'bookmark-status')
async def bookmark_status(request: Request, cur_user: CurUserDep):
    from bookmarks import bookmark_states

    _integration_mutation(request)
    body = await read_json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(422, 'Supply article_ids')
    states = await to_thread(bookmark_states, cur_user, body.get('article_ids'))
    return JSONResponse(states, headers={'Cache-Control': 'private, no-store'})


@route('post', 'update-bookmark')
async def update_bookmark(article_id: str, request: Request, cur_user: CurUserDep):
    from bookmark_service import set_bookmark

    _integration_mutation(request)
    body = await read_json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(422, 'Supply saved')
    result = await to_thread(set_bookmark, cur_user, article_id, body.get('saved'), request)
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


@route('post', 'email-auth')
async def email_auth(request: Request, cur_user: OptCurUserDep):
    from auth_action_service import require_action_request
    from auth_session import complete_sign_in, set_token_cookie
    from email_auth_service import run
    from login_flow import browser_cookie, claim_login, pending_login, return_url

    require_action_request(request)
    body = await read_json_body(request)
    state, linking = body.get('state'), body.get('link', False)
    if type(linking) is not bool or (state is not None and (not isinstance(state, str) or linking)):
        raise HTTPException(422, 'Invalid sign-in request')
    if linking and (not cur_user or cur_user.status != UserStatus.ACTIVE):
        raise HTTPException(403, 'Sign in to connect a login method')
    if state is not None:
        await to_thread(pending_login, request, state=state)

    identity = await to_thread(run, body)
    if identity is None:
        return JSONResponse({'ok': True})
    if linking:
        try:
            outcome = await to_thread(login_link_service.attach_login_identity, cur_user, identity, [])
        except login_link_service.LoginLinkError as error:
            outcome = error.reason
        destination = get_url(request, 'edit-user', user_id=cur_user.id, absolute=True, login_link=outcome)
        return JSONResponse({'redirect_url': destination + '#integrations'})

    pending = (await to_thread(claim_login, request, state=state) if state is not None else
               {'return_url': return_url(body.get('return_url'))})
    try:
        token, destination = await to_thread(complete_sign_in, identity, request, pending['return_url'], pending)
    except InvalidTokenError as error:
        raise HTTPException(401, str(error)) from None
    response = JSONResponse({'redirect_url': destination})
    set_token_cookie(token, response)
    browser_cookie(response)
    return response


@route('post', 'begin-auth-action')
async def begin_auth_action(request: Request):
    from auth_action_service import require_action_request, validate_intent
    from login_flow import begin_login, browser_cookie

    require_action_request(request)
    body = await read_json_body(request)
    intent = validate_intent(body)
    destination, binding = await to_thread(begin_login, request, body.get('return_url'), intent=intent)
    response = JSONResponse({'login_url': destination}, headers={'Cache-Control': 'no-store'})
    browser_cookie(response, binding)
    return response


@route('post', 'complete-auth-action')
async def complete_auth_action(request: Request, cur_user: CurUserDep):
    from auth_action_service import complete_action, require_action_request

    require_action_request(request)
    result = await to_thread(complete_action, cur_user, request, await read_json_body(request))
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


@route('post', 'welcome-seen')
async def welcome_seen(request: Request, cur_user: CurUserDep):
    from auth_action_service import require_action_request
    from welcome_service import acknowledge_welcome

    require_action_request(request)
    result = await to_thread(acknowledge_welcome, cur_user)
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


def _integration_mutation(request):
    origin = request.headers.get("origin")
    if origin and origin not in get_allowed_origins():
        raise HTTPException(403, "Untrusted request origin")
    if request.method != "DELETE" and request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Use application/json")


@route("post", "delete-account")
async def delete_account(user: UserDep, cur_user: CurUserDep, request: Request):
    import account_deletion_service

    _integration_mutation(request)
    try:
        payload = await read_json_body(request)
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Type DELETE to confirm account deletion") from None
    code = await to_thread(account_deletion_service.delete_own_account, user, cur_user, payload)
    response = JSONResponse(account_deletion_service.result(code, request), status_code=202,
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.delete_cookie("token", path="/", secure=is_prod(), httponly=True, samesite="lax")
    response.delete_cookie("token", path="/", domain=get_auth_cookie_domain(),
                           secure=is_prod(), httponly=True, samesite="lax")
    return response


@route("post", "retry-account-deletion")
async def retry_account_deletion(request: Request):
    from account_deletion_service import retry_deletion

    _integration_mutation(request)
    payload = await read_json_body(request)
    result = await to_thread(retry_deletion, payload.get("code"))
    return JSONResponse(result, status_code=202, headers={"Cache-Control": "no-store",
                                                          "Referrer-Policy": "no-referrer"})


@route("post", "provider-data-deletion")
async def provider_data_deletion(provider: str, request: Request):
    import account_deletion_service
    import provider_deletion_service

    length = request.headers.get("content-length", "0")
    if length.isdigit() and int(length) > 20000:
        raise HTTPException(413, "Request is too large")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 20000:
            raise HTTPException(413, "Request is too large")
    from urllib.parse import parse_qs
    try:
        payload = parse_qs(body.decode(), max_num_fields=10)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Invalid provider request") from None
    code = await to_thread(provider_deletion_service.accept_meta_request, provider,
                           (payload.get("signed_request") or [None])[0])
    return JSONResponse(account_deletion_service.result(code, request),
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@route("get", "login-connection")
async def login_connection(user: UserDep, cur_user: CurUserDep):
    result = login_link_service.connection_status(user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "login-connection")
async def connect_login_method(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    body = await read_json_body(request)
    result, binding = await to_thread(login_link_service.begin_connection, user, cur_user, request,
                                      provider=body.get('provider'))
    response = JSONResponse(result, headers={"Cache-Control": "no-store"})
    if binding is not None:
        response.set_cookie(login_link_service.COOKIE_NAME, binding,
                            max_age=login_link_service.CONNECT_LIFETIME_MS // 1000,
                            path=API_URL_ROUTES["login-link-callback"], secure=is_prod(), httponly=True, samesite="lax")
    return response


@route("get", "login-link-callback")
async def login_link_callback(cur_user: CurUserDep, request: Request):
    try:
        outcome = await to_thread(login_link_service.complete_connection, cur_user, request)
    except login_link_service.LoginLinkError as error:
        outcome = error.reason
    except (InvalidCodeError, CodeExchangeFailedError, InvalidTokenError):
        outcome = "failed"
    destination = get_url(request, "edit-user", user_id=cur_user.id, absolute=True)
    response = RedirectResponse(destination + "?" + urlencode({"login_link": outcome}) + "#integrations",
                                status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.delete_cookie(login_link_service.COOKIE_NAME, path=API_URL_ROUTES["login-link-callback"],
                           secure=is_prod(), httponly=True, samesite="lax")
    return response


@route("get", "telegram-connection")
async def telegram_connection(user: UserDep, cur_user: CurUserDep):
    result = await to_thread(telegram_service.connection_status, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "telegram-connection")
async def connect_telegram(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(telegram_service.begin_connection, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("delete", "telegram-connection")
async def disconnect_telegram(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(telegram_service.disconnect, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "share-article-telegram")
async def share_article_telegram(article: ArticleDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(telegram_service.share_article, article, cur_user, request)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "telegram-webhook")
async def telegram_webhook(request: Request):
    telegram_service.verify_webhook(request.headers.get("x-telegram-bot-api-secret-token"))
    body = await request.body()
    if len(body) > 65536:
        raise HTTPException(413, "Update too large")
    try:
        update = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid Telegram update") from None
    if not isinstance(update, dict):
        raise HTTPException(400, "Invalid Telegram update")
    result = await to_thread(telegram_service.handle_update, update)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("get", "linkedin-connection")
async def linkedin_connection(user: UserDep, cur_user: CurUserDep, request: Request):
    result = await to_thread(linkedin_service.connection_status, user, cur_user, request.cookies.get("token"))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "linkedin-connection")
async def connect_linkedin(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    destination = request.query_params.get("destination", "member")
    if destination == "select":
        return await to_thread(linkedin_service.select_page, user, cur_user, request.cookies.get("token"),
                               await read_json_body(request))
    if destination not in ("member", "page"):
        raise HTTPException(422, "Unknown LinkedIn destination")
    result, binding = await to_thread(linkedin_service.begin_connection, user, cur_user, request, destination == "page")
    response = JSONResponse(result, headers={"Cache-Control": "no-store"})
    response.set_cookie(linkedin_service.COOKIE_NAME, binding,
                        max_age=linkedin_service.CONNECT_LIFETIME_MS // 1000,
                        path=API_URL_ROUTES["linkedin-callback"], secure=True, httponly=True, samesite="lax")
    return response


@route("get", "linkedin-callback")
async def linkedin_callback(cur_user: CurUserDep, request: Request):
    reason = None
    try:
        connected = await to_thread(
            linkedin_service.complete_connection, cur_user,
            state=request.query_params.get("state"),
            binding=request.cookies.get(linkedin_service.COOKIE_NAME),
            code=request.query_params.get("code"),
            auth_cookie=request.cookies.get("token"),
            denied=bool(request.query_params.get("error"))
        )
        outcome = "select_page" if connected == "select_page" else ("connected" if connected else "denied")
    except HTTPException as error:
        if error.status_code not in (409, 422, 429, 502, 503):
            raise
        step = getattr(error, "connection_step", "validation")
        logger.warning("LinkedIn connection failed: step=%s status=%s", step, error.status_code)
        if error.status_code == 429:
            reason = "rate_limit"
        elif error.status_code == 503:
            reason = "configuration"
        elif step in ("authorization", "token", "profile"):
            reason = step
        elif error.status_code == 409:
            reason = "expired"
        outcome = "error"
    destination = get_url(request, "edit-user", user_id=cur_user.id, absolute=True,
                          linkedin=outcome, linkedin_reason=reason) + "#integrations"
    response = RedirectResponse(destination, status_code=303, headers={"Cache-Control": "no-store",
                                                                       "Referrer-Policy": "no-referrer"})
    response.delete_cookie(linkedin_service.COOKIE_NAME, path=API_URL_ROUTES["linkedin-callback"],
                           secure=True, httponly=True, samesite="lax")
    return response


@route("delete", "linkedin-connection")
async def disconnect_linkedin(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(linkedin_service.disconnect, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "share-article-linkedin")
async def share_article_linkedin(article: ArticleDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(linkedin_service.share_article, article, cur_user, request)
    return JSONResponse(result, status_code=202 if result.get("status") == "unconfirmed" else 200,
                        headers={"Cache-Control": "no-store"})


@route("get", "publishing-schedules")
async def publishing_schedules(cur_user: CurUserDep):
    from social_scheduler import overview

    return JSONResponse(await to_thread(overview, cur_user), headers={"Cache-Control": "no-store"})


@route("patch", "publishing-schedules")
async def update_publishing_schedules(cur_user: CurUserDep, request: Request):
    from social_scheduler import update_settings

    _integration_mutation(request)
    result = await to_thread(update_settings, cur_user, await read_json_body(request))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("get", "article-publishing-schedules")
async def article_publishing_schedules(article: ArticleDep, cur_user: CurUserDep):
    from social_scheduler import overview

    return JSONResponse(await to_thread(overview, cur_user, article), headers={"Cache-Control": "no-store"})


@route("get", "schedule-article-publication")
async def publishing_slot(provider: str, article: ArticleDep, cur_user: CurUserDep):
    from social_scheduler import preview

    result = await to_thread(preview, provider, cur_user, article)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "schedule-article-publication")
@route("patch", "schedule-article-publication")
async def schedule_article_publication(provider: str, article: ArticleDep, cur_user: CurUserDep, request: Request):
    from social_scheduler import book, edit_caption

    _integration_mutation(request)
    payload = await read_json_body(request)
    if not isinstance(payload, dict) or type(payload.get("scheduled_at")) is not int:
        raise HTTPException(422, "Preview a publishing slot before scheduling")
    if "caption" in payload and not isinstance(payload["caption"], str):
        raise HTTPException(422, "Enter a caption")
    date_reviewed = payload.get("date_reviewed") is True
    if request.method == "PATCH":
        if not all(isinstance(payload.get(key), str) for key in ("job_id", "caption_version", "caption")):
            raise HTTPException(422, "Preview a scheduled post before editing its caption")
        result = await to_thread(edit_caption, provider, cur_user, article, payload["job_id"], payload["scheduled_at"],
                                 payload["caption_version"], payload["caption"], date_reviewed=date_reviewed)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    result = await to_thread(book, provider, cur_user, article, payload["scheduled_at"], payload.get("caption"),
                             date_reviewed=date_reviewed)
    return JSONResponse(result, status_code=201, headers={"Cache-Control": "no-store"})


@route("post", "manage-scheduled-publication")
async def manage_scheduled_publication(provider: str, cur_user: CurUserDep, request: Request):
    from social_scheduler import manage_job

    _integration_mutation(request)
    payload = await read_json_body(request)
    if (not isinstance(payload, dict) or not isinstance(payload.get("job_id"), str)
            or payload.get("action") not in ("cancel", "retry")):
        raise HTTPException(422, "Choose a scheduled post and action")
    result = await to_thread(manage_job, provider, payload["job_id"], cur_user, payload["action"])
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("get", "personal-social-connection")
@route("get", "project-social-connection")
async def project_social_connection(provider: str, cur_user: CurUserDep, request: Request):
    from project_social_service import connection_status

    result = await to_thread(connection_status, provider, cur_user, request.cookies.get('token'),
                             personal=request.scope['route_name'] == 'personal-social-connection')
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


@route("post", "personal-social-connection")
@route("post", "project-social-connection")
async def connect_project_social(provider: str, cur_user: CurUserDep, request: Request):
    from project_social_service import COOKIE_NAME, begin_connection, callback_path

    _integration_mutation(request)
    personal = request.scope['route_name'] == 'personal-social-connection'
    destination = request.query_params.get('destination', 'member')
    if personal and destination != 'member':
        raise HTTPException(422, 'Unknown personal destination')
    if provider == 'linkedin' and destination == 'select':
        from project_social_service import select_linkedin_page
        return await to_thread(select_linkedin_page, cur_user, request.cookies.get('token'), await read_json_body(request))
    if destination != 'member' and (provider != 'linkedin' or destination != 'page'):
        raise HTTPException(422, 'Unknown project destination')
    result, binding = await to_thread(begin_connection, provider, cur_user, request.cookies.get('token'),
                                      destination == 'page', personal=personal)
    response = JSONResponse(result)
    if binding:
        response.set_cookie(COOKIE_NAME, binding, max_age=600, path=callback_path(provider),
                            secure=True, httponly=True, samesite='lax')
    return response


@route("get", "project-social-callback")
async def project_social_callback(provider: str, cur_user: CurUserDep, request: Request):
    from project_social_service import COOKIE_NAME, authorize, callback_path, complete_connection

    personal = request.query_params.get('state', '').startswith('user.')
    authorize(cur_user, provider, personal=personal)
    if provider == 'telegram':
        raise HTTPException(404, 'Telegram connects through its bot')
    try:
        connected = await to_thread(
            complete_connection, provider, cur_user, personal=personal, state=request.query_params.get('state'),
            code=request.query_params.get('code'), binding=request.cookies.get(COOKIE_NAME),
            auth_cookie=request.cookies.get('token'), denied=bool(request.query_params.get('error')),
        )
        outcome = 'select_page' if connected == 'select_page' else ('connected' if connected else 'cancelled')
    except HTTPException as error:
        if error.status_code not in {409, 422, 429, 502, 503}:
            raise
        logger.warning('Project %s connection failed with status %s', provider, error.status_code)
        outcome = 'error'
    if personal:
        location = get_url(request, 'edit-user', user_id=cur_user.id, absolute=True,
                           project_provider=provider, project_outcome=outcome) + '#integrations'
    else:
        location = get_url(request, 'utils', absolute=True, project_provider=provider,
                           project_outcome=outcome) + '#project-' + provider
    response = RedirectResponse(location, status_code=303, headers={'Referrer-Policy': 'no-referrer'})
    response.delete_cookie(COOKIE_NAME, path=callback_path(provider), secure=True, httponly=True, samesite='lax')
    return response


@route("delete", "personal-social-connection")
@route("delete", "project-social-connection")
async def disconnect_project_social(provider: str, cur_user: CurUserDep, request: Request):
    from project_social_service import disconnect

    _integration_mutation(request)
    return await to_thread(disconnect, provider, cur_user, personal=request.scope['route_name'] == 'personal-social-connection')


@route("post", "project-youtube-stage")
async def stage_project_youtube(cur_user: CurUserDep, request: Request):
    from youtube_service import stage

    _integration_mutation(request)
    return json_response(await to_thread(stage, cur_user, await read_json_body(request)), status_code=201)


@route("post", "project-youtube-upload")
async def upload_project_youtube(cur_user: CurUserDep, request: Request):
    from youtube_service import submit

    _integration_mutation(request)
    result = await to_thread(submit, cur_user, await read_json_body(request))
    return json_response(result, status_code=202 if result['status'] in {'queued', 'uploading'} else 200)


@route("get", "project-youtube-upload")
async def project_youtube_upload_status(cur_user: CurUserDep, request: Request):
    from youtube_service import status

    return json_response(await to_thread(status, cur_user, request.query_params.get('upload_id')))


@route("get", "project-pinterest-boards")
async def project_pinterest_boards(cur_user: CurUserDep):
    from project_social_service import pinterest_boards

    return await to_thread(pinterest_boards, cur_user)


@route("patch", "project-pinterest-boards")
async def select_project_pinterest_board(cur_user: CurUserDep, request: Request):
    from project_social_service import select_pinterest_board

    _integration_mutation(request)
    body = await read_json_body(request)
    return await to_thread(select_pinterest_board, cur_user, body.get('board_id'))


@route("post", "share-article-personal-social")
@route("post", "share-article-project-social")
async def share_article_project_social(article: ArticleDep, provider: str, cur_user: CurUserDep, request: Request):
    from project_social_service import publish

    _integration_mutation(request)
    body = await read_json_body(request)
    result = await to_thread(publish, provider, article, cur_user, request, body.get('event_id'),
                             personal=request.scope['route_name'] == 'share-article-personal-social', payload=body)
    return json_response(result, status_code=202 if result['status'] in {'processing', 'unconfirmed'} else 200)


@route("get", "personal-facebook-page-connection")
@route("get", "facebook-page-connection")
async def facebook_page_connection(cur_user: CurUserDep, request: Request):
    return await to_thread(facebook_service.connection_status, cur_user, request.cookies.get("token"),
                             personal='personal-facebook-page' in request.scope['route_name'])


@route("post", "personal-facebook-page-connection")
@route("post", "facebook-page-connection")
async def connect_facebook_page(cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result, binding = await to_thread(facebook_service.begin_connection, cur_user, request.cookies.get("token"),
                             personal='personal-facebook-page' in request.scope['route_name'])
    response = JSONResponse(result)
    response.set_cookie(facebook_service.COOKIE_NAME, binding,
                        max_age=facebook_service.CONNECT_LIFETIME_MS // 1000,
                        path=API_URL_ROUTES["facebook-page-callback"], secure=True, httponly=True, samesite="lax")
    return response


@route("get", "facebook-page-callback")
async def facebook_page_callback(cur_user: CurUserDep, request: Request):
    personal = request.query_params.get("state", "").startswith("user.")
    try:
        connected = await to_thread(
            facebook_service.complete_connection, cur_user, personal=personal,
            state=request.query_params.get("state"),
            binding=request.cookies.get(facebook_service.COOKIE_NAME),
            auth_cookie=request.cookies.get("token"),
            code=request.query_params.get("code"),
            denied=bool(request.query_params.get("error")),
        )
        outcome = "choose-page" if connected else "denied"
    except HTTPException as error:
        if error.status_code not in (409, 422, 429, 502, 503):
            raise
        logger.warning("Facebook Page connection failed: status=%s", error.status_code)
        outcome = "error"
    if personal:
        destination = get_url(request, "edit-user", user_id=cur_user.id, absolute=True, facebook=outcome) + "#integrations"
    else:
        destination = get_url(request, "utils", absolute=True, facebook=outcome) + "#facebook-page"
    response = RedirectResponse(destination, status_code=303)
    response.delete_cookie(facebook_service.COOKIE_NAME, path=API_URL_ROUTES["facebook-page-callback"],
                           secure=True, httponly=True, samesite="lax")
    return response


@route("delete", "personal-facebook-page-connection")
@route("delete", "facebook-page-connection")
async def disconnect_facebook_page(cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    return await to_thread(facebook_service.disconnect, cur_user,
                             personal='personal-facebook-page' in request.scope['route_name'])


@route("get", "personal-facebook-page-pages")
@route("get", "facebook-page-pages")
async def facebook_page_pages(cur_user: CurUserDep, request: Request):
    return await to_thread(facebook_service.list_pages, cur_user, request.cookies.get("token"),
                             personal='personal-facebook-page' in request.scope['route_name'])


@route("patch", "personal-facebook-page-connection")
@route("patch", "facebook-page-connection")
async def select_facebook_page(cur_user: CurUserDep, request: Request, payload: SharePayloadDep = None):
    _integration_mutation(request)
    page_id = payload.get("page_id") if isinstance(payload, dict) else None
    return await to_thread(facebook_service.select_page, cur_user, page_id, request.cookies.get("token"),
                             personal='personal-facebook-page' in request.scope['route_name'])


@route("post", "share-article-personal-facebook-page")
@route("post", "share-article-facebook-page")
async def share_article_facebook_page(article: ArticleDep, cur_user: CurUserDep, request: Request,
                                      payload: SharePayloadDep = None):
    _integration_mutation(request)
    event_id = payload.get("event_id") if isinstance(payload, dict) else None
    result = await to_thread(facebook_service.share_article, article, cur_user, request, event_id,
                             personal='personal-facebook-page' in request.scope['route_name'])
    return JSONResponse(result, status_code=202 if result.get("status") == "unconfirmed" else 200)


@route("get", "pinterest-connection")
async def pinterest_connection(user: UserDep, cur_user: CurUserDep):
    result = await to_thread(pinterest_service.connection_status, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "pinterest-connection")
async def connect_pinterest(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result, binding = await to_thread(pinterest_service.begin_connection, user, cur_user)
    response = JSONResponse(result, headers={"Cache-Control": "no-store"})
    response.set_cookie(pinterest_service.COOKIE_NAME, binding,
                        max_age=pinterest_service.CONNECT_LIFETIME_MS // 1000,
                        path=API_URL_ROUTES["pinterest-callback"], secure=True, httponly=True, samesite="lax")
    return response


@route("get", "pinterest-callback")
async def pinterest_callback(cur_user: CurUserDep, request: Request):
    reason = None
    try:
        connected = await to_thread(
            pinterest_service.complete_connection, cur_user,
            state=request.query_params.get("state"),
            binding=request.cookies.get(pinterest_service.COOKIE_NAME),
            code=request.query_params.get("code"),
            denied=bool(request.query_params.get("error"))
        )
        outcome = "connected" if connected else "denied"
    except HTTPException as error:
        if error.status_code not in (409, 422, 429, 502, 503):
            raise
        step = getattr(error, "connection_step", "validation")
        logger.warning("Pinterest connection failed: step=%s status=%s", step, error.status_code)
        if error.status_code == 429:
            reason = "rate_limit"
        elif error.status_code == 503:
            reason = "configuration"
        elif step in ("authorization", "token", "profile"):
            reason = step
        elif error.status_code == 409:
            reason = "expired"
        outcome = "error"
    destination = get_url(request, "edit-user", user_id=cur_user.id, absolute=True,
                          pinterest=outcome, pinterest_reason=reason) + "#integrations"
    response = RedirectResponse(destination, status_code=303, headers={"Cache-Control": "no-store",
                                                                       "Referrer-Policy": "no-referrer"})
    response.delete_cookie(pinterest_service.COOKIE_NAME, path=API_URL_ROUTES["pinterest-callback"],
                           secure=True, httponly=True, samesite="lax")
    return response


@route("delete", "pinterest-connection")
async def disconnect_pinterest(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(pinterest_service.disconnect, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("get", "pinterest-boards")
async def pinterest_boards(user: UserDep, cur_user: CurUserDep):
    result = await to_thread(pinterest_service.list_boards, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("patch", "pinterest-connection")
async def select_pinterest_board(user: UserDep, cur_user: CurUserDep, request: Request,
                                 payload: SharePayloadDep = None):
    _integration_mutation(request)
    board_id = payload.get("board_id") if isinstance(payload, dict) else None
    result = await to_thread(pinterest_service.select_board, user, cur_user, board_id)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "share-article-pinterest")
async def share_article_pinterest(article: ArticleDep, cur_user: CurUserDep, request: Request,
                                 payload: SharePayloadDep = None):
    _integration_mutation(request)
    event_id = payload.get("event_id") if isinstance(payload, dict) else None
    result = await to_thread(pinterest_service.share_article, article, cur_user, request, event_id)
    return JSONResponse(result, status_code=202 if result.get("status") == "unconfirmed" else 200,
                        headers={"Cache-Control": "no-store"})


@route("get", "threads-connection")
async def threads_connection(user: UserDep, cur_user: CurUserDep):
    result = await to_thread(threads_sharing_service.connection_status, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "threads-connection")
async def connect_threads(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result, binding = await to_thread(threads_sharing_service.begin_connection, user, cur_user)
    response = JSONResponse(result, headers={"Cache-Control": "no-store"})
    response.set_cookie(threads_sharing_service.COOKIE_NAME, binding,
                        max_age=threads_sharing_service.CONNECT_LIFETIME_MS // 1000,
                        path=API_URL_ROUTES["threads-callback"], secure=True, httponly=True, samesite="lax")
    return response


@route("get", "threads-callback")
async def threads_callback(cur_user: CurUserDep, request: Request):
    reason = None
    try:
        connected = await to_thread(
            threads_sharing_service.complete_connection, cur_user,
            state=request.query_params.get("state"),
            binding=request.cookies.get(threads_sharing_service.COOKIE_NAME),
            code=request.query_params.get("code"),
            denied=bool(request.query_params.get("error"))
        )
        outcome = "connected" if connected else "denied"
    except HTTPException as error:
        if error.status_code not in (409, 422, 429, 502, 503):
            raise
        step = getattr(error, "connection_step", "validation")
        logger.warning("Threads connection failed: step=%s status=%s", step, error.status_code)
        if error.status_code == 429:
            reason = "rate_limit"
        elif error.status_code == 503:
            reason = "configuration"
        elif step in ("authorization", "token", "profile"):
            reason = step
        elif error.status_code == 409:
            reason = "expired"
        outcome = "error"
    destination = get_url(request, "edit-user", user_id=cur_user.id, absolute=True,
                          threads=outcome, threads_reason=reason) + "#integrations"
    response = RedirectResponse(destination, status_code=303, headers={"Cache-Control": "no-store",
                                                                       "Referrer-Policy": "no-referrer"})
    response.delete_cookie(threads_sharing_service.COOKIE_NAME, path=API_URL_ROUTES["threads-callback"],
                           secure=True, httponly=True, samesite="lax")
    return response


@route("delete", "threads-connection")
async def disconnect_threads(user: UserDep, cur_user: CurUserDep, request: Request):
    _integration_mutation(request)
    result = await to_thread(threads_sharing_service.disconnect, user, cur_user)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@route("post", "share-article-threads")
async def share_article_threads(article: ArticleDep, cur_user: CurUserDep, request: Request,
                               payload: dict | None = None):
    _integration_mutation(request)
    continuation = payload.get('continuation') if isinstance(payload, dict) else None
    if continuation is not None:
        if not isinstance(continuation, str) or len(continuation) > 100000:
            raise HTTPException(422, 'Invalid sharing continuation')
        result = await to_thread(threads_sharing_service.share_article, article, cur_user, request,
                                 continuation=continuation)
    else:
        result = await to_thread(threads_sharing_service.share_article, article, cur_user, request)
    return JSONResponse(result, status_code=202 if result.get("status") in ("unconfirmed", "processing") else 200,
                        headers={"Cache-Control": "no-store"})


@route("post", "notify-creator-link-click")
async def creator_link_click(request: Request):
    from api_utils import notify_creator_link_click
    header = request.headers.get('authorization', '')
    if not header.startswith('Bearer '):
        raise HTTPException(401)
    await to_thread(notify_creator_link_click, header[7:], request)
    return JSONResponse({'accepted': True}, status_code=202, headers={'Cache-Control': 'no-store'})


@route('post', 'record-article-share')
async def record_article_share_click(article: ArticleDep, cur_user: OptCurUserDep, request: Request, payload: SharePayloadDep):
    from engagement_service import record_article_share, validate_share_click
    _integration_mutation(request)
    channel, event_id = validate_share_click(payload)
    recorded = await to_thread(record_article_share, article, cur_user, channel, event_id, request)
    return JSONResponse({'recorded': recorded}, headers={'Cache-Control': 'no-store'})


async def _direct_message_body(request, fields):
    _integration_mutation(request)
    try:
        body = await read_json_body(request)
    except ValueError as exc:
        raise HTTPException(422, "Expected message details as JSON") from exc
    if not isinstance(body, dict) or set(body) != set(fields):
        raise HTTPException(422, "Invalid message fields")
    return body


@route("get", "api-direct-messages")
async def direct_message_history(user_id: str, request: Request, cur_user: CurUserDep):
    from direct_messages import get_direct_messages, message_peer

    await to_thread(message_peer, cur_user, user_id)
    page = await to_thread(get_direct_messages, cur_user, user_id,
                           limit=request.query_params.get("limit", 30), offset=request.query_params.get("offset"),
                           after=request.query_params.get("after"))
    html = get_html_content("fragments/direct-message-list.html", {"messages": page["messages"], "viewer": cur_user})
    return JSONResponse({**page, "html": html}, headers={"Cache-Control": "private, no-store"})


@route("post", "send-direct-message")
async def direct_message_send(user_id: str, request: Request, cur_user: CurUserDep):
    from direct_messages import DirectMessageDTO
    from direct_message_service import send_direct_message
    from web import parse_dto

    body = await _direct_message_body(request, ("text", "message_id"))
    dto = parse_dto(DirectMessageDTO, body)
    item = await to_thread(send_direct_message, cur_user, user_id, dto)
    message = {"id": item["message_id"], "key": item["sk"], "sender_id": item["sender_id"],
               "text": item["text"], "created_at": int(item["created_at"])}
    html = get_html_content("fragments/direct-message-list.html", {"messages": [message], "viewer": cur_user})
    return JSONResponse({"message": message, "html": html}, headers={"Cache-Control": "private, no-store"})


@route("post", "read-direct-messages", status_code=204)
async def direct_message_read(user_id: str, request: Request, cur_user: CurUserDep):
    from direct_message_service import mark_direct_messages_read

    body = await _direct_message_body(request, ("message_key",))
    await to_thread(mark_direct_messages_read, cur_user, user_id, body["message_key"])
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


async def _empty_notification_mutation(request):
    _integration_mutation(request)
    try:
        body = await read_json_body(request)
    except ValueError as exc:
        raise HTTPException(422, "Expected an empty JSON object") from exc
    if body != {}:
        raise HTTPException(422, "Expected an empty JSON object")


@route("post", "record-presence")
async def current_user_presence(request: Request, cur_user: CurUserDep):
    from site_notification_service import record_presence

    await _empty_notification_mutation(request)
    return JSONResponse(await to_thread(record_presence, cur_user), headers={"Cache-Control": "private, no-store"})


@route("get", "notification-status")
async def current_notification_status(cur_user: CurUserDep):
    from site_notifications import notification_status, require_notification_user

    require_notification_user(cur_user)
    return JSONResponse(notification_status(cur_user), headers={"Cache-Control": "private, no-store"})


@route("get", "notification-history")
async def current_notification_history(request: Request, cur_user: CurUserDep):
    from site_notifications import get_site_notifications

    page = await to_thread(get_site_notifications, cur_user, limit=request.query_params.get("limit", 20),
                           offset=request.query_params.get("offset"))
    if request.query_params.get("format") == "html":
        return HTMLResponse(get_html_content("fragments/site-notification-list.html", page),
                            headers={"Cache-Control": "private, no-store"})
    return JSONResponse(page, headers={"Cache-Control": "private, no-store"})


@route("post", "read-notification")
async def read_site_notification(notification_id: str, request: Request, cur_user: CurUserDep):
    from site_notification_service import mark_site_notification_read

    await _empty_notification_mutation(request)
    return JSONResponse(await to_thread(mark_site_notification_read, cur_user, notification_id), headers={"Cache-Control": "private, no-store"})


@route('get', 'telegram-share-state')
async def telegram_share_state(article: ArticleDep, cur_user: CurUserDep):
    return JSONResponse(await to_thread(telegram_service.share_state, article, cur_user),
                        headers={'Cache-Control': 'private, no-store'})


@route('get', 'direct-conversations-fragment')
async def direct_conversations_fragment(request: Request, cur_user: CurUserDep):
    from direct_messages import get_message_inbox
    page = await get_message_inbox(cur_user, limit=request.query_params.get('limit', 20),
                                   offset=request.query_params.get('offset'))
    return HTMLResponse(get_html_content('fragments/direct-conversation-list.html', {**page, 'viewer': cur_user}),
                        headers={'Cache-Control': 'private, no-store'})
