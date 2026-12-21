import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from basic_dtos import BaseDTO, ImageFileDTO, UNSET
from catalog_content import GUIDE_FIELDS, UpdateCatalogGuideDTO
from support_links import validate_support_providers
from query_dtos import ArticleStatus
from validation import (normalize_slug, validate_catalog_text, validate_category_slug,
                        validate_http_url, validate_catalog_description)


def _validate_source(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"url", "published_at"}:
        raise ValueError("source must contain a URL and optional published_at")
    url = validate_catalog_text(value.get("url")).strip()
    if (not url or len(url) > 2048 or any(char.isspace() or ord(char) < 32 for char in url)
            or "\\" in url):
        raise ValueError("source.url must be a valid HTTP(S) URL without login details")
    validate_http_url(url)
    parsed = urlsplit(url)
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("source.url must be a valid HTTP(S) URL without login details")
    # Accessing port rejects malformed or out-of-range ports as well.
    _ = parsed.port
    published_at = value.get("published_at")
    if published_at is not None and (type(published_at) is not int or not 0 <= published_at <= 253402300799999):
        raise ValueError("source.published_at must be a UTC Unix timestamp in milliseconds")
    return {**value, "url": url}


def _validate_generation(value):
    if value is None:
        return None
    limits = {"model": 200, "version": 200, "reasoning_effort": 64}
    if not isinstance(value, dict) or set(value) - limits.keys():
        raise ValueError("generation must contain model and optional version and reasoning_effort")
    result = dict(value)
    for name, limit in limits.items():
        field = value.get(name)
        if field is None and name != "model":
            continue
        field = validate_catalog_text(field).strip()
        if not 1 <= len(field) <= limit or any(ord(char) < 32 for char in field):
            raise ValueError(f"generation.{name} must contain between 1 and {limit} characters")
        result[name] = field
    return result


def _validate_topic_details(details):
    if not isinstance(details, dict) or len(details) > 3:
        raise ValueError("topic_details must map up to three topic keys to reviewed metadata")
    fields = {"name", "description", "meta_description", "image_filename", *GUIDE_FIELDS}
    reviewed = {}
    for slug, values in details.items():
        if not isinstance(values, dict) or values.keys() - fields:
            raise ValueError("Unknown topic details")
        data = UpdateTopicDTO(**values).get_changes()
        missing = sorted(key for key in fields - {"official_url"} if not data.get(key))
        if missing:
            raise ValueError(f"Missing topic details for {slug}: {', '.join(missing)}")
        filename = data["image_filename"]
        if (not isinstance(filename, str) or not re.fullmatch(r"[a-f0-9-]+(?:_\d+x\d+)?\.[a-z]+", filename, re.I)
                or filename.rsplit(".", 1)[1].lower() not in ImageFileDTO.ALLOWED_IMAGE_EXTENSIONS):
            raise ValueError("Use an uploaded topic cover filename")
        reviewed[slug] = data
    return reviewed


def _validate_topics(values):
    result = list(dict.fromkeys(normalize_slug(validate_catalog_text(value)) for value in (values or [])))
    if not 1 <= len(result) <= 3:
        raise ValueError("topics must contain between 1 and 3 items")
    if any(not 2 <= len(value) <= 40 for value in result):
        raise ValueError("each topic must contain between 2 and 40 characters")
    return result


def _validate_title(value):
    validate_catalog_text(value)
    if not 2 <= len(value) <= 500:
        raise ValueError("title must contain between 10 and 500 characters")
    if not normalize_slug(value):
        raise ValueError("title must contain letters or digits for its URL slug")


def _validate_content(value):
    validate_catalog_text(value)
    if not 5_000 <= len(value) <= 100_000:
        raise ValueError("content must contain between 5000 and 100,000 characters")


def _validate_category(value):
    try:
        return validate_category_slug(value)
    except (TypeError, ValueError):
        raise ValueError(f"unsupported article category: {value}") from None


def _validate_comment_text(value):
    validate_catalog_text(value)
    if not 1 <= len(value) <= 5_000:
        raise ValueError("text must contain between 1 and 5000 characters")


@dataclass(slots=True)
class ArticleDTO(BaseDTO):
    title: str
    content: str
    topics: list[str]
    category: str
    support_wallets: list[str] | None = None
    support_providers: list[str] | None = None
    source: dict[str, Any] | None = None
    generation: dict[str, Any] | None = None
    topic_details: dict | None = None

    def __post_init__(self):
        if self.topic_details is not None:
            self.topic_details = _validate_topic_details(self.topic_details)
        self.source = _validate_source(self.source)
        self.generation = _validate_generation(self.generation)
        if self.support_wallets is not None:
            self.support_wallets = validate_support_providers(self.support_wallets)
        if self.support_providers is not None:
            self.support_providers = validate_support_providers(self.support_providers)
        _validate_title(self.title)
        _validate_content(self.content)
        self.topics = _validate_topics(self.topics)
        self.category = _validate_category(self.category)


@dataclass(slots=True)
class UpdateArticleDTO(BaseDTO):
    title: str | None | object = UNSET
    content: str | None | object = UNSET
    topics: list[str] | None | object = UNSET
    category: str | None | object = UNSET
    support_wallets: list[str] | None | object = UNSET
    support_providers: list[str] | None | object = UNSET
    source: dict[str, Any] | None | object = UNSET
    generation: dict[str, Any] | None | object = UNSET
    topic_details: dict | object = UNSET

    def __post_init__(self):
        if self.topic_details is not UNSET:
            self.topic_details = _validate_topic_details(self.topic_details)
        if self.source is not UNSET:
            self.source = _validate_source(self.source)
        if self.generation is not UNSET:
            self.generation = _validate_generation(self.generation)
        if self.support_wallets is not UNSET and self.support_wallets is not None:
            self.support_wallets = validate_support_providers(self.support_wallets)
        if self.support_providers is not UNSET and self.support_providers is not None:
            self.support_providers = validate_support_providers(self.support_providers)
        if self.title is not UNSET:
            if self.title is None:
                raise ValueError("title must contain between 10 and 500 characters")
            _validate_title(self.title)
        if self.content is not UNSET:
            if self.content is None:
                raise ValueError("content must contain between 5000 and 100,000 characters")
            _validate_content(self.content)
        if self.topics is not UNSET:
            self.topics = _validate_topics(self.topics)
        if self.category is not UNSET:
            if self.category is None:
                raise ValueError("category is required")
            self.category = _validate_category(self.category)


@dataclass(slots=True)
class UpdateTopicDTO(UpdateCatalogGuideDTO):
    description: str | object = UNSET
    meta_description: str | object = UNSET
    name: str | object = UNSET
    slug: str | object = UNSET
    image_action: str | None | object = UNSET
    image_filename: str | None | object = UNSET

    def __post_init__(self):
        self.validate_guide()
        if self.name is not UNSET:
            if self.name is None:
                raise ValueError("name must contain between 2 and 40 characters")
            self.name = validate_catalog_text(self.name).strip()
            if not 2 <= len(self.name) <= 40:
                raise ValueError("name must contain between 2 and 40 characters")
        if self.slug is not UNSET:
            raise ValueError("topic slug is immutable")
        for field_name in ('description', 'meta_description'):
            value = getattr(self, field_name)
            if value is not UNSET:
                setattr(self, field_name, validate_catalog_description(value))
        if self.image_action is not UNSET and self.image_action not in (None, "delete", "replace", "keep"):
            raise ValueError("invalid image action")


@dataclass(slots=True)
class UpdateArticleStatusDTO(BaseDTO):
    status: ArticleStatus
    comment: str | None = None

    def __post_init__(self):
        self.status = ArticleStatus(self.status)
        if self.comment is not None:
            validate_catalog_text(self.comment)
        if self.status == ArticleStatus.REJECTED and not self.comment:
            raise ValueError("Comment is required when rejecting an article")


class ArticleImpressionAction(StrEnum):
    LIKE = "like"
    DISLIKE = "dislike"


@dataclass(slots=True)
class UpdateArticleImpressionDTO(BaseDTO):
    action: ArticleImpressionAction

    def __post_init__(self):
        self.action = ArticleImpressionAction(self.action)


@dataclass(slots=True)
class ArticleCommentDTO(BaseDTO):
    text: str
    reply_to_id: str | None = None

    def __post_init__(self):
        _validate_comment_text(self.text)
        if self.reply_to_id is not None and (
                not isinstance(self.reply_to_id, str) or
                not re.fullmatch(r"[0-9]{1,16}#[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", self.reply_to_id)):
            raise ValueError("reply_to_id must identify an article comment")


@dataclass(slots=True)
class UpdateArticleCommentDTO(BaseDTO):
    text: str | None | object = UNSET

    def __post_init__(self):
        if self.text is not UNSET:
            if self.text is None:
                raise ValueError("text must contain between 1 and 5000 characters")
            _validate_comment_text(self.text)
