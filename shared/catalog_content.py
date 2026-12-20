"""Authored search metadata and guide content for categories and topics."""

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from basic_dtos import BaseDTO, UNSET
from validation import validate_catalog_text, validate_http_url


TEXT_LIMITS = {"meta_title": 80, "long_description": 10000, "use_cases": 4000, "engineering_tips": 4000}
ENTRY_LIMITS = {"faq": {"question": 250, "answer": 1000}, "resources": {"title": 200, "url": 2048}}
GUIDE_FIELDS = (*TEXT_LIMITS, *ENTRY_LIMITS, "official_url")
MIN_INDEXABLE_ARTICLES = 3


def index_catalog_entry(published_count):
    return published_count >= MIN_INDEXABLE_ARTICLES


def index_article_archive(published_count, *, offset=None):
    return not offset and published_count > 0


@dataclass(slots=True, kw_only=True)
class CatalogGuide:
    meta_title: str = ""
    long_description: str = ""
    use_cases: str = ""
    engineering_tips: str = ""
    faq: list[dict[str, str]] = field(default_factory=list)
    resources: list[dict[str, str]] = field(default_factory=list)
    official_url: str = ""


def _text(value, limit):
    value = validate_catalog_text(value).strip()
    if len(value) > limit or "<" in value or ">" in value:
        raise ValueError(f"must be plain text of at most {limit} characters")
    return value


def _url(value):
    value = _text(value, 2048)
    if value:
        parsed = urlsplit(value)
        if (not validate_http_url(value) or not parsed.hostname or parsed.username is not None
                or any(char.isspace() or char == "\\" for char in value)):
            raise ValueError("must be a public HTTP or HTTPS URL without credentials")
    return value


def _entries(value, limits):
    if not isinstance(value, list) or len(value) > 5:
        raise ValueError("must contain at most five entries")
    result = []
    for item in value:
        if not isinstance(item, dict) or item.keys() != limits.keys():
            raise ValueError("requires both fields in each entry")
        reviewed = {key: _url(item[key]) if key == "url" else _text(item[key], limit)
                    for key, limit in limits.items()}
        if not all(reviewed.values()) or reviewed in result:
            raise ValueError("requires complete, distinct entries")
        result.append(reviewed)
    return result


def validate_guide_field(name, value):
    try:
        if name in ENTRY_LIMITS:
            return _entries(value, ENTRY_LIMITS[name])
        if name == "official_url":
            return _url(value)
        value = _text(value, TEXT_LIMITS[name])
        if name == "meta_title" and any(char in value for char in "\n\r"):
            raise ValueError("must be one line")
        return value
    except ValueError as exc:
        raise ValueError(f"{name} {exc}") from exc


@dataclass(slots=True, kw_only=True)
class UpdateCatalogGuideDTO(BaseDTO):
    meta_title: str | object = UNSET
    long_description: str | object = UNSET
    use_cases: str | object = UNSET
    engineering_tips: str | object = UNSET
    faq: list[dict[str, str]] | object = UNSET
    resources: list[dict[str, str]] | object = UNSET
    official_url: str | object = UNSET

    def validate_guide(self):
        for name in GUIDE_FIELDS:
            value = getattr(self, name)
            if value is not UNSET:
                setattr(self, name, validate_guide_field(name, value))


def guide_from_item(item):
    return {name: item[name] for name in GUIDE_FIELDS if item.get(name)}
