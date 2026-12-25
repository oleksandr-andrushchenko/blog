from activity_counters import ACTIVITY_TIMEZONE, activity_counts
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, urlparse, urlsplit, urlunsplit

from catalog_indexing import MIN_INDEXABLE_ARTICLES
from site_statistics import get_site_statistics
from creator_links import encode_creator_click, get_creator_link
from starlette.background import BackgroundTask
from starlette.responses import RedirectResponse, Response
from web import HTTPException
from article_utils import canonical_article_order
from query_dtos import ArticleQueryType, ArticleStatus, UserStatus

from app_config import (
    get_auth_cookie_domain, get_cognito_client_id,
    get_cognito_domain, get_web_base_url, is_prod,
)
from shared_utils import (
    Article, ArticleNotFoundError, get_articles, get_dynamodb_item,
    ArticleByOldSlugRequestedError, User, UserNotFoundError,
    UserByOldSlugRequestedError, NotAuthenticatedError, Permission,
    find_article_by_slug_follow_redirects, find_user_by_username_follow_redirects,
    check_authorization, verify_authorization,
    article_comment_from_dynamodb, get_url, get_article_url, get_user_url, logger,
    query_dynamodb_table, Key,
    ArticleComment, Redirect,
    batch_read_items, category_from_dynamodb, find_topic, topic_from_dynamodb,
)


def redirect_with_query(url: str, query: str) -> RedirectResponse:
    """Keep repeated parameters and place them before any destination fragment."""
    if query:
        target = urlsplit(url)
        query = "&".join(filter(None, (target.query, query)))
        url = urlunsplit(target._replace(query=query))
    return RedirectResponse(url=url, status_code=308)


def find_redirect(path: str, query: str = "") -> Redirect | None:
    """Prefer an exact query match, reading both possible rules in one round trip."""
    if "?" in path or "#" in path or len(("REDIRECT#" + path).encode()) > 2048:
        return None
    exact = f"{path}?{query}"
    if query and len(("REDIRECT#" + exact).encode()) <= 2048:
        keys = [{"pk": "REDIRECT#" + source, "sk": "META"} for source in (exact, path)]
        items = {item["pk"]: item for item in batch_read_items(keys, consistent_read=False)}
        if item := items.get("REDIRECT#" + exact):
            return Redirect(path=exact, redirect_to=item["redirect_to"])
        item = items.get("REDIRECT#" + path)
    else:
        item = get_dynamodb_item("REDIRECT#" + path, "META")
    return Redirect(path=path, redirect_to=item["redirect_to"]) if item else None


def get_logout_redirect_url(callback_url: str) -> str:
    if is_prod():
        return (
            f"https://{get_cognito_domain()}/logout"
            f"?client_id={get_cognito_client_id()}"
            f"&logout_uri={quote(callback_url, safe='')}"
        )

    return callback_url


def get_auth_return_url(req, value: str | None) -> str:
    from login_flow import return_url
    return return_url(value)


def get_redirect_url(req) -> str:
    return get_auth_return_url(req, req.query_params.get("redirect_url") or req.headers.get("referer"))


def get_user_activities(user: User, year: int | None = None) -> dict[str, Any]:
    now = datetime.now(ACTIVITY_TIMEZONE)
    if year is None:
        # Show the current calendar month plus the preceding 11 months.
        month_index = now.year * 12 + (now.month - 1) - 11
        start_year, start_month = divmod(month_index, 12)
        start = datetime(start_year, start_month + 1, 1, tzinfo=ACTIVITY_TIMEZONE)
        end, calendar_year = now, None
    else:
        if year < 1970 or year > now.year:
            raise ValueError("invalid activity year")
        start, end, calendar_year = datetime(year, 1, 1, tzinfo=ACTIVITY_TIMEZONE), datetime(year + 1, 1, 1,
                                                                                        tzinfo=ACTIVITY_TIMEZONE), year
    first_day = start.date()
    last_day = (end - timedelta(milliseconds=1)).date()
    counts = {}
    cursor = None
    while True:
        page = query_dynamodb_table(
            key_condition_expr=Key('pk').eq(f'USER_ACTIVITY#{user.id}') & Key('sk').between(
                f'DAY#{first_day.isoformat()}', f'DAY#{last_day.isoformat()}'
            ),
            exclusive_start_key=cursor,
            consistent_read=True,
        )
        for item in page.get('Items', []):
            total = sum(activity_counts(item, include_legacy=True).values())
            if total:
                counts[item['sk'].removeprefix('DAY#')] = total
        cursor = page.get('LastEvaluatedKey')
        if not cursor:
            break

    calendar_days = []
    cursor = first_day
    while cursor <= last_day:
        key = cursor.isoformat()
        calendar_days.append({"date": key, "count": counts.get(key, 0)})
        cursor += timedelta(days=1)
    months = []
    for day in calendar_days:
        month_key = day["date"][:7]
        if not months or months[-1]["key"] != month_key:
            month_date = datetime.strptime(month_key, "%Y-%m")
            months.append({"key": month_key, "label": month_date.strftime("%b"), "days": []})
        months[-1]["days"].append(day)
    for month in months:
        first = datetime.strptime(month["key"], "%Y-%m").date()
        leading = (first.weekday() + 1) % 7
        cells = [{"date": None, "count": 0}] * leading + month["days"]
        while len(cells) % 7:
            cells.append({"date": None, "count": 0})
        month["weeks"] = [cells[index:index + 7] for index in range(0, len(cells), 7)]
        month["week_count"] = len(month["weeks"])
        while len(month["weeks"]) < 6:
            month["weeks"].append([{"date": None, "count": 0} for _ in range(7)])
    return {
        "year": calendar_year,
        "current_year": now.year,
        "total": sum(counts.values()),
        "days": counts,
        "calendar_days": calendar_days,
        "months": months
    }


def optional_site_statistics():
    try:
        return get_site_statistics()
    except Exception:
        logger.warning("Optional site statistics unavailable", exc_info=True)
        return None


def get_article_listing(query, cur_user):
    articles = get_articles(query, cur_user, cards_only=True)
    return articles, listing_canonical_order(query, articles)


def listing_canonical_order(query, articles):
    order = canonical_article_order(query, len(articles))
    if order == query.type or not articles[-1].offset:
        return order
    # Topic pages already use lookahead. A plain index cursor can also mean
    # the last item exactly filled a page, so confirm before folding the URL.
    if not query.topics:
        try:
            if not get_articles(replace(query, offset=articles[-1].offset, limit=1), cards_only=True):
                return order
        except Exception:
            logger.warning("Article archive lookahead unavailable", exc_info=True)
    return query.type


def listing_indexing_sample_count(query):
    """Only small display limits need another read to establish the threshold."""
    if query.offset or query.status != ArticleStatus.PUBLISHED or query.limit >= MIN_INDEXABLE_ARTICLES:
        return None
    try:
        return len(get_articles(replace(query, limit=MIN_INDEXABLE_ARTICLES), cards_only=True))
    except Exception:
        logger.warning("Article indexing sample unavailable", exc_info=True)
        return None


def get_topic_index():
    """Group public display names while retaining the original topic keys."""
    entries = []
    cursor = None
    while True:
        page = query_dynamodb_table(
            index_name="TAGS_BY_TYPE_NAME", key_condition_expr=Key("tag_type_pk").eq("POST_TAG"),
            projection_expr="#name, tag_name_sk", projection_names={"#name": "name"},
            exclusive_start_key=cursor, scan_index_forward=True,
        )
        for item in page.get("Items", []):
            slug = item["tag_name_sk"]
            name = (item.get("name") or "").strip() or slug
            entries.append((name, slug))
        cursor = page.get("LastEvaluatedKey")
        if not cursor:
            break

    groups = {}
    for name, slug in sorted(entries, key=lambda entry: (entry[0].casefold(), entry[1])):
        initial = name[0].upper() if name[0].isalpha() else "#"
        groups.setdefault(initial, []).append((name, slug))
    return groups


def get_topics_by_slugs(slugs):
    """Keep missing positions and resolve legacy redirects for filter labels."""
    unique_slugs = dict.fromkeys(slugs)
    keys = [{"pk": "POST_TAG#" + slug, "sk": "META"} for slug in unique_slugs]
    if not keys:
        return []
    rows = {row["pk"]: row for row in batch_read_items(keys, consistent_read=False)}
    topics = {}
    for slug in unique_slugs:
        row = rows.get("POST_TAG#" + slug)
        topics[slug] = topic_from_dynamodb(row) if row and not row.get("redirect_to") else find_topic(slug)
    return [topics[slug] for slug in slugs]


def get_categories_by_slugs(slugs):
    keys = [{"pk": "CATEGORY", "sk": slug} for slug in dict.fromkeys(slugs)]
    if not keys:
        return []
    rows = {row["sk"]: row for row in batch_read_items(keys, consistent_read=False)}
    return [category_from_dynamodb(slug, rows[slug]) for slug in slugs if slug in rows]


def get_related_topics(articles, *, exclude_slug=None):
    counts = Counter(slug for article in articles for slug in set(article.topics) if slug != exclude_slug)
    slugs = sorted(counts, key=lambda slug: (-counts[slug], slug))[:6]
    # Legacy aliases can resolve to the current topic or the same destination.
    return list({topic.slug: topic for topic in get_topics_by_slugs(slugs)
                 if topic and topic.slug != exclude_slug}.values())


def get_related_categories(articles):
    counts = Counter(article.category for article in articles if article.category)
    slugs = sorted(counts, key=lambda slug: (-counts[slug], slug))[:6]
    return get_categories_by_slugs(slugs)


def get_latest_article_comments(limit: int = 3) -> list[ArticleComment]:
    """Read the sparse public discussion feed maintained by the API."""
    if limit <= 0:
        return []
    fields = (
        "id", "user_id", "user_name", "user_avatar_filename", "user_username", "post_id",
        "post_title", "comment_post_slug", "post_user_id", "post_user_slug", "text", "created_at", "updated_at",
    )
    names = {f"#{field}": field for field in fields}
    page = query_dynamodb_table(
        index_name="POST_COMMENTS_BY_CREATED_AT",
        key_condition_expr=Key("post_comment_pk").eq("POST_COMMENT"),
        scan_index_forward=False, limit=limit,
        projection_expr=", ".join(names), projection_names=names,
    )
    return [article_comment_from_dynamodb(item) for item in page.get("Items", [])
            if item.get("post_user_id") and item.get("comment_post_slug")]


def parse_articles_url_slugs_path(slugs_path: str) -> dict:
    data = {}
    slugs = [p for p in slugs_path.split("/") if p]

    if not slugs:
        return {}

    try:
        data["type"] = ArticleQueryType(slugs[0])
        slugs = slugs[1:]
    except ValueError:
        pass

    data["topics"] = slugs

    return data


def get_article_by_slugs(user_slug: str, article_slug: str, cur_user: User = None) -> Article:
    article = find_article_by_slug_follow_redirects(article_slug)
    if article is None:
        raise ArticleNotFoundError(f"Post '{article_slug}' not found")
    if article.user_slug != user_slug:
        raise UserNotFoundError(f"User '{user_slug}' not found")
    if article.status != ArticleStatus.PUBLISHED and (
            not cur_user or not check_authorization(cur_user, Permission.READ_NON_PUBLISHED_ARTICLE, article)):
        raise ArticleNotFoundError(f"Post '{article_slug}' not found")
    if article.slug != article_slug:
        raise ArticleByOldSlugRequestedError(article_slug, article)
    return article


def get_user_by_slug(username: str, cur_user: User = None) -> User:
    user = find_user_by_username_follow_redirects(username)
    if user is None:
        raise UserNotFoundError(f"User '{username}' not found")
    if user.status != UserStatus.ACTIVE:
        if not cur_user:
            raise NotAuthenticatedError()
        verify_authorization(cur_user, Permission.READ_NON_ACTIVE_USER, user)
    if user.username != username:
        raise UserByOldSlugRequestedError(username, user)
    return user


def drop_token_cookie(response):
    response.delete_cookie("token")
    response.delete_cookie("token", domain=get_auth_cookie_domain())


def notify_creator_link_click(owner_id, kind, link_id, article_id, actor_id, req):
    """Deliver an authenticated event to the API; delivery failures preserve navigation."""
    import httpx

    try:
        token = encode_creator_click(owner_id, kind, link_id, article_id, actor_id)
        with httpx.Client(timeout=httpx.Timeout(15, connect=3, write=3, pool=3)) as client:
            response = client.post(get_url(req, 'notify-creator-link-click', absolute=True),
                                   headers={'Authorization': f'Bearer {token}'})
            response.raise_for_status()
    except Exception:
        logger.warning('Creator link click notification failed', exc_info=True)


def redirect_creator_link(user: User, link_id: str, req, cur_user: User | None = None,
                          article: Article | None = None, kind: str = 'support') -> Response:
    try:
        link = get_creator_link(user, kind, link_id, article)
    except ValueError:
        raise HTTPException(status_code=404)
    if req.method != 'POST':
        raise HTTPException(status_code=405, headers={'Allow': 'POST'})
    web_origin = urlparse(get_web_base_url())
    if (req.headers.get('origin') != f'{web_origin.scheme}://{web_origin.netloc}'
            or req.headers.get('sec-fetch-site') == 'cross-site'):
        raise HTTPException(status_code=403, detail='Open this link from its creator or article page')
    headers = {
        'Cache-Control': 'no-store', 'Referrer-Policy': 'strict-origin-when-cross-origin',
        'X-Robots-Tag': 'noindex, nofollow',
    }
    background = None
    prefetch = any('prefetch' in req.headers.get(header, '').lower()
                   for header in ('purpose', 'sec-purpose', 'x-purpose'))
    if prefetch:
        return Response(status_code=204, headers=headers)
    source_url = (get_article_url(req, article, absolute=True) if article is not None
                  else get_user_url(req, user, absolute=True))
    logger.info('Support link clicked', extra={'context': {
        'source': source_url, 'owner_id': user.id, 'link_id': link_id, 'link_name': link.name,
    }})
    if cur_user is None or cur_user.id != user.id:
        background = BackgroundTask(
            notify_creator_link_click, user.id, kind, link_id,
            article.id if article is not None else None, cur_user.id if cur_user is not None else None, req,
        )
    return RedirectResponse(link.url, status_code=303, background=background, headers=headers)
