import os
import re
import uuid
from dataclasses import asdict, replace
from functools import lru_cache
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlencode, urlparse

from activity_service import add_activity_counter
from app_config import (
    get_cloudfront_distribution_id, get_config, get_contact_topic_arn, get_dynamodb_table_name, get_static_base_url,
    get_static_files_dir, get_static_s3_bucket, get_web_base_url, is_prod,
)
from article_dtos import (
    ArticleCommentDTO, ArticleDTO, ArticleImpressionAction, UpdateArticleCommentDTO, UpdateArticleDTO,
    UpdateArticleImpressionDTO, UpdateArticleStatusDTO, UpdateTopicDTO,
)
from basic_dtos import ContactMessageDTO, FileDTO, ImageFileDTO, UNSET
from category_dtos import UpdateCategoryDTO
from cdn_cache_dtos import validate_cache_paths
from category_snapshots import guard_category, queue_category
from comment_snapshots import add_comment_sync, guard_comment_profiles, guard_snapshot, parent_snapshot, refresh_comments
from email_service import send_email
from moderation_email import deliver_local as deliver_local_moderation_email, queue_email as queue_moderation_email
from user_ban_scheduler import arm as arm_user_ban, disarm as disarm_user_ban, expiry_key as user_ban_expiry_key
from profile_sync_service import add_profile_sync, dispatch_profile_sync, dispatch_sync
from engagement_service import add_statistics_update, guard_reaction, write_reaction
from redirect_dtos import UpsertRedirectDTO
from search_engine_submissions import notify_search_engines
from site_statistics import add_site_counts
from topic_compat import TOPICS_STORAGE_FIELD
from shared_utils import (
    Article, Topic, User, find_article, find_article_by_slug_follow_redirects, find_user_by_username_follow_redirects,
    Category, Permission, Redirect, add_dynamodb_update_transact, find_category, get_category,
    add_update_category_published_count_transact, get_articles, get_dynamodb_item,
    logger, get_user, get_article, ArticleNotFoundError, ArticleComment,
    get_url, get_articles_url, get_article_url, get_article_comment_url, get_user_url,
    add_dynamodb_user_update_transact, add_dynamodb_put_transact, add_dynamodb_delete_transact, utc_now,
    DynamoDBTransactionError,
    verify_authorization, ArticlePublishedEvent, ContactMessage, Key, SlugDuplicationError, UserBannedError,
    UserNotFoundError, add_decrease_topics_rating_transact, add_delete_topic_combos_transact,
    add_dynamodb_article_update_transact, add_dynamodb_topic_update_transact, add_increase_topics_rating_transact,
    add_put_topic_combos_transact, article_comment_from_dynamodb, article_from_dynamodb,
    build_dynamodb_update_item_params, category_from_dynamodb, compute_rating_sk, dynamodb_transact_write,
    find_article_impression, find_user, find_user_impression, get_dynamodb_table, get_html_content,
    get_text_diff_percentage, query_dynamodb_table, sanitize_forbidden_html, sanitize_topics,
    topic_subscription_from_dynamodb, topic_subscription_key,
)
from query_dtos import ArticleQueryDTO, ArticleQueryType, ArticleStatus, UserStatus
from topic_subscription_dtos import TopicSubscription, TopicSubscriptionDTO
from user_dtos import (
    BAN_DURATIONS_MS, UpdateUserDTO, UpdateUserImpressionDTO, UpdateUserStatusDTO,
    UserImpressionAction,
)
from validation import normalize_slug, validate_catalog_text, validate_category_slug, validate_catalog_description
from web import HTTPException, RequestValidationError


class ArticleHrefExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name == "href" and value is not None:
                self.hrefs.append(value)


class ArticleImageSourceExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "img":
            return
        for name, value in attrs:
            if name.lower() == "src" and value is not None:
                self.sources.append(value)
                return


def upsert_redirect(dto: UpsertRedirectDTO, cur_user: User) -> Redirect:
    verify_authorization(cur_user, Permission.UPSERT_REDIRECT)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    get_dynamodb_table().put_item(Item={
        "pk": f"REDIRECT#{dto.path}",
        "sk": "META",
        "redirect_to": dto.redirect_to,
    })
    return Redirect(path=dto.path, redirect_to=dto.redirect_to)


def _get_internal_article_link(href: str) -> tuple[str, str | None, str] | None:
    """Return the lookup type, optional username, and article identifier for an internal article URL."""
    parsed = urlparse(href)
    if parsed.netloc:
        site = urlparse(get_web_base_url())
        if not site.netloc or parsed.netloc.lower() != site.netloc.lower():
            return None
    elif parsed.scheme:
        return None

    path = unquote(parsed.path).rstrip("/")
    parts = path.split("/")
    if len(parts) != 3 or parts[0]:
        return None

    user_slug, article_identifier = parts[1:]
    if user_slug == "articles":
        return "id", None, article_identifier
    if user_slug.startswith("@"):
        user_slug = user_slug[1:]
    if not user_slug or not article_identifier:
        return None
    return "slug", user_slug, article_identifier


def _internal_article_link_exists(link: tuple[str, str | None, str]) -> bool:
    lookup_type, user_slug, article_identifier = link
    if lookup_type == "id":
        return find_article(article_identifier) is not None

    article = find_article_by_slug_follow_redirects(article_identifier)
    user = find_user_by_username_follow_redirects(user_slug)
    return article is not None and user is not None and article.owner_id == user.id


def _normalize_href_for_duplicates(href: str) -> str:
    """Make absolute and root-relative same-site URLs comparable."""
    parsed = urlparse(href)
    if parsed.netloc:
        site = urlparse(get_web_base_url())
        if not site.netloc or parsed.netloc.lower() != site.netloc.lower():
            return href
    elif parsed.scheme or not parsed.path.startswith("/"):
        return href

    path = unquote(parsed.path).rstrip("/") or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    fragment = f"#{parsed.fragment}" if parsed.fragment else ""
    return f"{path}{query}{fragment}"


def validate_article_content_links(content: str) -> None:
    parser = ArticleHrefExtractor()
    parser.feed(content)
    parser.close()

    seen = set()
    duplicate_hrefs = []
    for href in parser.hrefs:
        normalized_href = _normalize_href_for_duplicates(href)
        if normalized_href in seen and href not in duplicate_hrefs:
            duplicate_hrefs.append(href)
        seen.add(normalized_href)

    missing_hrefs = []
    checked_internal_links = set()
    for href in parser.hrefs:
        link = _get_internal_article_link(href)
        if link is None or link in checked_internal_links:
            continue
        checked_internal_links.add(link)
        if not _internal_article_link_exists(link):
            missing_hrefs.append(href)

    errors = []
    if duplicate_hrefs:
        errors.append(f"duplicate links: {', '.join(duplicate_hrefs)}")
    if missing_hrefs:
        errors.append(f"non-existent internal links: {', '.join(missing_hrefs)}")
    if errors:
        raise RequestValidationError({"content": "; ".join(errors)})


def get_all_article_hrefs(cur_user: User | None = None) -> dict[str, list[str]]:
    query = ArticleQueryDTO()
    result = {}

    while articles := get_articles(query, cur_user):
        for article in articles:
            parser = ArticleHrefExtractor()
            parser.feed(article.content)
            parser.close()
            result[article.id] = parser.hrefs

        offset = articles[-1].offset
        if not offset:
            break

        query = replace(query, offset=offset)

    return result


def get_all_articles(cur_user: User = None) -> list[Article]:
    query = ArticleQueryDTO()
    result = []

    while True:
        articles = get_articles(query, cur_user, cards_only=True)

        if not articles:
            break

        result += articles

        offset = articles[-1].offset
        if not offset:
            break

        query = replace(query, offset=offset)

    return result


def drop_cdn_cache(user: User, paths: list[str]) -> tuple[bool, int]:
    verify_authorization(user, Permission.DROP_CDN_CACHE)
    res = _drop_cdn_cache(paths)
    return res.get("success"), res.get("items_count")


def _drop_cdn_cache(paths: list[str]) -> dict[str, Any]:
    paths = validate_cache_paths(paths)
    if not is_prod():
        return {
            "success": True,
            "invalidation_id": "",
            "status": "InProgress",
            "items_count": len(paths),
        }

    client = _get_cf_client()
    distribution_id = get_cloudfront_distribution_id()
    response = client.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {
                "Quantity": len(paths),
                "Items": paths,
            },
            "CallerReference": str(uuid.uuid4()),
        },
    )

    metadata = response.get("ResponseMetadata", {})
    invalidation = response.get("Invalidation", {})

    return {
        "success": metadata.get("HTTPStatusCode") == 201,
        "invalidation_id": invalidation.get("Id"),
        "status": invalidation.get("Status"),
        "items_count": len(paths),
    }


def safe_execute(label: str, func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Exception as e:
        logger.warning(f"{label} failed: {e}")
        return None


def _notify_article_search_engines(req, article: Article) -> None:
    if not is_prod():
        return
    # URL construction belongs inside the best-effort callback too. Local
    # fixture generation has no HTTP request and does not submit public URLs.
    notify_search_engines(get_article_url(req, article, absolute=True))


def create_topic_subscription(dto: TopicSubscriptionDTO, user: User, *, req=None, completion_writes=()) -> TopicSubscription:
    topic_subscription_id, now, key = str(uuid.uuid4()), utc_now(), topic_subscription_key(dto.topics)
    transacts = list(completion_writes)
    add_dynamodb_put_transact(transacts, (f"USER#{user.id}", f"ARTICLE_TAG_SUBSCRIPTION#{topic_subscription_id}"),
                              {"article_tag_subscription_id": topic_subscription_id, "user_id": user.id,
                               "topics": dto.topics, "article_tag_subscription_key": key, "created_at": now})
    add_dynamodb_put_transact(transacts, (f"ARTICLE_TAG_SUBSCRIBERS#{key}", f"USER#{user.id}"),
                              {"user_id": user.id, "article_tag_subscription_id": topic_subscription_id,
                               "article_tag_subscription_key": key, "created_at": now}, new_pk_only=True)
    add_dynamodb_user_update_transact(transacts, user, deltas={"article_tag_subscriptions_count": 1})
    if completion_writes:
        actor_update = next(write['Update'] for write in transacts if write.get('Update', {}).get('Key') ==
                            {'pk': f'USER#{user.id}', 'sk': 'META'})
        actor_update['ConditionExpression'] += ' AND #actor_status = :actor_active'
        actor_update.setdefault('ExpressionAttributeNames', {})['#actor_status'] = 'status'
        actor_update.setdefault('ExpressionAttributeValues', {})[':actor_active'] = 'active'
    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as exc:
        if exc.is_conditional():
            raise SlugDuplicationError("Topic subscription already exists", "topics")
        raise
    context = get_articles_url(req, topics=dto.topics, absolute=True) if req is not None else {
        "topic_subscription_id": topic_subscription_id, "user_id": user.id,
    }
    logger.info("New topic subscription created", extra={"context": context})
    return TopicSubscription(topic_subscription_id, user.id, dto.topics, now)


def delete_topic_subscription(topic_subscription_id: str, user: User) -> TopicSubscription:
    item = get_dynamodb_item(f"USER#{user.id}", f"ARTICLE_TAG_SUBSCRIPTION#{topic_subscription_id}")
    if not item:
        raise UserNotFoundError("Topic subscription not found")
    subscription = topic_subscription_from_dynamodb(item)
    key = item.get("tag_subscription_key") or item["article_tag_subscription_key"]
    transacts = []
    add_dynamodb_delete_transact(
        transacts, (f"USER#{user.id}", f"ARTICLE_TAG_SUBSCRIPTION#{topic_subscription_id}")
    )
    add_dynamodb_delete_transact(
        transacts, (f"ARTICLE_TAG_SUBSCRIBERS#{key}", f"USER#{user.id}")
    )
    add_dynamodb_user_update_transact(
        transacts, user, deltas={"article_tag_subscriptions_count": -1}
    )
    dynamodb_transact_write(transacts)
    return subscription


def _guard_image_reference(update: dict, expected_image: str | None) -> None:
    update["ExpressionAttributeNames"]["#old_image"] = "image_filename"
    if expected_image is None:
        update["ConditionExpression"] = (
            "attribute_exists(pk) AND (attribute_not_exists(#old_image) OR attribute_type(#old_image, :null_type))"
        )
        update["ExpressionAttributeValues"][":null_type"] = "NULL"
    else:
        update["ConditionExpression"] = "attribute_exists(pk) AND #old_image = :old_image"
        update["ExpressionAttributeValues"][":old_image"] = expected_image


def update_topic(topic: Topic, update_topic_dto: UpdateTopicDTO, cur_user: User,
                 req, *, expected_image: str | None | object = UNSET,
                 expected_resources: list[dict] | object = UNSET) -> None:
    verify_authorization(cur_user, Permission.UPDATE_TOPIC, topic)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    changes = update_topic_dto.get_changes(topic)
    if not changes:
        return

    image_action = changes.pop("image_action", "keep")

    if image_action == "delete":
        changes["image_filename"] = None
    elif image_action == "keep":
        changes.pop("image_filename", None)

    if not changes:
        return

    old_image = topic.image_filename
    transacts = []
    add_dynamodb_topic_update_transact(transacts, topic, changes)
    update = transacts[0]["Update"]
    if expected_image is not UNSET:
        _guard_image_reference(update, expected_image)
    if expected_resources is not UNSET:
        update["ExpressionAttributeNames"]["#old_resources"] = "resources"
        update["ExpressionAttributeValues"][":old_resources"] = expected_resources
        previous = update.get("ConditionExpression", "attribute_exists(pk)")
        resources_guard = "#old_resources = :old_resources"
        if not expected_resources:
            resources_guard += " OR attribute_not_exists(#old_resources)"
        update["ConditionExpression"] = f"({previous}) AND ({resources_guard})"
    dynamodb_transact_write(transacts)

    for field, value in changes.items():
        if hasattr(topic, field):
            setattr(topic, field, value)

    if old_image and image_action in {"delete", "replace"}:
        drop_public_file(old_image)


def update_category(category: Category, dto: UpdateCategoryDTO, cur_user: User, *,
                    preserve_previous_image: bool = False,
                    expected_image: str | None | object = UNSET) -> None:
    verify_authorization(cur_user, Permission.UPDATE_CATEGORY)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    changes = dto.get_changes(category)
    image_action = changes.pop("image_action", "keep")
    if image_action == "delete":
        changes["image_filename"] = None
    elif image_action == "keep":
        changes.pop("image_filename", None)
    if not changes:
        return

    renamed = "name" in changes
    old_image = category.image_filename
    if expected_image is UNSET:
        now = utc_now()
        existing = get_dynamodb_item("CATEGORY", category.slug)
        changes = {
            "category_slug": category.slug,
            **({"name": category.name} if not existing or "name" not in existing else {}),
            "description": category.description,
            "created_at": (existing or {}).get("created_at", now),
            **({"published_articles_count": category.published_articles_count} if not existing else {}),
            **changes,
        }
    transacts = []
    add_dynamodb_update_transact(transacts, ("CATEGORY", category.slug), changes)
    if renamed:
        queue_category(transacts, category.slug)
    if expected_image is not UNSET:
        _guard_image_reference(transacts[0]["Update"], expected_image)
    dynamodb_transact_write(transacts)
    for key, value in changes.items():
        if hasattr(category, key):
            setattr(category, key, value)
    if renamed:
        safe_execute("Category label refresh", dispatch_sync,
                     {"task": "sync-category", "payload": {"slug": category.slug}})
    if old_image and image_action in {"delete", "replace"} and not preserve_previous_image:
        drop_public_file(old_image)


def create_category(slug: str, name: str, description: str, cur_user: User, *,
                    req=None, meta_description: str = "") -> Category:
    verify_authorization(cur_user, Permission.UPDATE_CATEGORY)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    slug = validate_category_slug(slug)
    name = validate_catalog_text(name).strip()
    description = validate_catalog_description(description)
    meta_description = validate_catalog_description(meta_description)
    if not 2 <= len(name) <= 80:
        raise ValueError("name must contain between 2 and 80 characters")

    existing = find_category(slug)
    if existing:
        return existing

    return _insert_category(slug, {
        "name": name, "description": description, "meta_description": meta_description,
    }, cur_user, req)


def _insert_category(slug, fields, cur_user, req):
    values = {
        **fields, "category_slug": slug, "published_articles_count": 0, "created_at": utc_now(),
    }
    transacts = []
    add_dynamodb_put_transact(transacts, ("CATEGORY", slug), values, new_pk_only=True)
    add_site_counts(transacts, categories_count=1)
    dynamodb_transact_write(transacts)
    context = get_articles_url(req, category=slug, absolute=True) if req is not None else {
        "category_slug": slug, "user_id": cur_user.id,
    }
    logger.info("New category created", extra={"context": context})
    return category_from_dynamodb(slug, {**values, "pk": "CATEGORY", "sk": slug})


def create_catalog_guide(dto: UpdateTopicDTO | UpdateCategoryDTO, cur_user: User, req) -> str:
    topic = isinstance(dto, UpdateTopicDTO)
    if topic:
        verify_authorization(cur_user, Permission.READ_TOPIC)
    verify_authorization(cur_user, Permission.UPDATE_TOPIC if topic else Permission.UPDATE_CATEGORY)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    fields = dto.get_changes()
    if "name" not in fields:
        raise RequestValidationError({"name": "Name is required."})
    slug = normalize_slug(fields["name"])
    if topic:
        if not 2 <= len(slug) <= 40 or slug in (ArticleQueryType.LATEST, ArticleQueryType.POPULAR):
            raise RequestValidationError({"name": "Choose a topic name with a usable, non-reserved URL."})
    else:
        try:
            validate_category_slug(slug)
        except ValueError:
            raise RequestValidationError({"name": "Use English letters or digits for the category URL."}) from None

    if fields.pop("image_action", "keep") == "replace":
        filename = fields.get("image_filename")
        if (not isinstance(filename, str) or not re.fullmatch(r"[a-f0-9-]+(?:_\d+x\d+)?\.[a-z]+", filename, re.I)
                or filename.rsplit(".", 1)[1].lower() not in ImageFileDTO.ALLOWED_IMAGE_EXTENSIONS):
            raise RequestValidationError({"image_file": "Upload a valid cover image."})
        _require_uploaded_cover(filename, "topic" if topic else "category")
    else:
        fields.pop("image_filename", None)

    try:
        if topic:
            _insert_topic(slug, fields, req)
        else:
            _insert_category(slug, fields, cur_user, req)
    except DynamoDBTransactionError as exc:
        reasons = getattr(exc.__context__, "response", {}).get("CancellationReasons", [])
        if exc.is_conditional() or any(item.get("Code") == "ConditionalCheckFailed" for item in reasons):
            raise RequestValidationError({"name": "This URL is already in use. Choose another name."}) from exc
        raise
    return slug


def _insert_topic(slug, fields, req):
    now = utc_now()
    transacts = [{"ConditionCheck": {
        "TableName": get_dynamodb_table_name(),
        "Key": {"pk": f"POST_TAG_REDIRECT#{slug}", "sk": "META"},
        "ConditionExpression": "attribute_not_exists(pk)",
    }}]
    add_dynamodb_put_transact(transacts, (f"POST_TAG#{slug}", "META"), {
        **fields, "tag_name_sk": slug, "tag_type_pk": "POST_TAG",
        "rating_sk": compute_rating_sk(0, now), "posts_count": 0, "created_at": now, "updated_at": now,
    }, new_pk_only=True)
    add_site_counts(transacts, topics_count=1)
    dynamodb_transact_write(transacts)
    logger.info("New topic created", extra={"context": get_url(req, "topic", True, slug=slug)})


def save_public_file(file_dto: FileDTO, filename: str = None) -> str:
    if not filename:
        file_ext = file_dto.extension
        filename = str(uuid.uuid4())
        if isinstance(file_dto, ImageFileDTO):
            try:
                width, height = get_image_dimensions(file_dto.content)
                filename += f"_{width}x{height}"
            except ValueError:
                pass
        filename += f".{file_ext}"

    if not is_prod():
        filepath = os.path.join(get_static_files_dir(), filename)
        with open(filepath, "wb") as f:
            f.write(file_dto.content)
        return filename
    from io import BytesIO
    stream = BytesIO(file_dto.content)
    stream.seek(0)

    import mimetypes
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    get_s3_client().upload_fileobj(
        stream,
        get_static_s3_bucket(),
        filename,
        ExtraArgs={
            "ContentType": content_type,
            "ContentDisposition": "inline",
        },
    )
    return filename


def resize_public_image(file_dto: ImageFileDTO, max_width: int = 1200) -> ImageFileDTO:
    width, height = get_image_dimensions(file_dto.content)
    if width <= max_width:
        return file_dto

    from io import BytesIO

    from PIL import Image

    target_height = max(1, round(height * max_width / width))
    output = BytesIO()
    with Image.open(BytesIO(file_dto.content)) as image:
        resized = image.resize((max_width, target_height), Image.Resampling.LANCZOS)
        resized.save(output, format=image.format)

    return replace(file_dto, content=output.getvalue())


def drop_public_file(filename: str) -> None:
    if not is_prod():
        return

    get_s3_client().delete_object(Bucket=get_static_s3_bucket(), Key=filename)


def _check_topic_details(details, topics, generation, actor):
    verify_authorization(actor, Permission.UPDATE_TOPIC)
    if not generation or not details.keys() <= set(topics):
        raise HTTPException(422, "Provide details only for topics on this generated article")
    for record in details.values():
        _require_uploaded_cover(record["image_filename"])


def _require_uploaded_cover(filename, kind="topic"):
    if is_prod():
        from botocore.exceptions import ClientError

        try:
            get_s3_client().head_object(Bucket=get_static_s3_bucket(), Key=filename)
        except ClientError as error:
            if error.response["Error"]["Code"] not in {"404", "NoSuchKey", "NotFound"}:
                raise
            raise HTTPException(422, f"Upload the {kind} cover before saving") from None
    elif not os.path.isfile(os.path.join(get_static_files_dir(), filename)):
        raise HTTPException(422, f"Upload the {kind} cover before saving")


def create_article(article_dto: ArticleDTO, cur_user: User) -> Article:
    verify_authorization(cur_user, Permission.CREATE_ARTICLE)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    now = utc_now()
    status = ArticleStatus.UNPUBLISHED
    article_id = str(uuid.uuid4())
    title = article_dto.title
    content = sanitize_forbidden_html(article_dto.content)
    category = article_dto.category
    category_record = get_category(category)
    validate_article_content_links(content)
    preview = find_preview(content)
    image_filename = find_static_image_filename(content)
    topics = sanitize_topics(article_dto.topics)
    slug = normalize_slug(title)

    transacts = []

    _validate_article_support(article_dto.support_providers, cur_user)
    _validate_article_wallets(article_dto.support_wallets, cur_user)
    article_item = {
        "id": article_id,
        "title": title,
        "post_slug": slug,
        "user_id": cur_user.id,
        "user_name": cur_user.name,
        "content": content,
        "category": category,
        "category_name": category_record.name,
        "topics": topics,
        "rating_sk": compute_rating_sk(0, now),
        "status": status,
        "created_at": now,
        "post_status_pk": f"POST#{status}",
        "post_user_status_pk": f"POST#{cur_user.id}#{status}",
        "post_category_status_pk": f"POST#{category}#{status}",
        "support_providers": article_dto.support_providers,
        "support_wallets": article_dto.support_wallets,
    }
    if article_dto.topic_details:
        _check_topic_details(article_dto.topic_details, topics, article_dto.generation, cur_user)
        article_item["topic_details"] = article_dto.topic_details
    if article_dto.source is not None:
        article_item["source"] = article_dto.source
    if article_dto.generation is not None:
        article_item["generation"] = article_dto.generation
    if preview:
        article_item["preview"] = preview
    if image_filename:
        article_item["image_filename"] = image_filename
    if cur_user.username:
        article_item["user_slug"] = cur_user.username
    add_dynamodb_put_transact(transacts, (f"POST#{article_id}", "META"), article_item, new_pk_only=True)
    stored_article = transacts[-1]["Put"]["Item"]
    guard_category(transacts, category, category_record.name)

    add_activity_counter(transacts, cur_user.id, "article.created", now)
    add_dynamodb_user_update_transact(transacts, cur_user, deltas={
        "unpublished_posts_count": 1,
    })
    # todo: should be unique in combination with username (cur_user, post)
    add_dynamodb_put_transact(transacts, (f"POST_SLUG#{slug}", "META"), {"post_id": article_id}, new_pk_only=True)

    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as e:
        if e.is_conditional():
            current = find_category(category, consistent_read=True)
            if not current or current.name != category_record.name:
                raise HTTPException(409, "The category changed. Refresh before saving.") from None
            raise SlugDuplicationError(field="title")
        raise

    return article_from_dynamodb(stored_article)


def update_article(article: Article, update_article_dto: UpdateArticleDTO, cur_user: User, req, *,
                   fill_missing_cover: bool = False) -> None:
    verify_authorization(cur_user, Permission.UPDATE_ARTICLE, article)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    changes = update_article_dto.get_changes(article)
    if not changes:
        return
    if fill_missing_cover and set(changes) != {"content"}:
        raise ValueError("Cover backfill can only update the article body")

    if "support_wallets" in changes:
        _validate_article_wallets(changes["support_wallets"], get_user(article.owner_id))
    if "support_providers" in changes:
        _validate_article_support(changes["support_providers"], get_user(article.owner_id))

    if "category" in changes:
        changes["category_name"] = get_category(changes["category"]).name

    if "content" in changes:
        changes["content"] = sanitize_forbidden_html(changes["content"])
    if fill_missing_cover:
        # Keep existing article HTML, including legacy links, byte-for-byte.
        image_markup, separator, original_body = changes["content"].partition("\n")
        if (not separator or original_body != article.content
                or not re.fullmatch(r'<img src="/[a-zA-Z0-9_.-]+" alt="[^"<>]*">', image_markup)):
            raise ValueError("Cover backfill must prepend one static image to the unchanged article body")
    else:
        validate_article_content_links(changes.get("content", article.content))
    if "topics" in changes:
        changes["topics"] = sanitize_topics(changes["topics"])
    if "topic_details" in changes:
        _check_topic_details(changes["topic_details"], changes.get("topics", article.topics),
                             changes.get("generation", article.generation), cur_user)
    elif article.topic_details and changes.get("generation", UNSET) is None:
        changes["topic_details"] = {}
    elif article.topic_details and "topics" in changes:
        changes["topic_details"] = {k: v for k, v in article.topic_details.items() if k in changes["topics"]}
    old_status = article.status
    published_already = old_status == ArticleStatus.PUBLISHED
    now = utc_now()

    transacts = []

    old_title = article.title
    if "title" in changes:
        new_title = changes["title"]
        if published_already and get_text_diff_percentage(old_title, new_title) > 10:
            changes["status"] = ArticleStatus.UNPUBLISHED
        old_slug = article.slug
        slug = normalize_slug(new_title)
        if old_slug != slug:
            changes["post_slug"] = slug
            # Create redirect item so old slug resolves
            redirect_item = {
                "post_slug": old_slug,
                "redirect_to": slug,
                "created_at": now
            }
            add_dynamodb_put_transact(transacts, (f"POST_REDIRECT#{old_slug}", "META"), redirect_item, new_pk_only=True)
            # Create new slug lock
            add_dynamodb_put_transact(transacts, (f"POST_SLUG#{slug}", "META"), {"post_id": article.id},
                                      new_pk_only=True)

    old_content = article.content
    if "content" in changes:
        content = changes["content"]
        if published_already and not fill_missing_cover and get_text_diff_percentage(old_content, content) > 10:
            changes["status"] = ArticleStatus.UNPUBLISHED
        changes["preview"] = find_preview(content)
        changes["image_filename"] = find_static_image_filename(content)

    category_changed = "category" in changes and changes["category"] != article.category
    if published_already and category_changed:
        changes["status"] = ArticleStatus.UNPUBLISHED

    old_topics = list(article.topics)
    topics_changed = False
    if "topics" in changes:
        topics_changed = sorted(changes["topics"]) != sorted(old_topics)
        if published_already and topics_changed:
            changes["status"] = ArticleStatus.UNPUBLISHED

    if published_already and changes.get("status") == ArticleStatus.UNPUBLISHED:
        add_decrease_topics_rating_transact(transacts, old_topics, now)
        add_delete_topic_combos_transact(transacts, article)
    elif topics_changed:
        add_delete_topic_combos_transact(transacts, article)

    article_owner = get_user(article.owner_id)
    if article.user_name != article_owner.name:
        changes["user_name"] = article_owner.name
    if article.user_slug != article_owner.username:
        changes["user_slug"] = article_owner.username

    article_owner_deltas = {}

    status = changes.get("status", article.status)
    status_changed = status != old_status
    if fill_missing_cover:
        if article.image_filename or status_changed or not changes.get("image_filename"):
            raise ValueError("Cover backfill requires a missing cover and must preserve article status")
        changes.pop("preview", None)
    if status_changed:
        # Update post lists
        changes["post_status_pk"] = f"POST#{status}"
        changes["post_user_status_pk"] = f"POST#{article.user_id}#{status}"

        # User post counters
        article_owner_deltas[f"{old_status}_posts_count"] = -1
        article_owner_deltas[f"{status}_posts_count"] = 1
    if status_changed or "category" in changes:
        changes["post_category_status_pk"] = f"POST#{changes.get('category', article.category)}#{status}"

    crossed_published_boundary = (old_status == ArticleStatus.PUBLISHED) != (status == ArticleStatus.PUBLISHED)
    if crossed_published_boundary:
        add_update_category_published_count_transact(
            transacts, article.category, 1 if status == ArticleStatus.PUBLISHED else -1, now
        )

    add_dynamodb_user_update_transact(transacts, article_owner, deltas=article_owner_deltas)
    article_update_index = len(transacts)
    old_details = article.topic_details
    add_dynamodb_article_update_transact(transacts, article, changes)
    if "topic_details" in changes:
        update = transacts[article_update_index]["Update"]
        guard = update.get("ConditionExpression", "attribute_exists(pk)")
        update["ExpressionAttributeNames"].update({"#draft_topics": TOPICS_STORAGE_FIELD, "#draft_status": "status"})
        update["ExpressionAttributeValues"].update({
            ":draft_topics": old_topics, ":draft_status": old_status, ":draft_details": old_details,
        })
        details_guard = "topic_details = :draft_details"
        if not old_details:
            details_guard = f"(attribute_not_exists(topic_details) OR {details_guard})"
        update["ConditionExpression"] = (
            f"{guard} AND #draft_topics = :draft_topics AND #draft_status = :draft_status AND {details_guard}"
        )
    if fill_missing_cover:
        update = transacts[article_update_index]["Update"]
        _guard_image_reference(update, None)
        update["ExpressionAttributeNames"].update({"#cover_content": "content", "#cover_status": "status"})
        update["ExpressionAttributeValues"].update({":cover_content": old_content, ":cover_status": old_status})
        update["ConditionExpression"] += " AND #cover_content = :cover_content AND #cover_status = :cover_status"

    if cur_user.id != article_owner.id:
        add_dynamodb_user_update_transact(transacts, cur_user)

    if "category_name" in changes:
        guard_category(transacts, changes["category"], changes["category_name"])
    sync_comments = False
    if crossed_published_boundary or {"title", "post_slug", "user_slug"} & changes.keys():
        sync_comments = add_comment_sync(transacts, article, hide=crossed_published_boundary and published_already)
    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as e:
        if not fill_missing_cover and e.is_conditional():
            if "post_slug" in changes and get_dynamodb_item(
                    f"POST_SLUG#{changes['post_slug']}", "META", consistent_read=True):
                raise SlugDuplicationError(field="title") from None
            raise HTTPException(409, "The article changed. Refresh before saving.") from None
        raise

    for k, v in changes.items():
        if k == "post_slug":
            k = "slug"
        if hasattr(article, k):
            setattr(article, k, v)

    if sync_comments:
        safe_execute("Discussion refresh", refresh_comments, article.id)
    if article.status == ArticleStatus.PUBLISHED and not fill_missing_cover:
        safe_execute(
            "Search engine notification",
            _notify_article_search_engines,
            req,
            article,
        )


def create_article_comment(article: Article, article_comment_dto: ArticleCommentDTO, cur_user: User,
                           req) -> ArticleComment:
    verify_authorization(cur_user, Permission.CREATE_ARTICLE_COMMENT)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    now = utc_now()
    comment_id = f"{now}#{str(uuid.uuid4())}"

    transacts = []

    article_owner = cur_user if article.owner_id == cur_user.id else get_user(article.owner_id)
    article_comment_item = {
        "id": comment_id,

        "user_id": cur_user.id,
        "user_name": cur_user.name,
        "user_avatar_filename": cur_user.avatar_filename,
        "user_username": cur_user.username,

        "post_id": article.id,
        **{key: value for key, value in parent_snapshot(
            article.owner_id, article_owner.username, article.title, article.slug, article.status,
        ).items() if value is not None},
        "post_comment_user_pk": f"USER#{cur_user.id}",

        "text": article_comment_dto.text,
        "created_at": now,
    }

    parent_key = None
    parent_author_id = None
    if article_comment_dto.reply_to_id:
        parent_key = (f"POST#{article.id}", f"COMMENT#{article_comment_dto.reply_to_id}")
        parent = get_dynamodb_item(*parent_key, consistent_read=True)
        if not parent:
            raise HTTPException(404, {"field": "reply_to_id", "message": "The original comment is unavailable."})
        parent_author_id = parent["user_id"]
        article_comment_item["reply_to_id"] = article_comment_dto.reply_to_id
        transacts.append({"ConditionCheck": {
            "TableName": get_dynamodb_table_name(),
            "Key": dict(zip(("pk", "sk"), parent_key)),
            "ConditionExpression": "attribute_exists(pk)",
        }})

    add_dynamodb_put_transact(transacts, (f"POST#{article.id}", f"COMMENT#{comment_id}"), article_comment_item)
    add_dynamodb_article_update_transact(transacts, article, deltas={"comments_count": 1})
    source = {"user_id": article.owner_id, "status": article.status, "title": article.title, "post_slug": article.slug}
    guard_snapshot(transacts[-1]["Update"], source, source.keys())
    add_activity_counter(transacts, cur_user.id, "comment.created", now)
    add_dynamodb_user_update_transact(transacts, cur_user, deltas={
        "post_comments_count": 1,
    })

    statistics = {cur_user.id: {'article_comments_given_count': 1}}
    statistics.setdefault(article.owner_id, {})['article_comments_received_count'] = 1
    for user_id, deltas in statistics.items():
        add_statistics_update(transacts, user_id, deltas, baselines={
            'article_comments_given_count': cur_user.article_comments_count,
        } if user_id == cur_user.id else None)

    if cur_user.id != article.owner_id:
        add_dynamodb_user_update_transact(transacts, article_owner)
    guard_comment_profiles(transacts, article_owner, cur_user)

    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as e:
        if e.is_conditional():
            if parent_key and not get_dynamodb_item(*parent_key, consistent_read=True):
                raise HTTPException(404, {"field": "reply_to_id", "message": "The original comment is unavailable."}) from None
            raise HTTPException(409, "The article or profile changed. Refresh before commenting.") from None
        raise

    comment = article_comment_from_dynamodb(article_comment_item)
    if comment.reply_to_id:
        comment_url = get_article_comment_url(req, article, comment, focus=True, absolute=True)
    else:
        comment_url = get_article_url(req, article, absolute=True) + '#comment-' + comment.id.replace('#', '-')
    context = comment_url if req is not None else {'article_id': article.id, 'comment_id': comment_id}
    logger.info("New comment added", extra={"context": context})
    if cur_user.id != article.owner_id and article.owner_id != parent_author_id:
        safe_execute('Article comment email', _send_account_notification,
                     article_owner, 'notify_article_comments', 'New comment on your article',
                     f'{cur_user.name} commented on your article “{article.title}”.', article, req,
                     detail=comment.text,
                     target_url=comment_url)
    if parent_author_id and parent_author_id != cur_user.id:
        def notify_parent_author():
            parent_author = get_user(parent_author_id)
            _send_account_notification(
                parent_author, 'notify_article_comments', 'New reply to your comment',
                f'{cur_user.name} replied to your comment on “{article.title}”.', article, req,
                detail=comment.text, event_id=comment.id, actor_id=cur_user.id,
                target_url=get_article_comment_url(req, article, comment, focus=True, absolute=True),
            )

        safe_execute('Article comment reply notification', notify_parent_author)
    return comment


def update_article_comment(article: Article, article_comment: ArticleComment,
                           update_article_comment_dto: UpdateArticleCommentDTO,
                           cur_user: User, req) -> None:
    verify_authorization(cur_user, Permission.UPDATE_ARTICLE_COMMENT, article_comment)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    changes = update_article_comment_dto.get_changes(article_comment)
    if not changes:
        return

    transacts = []

    add_dynamodb_update_transact(transacts, (f"POST#{article.id}", f"COMMENT#{article_comment.id}"), changes)

    add_dynamodb_user_update_transact(transacts, cur_user)

    if cur_user.id != article.owner_id:
        article_owner = get_user(article.owner_id)
        add_dynamodb_user_update_transact(transacts, article_owner)

    dynamodb_transact_write(transacts)

    for k, v in changes.items():
        if hasattr(article_comment, k):
            setattr(article_comment, k, v)


def update_dynamodb_item(
        key: tuple[str, str],
        changes: dict[str, Any] | None = None,
        deltas: dict[str, Any] | None = None,
        add_updated_at: bool = True
) -> None:
    param_dict = dict(locals())
    update_item_params = build_dynamodb_update_item_params(**param_dict)
    if key[0].startswith("USER#") and key[1] == "META":
        update_item_params["Update"]["ConditionExpression"] = 'attribute_exists(pk) AND attribute_not_exists(deletion_id)'
    get_dynamodb_table().update_item(**update_item_params["Update"])


def update_user(user: User, update_user_dto: UpdateUserDTO, cur_user: User, req) -> None:
    verify_authorization(cur_user, Permission.UPDATE_USER, user)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    changes = update_user_dto.get_changes(user)
    from integration_profiles import VISIBILITY_FIELDS
    if cur_user.id != user.id and any(getattr(update_user_dto, name) is not UNSET for name in VISIBILITY_FIELDS):
        raise HTTPException(403, 'Only the account owner can manage public integration links')
    link_changes = {name: changes.pop(name) for name in ("support_links",) if name in changes}
    if link_changes:
        changes.update({name: [asdict(link) for link in links] for name, links in link_changes.items()})
    if not changes:
        safe_execute("Profile sync", dispatch_profile_sync, user.id)
        return

    now = utc_now()

    if "website" in changes and changes["website"]:
        website = str(changes["website"]).rstrip("/")
        if website == user.website:
            changes.pop("website")
        else:
            changes["website"] = website

    transacts = []
    from integration_visibility import prepare_visibility_changes
    prepare_visibility_changes(user, changes, transacts)

    avatar_action = changes.pop("avatar_action", "keep")

    if avatar_action == "delete":
        changes["avatar_filename"] = None
    elif avatar_action == "keep":
        changes.pop("avatar_filename", None)

    if not changes:
        safe_execute("Profile sync", dispatch_profile_sync, user.id)
        return

    old_avatar = user.avatar_filename
    if "username" in changes:
        old_slug = user.username
        slug = changes["username"]

        if old_slug and slug:
            redirect_item = {
                "username": old_slug,
                "redirect_to": slug,
                "created_at": now
            }
            add_dynamodb_put_transact(transacts, (f"USER_REDIRECT#{old_slug}", "META"), redirect_item, new_pk_only=True)

        if slug:
            add_dynamodb_put_transact(transacts, (f"USER_SLUG#{slug}", "META"), {"user_id": user.id}, new_pk_only=True)
        elif old_slug:
            add_dynamodb_delete_transact(transacts, (f"USER_SLUG#{old_slug}", "META"))

    if {"name", "username", "avatar_filename"} & changes.keys():
        add_profile_sync(transacts, user.id)

    add_dynamodb_user_update_transact(transacts, user, changes, {})

    if user.id != cur_user.id:
        add_dynamodb_user_update_transact(transacts, cur_user)

    try:
        if link_changes:
            from creator_click_service import write_user_creator_links
            write_user_creator_links(transacts, user, link_changes)
        else:
            dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as e:
        if e.is_conditional():
            if any(name in changes for name in VISIBILITY_FIELDS):
                raise HTTPException(409, 'Connection changed. Reload your profile before saving visibility') from None
            raise SlugDuplicationError(field="username")
        raise

    safe_execute("Profile sync", dispatch_profile_sync, user.id)

    if old_avatar and avatar_action in {"delete", "replace"}:
        drop_public_file(old_avatar)


def update_user_status(user: User, update_user_status_dto: UpdateUserStatusDTO, cur_user: User, req) -> None:
    verify_authorization(cur_user, Permission.UPDATE_USER_STATUS)
    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()
    if cur_user.id == user.id:
        return

    previous_status = user.status
    previous_schedule = user.ban_schedule_id
    status = update_user_status_dto.status
    duration = update_user_status_dto.ban_duration
    if status == UserStatus.ACTIVE:
        deadline, schedule_id = None, None
    elif duration is UNSET:
        deadline, schedule_id = user.ban_until, previous_schedule
    elif (duration_ms := BAN_DURATIONS_MS[duration]) is None:
        deadline, schedule_id = None, None
    else:
        deadline, schedule_id = utc_now() + duration_ms, uuid.uuid4().hex

    new_schedule = schedule_id if schedule_id != previous_schedule else None
    if new_schedule:
        try:
            arm_user_ban(new_schedule, deadline)
        except Exception as error:
            disarm_user_ban(new_schedule)
            logger.warning('Could not schedule a temporary user ban')
            raise HTTPException(503, 'Could not schedule this ban. Please try again') from error

    transacts = []
    add_dynamodb_user_update_transact(transacts, cur_user)
    actor_guard = transacts[-1]['Update']
    actor_guard['ConditionExpression'] += ' AND (attribute_not_exists(#actor_status) OR #actor_status = :active)'
    actor_guard['ExpressionAttributeNames']['#actor_status'] = 'status'
    actor_guard['ExpressionAttributeValues'][':active'] = UserStatus.ACTIVE
    add_dynamodb_user_update_transact(transacts, user, {
        'status': status, 'user_status_pk': f'USER#{status}',
        'comment': update_user_status_dto.comment if status == UserStatus.BANNED else None,
        'ban_until': deadline, 'ban_schedule_id': schedule_id,
    })
    guard = transacts[-1]['Update']
    guard['ConditionExpression'] += (
        ' AND (#new_status = :previous_status OR attribute_not_exists(#new_status))'
        if previous_status == UserStatus.ACTIVE else ' AND #new_status = :previous_status'
    )
    guard['ExpressionAttributeValues'][':previous_status'] = previous_status
    add_site_counts(transacts, users_count=int(status == UserStatus.ACTIVE) - int(previous_status == UserStatus.ACTIVE))
    if previous_schedule:
        guard['ConditionExpression'] += ' AND #new_ban_schedule_id = :previous_schedule'
        guard['ExpressionAttributeValues'][':previous_schedule'] = previous_schedule
    else:
        guard['ConditionExpression'] += ' AND attribute_not_exists(#new_ban_schedule_id)'
    if new_schedule:
        add_dynamodb_put_transact(transacts, user_ban_expiry_key(new_schedule), {
            'user_id': user.id, 'ban_until': deadline,
        }, new_pk_only=True)
    if previous_schedule and previous_schedule != schedule_id:
        add_dynamodb_delete_transact(transacts, user_ban_expiry_key(previous_schedule))
    email_key = None
    if previous_status != status or previous_schedule != schedule_id:
        if status == UserStatus.ACTIVE:
            action = 'lifted'
        elif deadline is None:
            action = 'permanent'
        else:
            action = 'rescheduled' if previous_status == UserStatus.BANNED else 'temporary'
        email_key = queue_moderation_email(
            transacts, user.id, action,
            reason=update_user_status_dto.comment if status == UserStatus.BANNED else None, ban_until=deadline,
        )
    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as error:
        if not error.is_conditional():
            raise
        disarm_user_ban(new_schedule)
        raise HTTPException(409, 'The user status changed. Reload and try again') from error

    if previous_schedule and previous_schedule != schedule_id:
        disarm_user_ban(previous_schedule)
    deliver_local_moderation_email(email_key)
    if previous_status != status or previous_schedule != schedule_id:
        logger.info('User status changed', extra={'context': {
            'previous_status': previous_status,
            'status': status,
            'ban_until': deadline,
            'url': get_user_url(req, user, absolute=True) if req else None,
            **({'by': get_user_url(req, cur_user, absolute=True)} if req and cur_user and cur_user.id != user.id else {}),
        }})


def update_article_status(article: Article, update_article_status_dto: UpdateArticleStatusDTO, cur_user: User,
                          req, *, manual: bool = False) -> None:
    verify_authorization(cur_user, Permission.UPDATE_ARTICLE_STATUS)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    changes = update_article_status_dto.get_changes()
    if not changes:
        return
    if not "comment" in changes:
        changes["comment"] = None

    old_status = article.status
    status = changes["status"]
    now = utc_now()

    transacts = []

    article_owner = get_user(article.owner_id)
    deltas = {
        f"{old_status}_posts_count": -1,
        f"{status}_posts_count": 1,
    } if old_status != status else {}
    add_dynamodb_user_update_transact(transacts, article_owner, deltas=deltas)

    crossed_published_boundary = (old_status == ArticleStatus.PUBLISHED) != (status == ArticleStatus.PUBLISHED)
    if crossed_published_boundary and status == ArticleStatus.PUBLISHED:
        if not article.published_at:
            changes["published_at"] = now
        if article_owner:
            changes["user_slug"] = article_owner.username

        if article.generation:
            try:
                add_increase_topics_rating_transact(transacts, article.topics, now, topic_details=article.topic_details)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            if article.topic_details:
                changes["topic_details"] = None
        else:
            add_increase_topics_rating_transact(transacts, article.topics, now)
        add_put_topic_combos_transact(transacts, article)
        add_update_category_published_count_transact(transacts, article.category, 1, now)
    elif crossed_published_boundary:
        add_decrease_topics_rating_transact(transacts, article.topics, now)
        add_delete_topic_combos_transact(transacts, article)
        add_update_category_published_count_transact(transacts, article.category, -1, now)

    changes["post_status_pk"] = f"POST#{status}"
    changes["post_user_status_pk"] = f"POST#{article.user_id}#{status}"
    changes["post_category_status_pk"] = f"POST#{article.category}#{status}"

    details = article.topic_details
    article_index = len(transacts)
    add_dynamodb_article_update_transact(transacts, article, changes)
    if "topic_details" in changes:
        update = transacts[article_index]["Update"]
        update["ConditionExpression"] += " AND topic_details = :reviewed"
        update["ExpressionAttributeValues"][":reviewed"] = details
        article.topic_details = {}

    if cur_user.id != article_owner.id:
        add_dynamodb_user_update_transact(transacts, cur_user)

    sync_comments = crossed_published_boundary and add_comment_sync(
        transacts, article, hide=old_status == ArticleStatus.PUBLISHED)
    try:
        dynamodb_transact_write(transacts)
    except DynamoDBTransactionError as error:
        if error.is_conditional():
            raise HTTPException(409, "The article changed. Refresh before moderating.") from None
        raise
    if sync_comments:
        safe_execute("Discussion refresh", refresh_comments, article.id)

    logger.debug("Article status changed", extra={"context": {"article_id": article.id, "status": status}})
    if crossed_published_boundary and status == ArticleStatus.PUBLISHED:
        try:
            dispatch_article_published_event(article)
        except Exception:
            logger.exception("Unable to dispatch article published event")
        safe_execute(
            "Search engine notification",
            _notify_article_search_engines,
            req,
            article,
        )

    if manual and old_status != status:
        safe_execute('Article status email', _send_account_notification,
                     article_owner, 'notify_article_status', 'Your article status changed',
                     f'Your article “{article.title}” changed from {old_status} to {status}.',
                     article, req, detail=article.comment, action=status)


def create_contact_message(message_dto: ContactMessageDTO, user: User = None, *, req=None,
                           report_target: Article | User | None = None) -> ContactMessage:
    user and verify_authorization(user, Permission.CREATE_CONTACT_MESSAGE)

    if user and report_target is not None:
        owner_id = report_target.owner_id if isinstance(report_target, Article) else report_target.id
        if user.id == owner_id:
            raise HTTPException(403, 'You cannot report yourself or your own articles.')

    now = utc_now()
    message_id = str(uuid.uuid4())

    name = message_dto.name
    message = message_dto.message

    message_item = {
        "pk": f"CONTACT_MESSAGE#{message_id}",
        "sk": "META",
        "message_id": message_id,
        "name": name,
        "email": message_dto.email,
        "message": message,
        "created_at": now,
    }
    if user:
        message_item["user_id"] = user.id

    if isinstance(report_target, Article):
        message_item['article_id'] = report_target.id
    elif isinstance(report_target, User):
        message_item['target_user_id'] = report_target.id

    if user or report_target is not None:
        from account_guard import add_account_guard
        writes = []
        add_dynamodb_put_transact(writes, (message_item['pk'], message_item['sk']), message_item)
        if isinstance(report_target, Article):
            add_dynamodb_update_transact(writes, (f'POST#{report_target.id}', 'META'),
                                         deltas={'reports_count': 1}, add_updated_at=False)
            operation = writes[-1]['Update']
            operation['ConditionExpression'] = ('attribute_exists(pk) AND #report_status = :report_status '
                                                'AND #report_owner = :report_owner')
            operation['ExpressionAttributeNames'].update({'#report_status': 'status', '#report_owner': 'user_id'})
            operation['ExpressionAttributeValues'].update({':report_status': report_target.status,
                                                          ':report_owner': report_target.owner_id})
            add_dynamodb_update_transact(writes, (f'USER#{report_target.owner_id}', 'META'),
                                         deltas={'article_reports_count': 1}, add_updated_at=False)
            writes[-1]['Update']['ConditionExpression'] = 'attribute_exists(pk)'
            add_account_guard(writes, report_target.owner_id)
        elif isinstance(report_target, User):
            add_dynamodb_update_transact(writes, (f'USER#{report_target.id}', 'META'),
                                         deltas={'reports_count': 1}, add_updated_at=False)
            writes[-1]['Update']['ConditionExpression'] = 'attribute_exists(pk)'
            add_account_guard(writes, report_target.id)
        if user:
            add_account_guard(writes, user.id)
        try:
            dynamodb_transact_write(writes)
        except DynamoDBTransactionError as error:
            if report_target is not None and error.is_conditional():
                raise HTTPException(409, 'This resource changed. Refresh the page and try again.') from error
            raise
    else:
        get_dynamodb_table().put_item(Item=message_item)
    if is_prod():
        text = (
            f"New contact form submission:\n"
            f"ID: {message_id}\n"
            f"Name: {name}\n"
            f"Email: {message_dto.email}\n"
            f"Message: {message}\n"
            f"User ID: {user.id if user else 'N/A'}"
        )
        safe_execute("Contact notification", lambda: get_sns_client().publish(
            TopicArn=get_contact_topic_arn(),
            Message=text,
            Subject="New Contact Form Submission"
        ))

    logger.info("New contact message", extra={"context": {
        "message_id": message_id,
        "name": name, "email": message_dto.email, "message": message,
        **({"by": get_user_url(req, user, absolute=True)} if req and user else {}),
    }})

    return ContactMessage(
        id=message_id,
        name=message_item["name"],
        email=str(message_item["email"]),
        message=message_item["message"],
        user_id=message_item.get("user_id"),
        created_at=now,
    )


def update_article_impression(article: Article, update_article_impression_dto: UpdateArticleImpressionDTO,
                              cur_user: User,
                              req, *, ensure=False, completion_writes=()) -> None:
    verify_authorization(cur_user, Permission.UPDATE_ARTICLE_IMPRESSION, article)

    if cur_user.status == UserStatus.BANNED:
        raise UserBannedError()

    current_impression = find_article_impression(article, cur_user)
    current_action = current_impression.action if current_impression else None
    action = update_article_impression_dto.action
    if ensure and current_action == action:
        from account_write_guards import add_account_guard
        writes = list(completion_writes)
        add_account_guard(writes, cur_user.id)
        guard = writes[-1]['ConditionCheck']
        guard['ConditionExpression'] += ' AND #actor_status = :actor_active'
        guard['ExpressionAttributeNames'] = {'#actor_status': 'status'}
        guard['ExpressionAttributeValues'] = {':actor_active': 'active'}
        dynamodb_transact_write(writes)
        return
    article_impression_item = {
        "post_id": article.id,
        "user_id": cur_user.id,
        "action": action,
    }
    transacts = list(completion_writes)

    article_deltas = {}
    article_imp_key = (f"POST#{article.id}", f"IMP#{cur_user.id}")

    if action == ArticleImpressionAction.LIKE:
        if current_action == ArticleImpressionAction.LIKE:
            add_dynamodb_delete_transact(transacts, article_imp_key)
            article_deltas["likes_count"] = -1
            article_deltas["rating_sk"] = compute_rating_sk(-1)
        elif current_action == ArticleImpressionAction.DISLIKE:
            add_dynamodb_update_transact(transacts, article_imp_key, {"action": ArticleImpressionAction.LIKE})
            article_deltas["dislikes_count"] = -1
            article_deltas["likes_count"] = 1
            article_deltas["rating_sk"] = compute_rating_sk(2)
        else:
            add_dynamodb_put_transact(transacts, article_imp_key,
                                      {**article_impression_item, "action": ArticleImpressionAction.LIKE},
                                      new_pk_only=True)
            article_deltas["likes_count"] = 1
            article_deltas["rating_sk"] = compute_rating_sk(1)

    elif action == ArticleImpressionAction.DISLIKE:
        if current_action == ArticleImpressionAction.DISLIKE:
            add_dynamodb_delete_transact(transacts, article_imp_key)
            article_deltas["dislikes_count"] = -1
            article_deltas["rating_sk"] = compute_rating_sk(1)
        elif current_action == ArticleImpressionAction.LIKE:
            add_dynamodb_update_transact(transacts, article_imp_key, {"action": ArticleImpressionAction.DISLIKE})
            article_deltas["likes_count"] = -1
            article_deltas["dislikes_count"] = 1
            article_deltas["rating_sk"] = compute_rating_sk(-2)
        else:
            add_dynamodb_put_transact(transacts, article_imp_key,
                                      {**article_impression_item, "action": ArticleImpressionAction.DISLIKE},
                                      new_pk_only=True)
            article_deltas["dislikes_count"] = 1
            article_deltas["rating_sk"] = compute_rating_sk(-1)

    add_dynamodb_article_update_transact(transacts, article, deltas=article_deltas)

    add_dynamodb_user_update_transact(transacts, cur_user)

    if cur_user.id != article.owner_id:
        article_owner = get_user(article.owner_id)
        add_dynamodb_user_update_transact(transacts, article_owner)

    statistics = {}
    for user_id, direction in ((cur_user.id, 'given'), (article.owner_id, 'received')):
        statistics.setdefault(user_id, {}).update({
            f'article_{name.removesuffix("_count")}_{direction}_count': delta
            for name, delta in article_deltas.items() if name in ('likes_count', 'dislikes_count')
        })
    for user_id, deltas in statistics.items():
        add_statistics_update(transacts, user_id, deltas)
    guard_reaction(transacts, article_imp_key, current_action)
    if completion_writes:
        actor_update = next(write['Update'] for write in transacts if write.get('Update', {}).get('Key') ==
                            {'pk': f'USER#{cur_user.id}', 'sk': 'META'})
        actor_update['ConditionExpression'] += ' AND #actor_status = :actor_active'
        actor_update.setdefault('ExpressionAttributeNames', {})['#actor_status'] = 'status'
        actor_update.setdefault('ExpressionAttributeValues', {})[':actor_active'] = 'active'
    write_reaction(transacts, writer=dynamodb_transact_write)
    logger.info('Article impression changed', extra={'context': {
        'article_url': get_article_url(req, article, absolute=True) if req else None,
        'by': get_user_url(req, cur_user, absolute=True) if req else cur_user.id,
        'previous_action': current_action,
        'action': None if current_action == action else action,
    }})

    if current_impression is None and cur_user.id != article.owner_id:
        verb = 'liked' if action == ArticleImpressionAction.LIKE else 'disliked'
        safe_execute('Article reaction email', _send_account_notification,
                     article_owner, 'notify_article_impressions', 'New reaction to your article',
                     f'{cur_user.name} {verb} your article “{article.title}”.',
                     article, req, action=action)


def update_user_impression(user: User, update_relation_dto: UpdateUserImpressionDTO, cur_user: User, req) -> None:
    verify_authorization(cur_user, Permission.UPDATE_USER_IMPRESSION, user)

    if user.status == UserStatus.BANNED:
        raise UserBannedError()

    if user.id == cur_user.id:
        return

    current_relation = find_user_impression(user, cur_user)
    current_action = current_relation.action if current_relation else None
    action = update_relation_dto.action
    relation_item = {
        "user_id": cur_user.id,
        "target_user_id": user.id,
        "action": action,
    }
    transacts = []

    cur_user_deltas = {
    }
    user_deltas = {
    }
    relation_key = (f"USER#{cur_user.id}", f"REL#{user.id}")

    if action == UserImpressionAction.FOLLOW:
        if current_action == UserImpressionAction.FOLLOW:
            # Unfollow
            add_dynamodb_delete_transact(transacts, relation_key)
            cur_user_deltas["following_count"] = -1
            user_deltas["followers_count"] = -1
            user_deltas["rating_sk"] = compute_rating_sk(-1)
        elif current_action == UserImpressionAction.BLOCK:
            # Switching from block to follow
            add_dynamodb_update_transact(transacts, relation_key, {"action": UserImpressionAction.FOLLOW})
            cur_user_deltas["following_count"] = 1
            user_deltas["followers_count"] = 1
            user_deltas["rating_sk"] = compute_rating_sk(2)
        else:
            # New follow
            add_dynamodb_put_transact(transacts, relation_key, relation_item, new_pk_only=True)
            cur_user_deltas["following_count"] = 1
            user_deltas["followers_count"] = 1
            user_deltas["rating_sk"] = compute_rating_sk(1)

    elif action == UserImpressionAction.BLOCK:
        if current_action == UserImpressionAction.BLOCK:
            # Unblock
            add_dynamodb_delete_transact(transacts, relation_key)
            user_deltas["rating_sk"] = compute_rating_sk(1)
        elif current_action == UserImpressionAction.FOLLOW:
            # Switching from follow to block
            add_dynamodb_update_transact(transacts, relation_key, {"action": UserImpressionAction.BLOCK})
            cur_user_deltas["following_count"] = -1
            user_deltas["followers_count"] = -1
            user_deltas["rating_sk"] = compute_rating_sk(-2)
        else:
            # New block
            add_dynamodb_put_transact(transacts, relation_key, relation_item, new_pk_only=True)
            user_deltas["rating_sk"] = compute_rating_sk(-1)

    add_dynamodb_user_update_transact(transacts, cur_user, deltas=cur_user_deltas)
    add_dynamodb_user_update_transact(transacts, user, deltas=user_deltas)

    block_delta = int(action == UserImpressionAction.BLOCK and current_action != action) - int(
        current_action == UserImpressionAction.BLOCK)
    if block_delta:
        add_statistics_update(transacts, cur_user.id, {'blocking_count': block_delta})
        add_statistics_update(transacts, user.id, {'blockers_count': block_delta})
    guard_reaction(transacts, relation_key, current_action)
    write_reaction(transacts, writer=dynamodb_transact_write)

    if current_relation is None:
        verb = 'followed' if action == UserImpressionAction.FOLLOW else 'blocked'
        safe_execute('Profile reaction email', _send_account_notification,
                     user, 'notify_user_impressions', 'New profile reaction',
                     f'{cur_user.name} {verb} your profile.',
                     cur_user, req)


def dispatch_article_published_event(article: Article) -> None:
    handle_article_published_event(ArticlePublishedEvent(article))


def _send_account_notification(user: User, preference: str, subject: str, message: str,
                               target: Article | User, req=None, *, detail: str | None = None, target_url: str | None = None,
                               event_id: str | None = None, action: str | None = None, actor_id: str | None = None,
                               email_message: str | None = None) -> None:
    if user.status != UserStatus.ACTIVE or not getattr(user, preference):
        return
    target_url = target_url or (get_article_url(req, target, absolute=True) if isinstance(target, Article)
                  else get_user_url(req, target, absolute=True))
    from site_notification_service import create_site_notification
    delivery = create_site_notification(user, preference, subject, message, target_url,
                                        detail=detail, event_id=event_id, action=action, actor_id=actor_id,
                                        article_id=target.id if isinstance(target, Article) else None)
    if not delivery['email'] or not user.email:
        return
    settings_url = get_url(req, 'edit-user', user_id=user.id, absolute=True) + '#notifications'
    message = email_message or message
    text = f'Hello {user.name or "there"},\n\n{message}\n'
    if detail:
        text += f'\n{detail}\n'
    text += f'\n{target_url}\n\nNotification settings: {settings_url}\n'
    html = get_html_content('emails/account-notification.html', {
        'recipient_name': user.name or 'there', 'subject': subject, 'message': message,
        'detail': detail, 'target_url': target_url, 'notification_settings_url': settings_url,
    })
    send_email(user.email, subject, text, html)


def handle_article_published_event(event: ArticlePublishedEvent) -> None:
    from itertools import combinations

    article = event.article
    matching_subscription_topics = {}

    for size in range(1, len(article.topics) + 1):
        for combo in combinations(sorted(article.topics), size):
            subscription_key = "ARTICLE_TAG_SUBSCRIBERS#" + "#".join(combo)
            exclusive_start_key = None
            while True:
                response = query_dynamodb_table(
                    key_condition_expr=Key("pk").eq(subscription_key),
                    exclusive_start_key=exclusive_start_key,
                )
                for item in response.get("Items", []):
                    matching_subscription_topics.setdefault(item["user_id"], set()).add(combo)
                exclusive_start_key = response.get("LastEvaluatedKey")
                if not exclusive_start_key:
                    break

    if not matching_subscription_topics:
        return

    base_url = get_web_base_url().rstrip('/')
    article_url = f"{base_url}/articles/{article.id}"
    subject = f"New article matching your interests: {article.title}"

    for user_id, subscriptions in matching_subscription_topics.items():

        if user_id == article.user_id:
            continue
        user = find_user(user_id)
        if not user or user.status != UserStatus.ACTIVE or not user.notify_topic_articles:
            continue

        topic_links = [
            {
                "name": " + ".join(subscription_topics),
                "url": f"{base_url}/articles?{urlencode([('type', 'latest'), ('status', 'published')] + [('topics', topic) for topic in subscription_topics])}",
            }
            for subscription_topics in sorted(subscriptions)
        ]
        subscribed_topics_text = ", ".join(link["name"] for link in topic_links)
        text_body = (
                f"Hello {user.name or 'there'},\n\n"
                "A new article matching your interests was published:\n\n"
                f"{article.title}\n"
                f"Subscribed interests: {subscribed_topics_text}\n"
                + "\n".join(f"{topic['name']}: {topic['url']}" for topic in topic_links)
                + f"\n\nRead it here: {article_url}\n\n"
                  f"Best regards,\n{get_config().get('site_name', 'The team')}\n"
        )
        html_body = get_html_content("emails/article-published-notification.html", {
            "recipient_name": user.name or "there",
            "article_title": article.title,
            "article_url": article_url,
            "topic_links": topic_links,
        })
        try:
            from site_notification_service import create_site_notification
            delivery = create_site_notification(
                user, 'notify_topic_articles', subject,
                f'A new article matching your interests was published: {article.title}', article_url,
                event_id=f'article-published:{article.id}:{article.published_at or article.updated_at or article.created_at}',
            )
            if delivery['email'] and user.email:
                send_email(user.email, subject, text_body, html_body)
        except Exception:
            logger.exception(
                "Unable to send article publication notification",
                extra={"user_id": user_id, "article_id": article.id},
            )


@lru_cache
def get_s3_client():
    import boto3
    return boto3.client("s3")


@lru_cache
def _get_cf_client():
    import boto3
    return boto3.client("cloudfront")


@lru_cache
def get_sns_client():
    import boto3
    return boto3.client("sns")


def get_image_dimensions(data: bytes) -> tuple[int, int]:
    """Return (width, height) for supported upload images from raw bytes."""

    import struct

    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if len(data) < 24:
            raise ValueError("PNG file too short")
        width, height = struct.unpack(">II", data[16:24])
        return width, height

    # GIF
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        if len(data) < 10:
            raise ValueError("GIF file too short")
        width, height = struct.unpack("<HH", data[6:10])
        return width, height

    # JPEG
    elif data[:2] == b"\xff\xd8":
        offset = 2
        while offset + 1 < len(data):
            if data[offset] != 0xFF:
                raise ValueError("Invalid JPEG marker")
            marker = data[offset + 1]

            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                # SOF payload starts with precision, followed by height and width.
                segment = data[offset + 4:offset + 9]
                if len(segment) < 5:
                    raise ValueError("JPEG SOF segment too short")
                height, width = struct.unpack(">xHH", segment)
                return width, height
            else:
                if offset + 4 > len(data):
                    raise ValueError("Truncated JPEG")
                seg_len = struct.unpack(">H", data[offset + 2:offset + 4])[0]
                if seg_len < 2:
                    raise ValueError("Invalid segment length")
                offset += 2 + seg_len

        raise ValueError("No SOF marker found in JPEG")

    # Modern formats have more complex containers; use the installed codecs.
    import filetype
    kind = filetype.guess(data)
    if kind and kind.extension in {"webp", "avif"}:
        from io import BytesIO
        from PIL import Image

        try:
            with Image.open(BytesIO(data)) as image:
                return image.size
        except (OSError, ValueError) as error:
            raise ValueError("Invalid image data") from error

    raise ValueError("Unsupported image type")


def find_preview(html_content: str) -> str | None:
    from html_parsers import FirstPExtractor
    parser = FirstPExtractor()
    parser.feed(html_content)

    text = " ".join(part.strip() for part in parser.text_parts if part.strip())

    if not text:
        return None

    return text[:300]


def find_static_image_filename(html_content: str) -> str | None:
    allowed_extensions = "|".join(
        re.escape(extension) for extension in sorted(ImageFileDTO.ALLOWED_IMAGE_EXTENSIONS)
    )
    filename_pattern = re.compile(
        rf"[0-9a-fA-F-]+(?:_[0-9]+x[0-9]+)?\.(?:{allowed_extensions})",
        flags=re.IGNORECASE,
    )
    static_origin = urlparse(get_static_base_url())

    parser = ArticleImageSourceExtractor()
    parser.feed(html_content)
    parser.close()

    for source in parser.sources:
        parsed_source = urlparse(source)
        if parsed_source.netloc:
            if not static_origin.netloc or parsed_source.netloc.lower() != static_origin.netloc.lower():
                continue
            if parsed_source.scheme and parsed_source.scheme.lower() != static_origin.scheme.lower():
                continue
            path = parsed_source.path
        elif parsed_source.scheme:
            continue
        else:
            path = parsed_source.path
            if "/" in path.lstrip("/"):
                continue

        filename = path.rsplit("/", 1)[-1]
        if filename_pattern.fullmatch(filename):
            return filename

    return None


def notify_creator_link_click(token: str, req) -> None:
    from hashlib import sha256
    from creator_links import decode_creator_click
    from creator_click_worker import dispatch_creator_click
    try:
        claims = decode_creator_click(token)
    except ValueError:
        raise HTTPException(status_code=401)
    event = {key: claims.get(key) for key in ('owner_id', 'kind', 'link_id', 'article_id', 'actor_id')}
    event['event_id'] = sha256(token.encode()).hexdigest()
    dispatch_creator_click(event)


def process_creator_link_click(event: dict, req) -> None:
    from creator_links import get_creator_link
    from creator_click_service import record_creator_link_click
    user = find_user(event['owner_id'])
    if user is None:
        raise HTTPException(status_code=404)
    actor = find_user(event.get('actor_id')) if event.get('actor_id') else None
    if event.get('actor_id') and actor is None:
        raise HTTPException(status_code=404)
    try:
        article = get_article(event.get('article_id'), actor) if event.get('article_id') else None
        get_creator_link(user, event['kind'], event['link_id'], article)
    except (ValueError, ArticleNotFoundError):
        raise HTTPException(status_code=404)
    if actor is not None and actor.id == user.id:
        return
    record_creator_link_click(user, event['link_id'], article, kind=event['kind'], event_id=event['event_id'])


def _validate_article_support(providers, owner):
    if providers is not None and set(providers) - {link.id for link in owner.support_links}:
        raise RequestValidationError({'support_providers': 'Choose support links saved by the article author'})


def _validate_article_wallets(wallets, owner):
    if wallets is not None and set(wallets) - {wallet['id'] for wallet in owner.crypto_wallets}:
        raise RequestValidationError({'support_wallets': 'Choose wallets saved by the article author'})
