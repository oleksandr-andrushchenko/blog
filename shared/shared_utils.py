from integration_profiles import visible_profile
import base64
import copy
import datetime
import html
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from heapq import nlargest
from html import unescape
from threading import local
from typing import Callable, TypeVar, Any
from unicodedata import normalize
from urllib.parse import quote, urlencode, urlsplit

from jinja2 import Environment, FileSystemLoader, pass_context, select_autoescape

from starlette.routing import Route

from site_statistics import add_site_counts
from api_route_metadata import API_URL_ROUTES
from web_route_metadata import WEB_URL_ROUTES
from app_config import (
    get_config,
    get_api_base_url,
    get_web_base_url,
    get_permission_hierarchy,
    is_prod,
    get_static_base_url,
    get_function_templates_dir,
    get_aws_region,
    get_dynamodb_endpoint,
    get_dynamodb_table_name,
    get_auth_jwt_secret,
)
from article_dtos import ArticleImpressionAction
from basic_dtos import UserTokenDTO
from catalog_content import CatalogGuide, guide_from_item
from notifications import ContextFormatter, configure_telegram_logging
from article_listing_index import TOPIC_LISTING_READY_KEY, TOPIC_RATING_INDEX, topic_listing_fields, topic_rating_key
from query_dtos import (BaseQueryDTO, ArticleCommentQueryDTO, ArticleQueryDTO, ArticleQueryType, ArticleStatus,
                        CategoryQueryDTO, CategorySortType,
                        TopicQueryDTO, TopicQueryType, UserQueryDTO, UserQueryType, UserStatus)
from topic_subscription_dtos import TopicSubscription
from topic_compat import (
    LEGACY_TOPIC_PERMISSIONS, TOPICS_STORAGE_FIELD, TOPIC_NOTIFICATION_STORAGE_FIELD, TOPIC_STORAGE_NAMES,
)
from user_dtos import UserImpressionAction
from creator_link_models import SupportLink


def Key(*args, **kwargs):
    from boto3.dynamodb.conditions import Key as DynamoDBKey
    return DynamoDBKey(*args, **kwargs)


def is_aws_client_error(exc: Exception) -> bool:
    from botocore.exceptions import ClientError
    return isinstance(exc, ClientError)


@dataclass(slots=True)
class User:
    id: str
    owner_id: str | None
    email: str | None
    avatar_filename: str | None
    name: str
    username: str | None
    github_username: str | None
    headline: str | None
    website: str | None
    address: str | None
    about: str | None
    providers: dict[str, dict[str, str | None]]
    permissions: list[str]
    status: UserStatus
    published_articles_count: int
    unpublished_articles_count: int
    rejected_articles_count: int
    rating: int
    followers_count: int
    following_count: int
    comment: str | None
    article_comments_count: int
    topic_subscriptions_count: int
    redirect_to: str | None
    created_at: int
    updated_at: int | None
    offset: str | None
    telegram_show_on_user_page: bool = False
    telegram_show_on_articles_pages: bool = False
    threads_show_on_user_page: bool = False
    threads_show_on_articles_pages: bool = False
    pinterest_show_on_user_page: bool = False
    pinterest_show_on_articles_pages: bool = False
    telegram_public_profile: dict | None = None
    threads_public_profile: dict | None = None
    pinterest_public_profile: dict | None = None
    has_pinterest_integration: bool = False
    has_threads_integration: bool = False
    has_linkedin_integration: bool = False
    support_links: list[SupportLink] = field(default_factory=list)
    has_telegram_integration: bool = False
    ban_until: int | None = None
    ban_schedule_id: str | None = None
    last_seen_at: int | None = None
    unread_notifications_count: int = 0
    notifications_revision: int = 0
    notify_direct_messages: bool = True
    crypto_wallets: list[dict] = field(default_factory=list)
    notify_article_status: bool = True
    notify_user_impressions: bool = True
    notify_article_impressions: bool = True
    notify_topic_articles: bool = True
    notify_article_comments: bool = True
    notify_article_shares: bool = True
    notify_article_bookmarks: bool = True
    activity_version: int = 0
    welcome_state: str | None = None
    welcome_seen_at: int | None = None
    blockers_count: int = 0
    blocking_count: int = 0
    article_likes_received_count: int = 0
    reports_count: int = 0
    article_reports_count: int = 0
    article_likes_given_count: int = 0
    article_dislikes_received_count: int = 0
    article_dislikes_given_count: int = 0
    article_comments_received_count: int = 0
    article_comments_given_count: int = 0
    article_shares_received_counts: dict[str, int] = field(default_factory=dict)
    article_shares_given_counts: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class UserImpression:
    owner_id: str
    action: UserImpressionAction
    user_id: str
    target_user_id: str
    created_at: int
    updated_at: int | None


@dataclass(slots=True)
class ContactMessage:
    id: str
    name: str
    email: str
    message: str
    user_id: str | None
    created_at: int


@dataclass(slots=True)
class Redirect:
    path: str
    redirect_to: str


def sanitize_forbidden_html(value):
    if not value or not isinstance(value, str):
        return value

    import nh3
    cleaned = nh3.clean(
        value,
        tags={
            "h2", "h3", "h4", "h5", "h6",
            "p", "br",
            "b", "strong", "i", "em", "u", "span",
            "ul", "ol", "li",
            "a",
            "img",
            "blockquote",
            "table", "thead", "tbody", "tfoot", "tr", "th", "td",
            "div", "pre", "code",
        },
        attributes={
            "h2": {"id"},
            "h3": {"id"},
            "h4": {"id"},
            "h5": {"id"},
            "h6": {"id"},
            "a": {"href", "title", "target"},
            "img": {"src", "alt"},
            "span": {"class"},
            "div": {"class"},
            "table": {"class", "border", "cellpadding", "cellspacing"},
            "th": {"colspan", "rowspan"},
            "td": {"colspan", "rowspan"},
            "code": {"class"},
            "pre": {"class"},
        },
        url_schemes={"http", "https"},
        strip_comments=True,
        link_rel="noopener noreferrer",
    )

    normalized = re.sub(r"<p>\s*</p>", "<br>", cleaned, flags=re.IGNORECASE)
    normalized = re.sub(r"^(?:<br\s*/?>\s*)+", "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"(?:<br\s*/?>\s*)+$", "", normalized, flags=re.IGNORECASE)
    normalized = normalized.strip()

    # Remove image-only paragraph wrappers produced by rich-text editors.
    normalized = re.sub(
        r"<p\b[^>]*>\s*(<img\b[^>]*>)\s*</p>",
        r"\1",
        normalized,
        flags=re.IGNORECASE,
    )

    return normalized


@dataclass(slots=True)
class Topic(CatalogGuide):
    name: str
    slug: str
    rating: int
    articles_count: int
    image_filename: str | None
    offset: str | None
    description: str = ""
    meta_description: str = ""


@dataclass(slots=True)
class Category(CatalogGuide):
    name: str
    slug: str
    description: str
    published_articles_count: int
    image_filename: str | None
    meta_description: str = ""


@dataclass(slots=True)
class ArticleImpression:
    owner_id: str
    article_id: str
    action: ArticleImpressionAction
    user_id: str
    created_at: int
    updated_at: int | None


@dataclass(slots=True)
class Article:
    id: str
    owner_id: str
    title: str
    slug: str
    user_id: str
    user_slug: str | None
    user_name: str | None

    def get_user(self) -> User | None:
        if self.user_name:
            return user_from_dynamodb({
                "id": self.user_id,
                "name": self.user_name,
                "username": self.user_slug,
                "created_at": 0,
            })
        return None

    content: str
    category: str
    preview: str | None
    topics: list[str]
    status: ArticleStatus
    comment: str | None
    rating: int
    likes_count: int
    dislikes_count: int
    image_filename: str | None
    redirect_to: str | None
    comments_count: int
    created_at: int
    updated_at: int | None
    published_at: int | None
    is_premium: bool | None
    offset: str | None
    telegram_shared_at: int | None = None
    threads_shared_at: int | None = None
    linkedin_shared_at: int | None = None
    facebook_shared_at: int | None = None
    pinterest_shared_at: int | None = None
    project_shares: dict = field(default_factory=dict)
    support_wallets: list[str] | None = None
    support_providers: list[str] | None = None
    support_link_click_counts: dict[str, int] = field(default_factory=dict)
    reports_count: int = 0
    shares_counts: dict[str, int] = field(default_factory=dict)
    category_name: str | None = None
    source: dict[str, Any] | None = None
    generation: dict[str, Any] | None = None
    bookmarks_count: int = 0


@dataclass(slots=True)
class ArticlePublishedEvent:
    article: Article


@dataclass(slots=True)
class ArticleComment:
    id: str
    owner_id: str

    user_id: str
    user_name: str | None
    user_avatar_filename: str | None
    # todo: rename to user_slug
    user_username: str | None

    def get_user(self) -> User:
        return user_from_dynamodb({
            "id": self.user_id,
            "name": self.user_name,
            "avatar_filename": self.user_avatar_filename,
            "username": self.user_username,
            "created_at": 0,
        })

    article_id: str
    article_title: str
    article_slug: str

    def get_article(self) -> Article:
        """Build a display link without asserting current publication or access."""
        return article_from_dynamodb({
            "id": self.article_id,
            "user_id": self.article_owner_id,
            "user_slug": self.article_owner_slug,
            "content": "",
            "title": self.article_title,
            "post_slug": self.article_slug,
            "status": None,
            "rating_sk": 0,
            "created_at": 0,
        })

    text: str
    replies_count: int
    created_at: int
    updated_at: int | None
    offset: str | None
    reply_to_id: str | None = None
    article_owner_id: str | None = None
    article_owner_slug: str | None = None


class Permission(StrEnum):
    REGULAR = "regular"
    ROOT = "root"
    ALL = "*"

    UPDATE_USER = "update_user"
    UPDATE_USER_STATUS = "update_user_status"
    UPDATE_USER_IMPRESSION = "update_user_impression"
    READ_NON_ACTIVE_USER = "read_non_active_user"

    CREATE_ARTICLE = "create_post"
    UPDATE_ARTICLE = "update_post"
    UPDATE_ARTICLE_STATUS = "update_post_status"
    CREATE_CONTACT_MESSAGE = "create_contact_message"
    UPDATE_ARTICLE_IMPRESSION = "toggle_post_impression"
    READ_NON_PUBLISHED_ARTICLE = "read_non_published_post"

    READ_TOPIC = "read_post_topic"
    UPDATE_TOPIC = "update_post_topic"
    UPDATE_CATEGORY = "update-category"

    CREATE_ARTICLE_COMMENT = "create_post_comment"
    UPDATE_ARTICLE_COMMENT = "update_post_comment"
    READ_NON_PUBLISHED_ARTICLE_COMMENT = "read_non_published_post_comment"

    MANAGE_FACEBOOK_PAGE = "manage-facebook-page"
    MANAGE_PROJECT_SOCIAL = "manage-project-social"
    UTILS = "utils"
    GENERATE_SITEMAP = "generate_sitemap"
    DROP_CDN_CACHE = "drop_cdn_cache"
    UPSERT_REDIRECT = "upsert_redirect"


class BaseError(Exception):
    def __init__(self, message: str = "An error occurred", field: str = None):
        self.message = message
        self.field = field
        super().__init__(self.message)

    def to_dict(self):
        if self.field:
            return {self.field: self.message}
        return {"error": self.message}


class InvalidTokenError(BaseError):
    pass


class InvalidCodeError(BaseError):
    pass


class CodeExchangeFailedError(BaseError):
    pass


class DynamoDBTransactionError(BaseError):
    def is_conditional(self) -> bool:
        return "ConditionalCheckFailed" in str(self)


class SlugDuplicationError(BaseError):
    def __init__(self, message: str = "Slug already exists", field: str = "title"):
        super().__init__(message=message, field=field)


class ArticleNotFoundError(BaseError):
    pass


class ArticleAlreadyPublishedError(BaseError):
    def __init__(self, message: str = "Article already published", field: str = "title"):
        super().__init__(message=message, field=field)


class ArticleByOldSlugRequestedError(Exception):
    def __init__(self, slug: str, article: Article):
        self.slug = slug
        self.article = article


class TopicNotFoundError(BaseError):
    pass


class CategoryNotFoundError(BaseError):
    pass


class TopicByOldSlugRequestedError(Exception):
    def __init__(self, slug: str, topic: Topic):
        self.slug = slug
        self.topic = topic


class ArticleCommentNotFoundError(BaseError):
    pass


class UserNotFoundError(BaseError):
    pass


class NotAuthenticatedError(BaseError):
    def __init__(self, message: str = None):
        super().__init__(message=message if message else f"Not authenticated")


class NotAuthorizedError(BaseError):
    def __init__(self, permission: str, message: str = None):
        self.permission = permission
        super().__init__(message=message if message else f"Not authorized: {permission}")


class UserBannedError(BaseError):
    pass


class UserByOldSlugRequestedError(Exception):
    def __init__(self, slug: str, user: User):
        self.slug = slug
        self.user = user


def topic_subscription_key(topics: list[str]) -> str:
    return "#".join(sorted(set(sanitize_topics(topics))))


def topic_subscription_from_dynamodb(item: dict[str, Any]) -> TopicSubscription:
    return TopicSubscription(item.get("tag_subscription_id") or item["article_tag_subscription_id"], item["user_id"],
                           item[TOPICS_STORAGE_FIELD],
                           item["created_at"])


def get_user_topic_subscriptions(user: User) -> list[TopicSubscription]:
    if user.topic_subscriptions_count == 0:
        return []
    response = query_dynamodb_table(
        key_condition_expr=Key("pk").eq(f"USER#{user.id}") & Key("sk").begins_with("ARTICLE_TAG_SUBSCRIPTION#"))
    return [topic_subscription_from_dynamodb(item) for item in response.get("Items", [])]


def get_user_topic_subscription_for_topics(user: User, topics: list[str]) -> TopicSubscription | None:
    wanted = topic_subscription_key(topics)
    return next((item for item in get_user_topic_subscriptions(user) if item.key == wanted), None)


class Lazy:
    def __init__(self, factory: Callable):
        self._factory = factory
        self._instance = None

    def __call__(self):
        if self._instance is None:
            self._instance = self._factory()
        return self._instance


def verify_authorization(
        user: User,
        permission: str,
        resource: object = None,
        permissions: list[str] | None = None,
        hierarchy: dict[str, list[str]] | None = None,
) -> bool:
    """
    Verify if user has access to perform action requiring `permission`.
    """
    hierarchy = hierarchy or get_permission_hierarchy()
    permission = LEGACY_TOPIC_PERMISSIONS.get(permission, permission)

    # Owner check
    if resource:
        data = asdict(resource)
        owner_id = data.get("owner_id")
        if owner_id and str(owner_id) == str(user.id):
            return True

    # Default to user permissions
    permissions = permissions or user.permissions or [Permission.REGULAR]

    # Root/all permissions
    if Permission.ALL in permissions:
        return True

    if any(LEGACY_TOPIC_PERMISSIONS.get(grant, grant) == permission for grant in permissions):
        return True

    # Check inherited permissions
    for user_permission in permissions:
        children = hierarchy.get(user_permission, [])
        if children:
            if verify_authorization(user, permission, resource, children, hierarchy):
                return True

    # No match → fail
    raise NotAuthorizedError(permission)


def check_authorization(
        user: User,
        permission: str,
        resource: object = None,
        permissions: list[str] | None = None,
        hierarchy: dict[str, list[str]] | None = None
) -> bool:
    try:
        verify_authorization(user, permission, resource, permissions, hierarchy)
        return True
    except NotAuthorizedError:
        return False


def sanitize_topics(value):
    if not value:
        return []
    # Preserve existing topic/subscription keys; DTOs normalize newly supplied article topics.
    normalized = [re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", topic.lower().strip())) for topic in value]
    return list(dict.fromkeys(normalized))


def utc_now() -> int:
    return int(time.time() * 1000)


def dynamodb_transact_write(transacts: list[dict[str, Any]]):
    """
    Executes a DynamoDB TransactWriteItems call and raises a
    DynamoTransactionError with detailed reasons if it fails.
    """
    try:
        get_dynamodb_table().meta.client.transact_write_items(TransactItems=transacts)
    except Exception as e:
        if not is_aws_client_error(e):
            raise
        error_code = e.response.get("Error", {}).get("Code")
        if error_code == "TransactionCanceledException":
            details = []
            reasons = e.response.get("CancellationReasons", [])

            for reason in reasons:
                if not reason or not isinstance(reason, dict):
                    continue

                code = reason.get("Code")
                if not code or code == "None":
                    continue

                msg = reason.get("Message")
                if not msg:
                    continue

                details.append(f"{code} - {msg}")

            if details:
                details_text = " (" + ". ".join(details) + ")"
            else:
                details_text = ""

            raise DynamoDBTransactionError(f"DynamoDB transaction failed{details_text}")
        raise


def get_logger():
    lg = logging.getLogger("app")
    if not lg.handlers:
        lg.setLevel(logging.INFO if is_prod() else logging.DEBUG)
        handler = logging.StreamHandler(sys.stdout)
        formatter = ContextFormatter(
            "%(asctime)s [%(levelname)s] %(name)s - %(message)s"
        )
        handler.setFormatter(formatter)
        handler.setLevel(lg.level)
        lg.addHandler(handler)
    configure_telegram_logging(lg)
    return lg


logger = get_logger()


@pass_context
def jinja2_url(ctx, name: str, **params) -> str:
    req = ctx.get("request")
    if not req:
        raise ValueError("Request not found in context")
    return get_url(req, name, **params)


@pass_context
def jinja2_user_url(ctx, user: User, **params) -> str:
    return get_user_url(ctx.get("request"), user, **params)


def get_user_url(req, user: User, **params) -> str:
    if user.username:
        return get_url(req, "user-by-slug", slug=user.username, **params)
    return get_static_user_url(req, user, **params)


def get_static_user_url(req, user: User, **params) -> str:
    return get_url(req, "user", user_id=user.id, **params)


@pass_context
def jinja2_article_url(ctx, article: Article, **params) -> str:
    return get_article_url(ctx.get("request"), article, **params)


def get_article_url(req, article: Article, **params) -> str:
    if article.user_slug:
        return get_url(req, "article-by-slugs", user_slug=article.user_slug, article_slug=article.slug, **params)
    return get_static_article_url(req, article, **params)


def get_static_article_url(req, article: Article, **params) -> str:
    return get_url(req, "article", article_id=article.id, **params)


def get_article_comment_url(req, article: Article, article_comment: ArticleComment, *, focus=False, **params) -> str:
    if not focus:
        return get_article_url(req, article, **params)
    return (get_article_url(req, article, comment=article_comment.id, **params)
            + "#comment-" + article_comment.id.replace("#", "-"))


def get_current_url(req) -> str:
    path = req.url.path
    query = req.url.query
    return f"{path}?{query}" if query else path


@pass_context
def jinja2_articles_url(ctx, query: ArticleQueryDTO | None = None, **params) -> str:
    return get_articles_url(ctx.get("request"), query=query, **params)


@pass_context
def jinja2_topic_url(ctx, topic: Topic, **params) -> str:
    return get_topic_url(ctx.get("request"), topic, **params)


def get_articles_url(req, query: ArticleQueryDTO | None = None, **params) -> str:
    if not query:
        query = ArticleQueryDTO()

    params = query.get_dict(params)

    slugs: list[str] = []

    type_ = params.pop("type", None)
    if type_:
        type_ = str(type_)
        if type_ != str(ArticleQueryDTO.DEFAULT_TYPE):
            slugs.append(type_)

    topics = params.pop("topics", None)
    if topics:
        slugs.extend(sorted({str(t) for t in topics if t}))

    status = params.pop("status", None)
    if status:
        status = str(status)
        if status != str(ArticleQueryDTO.DEFAULT_STATUS):
            params["status"] = status

    offset = params.pop("offset", None)
    if offset and offset != ArticleQueryDTO.DEFAULT_OFFSET:
        params["offset"] = offset

    limit = params.pop("limit", None)
    if limit and limit != ArticleQueryDTO.DEFAULT_LIMIT:
        params["limit"] = limit

    if not slugs:
        return get_url(req, "articles", **params)

    return get_url(req, "articles-by-slugs", slugs_path="/".join(slugs), **params)


def get_topic_url(req, topic: Topic, **params) -> str:
    return get_url(req, "topic", slug=topic.slug, **params)


@pass_context
def jinja2_users_url(ctx, query: UserQueryDTO | None = None, **params) -> str:
    return get_users_url(ctx.get("request"), query=query, **params)


def get_users_url(req, query: UserQueryDTO | None = None, **params) -> str:
    if not query:
        query = UserQueryDTO()

    params = query.get_dict(params)

    slugs: list[str] = []

    type_ = params.pop("type", None)
    if type_:
        type_ = str(type_)
        if type_ != str(UserQueryDTO.DEFAULT_TYPE):
            slugs.append(type_)

    status = params.pop("status", None)
    if status:
        status = str(status)
        if status != str(UserQueryDTO.DEFAULT_STATUS):
            params["status"] = status

    offset = params.pop("offset", None)
    if offset and offset != UserQueryDTO.DEFAULT_OFFSET:
        params["offset"] = offset

    limit = params.pop("limit", None)
    if limit and limit != UserQueryDTO.DEFAULT_LIMIT:
        params["limit"] = limit

    if not slugs:
        return get_url(req, "users", **params)

    return get_url(req, "users-by-slugs", type=slugs[0], **params)


def get_url(req, name: str, absolute: bool = False, **params) -> str:
    """
    Generate a URL for a named route.
    By default, returns path-only URLs; set absolute=True to prepend the configured route base URL.
    Request-free callers resolve paths from the canonical route metadata.
    """
    route = req.app.routes_by_name.get(name) if req is not None else None
    if req is None:
        path = API_URL_ROUTES.get(name) or WEB_URL_ROUTES.get(name)
        if path is not None:
            route = Route(path, lambda request: None, name=name)
    if route is None:
        raise LookupError(f"Unknown route: {name}")
    path_param_names = getattr(route, "param_convertors", {}).keys()

    # Split params into path vs query, skipping None
    path_params = {k: v for k, v in params.items() if k in path_param_names and v is not None}
    query_params = {k: v for k, v in params.items() if k not in path_param_names and v is not None}

    # Format the resolved route directly. Mounted handlers still need the request prefix.
    if req is not None and req.scope.get("root_path") and route in req.app.routes:
        url_path_value = req.url_for(name, **path_params).path
    else:
        url_path_value = route.url_path_for(name, **path_params)
    # Browser endpoint templates intentionally retain brace-delimited placeholders.
    url_path = quote(url_path_value, safe="/:@-._~!$&'()*+,;=%{}")

    if absolute and url_path == "/":
        url_path = ""

    # Handle query parameters
    if query_params:
        items = []
        for k, v in query_params.items():
            if isinstance(v, bool):
                v = int(v)
            if isinstance(v, (list, tuple)):
                items.extend((k, int(i) if isinstance(i, bool) else i) for i in v)
            else:
                items.append((k, v))
        if items:
            url_path = f"{url_path}?{urlencode(items)}"

    if absolute:
        base_url = get_api_base_url() if name in API_URL_ROUTES else get_web_base_url()
        return f"{base_url.rstrip("/")}{url_path}"

    return url_path


def get_static_url(req, filename, **params) -> str:
    absolute = params.pop("absolute", False)
    static_base_url = get_static_base_url()
    if static_base_url:
        url_path = get_url(req, "static-file", filename=filename, **params)
        return f"{static_base_url.rstrip('/')}{url_path}"
    return get_url(req, "static-file", filename=filename, absolute=absolute, **params)


@pass_context
def jinja2_static_url(ctx, filename, **params) -> str:
    return get_static_url(ctx.get("request"), filename, **params)


@pass_context
def jinja2_image_sources(ctx, filename, width=None, height=None, sizes=None, responsive=True):
    """Resolve the original URL once and reuse its escaped path for WebP variants."""
    external = filename.startswith(("http://", "https://"))
    url = filename if external else get_static_url(ctx.get("request"), filename)
    if not width or not height:
        file_width, file_height = extract_image_filename_dimensions(urlsplit(filename).path if external else filename)
        width = width or file_width
        height = height or file_height

    if (external or not responsive or not width or not height or "_" not in filename
            or filename.rsplit("/", 1)[-1].rsplit("_", 1)[0] == "branding"
            or not filename.endswith((".png", ".jpg", ".jpeg", ".avif", ".webp"))):
        return url, width, height, "", ""

    try:
        source_width, source_height = int(width), int(height)
    except (TypeError, ValueError):
        return url, width, height, "", ""
    if source_width <= 0 or source_height <= 0:
        return url, width, height, "", ""

    # The local static server has original uploads only, without the CDN image resizer.
    if not is_prod() and re.fullmatch(r"[0-9a-f-]{36}_\d+x\d+\.webp", filename):
        return url, width, height, "", ""
    if filename.endswith(".webp") and source_width <= 160:
        return url, width, height, "", ""
    base = url.rsplit("_", 1)[0]
    candidates = []
    for target in (160, 320, 640, 1024):
        if target >= source_width:
            break
        scaled = max(1, round(target * source_height / source_width))
        candidates.append(f"{base}_{target}x{scaled}.webp {target}w")
    candidates.append(f"{base}_{source_width}x{source_height}.webp {source_width}w")

    if sizes is None:
        sizes = {"default": "100vw"}
    parts = [f"(min-width: {key}) {size}" for key, size in sizes.items() if key != "default"]
    if "default" in sizes:
        parts.append(str(sizes["default"]))
    return url, width, height, ", ".join(candidates), ", ".join(parts)


def jinja2_build_responsive_classes(
        sizes: int | dict[str, int],
        prefixes: dict[str, str],
        inverse: bool = False
) -> str:
    """
    Generic helper for responsive Bootstrap-like class builders.

    Converts:
        {"def": 3, "sm": 2} → "col-3 col-sm-2"

    If inverse=True:
        value is transformed as: 12 - value
    """

    if isinstance(sizes, int):
        sizes = {"def": sizes}

    if not isinstance(sizes, dict):
        raise TypeError("Expected dict or int")

    transform = (lambda v: 12 - v) if inverse else None

    classes: list[str] = []

    for k, v in sizes.items():
        if not isinstance(v, int):
            continue

        prefix = prefixes.get(k)
        if prefix is None:
            continue

        final_value = transform(v) if transform else v
        classes.append(f"{prefix}{final_value}")

    return " ".join(classes)


def jinja2_col_classes(sizes, inverse: bool = False) -> str:
    prefixes = {
        "def": "col-",
        "sm": "col-sm-",
        "md": "col-md-",
        "lg": "col-lg-",
        "xl": "col-xl-",
        "xxl": "col-xxl-",
    }

    responsive_classes = jinja2_build_responsive_classes(sizes, prefixes, inverse)
    return " ".join(filter(None, ("col", responsive_classes)))


def jinja2_row_classes(sizes) -> str:
    prefixes = {
        "def": "row-cols-",
        "sm": "row-cols-sm-",
        "md": "row-cols-md-",
        "lg": "row-cols-lg-",
        "xl": "row-cols-xl-",
        "xxl": "row-cols-xxl-",
    }

    responsive_classes = jinja2_build_responsive_classes(sizes, prefixes)
    return " ".join(filter(None, ("row", responsive_classes)))


def jinja2_order_classes(orders, inverse: bool = False) -> str:
    prefixes = {
        "def": "order-",
        "sm": "order-sm-",
        "md": "order-md-",
        "lg": "order-lg-",
        "xl": "order-xl-",
        "xxl": "order-xxl-",
    }

    return jinja2_build_responsive_classes(orders, prefixes, inverse)


@pass_context
def jinja2_render_article_content(ctx, content):
    import re

    image_template = jinja2_env().get_template("fragments/image.html")
    context = ctx.get_all()
    image_pattern = re.compile(r"<img\b(?P<attributes>[^>]*)>", re.IGNORECASE)
    attribute_pattern = re.compile(r"([A-Za-z_:][A-Za-z0-9_.:-]*)\s*=\s*([\"'])(.*?)\2")

    def replace_image(match):
        attributes = {
            name.lower(): html.unescape(value)
            for name, _, value in attribute_pattern.findall(match.group("attributes"))
        }
        src = attributes.get("src")
        if not src:
            return ""
        return image_template.render({
            **context,
            "filename": src.rsplit("/", 1)[-1],
            "alt": attributes.get("alt", ""),
            "figure": True,
            "img_sizes": {"1200px": "760px", "992px": "480px", "default": "100vw"},
        })

    return image_pattern.sub(replace_image, content or "")


def get_jinja2_env():
    shared_templates_dir = os.path.join(os.path.dirname(__file__), "templates")
    function_templates_dir = get_function_templates_dir()
    templates_dirs = [path for path in function_templates_dir.split(os.pathsep) if path]
    templates_dirs.append(shared_templates_dir)
    jinja2_env = Environment(
        loader=FileSystemLoader(templates_dirs),
        trim_blocks=True,
        lstrip_blocks=True,
        auto_reload=not is_prod(),
        autoescape=select_autoescape(("html", "htm", "xml"))
    )
    jinja2_env.filters.update({
        "unix_to_month_year": unix_to_month_year,
        "unix_to_full_date": unix_to_full_date,
        "iso_utc": jinja2_iso_utc,
        "col_classes": jinja2_col_classes,
        "row_classes": jinja2_row_classes,
        "order_classes": jinja2_order_classes,
    })
    jinja2_env.globals.update(get_config())
    from app_config import get_publisher_enabled
    jinja2_env.globals.update({provider + '_publisher_enabled': get_publisher_enabled(provider)
                              for provider in ('telegram', 'threads', 'linkedin', 'pinterest', 'facebook_page', 'instagram', 'x')})
    jinja2_env.globals.update({
        "static_url": jinja2_static_url,
        "image_sources": jinja2_image_sources,
        "render_article_content": jinja2_render_article_content,
        "url": jinja2_url,
        "user_url": jinja2_user_url,
        "article_url": jinja2_article_url,
        "articles_url": jinja2_articles_url,
        "users_url": jinja2_users_url,
        "topic_url": jinja2_topic_url,
        "Permission": Permission,
        "check_auth": check_authorization,
        "ArticleStatus": ArticleStatus,
        "ArticleImpressionAction": ArticleImpressionAction,
        "UserImpressionAction": UserImpressionAction,
        "ArticleQueryType": ArticleQueryType,
        "TopicQueryType": TopicQueryType,
        "UserQueryType": UserQueryType,
        "UserStatus": UserStatus,
        "ArticleQueryDTO": ArticleQueryDTO,
        "TopicQueryDTO": TopicQueryDTO,
        "UserQueryDTO": UserQueryDTO,
        "article_sentiment_rating": article_sentiment_rating,
        "html_to_text": html_to_text,
        "img_dims": extract_image_filename_dimensions,
    })
    return jinja2_env


jinja2_env = Lazy(get_jinja2_env)


_dynamodb_thread_state = local()


def get_dynamodb_resource():
    if not hasattr(_dynamodb_thread_state, "resource"):
        from boto3 import Session

        args = {} if is_prod() else {
            "region_name": get_aws_region(),
            "endpoint_url": get_dynamodb_endpoint(),
        }
        _dynamodb_thread_state.resource = Session().resource("dynamodb", **args)
    return _dynamodb_thread_state.resource


def get_dynamodb_table():
    if not hasattr(_dynamodb_thread_state, "table"):
        _dynamodb_thread_state.table = get_dynamodb_resource().Table(get_dynamodb_table_name())
    return _dynamodb_thread_state.table


template_request = ContextVar("template_request", default=None)


def get_html_content(template: str, data: dict[str, Any] | None = None) -> str:
    # Keep request state in each render, never in the cached Jinja environment.
    context = {"request": template_request.get(), **(data or {})}
    template = jinja2_env().get_template(template)
    return template.render(context)


def to_datetime(ts: Any) -> datetime:
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts, tz=timezone.utc)

    if isinstance(ts, Decimal):
        return datetime.fromtimestamp(float(ts), tz=timezone.utc)

    if isinstance(ts, str):
        return datetime.fromtimestamp(float(ts), tz=timezone.utc)

    raise TypeError(f"Invalid timestamp type: {type(ts)} -> {ts}")


def get_user_by_user_token(token: UserTokenDTO) -> User | None:
    if not token.sub or not token.iss:
        return None
    issuer = token.iss.split("/")[-1]
    provider = get_dynamodb_item(f"PROVIDER_USER#{issuer}#{token.sub}", "META", consistent_read=True)
    if not provider:
        return None
    user_id = provider["user_id"]
    item = get_dynamodb_item(f"USER#{user_id}", "META", consistent_read=True)
    if not item or item.get("deletion_id"):
        return None
    return user_from_dynamodb({
        "id": user_id, **item,
        "user_email_pk": item.get("user_email_pk") or token.email,
        "name": item.get("name") or token.name,
    })


def build_user_name(raw_name: str | None, now: int) -> str:
    if not raw_name:
        return f"User {now}"

    return raw_name


def build_user_username(raw_name: str | None, raw_username: str | None, now: int) -> str | None:
    # Authentication provider usernames must never become public profile slugs.
    base = raw_name
    if not base:
        return None

    # Lowercase
    username = base.lower()

    # Replace invalid characters with hyphen
    username = re.sub(r"[^a-z0-9]+", "-", username)

    # Remove consecutive hyphens
    username = re.sub(r"-{2,}", "-", username)

    # Remove leading/trailing hyphens
    username = username.strip("-").strip()

    if not username:
        return None

    # Keep generated usernames within the same 30-character limit as profile edits.
    suffix = f"-{now}"
    username = username[:30 - len(suffix)].rstrip("-")
    return username + suffix


def upsert_user_by_user_token(token: UserTokenDTO, status: UserStatus = UserStatus.ACTIVE, *, req=None) -> User:
    now = utc_now()
    issuer = token.iss.split("/")[-1]
    association = get_dynamodb_item(f"PROVIDER_USER#{issuer}#{token.sub}", "META", consistent_read=True)
    if association:
        profile = get_dynamodb_item(f"USER#{association['user_id']}", "META", consistent_read=True)
        if profile and profile.get("deletion_id"):
            raise InvalidTokenError("This account is being deleted")

    user = get_user_by_user_token(token)
    is_new_user = user is None
    if user:
        user_id = user.id
        providers = user.providers
    else:
        user_id = str(uuid.uuid4())
        providers = {}

    iss = token.iss.split("/")[-1]
    providers[iss] = {"sub": token.sub, "username": token.username, "name": token.name}

    transacts = []

    if user:
        add_dynamodb_user_update_transact(transacts, user, {"providers": providers})
    else:
        name = build_user_name(token.name, now)
        user_item = {
            "id": user_id,
            "name": name,
            "providers": providers,
            "status": status,
            "rating_sk": compute_rating_sk(0, now),
            "created_at": now,
            "user_status_pk": f"USER#{status}",
            "welcome_state": "pending",
            "activity_v": 1,
        }
        if token.email:
            user_item["user_email_pk"] = token.email
        username = build_user_username(token.name, token.username, now)
        if username:
            user_item["username"] = username
            add_dynamodb_put_transact(transacts, (f"USER_SLUG#{username}", "META"), {"user_id": user_id},
                                      new_pk_only=True)
        add_dynamodb_put_transact(transacts, (f"USER#{user_id}", "META"), user_item)
        if status == UserStatus.ACTIVE:
            add_site_counts(transacts, users_count=1)
        user = user_from_dynamodb(user_item)

    add_dynamodb_put_transact(transacts, (f"PROVIDER_USER#{iss}#{token.sub}", "META"), {
        "user_id": user_id,
        **({"email": token.email} if token.email else {}),
        "created_at": (association or {}).get("created_at", now),
        "updated_at": now
    }, new_pk_only=is_new_user)
    if not is_new_user:
        operation = transacts[-1]["Put"]
        operation["ConditionExpression"] = "user_id = :owner"
        operation["ExpressionAttributeValues"] = {":owner": user_id}

    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as e:
        if e.is_conditional():
            if is_new_user:
                # An explicit connection or another sign-in can win this identity
                # while signup is in flight. Never overwrite that association.
                existing_user = get_user_by_user_token(token)
                if existing_user is not None:
                    return existing_user
            raise SlugDuplicationError(field="username")
        raise

    if is_new_user:
        context = get_user_url(req, user, absolute=True) if req is not None else {"user_id": user.id}
        logger.info("New user registered", extra={"context": context})
    return user


def user_token_from_jwt_claims(claims: dict[str, Any], plain_token: str | None = None) -> UserTokenDTO:
    exp = to_datetime(claims.get("exp"))
    max_age = None

    if exp is not None:
        now = datetime.now(timezone.utc)
        delta = exp - now
        max_age = max(0, int(delta.total_seconds()))

    return UserTokenDTO(
        sub=claims.get("sub"),
        iss=claims.get("iss"),
        email=claims.get("email"),
        name=claims.get("name"),
        username=claims.get("cognito:username"),
        iat=to_datetime(claims.get("iat")),
        exp=exp,
        max_age=max_age,
        aud=claims.get("aud"),
        plain_token=plain_token,
    )


def get_dummy_user_token(
        *,
        sub: str = "test-sub",
        iss: str = "test-iss",
        username: str | None = None,
        email: str = "test@example.com",
        name: str | None = None
) -> UserTokenDTO:
    return UserTokenDTO(
        sub=sub,
        iss=iss,
        username=username,
        email=email,
        name=name,
        iat=None,
        exp=None,
        max_age=None,
        aud="",
        plain_token=encode_offset(dict(locals()))
    )


def get_user_by_auth_token(token: str | None) -> User | None:
    user_token = get_user_token_by_auth_jwt_token(token)

    if user_token is None:
        return None

    # logger.debug(f"user_token: {user_token}")

    user = get_user_by_user_token(user_token)
    # logger.debug(f"user: {user}")

    return user


def get_user_token_by_auth_jwt_token(token: str | None) -> UserTokenDTO | None:
    if not token:
        return None

    from jose import jwt
    from jose.exceptions import JWTError, ExpiredSignatureError

    try:
        payload = jwt.decode(
            token,
            get_auth_jwt_secret(),
            algorithms=["HS256"],
            options={"verify_aud": False}
        )

        if payload.get("type") != "auth_token":
            raise InvalidTokenError("Invalid token type")

        return UserTokenDTO(
            sub=payload.get("sub"),
            iss=payload.get("origin_iss") or "internal_auth",
            email=payload.get("email"),
            name=payload.get("name"),
            username=payload.get("username"),
            aud=payload.get("aud"),
            iat=to_datetime(payload["iat"]),
            exp=to_datetime(payload["exp"]),
        )

    except ExpiredSignatureError:
        raise InvalidTokenError("Session token expired")

    except JWTError:
        raise InvalidTokenError("Invalid session token")


def article_from_dynamodb(d_item: dict[str, Any]) -> Article:
    owner_id = d_item["user_id"]
    content = d_item["content"]
    return Article(
        id=d_item["id"],
        owner_id=owner_id,
        title=d_item["title"],
        slug=d_item["post_slug"],
        user_id=owner_id,
        user_slug=d_item.get("user_slug"),
        user_name=d_item.get("user_name"),
        content=content,
        category=d_item.get("category", "other"),
        category_name=d_item.get("category_name"),
        source=d_item.get("source"),
        generation=d_item.get("generation"),
        bookmarks_count=int(d_item.get("bookmarks_count", 0)),
        preview=d_item.get("preview"),
        topics=d_item.get(TOPICS_STORAGE_FIELD, []),
        status=d_item["status"],
        comment=d_item.get("comment"),
        rating=d_item["rating_sk"],
        likes_count=d_item.get("likes_count", 0),
        dislikes_count=d_item.get("dislikes_count", 0),
        image_filename=d_item.get("image_filename"),
        telegram_shared_at=d_item.get("telegram_shared_at"),
        threads_shared_at=d_item.get("threads_shared_at"),
        linkedin_shared_at=d_item.get("linkedin_shared_at"),
        facebook_shared_at=d_item.get("facebook_shared_at"),
        pinterest_shared_at=d_item.get("pinterest_shared_at"),
        project_shares=d_item.get("project_shares") or {},
        support_wallets=d_item.get("support_wallets"),
        support_providers=d_item.get("support_providers"),
        support_link_click_counts=d_item.get("support_link_click_counts", {}),
        reports_count=d_item.get("reports_count", 0),
        shares_counts=d_item.get("shares_counts", {}),
        redirect_to=d_item.get("redirect_to"),
        comments_count=d_item.get("comments_count", 0),
        created_at=d_item["created_at"],
        updated_at=d_item.get("updated_at"),
        published_at=d_item.get("published_at"),
        is_premium=False,
        offset=None,
    )


def article_comment_from_dynamodb(d_item: dict[str, Any]) -> ArticleComment:
    owner_id = d_item["user_id"]
    return ArticleComment(
        id=d_item["id"],
        owner_id=owner_id,
        user_id=owner_id,
        user_name=d_item.get("user_name"),
        user_avatar_filename=d_item.get("user_avatar_filename"),
        user_username=d_item.get("user_username"),
        article_id=d_item["post_id"],
        article_title=d_item["post_title"],
        article_owner_id=d_item.get("post_user_id"),
        article_owner_slug=d_item.get("post_user_slug"),
        article_slug=d_item.get("comment_post_slug") or d_item["post_slug"],
        text=d_item["text"],
        replies_count=d_item.get("replies_count", 0),
        created_at=d_item["created_at"],
        updated_at=d_item.get("updated_at"),
        offset=None,
        reply_to_id=d_item.get("reply_to_id"),
    )


def compute_rating_sk(rating: int, created_at: int = 0) -> int:
    return rating * 10_000_000_000_000 + created_at


def article_sentiment_rating(likes_count: int, dislikes_count: int) -> dict[str, Any] | None:
    """Return a five-star visual rating derived from binary article feedback."""
    likes_count = max(0, int(likes_count or 0))
    dislikes_count = max(0, int(dislikes_count or 0))
    total_count = likes_count + dislikes_count
    if not total_count:
        return None

    score = likes_count / total_count * 5
    rounded_half_score = math.floor(score * 2 + 0.5) / 2
    filled_stars = math.floor(rounded_half_score)
    return {
        "score": round(score, 1),
        "total_count": total_count,
        "filled_stars": filled_stars,
        "has_half_star": rounded_half_score - filled_stars == 0.5,
    }


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    value = re.sub(r"<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>", " ", value,
                   flags=re.IGNORECASE | re.DOTALL)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", unescape(value)).strip()


def get_text_diff_percentage(t1, t2) -> int:
    import difflib
    seq = difflib.SequenceMatcher(None, t1, t2)
    similarity = seq.ratio()
    change_percentage = (1 - similarity) * 100
    return int(change_percentage)


def add_put_topic_combos_transact(transacts: list, article: Article, slug: str | None = None) -> None:
    from itertools import combinations
    for r in range(1, len(article.topics) + 1):
        for combo in combinations(sorted(article.topics), r):
            if slug is None or slug in combo:
                topic_combo_key = ("POST_TAG_COMBO#" + "#".join(combo),
                                 f"POST#{article.created_at}#{article.id}")
                add_dynamodb_put_transact(transacts, topic_combo_key, topic_listing_fields(article))


def add_delete_topic_combos_transact(transacts: list, article: Article, slug: str | None = None) -> None:
    from itertools import combinations
    for r in range(1, len(article.topics) + 1):
        for combo in combinations(sorted(article.topics), r):
            if slug is None or slug in combo:
                topic_combo_key = ("POST_TAG_COMBO#" + "#".join(combo),
                                 f"POST#{article.created_at}#{article.id}")
                add_dynamodb_delete_transact(transacts, topic_combo_key)


def add_increase_topics_rating_transact(transacts: list, topics: list, now):
    keys = [{"pk": f"POST_TAG#{topic}", "sk": "META"} for topic in topics]
    indexed = {item["pk"] for item in batch_read_items(keys, projection={"ProjectionExpression": "pk, tag_type_pk"})
               if item.get("tag_type_pk") == "POST_TAG"}
    add_site_counts(transacts, topics_count=len(keys) - len(indexed))
    for topic in topics:
        transacts.append({
            "Update": {
                "TableName": get_dynamodb_table_name(),
                "Key": {
                    "pk": f"POST_TAG#{topic}",
                    "sk": "META"
                },
                "ConditionExpression": ("#new_topic_type_pk = :topic_type_pk" if f"POST_TAG#{topic}" in indexed
                                        else "attribute_not_exists(#new_topic_type_pk)"),
                "UpdateExpression": (
                    "SET #new_topic_name_sk = if_not_exists(#new_topic_name_sk, :topic_name_sk), "
                    "    #new_name = if_not_exists(#new_name, :name), "
                    "    #new_topic_type_pk = if_not_exists(#new_topic_type_pk, :topic_type_pk), "
                    "    #new_rating_sk = if_not_exists(#new_rating_sk, :def_rating_sk) + :rating_sk_inc, "
                    "    #posts_count = if_not_exists(#posts_count, :zero) + :inc, "
                    "    #new_created_at = if_not_exists(#new_created_at, :now), "
                    "    #new_updated_at = :now "
                ),
                "ExpressionAttributeNames": {
                    "#new_topic_name_sk": "tag_name_sk",
                    "#new_name": "name",
                    "#new_topic_type_pk": "tag_type_pk",
                    "#new_rating_sk": "rating_sk",
                    "#posts_count": "posts_count",
                    "#new_created_at": "created_at",
                    "#new_updated_at": "updated_at",
                },
                "ExpressionAttributeValues": {
                    ":topic_name_sk": topic,
                    ":name": topic,
                    ":topic_type_pk": "POST_TAG",
                    ":now": now,
                    ":def_rating_sk": compute_rating_sk(0, now),
                    ":rating_sk_inc": compute_rating_sk(1),
                    ":zero": 0,
                    ":inc": 1,
                }
            }
        })


def add_decrease_topics_rating_transact(transacts: list, topics: list, now):
    for topic in topics:
        transacts.append({
            "Update": {
                "TableName": get_dynamodb_table_name(),
                "Key": {
                    "pk": f"POST_TAG#{topic}",
                    "sk": "META"
                },
                "UpdateExpression": (
                    "SET rating_sk = rating_sk - :rating_sk_dec,"
                    "    #posts_count = if_not_exists(#posts_count, :zero) - :dec,"
                    "    updated_at = :now"
                ),
                "ExpressionAttributeNames": {
                    "#posts_count": "posts_count",
                },
                "ExpressionAttributeValues": {
                    ":rating_sk_dec": compute_rating_sk(1),
                    ":dec": 1,
                    ":now": now,
                    ":zero": 0,
                }
            }
        })


def add_update_category_published_count_transact(transacts: list, category_slug: str,
                                                 delta: int, now: int) -> None:
    add_site_counts(transacts, published_articles_count=delta)
    default_count = 0 if delta > 0 else 1
    transacts.append({
        "Update": {
            "TableName": get_dynamodb_table_name(),
            "Key": {"pk": "CATEGORY", "sk": category_slug},
            "UpdateExpression": (
                "SET #published_articles_count = "
                "if_not_exists(#published_articles_count, :default_count) + :delta, "
                "#created_at = if_not_exists(#created_at, :now), #updated_at = :now"
            ),
            "ExpressionAttributeNames": {
                "#published_articles_count": "published_articles_count",
                "#created_at": "created_at",
                "#updated_at": "updated_at",
            },
            "ExpressionAttributeValues": {
                ":default_count": default_count,
                ":delta": delta,
                ":now": now,
            },
        }
    })


def find_article(article_id: str) -> Article | None:
    item = get_dynamodb_item(f"POST#{article_id}", "META")
    if item:
        owner = get_dynamodb_item(f"USER#{item['user_id']}", "META", consistent_read=True)
        if owner and owner.get("deletion_id"):
            return None
    return article_from_dynamodb(item) if item else None


def get_article(article_id: str, cur_user: User = None) -> Article:
    article = find_article(article_id)
    if article is None:
        raise ArticleNotFoundError(f"Post '{article_id}' not found")
    if article.status != ArticleStatus.PUBLISHED and (
            not cur_user or cur_user.status != UserStatus.ACTIVE
            or not check_authorization(cur_user, Permission.READ_NON_PUBLISHED_ARTICLE, article)):
        raise ArticleNotFoundError(f"Post '{article_id}' not found")
    return article


def find_article_slug_item(slug: str) -> dict[str, Any] | None:
    resp = query_dynamodb_table(
        index_name="POSTS_BY_SLUG",
        key_condition_expr=Key("post_slug").eq(slug),
    )
    for item in resp.get("Items", []):
        if item.get("sk") == "META":
            return item
    return None


def find_article_by_slug(slug: str) -> Article | None:
    item = find_article_slug_item(slug)
    # logger.debug(f"Post by slug: {item}")
    return article_from_dynamodb(item) if item else None


def find_article_by_slug_follow_redirects(slug: str) -> Article | None:
    visited = set()
    current_slug = slug

    while True:
        if current_slug in visited:
            raise RuntimeError("Redirect loop detected")

        visited.add(current_slug)

        item = find_article_slug_item(current_slug)
        if not item:
            return None

        redirect_to = item.get("redirect_to")
        if redirect_to:
            current_slug = redirect_to
            continue

        return article_from_dynamodb(item)


def find_article_comment(article_id: str, article_comment_id: str) -> ArticleComment | None:
    item = get_dynamodb_item(f"POST#{article_id}", f"COMMENT#{article_comment_id}")
    return article_comment_from_dynamodb(item) if item else None


def get_article_comment(article_id: str, article_comment_id: str) -> ArticleComment:
    article_comment = find_article_comment(article_id, article_comment_id)
    if article_comment is None:
        raise ArticleCommentNotFoundError(f"Article comment '{article_comment_id}' not found")
    return article_comment


def user_from_dynamodb(d_item: dict[str, Any]) -> User:
    owner_id = d_item["id"]
    support_links = d_item.get("support_links")
    # Explicit saved lists, including [], supersede the legacy donation field.
    if support_links is None and d_item.get("bmc_username"):
        support_links = [{"id": "buy-me-a-coffee", "name": "Buy Me a Coffee",
                          "url": "https://buymeacoffee.com/" + d_item["bmc_username"],
                          "text": "Buy me a coffee"}]
    return User(
        id=owner_id,
        owner_id=owner_id,
        email=d_item.get("user_email_pk"),
        avatar_filename=d_item.get("avatar_filename"),
        name=d_item["name"],
        username=d_item.get("username"),
        github_username=d_item.get("github_username"),
        headline=d_item.get("headline"),
        website=d_item.get("website"),
        address=d_item.get("address"),
        about=d_item.get("about"),
        providers=d_item.get("providers", {}),
        permissions=[LEGACY_TOPIC_PERMISSIONS.get(grant, grant)
                     for grant in d_item.get("permissions", [Permission.REGULAR])],
        status=d_item.get("status", UserStatus.ACTIVE),
        published_articles_count=d_item.get("published_posts_count", 0),
        unpublished_articles_count=d_item.get("unpublished_posts_count", 0),
        rejected_articles_count=d_item.get("rejected_posts_count", 0),
        rating=d_item.get("rating_sk", 0),
        followers_count=d_item.get("followers_count", 0),
        following_count=d_item.get("following_count", 0),
        comment=d_item.get("comment"),
        ban_until=d_item.get("ban_until"),
        ban_schedule_id=d_item.get("ban_schedule_id"),
        article_comments_count=d_item.get("post_comments_count", 0),
        topic_subscriptions_count=d_item.get("tag_subscriptions_count", d_item.get("article_tag_subscriptions_count", 0)),
        has_telegram_integration=d_item.get("has_telegram_integration", False),
        telegram_show_on_user_page=d_item.get("telegram_show_on_user_page", False),
        telegram_show_on_articles_pages=d_item.get("telegram_show_on_articles_pages", False),
        threads_show_on_user_page=d_item.get("threads_show_on_user_page", False),
        threads_show_on_articles_pages=d_item.get("threads_show_on_articles_pages", False),
        pinterest_show_on_user_page=d_item.get("pinterest_show_on_user_page", False),
        pinterest_show_on_articles_pages=d_item.get("pinterest_show_on_articles_pages", False),
        telegram_public_profile=visible_profile("telegram", d_item),
        threads_public_profile=visible_profile("threads", d_item),
        pinterest_public_profile=visible_profile("pinterest", d_item),
        has_pinterest_integration=d_item.get("has_pinterest_integration", False),
        has_threads_integration=d_item.get("has_threads_integration", False),
        has_linkedin_integration=d_item.get("has_linkedin_integration", False),
        support_links=[SupportLink(**link) for link in support_links or []],
        last_seen_at=d_item.get("last_seen_at"),
        unread_notifications_count=d_item.get("unread_notifications_count", 0),
        notifications_revision=d_item.get("notifications_revision", 0),
        notify_direct_messages=d_item.get("notify_direct_messages", True),
        crypto_wallets=d_item.get("crypto_wallets", []),
        notify_article_status=d_item.get("notify_article_status", True),
        notify_user_impressions=d_item.get("notify_user_impressions", True),
        notify_article_impressions=d_item.get("notify_article_impressions", True),
        notify_topic_articles=d_item.get(TOPIC_NOTIFICATION_STORAGE_FIELD, True),
        notify_article_comments=d_item.get("notify_article_comments", True),
        notify_article_shares=d_item.get("notify_article_shares", True),
        notify_article_bookmarks=d_item.get("notify_article_bookmarks", True),
        activity_version=int(d_item.get("activity_v", 0)),
        welcome_state=d_item.get("welcome_state"),
        welcome_seen_at=d_item.get("welcome_seen_at"),
        blockers_count=d_item.get("blockers_count", 0),
        blocking_count=d_item.get("blocking_count", 0),
        article_likes_received_count=d_item.get("article_likes_received_count", 0),
        reports_count=d_item.get("reports_count", 0),
        article_reports_count=d_item.get("article_reports_count", 0),
        article_likes_given_count=d_item.get("article_likes_given_count", 0),
        article_dislikes_received_count=d_item.get("article_dislikes_received_count", 0),
        article_dislikes_given_count=d_item.get("article_dislikes_given_count", 0),
        article_comments_received_count=d_item.get("article_comments_received_count", 0),
        article_comments_given_count=d_item.get("article_comments_given_count", d_item.get("post_comments_count", 0)),
        article_shares_received_counts=d_item.get("article_shares_received_counts", {}),
        article_shares_given_counts=d_item.get("article_shares_given_counts", {}),
        redirect_to=d_item.get("redirect_to"),
        created_at=d_item["created_at"],
        updated_at=d_item.get("updated_at"),
        offset=None,
    )


def find_user(user_id: str) -> User | None:
    item = get_dynamodb_item(f"USER#{user_id}", "META")
    return user_from_dynamodb(item) if item and not item.get("deletion_id") else None


def user_impression_from_dynamodb(d_item: dict[str, Any]) -> UserImpression:
    user_id = d_item["user_id"]
    return UserImpression(
        owner_id=user_id,
        user_id=user_id,
        target_user_id=d_item["target_user_id"],
        action=d_item["action"],
        created_at=d_item["created_at"],
        updated_at=d_item.get("updated_at")
    )


def find_user_impression(user: User, cur_user: User) -> UserImpression | None:
    item = get_dynamodb_item(f"USER#{cur_user.id}", f"REL#{user.id}")
    return user_impression_from_dynamodb(item) if item else None


def build_dynamodb_put_item_params(
        key: tuple[str, str],
        values: dict[str, Any] | None = None,
        new_pk_only: bool = False
) -> dict[str, Any]:
    if values is None:
        values = {}
    if not values.get("created_at"):
        values["created_at"] = utc_now()

    pk, sk = key
    params = {
        "TableName": get_dynamodb_table_name(),
        "Item": {
            **{TOPIC_STORAGE_NAMES.get(name, name): value for name, value in values.items()},
            "pk": pk,
            "sk": sk
        }
    }
    if new_pk_only:
        params["ConditionExpression"] = "attribute_not_exists(pk)"
    return {
        "Put": params
    }


def add_dynamodb_put_transact(
        transacts: list,
        key: tuple[str, str],
        values: dict[str, Any] | None = None,
        new_pk_only: bool = False
) -> None:
    param_dict = dict(locals())
    param_dict.pop("transacts", None)
    transacts.append(build_dynamodb_put_item_params(**param_dict))


def build_dynamodb_update_item_params(
        key: tuple[str, str],
        changes: dict[str, Any] | None = None,
        deltas: dict[str, Any] | None = None,
        add_updated_at: bool = True
) -> dict[str, Any]:
    set_parts = []
    remove_parts = []
    add_parts = []
    expr_attr_names = {}
    expr_attr_values = {}

    # Set updated_at
    if add_updated_at:
        if not changes:
            changes = {}
        changes["updated_at"] = utc_now()

    # Handle normal changes (SET / REMOVE)
    if changes:
        for field, value in changes.items():
            name_alias = f"#new_{field}"
            value_alias = f":new_{field}"
            expr_attr_names[name_alias] = TOPIC_STORAGE_NAMES.get(field, field)

            if value is None:
                remove_parts.append(name_alias)
            else:
                set_parts.append(f"{name_alias} = {value_alias}")
                expr_attr_values[value_alias] = value

    # Handle numeric deltas (ADD)
    if deltas:
        for field, delta in deltas.items():
            name_alias = f"#delta_{field}"
            value_alias = f":delta_{field}"
            expr_attr_names[name_alias] = field
            expr_attr_values[value_alias] = delta
            add_parts.append(f"{name_alias} {value_alias}")

    # Combine expressions
    update_expr_parts = []
    if set_parts:
        update_expr_parts.append("SET " + ", ".join(set_parts))
    if add_parts:
        update_expr_parts.append("ADD " + ", ".join(add_parts))
    if remove_parts:
        update_expr_parts.append("REMOVE " + ", ".join(remove_parts))

    update_expr = " ".join(update_expr_parts)

    pk, sk = key
    # logger.debug(f"DynamoDB UpdateExpression: {update_expr}")

    return {
        "Update": {
            "TableName": get_dynamodb_table_name(),
            "Key": {"pk": pk, "sk": sk},
            "UpdateExpression": update_expr,
            "ExpressionAttributeNames": expr_attr_names,
            "ExpressionAttributeValues": expr_attr_values,
        }
    }


def add_dynamodb_update_transact(
        transacts: list,
        key: tuple[str, str],
        changes: dict[str, Any] | None = None,
        deltas: dict[str, Any] | None = None,
        add_updated_at: bool = True
) -> None:
    if not changes and not deltas:
        return
    param_dict = dict(locals())
    param_dict.pop("transacts", None)
    transacts.append(build_dynamodb_update_item_params(**param_dict))


def add_dynamodb_obj_update_transact(transacts: list, obj: object, key: tuple[str, str],
                                     changes: dict[str, Any] | None = None,
                                     deltas: dict[str, Any] | None = None, *, add_updated_at: bool = True) -> None:
    add_dynamodb_update_transact(transacts, key, changes=changes, deltas=deltas, add_updated_at=add_updated_at)
    if changes:
        for k, v in changes.items():
            if hasattr(obj, k):
                setattr(obj, k, v)
    if deltas:
        for k, delta in deltas.items():
            if hasattr(obj, k):
                setattr(obj, k, getattr(obj, k) + delta)


def add_dynamodb_user_update_transact(transacts: list, user: User, changes: dict[str, Any] | None = None,
                                      deltas: dict[str, Any] | None = None) -> None:
    if not changes and not deltas:
        existing = next((write['Update'] for write in transacts if write.get('Update', {}).get('Key') ==
                         {'pk': f'USER#{user.id}', 'sk': 'META'}), None)
        if existing is not None:
            previous = existing.get('ConditionExpression')
            existing['ConditionExpression'] = ((previous + ' AND ') if previous else '') + 'attribute_not_exists(deletion_id)'
            return
    add_dynamodb_obj_update_transact(transacts, user, (f"USER#{user.id}", "META"),
                                    changes=changes or (None if deltas else {"updated_at": utc_now()}), deltas=deltas)
    transacts[-1]['Update']['ConditionExpression'] = 'attribute_exists(pk) AND attribute_not_exists(deletion_id)'


def add_dynamodb_article_update_transact(transacts: list, article: Article, changes: dict[str, Any] | None = None,
                                         deltas: dict[str, Any] | None = None, *, add_updated_at: bool = True) -> None:
    previous = copy.copy(article)
    add_dynamodb_obj_update_transact(transacts, article, (f"POST#{article.id}", "META"),
                                    changes=changes, deltas=deltas, add_updated_at=add_updated_at)
    article.rating = (changes or {}).get('rating_sk', previous.rating) + (deltas or {}).get('rating_sk', 0)
    if "status" in (changes or {}) and article.status != ArticleStatus.PUBLISHED:
        update = transacts[-1]["Update"]
        update["ConditionExpression"] = "#prior_status = :prior_status"
        update["ExpressionAttributeNames"]["#prior_status"] = "status"
        update["ExpressionAttributeValues"][":prior_status"] = previous.status
    if article.status != ArticleStatus.PUBLISHED or not (
            {'rating_sk', 'category', 'topics', 'status'} & ((changes or {}).keys() | (deltas or {}).keys())):
        return
    update = transacts[-1]['Update']
    names = update.setdefault('ExpressionAttributeNames', {})
    values = update.setdefault('ExpressionAttributeValues', {})
    guards = [update.get('ConditionExpression', 'attribute_exists(pk)')]
    for name, value in (('status', previous.status), ('rating_sk', previous.rating),
                        ('topics', previous.topics), ('category', previous.category)):
        alias, token = '#listing_' + name, ':listing_' + name
        names[alias], values[token] = TOPIC_STORAGE_NAMES.get(name, name), value
        default_value = not value or (name == 'category' and value == 'other')
        guards.append(f'({alias} = {token} OR attribute_not_exists({alias}))' if default_value else f'{alias} = {token}')
    update['ConditionExpression'] = ' AND '.join(guards)
    writes = []
    add_put_topic_combos_transact(writes, article)
    for write in writes:
        item = write['Put']['Item']
        existing = next((i for i, operation in enumerate(transacts)
                         if operation.get('Put', {}).get('Item', {}).get('pk') == item['pk']
                         and operation['Put']['Item'].get('sk') == item['sk']), None)
        if existing is None:
            transacts.append(write)
        else:
            transacts[existing] = write


def add_dynamodb_topic_update_transact(transacts: list, topic: Topic,
                                     changes: dict[str, Any] | None = None,
                                     deltas: dict[str, Any] | None = None) -> None:
    return add_dynamodb_obj_update_transact(transacts, topic, (f"POST_TAG#{topic.slug}", "META"),
                                            changes=changes,
                                            deltas=deltas)


def build_dynamodb_delete_item_params(key: tuple[str, str]) -> dict[str, Any]:
    pk, sk = key

    return {
        "Delete": {
            "TableName": get_dynamodb_table_name(),
            "Key": {
                "pk": pk,
                "sk": sk
            }
        }
    }


def add_dynamodb_delete_transact(
        transacts: list,
        key: tuple[str, str]
) -> None:
    param_dict = dict(locals())
    param_dict.pop("transacts", None)
    transacts.append(build_dynamodb_delete_item_params(**param_dict))


def get_dynamodb_item(pk: str, sk: str, *, consistent_read: bool = False) -> dict[str, Any] | None:
    options = {"ConsistentRead": True} if consistent_read else {}
    resp = get_dynamodb_table().get_item(Key={"pk": pk, "sk": sk}, **options)
    return resp.get("Item")


def get_user(user_id: str, cur_user: User = None) -> User:
    user = find_user(user_id)
    if user is None:
        raise UserNotFoundError(f"User '{user_id}' not found")
    if user.status != UserStatus.ACTIVE:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_ACTIVE_USER, user)
    return user


def find_user_by_username(username: str) -> User | None:
    resp = query_dynamodb_table(
        index_name="USERS_BY_USERNAME",
        key_condition_expr=Key("username").eq(username),
        limit=1
    )
    items = resp.get("Items", [])
    if not items:
        return None
    item = items[0]
    # logger.debug(f"User: {item}")
    return user_from_dynamodb(item) if not item.get("deletion_id") else None


def find_user_by_username_follow_redirects(slug: str) -> User | None:
    visited = set()
    current_slug = slug

    while True:
        if current_slug in visited:
            raise RuntimeError("Redirect loop detected")

        visited.add(current_slug)

        resp = query_dynamodb_table(
            index_name="USERS_BY_USERNAME",
            key_condition_expr=Key("username").eq(current_slug),
            limit=1,
        )

        items = resp.get("Items", [])
        if not items:
            return None

        item = items[0]
        redirect_to = item.get("redirect_to")
        if redirect_to:
            current_slug = redirect_to
            continue

        return user_from_dynamodb(item) if not item.get("deletion_id") else None


class DecimalEncoder(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, Decimal):
            # you can cast to int if you know it’s always an integer
            if o % 1 == 0:
                return int(o)
            return float(o)
        return super().default(o)


def encode_offset(offset: dict) -> str | None:
    if not offset:
        return None
    return base64.urlsafe_b64encode(
        json.dumps(offset, cls=DecimalEncoder).encode()
    ).decode()


def decode_offset(token: str) -> dict | None:
    if not token:
        return None
    return json.loads(
        base64.urlsafe_b64decode(token.encode()).decode()
    )


def get_articles(query_dto: ArticleQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[Article]:
    if query_dto is None:
        query_dto = ArticleQueryDTO()
    if query_dto.topics and query_dto.status == ArticleStatus.PUBLISHED and topic_listing_index_ready():
        return get_indexed_topic_articles(query_dto, cards_only=cards_only)
    if query_dto.category and query_dto.topics:
        fetch_page = get_popular_articles if query_dto.type == ArticleQueryType.POPULAR else get_latest_articles
        page_query = copy.copy(query_dto)
        articles = []
        wanted_topics = set(query_dto.topics)
        continuation_offset = None
        while len(articles) < query_dto.limit:
            page_query.limit = query_dto.limit - len(articles)
            page = fetch_page(page_query, cur_user, cards_only=cards_only)
            if not page:
                continuation_offset = None
                break
            continuation_offset = page[-1].offset
            articles.extend(article for article in page if wanted_topics.issubset(set(article.topics)))
            if not continuation_offset:
                break
            page_query.offset = continuation_offset
        if articles:
            articles[-1].offset = continuation_offset
        return articles
    if query_dto.category:
        return (get_popular_articles(query_dto, cur_user, cards_only=cards_only)
                if query_dto.type == ArticleQueryType.POPULAR
                else get_latest_articles(query_dto, cur_user, cards_only=cards_only))
    if query_dto.type == ArticleQueryType.POPULAR:
        if query_dto.topics:
            return get_popular_articles_by_topics(query_dto, cur_user)
        return get_popular_articles(query_dto, cur_user, cards_only=cards_only)
    if query_dto.topics:
        return get_latest_articles_by_topics(query_dto, cur_user, cards_only=cards_only)
    return get_latest_articles(query_dto, cur_user, cards_only=cards_only)


def get_catalog_article_page(query: ArticleQueryDTO) -> list[Article]:
    """Keep public catalog cards and fragment cursors in the same order across both Lambdas."""
    if query.status != ArticleStatus.PUBLISHED or (bool(query.category), len(query.topics)) not in (
            (True, 0), (False, 1)):
        raise ValueError("Catalog pages require a single public category or topic")
    results = []
    seen = set()
    page_query = copy.copy(query)
    offset = None
    while len(results) < query.limit:
        page_query.limit = query.limit - len(results)
        page = get_articles(page_query, cards_only=True)
        if not page:
            offset = None
            break
        offset = page[-1].offset
        for article in page:
            if (article.id in seen or article.status != ArticleStatus.PUBLISHED
                    or (query.category and article.category != query.category)
                    or (query.topics and query.topics[0] not in article.topics)):
                continue
            seen.add(article.id)
            article.offset = None
            results.append(article)
        if not offset or offset == page_query.offset:
            offset = None
            break
        page_query.offset = offset

    # Before index activation, rank recent topic pages without changing their read cursors.
    if query.topics and query.type == ArticleQueryType.LATEST:
        results.sort(key=lambda item: (item.rating, item.id), reverse=True)
    if results:
        results[-1].offset = offset
    return results


def dynamodb_projection(*fields):
    """Alias every projected attribute to handle DynamoDB reserved words."""
    names = {f"#{field}": field for field in fields}
    return {"ProjectionExpression": ", ".join(names), "ExpressionAttributeNames": names}


# Retain card, access and ordering fields.
_CARD_FIELDS = (
    "id", "user_id", "user_slug", "user_name", "title", "post_slug", "category", "category_name",
    TOPICS_STORAGE_FIELD, "status", "comment", "preview", "rating_sk", "likes_count", "dislikes_count",
    "reports_count", "bookmarks_count", "comments_count", "image_filename", "created_at", "updated_at",
    "published_at", "redirect_to",
)
_CARD_PROJECTION = dynamodb_projection(*_CARD_FIELDS)
_TOPIC_CARD_PROJECTION = dynamodb_projection(
    "tag_name_sk", "name", "rating_sk", "posts_count", "image_filename", "description",
)
_USER_CARD_PROJECTION = dynamodb_projection(
    "id", "name", "username", "avatar_filename", "headline", "status", "comment", "created_at",
    "followers_count", "following_count", "published_posts_count", "article_comments_given_count",
    "post_comments_count", "reports_count",
)


def article_card_from_dynamodb(item):
    return article_from_dynamodb({**item, "content": ""})


def query_dynamodb_table(
        index_name: str | None = None,
        key_condition_expr: Any = None,
        scan_index_forward: bool | None = None,
        limit: int | None = None,
        exclusive_start_key: dict | None = None,
        projection_expr: str | None = None,
        consistent_read: bool = False,
        cards_only: bool = False,
        projection_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    query_args: dict[str, Any] = {}
    if index_name is not None:
        query_args["IndexName"] = index_name
    if key_condition_expr is not None:
        query_args["KeyConditionExpression"] = key_condition_expr
    if scan_index_forward is not None:
        query_args["ScanIndexForward"] = scan_index_forward
    if limit is not None:
        query_args["Limit"] = limit
    if exclusive_start_key is not None:
        query_args["ExclusiveStartKey"] = exclusive_start_key
    if cards_only:
        query_args.update(_CARD_PROJECTION)
    if projection_expr is not None:
        query_args["ProjectionExpression"] = projection_expr
    if projection_names:
        query_args["ExpressionAttributeNames"] = projection_names
    if consistent_read:
        query_args["ConsistentRead"] = True

    try:
        return get_dynamodb_table().query(**query_args)
    except Exception as e:
        if not is_aws_client_error(e):
            raise
        error = e.response.get("Error", {})
        logger.error(
            f"DynamoDB query failed on {index_name or 'base table'}: "
            f"{error.get('Code', 'Unknown')} — {error.get('Message', str(e))}"
        )
        raise


T = TypeVar("T")


def query_dynamodb_items(
        query_dto: BaseQueryDTO,
        map_fn: Callable[[dict], T],
        index_name: str | None = None,
        key_condition_expr: Any = None,
        scan_index_forward: bool = False,
        cards_only: bool = False,
        projection: dict | None = None,
) -> list[T]:
    """Generic DynamoDB query executor with pagination and mapping."""
    resp = query_dynamodb_table(
        index_name=index_name,
        key_condition_expr=key_condition_expr,
        scan_index_forward=scan_index_forward,
        cards_only=cards_only,
        projection_expr=projection["ProjectionExpression"] if projection else None,
        projection_names=projection["ExpressionAttributeNames"] if projection else None,
        limit=query_dto.limit,
        exclusive_start_key=decode_offset(query_dto.offset) if query_dto.offset else None
    )

    items = resp.get("Items", [])
    results = [map_fn(item) for item in items]

    # DynamoDB can return fewer items than Limit when the response reaches its
    # 1 MB page-size cap, so paginate based on LastEvaluatedKey rather than the
    # number of returned items.
    if results and resp.get("LastEvaluatedKey"):
        results[-1].offset = encode_offset(resp["LastEvaluatedKey"])

    return results


def get_latest_articles(query_dto: ArticleQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[Article]:
    if query_dto is None:
        query_dto = ArticleQueryDTO()

    if query_dto.status != ArticleStatus.PUBLISHED:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_PUBLISHED_ARTICLE)

    category_key = (f"POST#{query_dto.category}#{query_dto.status}"
                    if query_dto.category else None)
    return query_dynamodb_items(
        query_dto=query_dto,
        index_name=("POSTS_BY_CATEGORY_STATUS_CREATED_AT" if category_key
                    else "POSTS_BY_STATUS_CREATED_AT_2"),
        key_condition_expr=(Key("post_category_status_pk").eq(category_key) if category_key
                            else Key("post_status_pk").eq(f"POST#{query_dto.status}")),
        cards_only=cards_only,
        map_fn=article_card_from_dynamodb if cards_only else article_from_dynamodb,
    )


def get_popular_articles(query_dto: ArticleQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[Article]:
    if query_dto is None:
        query_dto = ArticleQueryDTO()

    if query_dto.status != ArticleStatus.PUBLISHED:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_PUBLISHED_ARTICLE)

    category_key = (f"POST#{query_dto.category}#{query_dto.status}"
                    if query_dto.category else None)
    return query_dynamodb_items(
        query_dto=query_dto,
        index_name=("POSTS_BY_CATEGORY_STATUS_RATING" if category_key
                    else "POSTS_BY_STATUS_RATING"),
        key_condition_expr=(Key("post_category_status_pk").eq(category_key) if category_key
                            else Key("post_status_pk").eq(f"POST#{query_dto.status}")),
        cards_only=cards_only,
        map_fn=article_card_from_dynamodb if cards_only else article_from_dynamodb,
    )


def get_latest_articles_by_topics(query_dto: ArticleQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[Article]:
    if query_dto is None:
        query_dto = ArticleQueryDTO()
    if not query_dto.topics:
        return get_latest_articles(query_dto, cur_user, cards_only=cards_only)

    table = get_dynamodb_table()
    query_args = {
        "KeyConditionExpression": Key("pk").eq("POST_TAG_COMBO#" + "#".join(sorted(query_dto.topics))),
        "ScanIndexForward": False,
        "Limit": query_dto.limit,
    }
    if query_dto.offset:
        query_args["ExclusiveStartKey"] = decode_offset(query_dto.offset)
    resp = table.query(**query_args)
    combo_items = resp.get("Items", [])
    last_evaluated_key = resp.get("LastEvaluatedKey")
    # logger.debug(combo_items)
    if not combo_items:
        return []

    articles = get_articles_by_ids((item["post_id"] for item in combo_items), cards_only=cards_only)
    if articles and last_evaluated_key:
        articles[-1].offset = encode_offset(last_evaluated_key)
    return articles


def get_article_comments(article: Article, query_dto: ArticleCommentQueryDTO | None = None, *,
                         focus: str | None = None) -> list[ArticleComment]:
    if article.comments_count == 0:
        return []
    if query_dto is None:
        query_dto = ArticleCommentQueryDTO()

    partition = f"POST#{article.id}"
    sort_key = Key("sk")
    bounds = sort_key.begins_with("COMMENT#")
    # Start at a linked comment only if it still exists. Deleted links show the newest page.
    if (focus and not query_dto.offset and re.fullmatch(r"[0-9]{1,20}#[A-Za-z0-9_-]{1,128}", focus)
            and get_dynamodb_item(partition, "COMMENT#" + focus)):
        bounds = sort_key.between("COMMENT#", "COMMENT#" + focus)
    return query_dynamodb_items(
        query_dto=query_dto,
        key_condition_expr=Key("pk").eq(partition) & bounds,
        map_fn=article_comment_from_dynamodb,
    )


def get_popular_articles_by_topics(
        query_dto: ArticleQueryDTO = None,
        cur_user: User = None,
        or_mode: bool = False
) -> list[Article]:
    if query_dto is None:
        query_dto = ArticleQueryDTO()

    if not query_dto.topics:
        return get_popular_articles(query_dto, cur_user)

    if (query_dto.status == ArticleStatus.PUBLISHED and not or_mode and not query_dto.category):
        if topic_listing_index_ready():
            indexed_query = copy.copy(query_dto)
            indexed_query.type = ArticleQueryType.POPULAR
            return get_indexed_topic_articles(indexed_query)
        after = None
        if query_dto.offset:
            cursor = decode_offset(query_dto.offset)
            if 'tag_rating_sk' in cursor:
                rating, article_id = cursor['tag_rating_sk'].split('#', 1)
                after = (int(rating) - 10 ** 38, article_id)
            else:
                after = (cursor["rating_sk"], cursor["pk"].removeprefix("POST#"))
        ranked = nlargest(query_dto.limit + 1, _popular_topic_candidates(query_dto.topics, after),
                          key=lambda article: (article.rating, article.id))
        results = ranked[:query_dto.limit]
        for article in results:
            article.offset = None
        if results and len(ranked) > len(results):
            last = results[-1]
            last.offset = encode_offset({
                "pk": f"POST#{last.id}", "sk": "META",
                "post_status_pk": f"POST#{ArticleStatus.PUBLISHED}", "rating_sk": last.rating,
            })
        return results

    # Popular articles are ordered by a global index, so topic filtering has to
    # happen after each query. Keep following DynamoDB's continuation cursor:
    # a response can stop at the 1 MB page-size limit before any matching
    # article is encountered.
    page_query = copy.copy(query_dto)
    page_query.limit = max(query_dto.limit * 5, 100)
    page_query.offset = query_dto.offset
    wanted_topics = set(query_dto.topics)
    filtered_articles = []

    while len(filtered_articles) < query_dto.limit:
        articles = get_popular_articles(page_query, cur_user)
        if not articles:
            break

        next_offset = articles[-1].offset
        for article in articles:
            article_topics = set(article.topics)
            matches = bool(wanted_topics.intersection(article_topics)) if or_mode \
                else wanted_topics.issubset(article_topics)
            if not matches:
                continue

            article.offset = None
            filtered_articles.append(article)
            if len(filtered_articles) == query_dto.limit:
                article.offset = encode_offset({
                    "pk": f"POST#{article.id}",
                    "sk": "META",
                    "post_status_pk": f"POST#{article.status}",
                    "rating_sk": article.rating,
                })
                return filtered_articles

        page_query.offset = next_offset
        if not page_query.offset:
            break

    return filtered_articles


def batch_read_items(keys, *, consistent_read=True, projection=None):
    """Finish every batch before a caller advances its listing cursor."""
    table = get_dynamodb_table()
    items = []
    for start in range(0, len(keys), 100):
        pending = keys[start:start + 100]
        for attempt in range(3):
            request = {"Keys": pending, "ConsistentRead": consistent_read}
            if projection:
                request.update(projection)
            response = table.meta.client.batch_get_item(RequestItems={table.name: request})
            items.extend(response.get("Responses", {}).get(table.name, []))
            pending = response.get("UnprocessedKeys", {}).get(table.name, {}).get("Keys", [])
            if not pending:
                break
            if attempt < 2:
                time.sleep(0.05 * 2 ** attempt)
        if pending:
            raise RuntimeError("Unable to read all requested records; retry this page")
    return items


def get_articles_by_ids(article_ids, *, consistent_read=False, cards_only=False):
    identifiers = list(dict.fromkeys(article_ids))
    items = batch_read_items([{"pk": "POST#" + identifier, "sk": "META"} for identifier in identifiers],
                             consistent_read=consistent_read, projection=_CARD_PROJECTION if cards_only else None)
    records = {item["id"]: item for item in items}
    mapper = article_card_from_dynamodb if cards_only else article_from_dynamodb
    return [mapper(records[identifier]) for identifier in identifiers if identifier in records]


def get_undeleted_user_ids(user_ids):
    if not user_ids:
        return set()
    profiles = batch_read_items([{"pk": "USER#" + user_id, "sk": "META"} for user_id in user_ids],
                                projection={"ProjectionExpression": "pk, deletion_id"})
    return {item["pk"].removeprefix("USER#") for item in profiles if not item.get("deletion_id")}


def get_public_article_cards(article_ids):
    """Resolve current publication and owner deletion state for saved references."""
    articles = get_articles_by_ids(article_ids, consistent_read=True, cards_only=True)
    published = [article for article in articles if article.status == ArticleStatus.PUBLISHED]
    live = get_undeleted_user_ids(sorted({article.user_id for article in published}))
    return [article for article in published if article.user_id in live]


def topic_listing_index_ready():
    """The migration enables reads only after existing relations are indexed."""
    state = get_dynamodb_item(*TOPIC_LISTING_READY_KEY)
    return bool(state and state.get('version') == 1)


def get_indexed_topic_articles(query_dto, *, cards_only=False):
    """Read only ordered matching relations and one page of article metadata."""
    from boto3.dynamodb.conditions import Attr

    table = get_dynamodb_table()
    partition = 'POST_TAG_COMBO#' + '#'.join(sorted(query_dto.topics))
    popular = query_dto.type == ArticleQueryType.POPULAR
    condition = Key('pk').eq(partition)
    params = {'ScanIndexForward': False}
    if popular:
        params['IndexName'] = TOPIC_RATING_INDEX
    else:
        condition &= Key('sk').begins_with('POST#')
    if query_dto.offset:
        cursor = decode_offset(query_dto.offset)
        if cursor.get('pk') == partition and (not popular or 'tag_rating_sk' in cursor):
            params['ExclusiveStartKey'] = cursor
        elif popular:
            article_id = (cursor['pk'].removeprefix('POST#') if cursor['sk'] == 'META'
                         else cursor['sk'].split('#', 2)[2])
            condition &= Key('tag_rating_sk').lt(topic_rating_key(cursor['rating_sk'], article_id))
        else:
            sk = (cursor['sk'] if cursor['sk'] != 'META'
                  else f"POST#{cursor['created_at']}#{cursor['pk'].removeprefix('POST#')}")
            condition &= Key('sk').lt(sk)
    params['KeyConditionExpression'] = condition
    filters = []
    if query_dto.category:
        filters.append(Attr('category').eq(query_dto.category))
    for expression in filters:
        params['FilterExpression'] = (params['FilterExpression'] & expression
                                    if 'FilterExpression' in params else expression)
    wanted = set(query_dto.topics)
    matches = []
    seen = set()
    while len(matches) <= query_dto.limit:
        # With extra filters, evaluate a bounded relation batch rather than
        # making one round trip for every nonmatching article.
        remaining = query_dto.limit + 1 - len(matches)
        params['Limit'] = min(100, max(remaining, 100) if filters else remaining)
        page = table.query(**params)
        relations = page.get('Items', [])
        articles = {article.id: article for article in get_articles_by_ids(
            (item['post_id'] for item in relations), cards_only=cards_only)}
        for item in relations:
            article = articles.get(item['post_id'])
            if (article is None or article.id in seen or article.status != ArticleStatus.PUBLISHED
                    or not wanted.issubset(article.topics)
                    or (query_dto.category and article.category != query_dto.category)):
                continue
            seen.add(article.id)
            cursor = {key: item[key] for key in (('pk', 'sk', 'tag_rating_sk') if popular else ('pk', 'sk'))}
            matches.append((article, cursor))
            if len(matches) > query_dto.limit:
                break
        if len(matches) > query_dto.limit or not page.get('LastEvaluatedKey'):
            break
        params['ExclusiveStartKey'] = page['LastEvaluatedKey']
    results = [article for article, _cursor in matches[:query_dto.limit]]
    for article in results:
        article.offset = None
    if len(matches) > query_dto.limit:
        results[-1].offset = encode_offset(matches[query_dto.limit - 1][1])
    return results


def _popular_topic_candidates(topics, after):
    """Rank only topic members, loading bounded batches and retaining no full catalog."""
    table = get_dynamodb_table()
    params = {
        "KeyConditionExpression": Key("pk").eq("POST_TAG_COMBO#" + "#".join(sorted(topics))),
        "ProjectionExpression": "post_id",
        "Limit": 100,
    }
    wanted_topics = set(topics)
    seen = set()
    while True:
        page = table.query(**params)
        ids = list(dict.fromkeys(item["post_id"] for item in page.get("Items", [])
                                if item["post_id"] not in seen))
        seen.update(ids)
        keys = [{"pk": f"POST#{article_id}", "sk": "META"} for article_id in ids]
        for start in range(0, len(keys), 100):
            pending = keys[start:start + 100]
            for attempt in range(3):
                response = table.meta.client.batch_get_item(RequestItems={table.name: {"Keys": pending}})
                for item in response.get("Responses", {}).get(table.name, []):
                    article = article_from_dynamodb(item)
                    if (article.status == ArticleStatus.PUBLISHED and wanted_topics.issubset(article.topics)
                            and (after is None or (article.rating, article.id) < after)):
                        yield article
                pending = response.get("UnprocessedKeys", {}).get(table.name, {}).get("Keys", [])
                if not pending:
                    break
                if attempt < 2:
                    time.sleep(0.05 * 2 ** attempt)
            if pending:
                raise RuntimeError("Unable to load all popular article candidates; retry this page")
        if not page.get("LastEvaluatedKey"):
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def topic_from_dynamodb(d_item: dict[str, Any]) -> Topic:
    # logger.debug(d_item)
    slug = d_item["tag_name_sk"]
    return Topic(
        name=d_item.get("name") or slug,
        slug=slug,
        rating=d_item["rating_sk"],
        articles_count=d_item.get("posts_count", 0),
        image_filename=d_item.get("image_filename"),
        offset=None,
        description=d_item.get("description", ""),
        meta_description=d_item.get("meta_description", ""),
        **guide_from_item(d_item),
    )


def category_from_dynamodb(slug: str, d_item: dict[str, Any]) -> Category:
    return Category(
        name=d_item["name"],
        slug=d_item.get("category_slug", slug),
        description=d_item.get("description", ""),
        meta_description=d_item.get("meta_description", ""),
        published_articles_count=d_item.get("published_articles_count", 0),
        image_filename=d_item.get("image_filename"),
        **guide_from_item(d_item),
    )


def find_category(slug: str, *, consistent_read: bool = False) -> Category | None:
    item = get_dynamodb_item("CATEGORY", slug, consistent_read=consistent_read)
    return category_from_dynamodb(slug, item) if item else None


def get_category(slug: str) -> Category:
    category = find_category(slug)
    if category is None:
        raise CategoryNotFoundError(f"Category '{slug}' not found")
    return category


def get_categories(query: CategoryQueryDTO | None = None) -> list[Category]:
    query = query or CategoryQueryDTO()
    prefix = normalize("NFKC", query.prefix).casefold()
    slug_prefix = "-".join(prefix.split())
    condition = Key("pk").eq("CATEGORY")
    categories = []
    cursor = None
    while True:
        page = query_dynamodb_table(key_condition_expr=condition, exclusive_start_key=cursor)
        for item in page.get("Items", []):
            category = category_from_dynamodb(item["sk"], item)
            if (not prefix or normalize("NFKC", category.name).casefold().startswith(prefix)
                    or normalize("NFKC", category.slug).casefold().startswith(slug_prefix)):
                categories.append(category)
        cursor = page.get("LastEvaluatedKey")
        if not cursor:
            break
    if query.type == CategorySortType.POPULAR:
        return sorted(categories, key=lambda category: (-category.published_articles_count,
                                                       category.name.casefold(), category.slug))
    return sorted(categories, key=lambda category: (category.name.casefold(), category.slug))


def get_popular_topics(query_dto: TopicQueryDTO = None, *, cards_only: bool = False) -> list[Topic]:
    if query_dto is None:
        query_dto = TopicQueryDTO()

    return query_dynamodb_items(
        query_dto=query_dto,
        index_name="TAGS_BY_TYPE_RATING",
        key_condition_expr=Key("tag_type_pk").eq("POST_TAG"),
        map_fn=topic_from_dynamodb,
        projection=_TOPIC_CARD_PROJECTION if cards_only else None,
    )


def get_topics_by_name(query_dto: TopicQueryDTO = None, *, cards_only: bool = False) -> list[Topic]:
    if query_dto is None:
        query_dto = TopicQueryDTO()
    condition = Key("tag_type_pk").eq("POST_TAG")
    if query_dto.prefix:
        condition &= Key("tag_name_sk").begins_with(query_dto.prefix)
    return query_dynamodb_items(
        query_dto=query_dto,
        index_name="TAGS_BY_TYPE_NAME",
        key_condition_expr=condition,
        scan_index_forward=True,
        map_fn=topic_from_dynamodb,
        projection=_TOPIC_CARD_PROJECTION if cards_only else None,
    )


def get_latest_topics(query_dto: TopicQueryDTO = None, *, cards_only: bool = False) -> list[Topic]:
    if query_dto is None:
        query_dto = TopicQueryDTO(type=TopicQueryType.LATEST)

    return query_dynamodb_items(
        query_dto=query_dto,
        index_name="TAGS_BY_TYPE_CREATED_AT",
        key_condition_expr=Key("tag_type_pk").eq("POST_TAG"),
        map_fn=topic_from_dynamodb,
        projection=_TOPIC_CARD_PROJECTION if cards_only else None,
    )


def get_topics(query_dto: TopicQueryDTO = None, *, cards_only: bool = False) -> list[Topic]:
    if query_dto is None:
        query_dto = TopicQueryDTO()
    if query_dto.prefix or query_dto.type == TopicQueryType.ALPHABETICAL:
        return get_topics_by_name(query_dto, cards_only=cards_only)
    if query_dto.type == TopicQueryType.POPULAR:
        return get_popular_topics(query_dto, cards_only=cards_only)
    return get_latest_topics(query_dto, cards_only=cards_only)


def find_topic_slug_item(slug: str) -> dict[str, Any] | None:
    item = get_dynamodb_item(f"POST_TAG#{slug}", "META")
    if item:
        return item
    return get_dynamodb_item(f"POST_TAG_REDIRECT#{slug}", "META")


def find_topic_by_slug_follow_redirects(slug: str) -> Topic | None:
    visited = set()
    current_slug = slug

    while True:
        if current_slug in visited:
            raise RuntimeError("Redirect loop detected")

        visited.add(current_slug)

        item = find_topic_slug_item(current_slug)
        if not item:
            return None

        redirect_to = item.get("redirect_to")
        if redirect_to:
            current_slug = redirect_to
            continue

        return topic_from_dynamodb(item)


def find_topic(slug: str) -> Topic | None:
    return find_topic_by_slug_follow_redirects(slug)


def get_topic(slug: str, cur_user: User) -> Topic:
    topic = find_topic_by_slug_follow_redirects(slug)
    if topic is None:
        raise TopicNotFoundError(f"Topic '{slug}' not found")
    verify_authorization(cur_user, Permission.READ_TOPIC, topic)
    if topic.slug != slug:
        raise TopicByOldSlugRequestedError(slug, topic)
    return topic


def get_latest_users(query_dto: UserQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[User]:
    if query_dto is None:
        query_dto = UserQueryDTO()

    if query_dto.status != UserStatus.ACTIVE:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_ACTIVE_USER)

    return query_dynamodb_items(
        query_dto=query_dto,
        index_name="USERS_BY_STATUS_CREATED_AT_2",
        key_condition_expr=Key("user_status_pk").eq(f"USER#{query_dto.status}"),
        map_fn=user_from_dynamodb,
        projection=_USER_CARD_PROJECTION if cards_only else None,
    )


def get_users(query_dto: UserQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[User]:
    if query_dto is None:
        query_dto = UserQueryDTO()
    if query_dto.type == UserQueryType.POPULAR:
        return get_popular_users(query_dto, cur_user, cards_only=cards_only)
    return get_latest_users(query_dto, cur_user, cards_only=cards_only)


def unix_to_month_year(timestamp: int) -> str:
    """
    Convert Unix timestamp to 'Feb 2024' format in UTC.
    """
    dt = to_datetime(timestamp)
    return dt.strftime("%b %Y")


def unix_to_full_date(timestamp: int) -> str:
    """
    Convert Unix timestamp to 'Mar 14' or 'Mar 14, 2025' format.
    If the date is in the current year, omit the year.
    Dates and the current year use UTC.
    """
    dt = to_datetime(timestamp)

    now = datetime.now(timezone.utc)
    if dt.year == now.year:
        return dt.strftime("%b %d")  # e.g., "Mar 14"
    return dt.strftime("%b %d, %Y")  # e.g., "Mar 14, 2025"


def jinja2_iso_utc(timestamp_ms: int) -> str:
    dt = to_datetime(timestamp_ms / 1000)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def get_latest_published_articles_by_user(user: User) -> list[Article]:
    return get_latest_articles_by_user(user)


def get_latest_articles_by_user(user: User, query_dto: ArticleQueryDTO = None, cur_user: User = None,
                                *, cards_only=False) -> list[Article]:
    if query_dto is None:
        query_dto = ArticleQueryDTO()

    if query_dto.status != ArticleStatus.PUBLISHED:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_PUBLISHED_ARTICLE, user)

    if getattr(user, f"{query_dto.status}_articles_count") == 0:
        return []

    return query_dynamodb_items(
        query_dto=query_dto,
        index_name="POSTS_BY_USER_STATUS_CREATED_AT_2",
        cards_only=cards_only,
        key_condition_expr=Key("post_user_status_pk").eq(f"POST#{user.id}#{query_dto.status}"),
        map_fn=article_card_from_dynamodb if cards_only else article_from_dynamodb,
    )


def get_other_author_articles(author: User, excluded_id: str, offset: str | None = None) -> list[Article]:
    """Show eight published cards and keep the current article out of every page."""
    if author.status != UserStatus.ACTIVE:
        return []
    query = ArticleQueryDTO(limit=9, status=ArticleStatus.PUBLISHED, offset=offset)
    page = get_latest_articles_by_user(author, query, cards_only=True)
    visible = [item for item in page if item.id != excluded_id]
    if len(visible) > 8:
        # The ninth item is lookahead. Resume after the last displayed card.
        visible = visible[:8]
        last = visible[-1]
        last.offset = encode_offset({
            "pk": f"POST#{last.id}", "sk": "META", "created_at": last.created_at,
            "post_user_status_pk": f"POST#{author.id}#{ArticleStatus.PUBLISHED}",
        })
    elif visible and page[-1].id == excluded_id:
        visible[-1].offset = page[-1].offset
    return visible


def get_popular_users(query_dto: UserQueryDTO = None, cur_user: User = None, *, cards_only=False) -> list[User]:
    if query_dto is None:
        query_dto = UserQueryDTO()

    if query_dto.status != UserStatus.ACTIVE:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_ACTIVE_USER)

    return query_dynamodb_items(
        query_dto=query_dto,
        index_name="USERS_BY_STATUS_RATING",
        key_condition_expr=Key("user_status_pk").eq(f"USER#{query_dto.status}"),
        map_fn=user_from_dynamodb,
        projection=_USER_CARD_PROJECTION if cards_only else None,
    )


def article_impression_from_dynamodb(d_item: dict[str, Any]) -> ArticleImpression:
    user_id = d_item["user_id"]
    return ArticleImpression(
        owner_id=user_id,
        article_id=d_item["post_id"],
        user_id=user_id,
        action=d_item["action"],
        created_at=d_item["created_at"],
        updated_at=d_item.get("updated_at")
    )


def find_article_impression(article: Article, user: User) -> ArticleImpression | None:
    item = get_dynamodb_item(f"POST#{article.id}", f"IMP#{user.id}")
    return article_impression_from_dynamodb(item) if item else None


def enum_to_value(obj):
    if isinstance(obj, StrEnum):
        return obj
    elif isinstance(obj, dict):
        return {k: enum_to_value(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [enum_to_value(v) for v in obj]
    elif isinstance(obj, tuple):
        return tuple(enum_to_value(v) for v in obj)
    else:
        return obj


def extract_image_filename_dimensions(filename: str) -> tuple[int | None, int | None]:
    if not filename:
        return None, None

    match = re.search(r'_(\d+)x(\d+)(?:\.\w+)?$', filename)
    if match:
        return match.group(1), match.group(2)

    return None, None
