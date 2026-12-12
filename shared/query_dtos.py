import base64
import json
import math
import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum

from validation import validate_category_slug


def decode_query_offset(value: str) -> dict:
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 32768:
            raise ValueError()
        cursor = json.loads(base64.b64decode(value, altchars=b'-_', validate=True).decode())
        if not isinstance(cursor, dict) or not cursor:
            raise ValueError()
        return cursor
    except (ValueError, UnicodeError, TypeError, RecursionError) as exc:
        raise ValueError("offset must be a valid pagination cursor") from exc


class CategorySortType(StrEnum):
    ALPHABETICAL = "alphabetical"
    POPULAR = "popular"


@dataclass(slots=True)
class CategoryQueryDTO:
    type: CategorySortType = CategorySortType.ALPHABETICAL
    prefix: str = ""

    def __post_init__(self):
        try:
            self.type = CategorySortType(self.type)
        except ValueError as exc:
            raise ValueError("type must be alphabetical or popular") from exc
        self.prefix = self.prefix[:80].strip()


@dataclass(slots=True)
class BaseQueryDTO:
    DEFAULT_OFFSET = None
    DEFAULT_LIMIT = 40

    offset: str | None = DEFAULT_OFFSET
    limit: int = DEFAULT_LIMIT

    def __post_init__(self):
        self.limit = _limit(self.limit)
        if self.offset is not None:
            self.validate_offset()

    def validate_offset(self):
        cursor = decode_query_offset(self.offset)
        try:
            valid = all(isinstance(cursor.get(key), str) and 0 < len(cursor[key].encode()) <= length
                        for key, length in (("pk", 2048), ("sk", 1024)))
            valid = valid and all(
                (isinstance(value, str) and len(value.encode()) <= 2048)
                or (type(value) in (int, float) and math.isfinite(value))
                for value in cursor.values()
            )
        except (UnicodeError, OverflowError):
            valid = False
        if not valid:
            raise ValueError("offset must be a valid database pagination cursor")

    def get_dict(self, rewrite=None):
        result = asdict(self)
        result.update(rewrite or {})
        return {k: v.value if isinstance(v, StrEnum) else v for k, v in result.items()}

    def has_params(self):
        return self.offset is not None or self.limit != self.DEFAULT_LIMIT


def _limit(value) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    if not 1 <= value <= BaseQueryDTO.DEFAULT_LIMIT and value != 1000:
        raise ValueError("limit must be between 1 and " + str(BaseQueryDTO.DEFAULT_LIMIT))
    return value


class UserQueryType(StrEnum):
    LATEST = "latest"
    POPULAR = "popular"


class UserStatus(StrEnum):
    ACTIVE = "active"
    BANNED = "banned"


@dataclass(slots=True)
class UserQueryDTO(BaseQueryDTO):
    DEFAULT_TYPE = UserQueryType.LATEST
    DEFAULT_STATUS = UserStatus.ACTIVE

    type: UserQueryType = UserQueryType.LATEST
    status: UserStatus = UserStatus.ACTIVE

    def __post_init__(self):
        BaseQueryDTO.__post_init__(self)
        self.type = UserQueryType(self.type)
        self.status = UserStatus(self.status)
        if self.offset is not None:
            cursor = decode_query_offset(self.offset)
            sort_key = "rating_sk" if self.type == UserQueryType.POPULAR else "created_at"
            if (set(cursor) != {"pk", "sk", "user_status_pk", sort_key}
                    or not cursor["pk"].startswith("USER#") or cursor["sk"] != "META"
                    or cursor["user_status_pk"] != f"USER#{self.status}"
                    or type(cursor[sort_key]) not in (int, float)):
                raise ValueError("offset does not match this user listing, status, or sort order")

    def has_params(self):
        return BaseQueryDTO.has_params(self) or self.type != self.DEFAULT_TYPE or self.status != self.DEFAULT_STATUS


class TopicQueryType(StrEnum):
    ALPHABETICAL = "alphabetical"
    LATEST = "latest"
    POPULAR = "popular"


@dataclass(slots=True)
class TopicQueryDTO(BaseQueryDTO):
    DEFAULT_TYPE = TopicQueryType.ALPHABETICAL

    type: TopicQueryType | None = None
    prefix: str | None = None

    def __post_init__(self):
        BaseQueryDTO.__post_init__(self)
        cursor = decode_query_offset(self.offset) if self.offset is not None else {}
        if self.type is None:
            # Existing clients may send a newest-first cursor without a sort parameter.
            self.type = TopicQueryType.LATEST if not self.prefix and "created_at" in cursor else self.DEFAULT_TYPE
        else:
            self.type = TopicQueryType(self.type)
        if self.prefix is not None:
            self.prefix = re.sub(r"\s+", "-", self.prefix.strip().lower())
        if self.prefix is not None and not 1 <= len(self.prefix) <= 40:
            raise ValueError("prefix must contain between 1 and 40 characters")
        if self.offset is not None:
            sort_key = (
                "tag_name_sk" if self.prefix or self.type == TopicQueryType.ALPHABETICAL
                else "rating_sk" if self.type == TopicQueryType.POPULAR else "created_at"
            )
            valid = (set(cursor) == {"pk", "sk", "tag_type_pk", sort_key}
                     and cursor["pk"].startswith("POST_TAG#") and cursor["sk"] == "META"
                     and cursor["tag_type_pk"] == "POST_TAG")
            if sort_key == "tag_name_sk":
                valid = valid and isinstance(cursor[sort_key], str) and cursor[sort_key].startswith(self.prefix or "")
            else:
                valid = valid and type(cursor[sort_key]) in (int, float)
            if not valid:
                raise ValueError("offset does not match this topic listing or sort order")

    def has_params(self):
        return BaseQueryDTO.has_params(self) or self.type != self.DEFAULT_TYPE or self.prefix is not None


class ArticleQueryType(StrEnum):
    LATEST = "latest"
    POPULAR = "popular"


class ArticleStatus(StrEnum):
    UNPUBLISHED = "unpublished"
    PUBLISHED = "published"
    REJECTED = "rejected"


@dataclass(slots=True)
class ArticleQueryDTO(BaseQueryDTO):
    DEFAULT_TYPE = ArticleQueryType.LATEST
    DEFAULT_STATUS = ArticleStatus.PUBLISHED

    topics: list[str] = field(default_factory=list)
    category: str | None = None
    type: ArticleQueryType = ArticleQueryType.LATEST
    status: ArticleStatus = ArticleStatus.PUBLISHED

    def __post_init__(self):
        BaseQueryDTO.__post_init__(self)
        self.topics = sorted({topic for topic in self.topics if topic})
        self.type = ArticleQueryType(self.type)
        self.status = ArticleStatus(self.status)
        if self.category is not None:
            self.category = validate_category_slug(self.category)
        if self.offset and self.topics and self.status == ArticleStatus.PUBLISHED:
            cursor = decode_query_offset(self.offset)
            partition = 'POST_TAG_COMBO#' + '#'.join(self.topics)
            if cursor.get('pk') == partition:
                expected = {'pk', 'sk', 'tag_rating_sk'} if self.type == ArticleQueryType.POPULAR else {'pk', 'sk'}
                valid = set(cursor) == expected and cursor['sk'].startswith('POST#')
                if self.type == ArticleQueryType.POPULAR:
                    import re
                    valid = valid and bool(re.fullmatch(r'[0-9]{39}#[^#]+', cursor.get('tag_rating_sk', '')))
                if not valid:
                    raise ValueError('offset does not match this topic listing or sort order')
                return
        if self.offset and self.category:
            try:
                cursor = json.loads(base64.urlsafe_b64decode(self.offset).decode())
            except (ValueError, UnicodeError) as exc:
                raise ValueError("offset must be a valid pagination cursor") from exc
            sort_key = "rating_sk" if self.type == ArticleQueryType.POPULAR else "created_at"
            expected_keys = {"pk", "sk", "post_category_status_pk", sort_key}
            if (not isinstance(cursor, dict) or set(cursor) != expected_keys
                    or cursor.get("post_category_status_pk") != f"POST#{self.category}#{self.status}"
                    or not isinstance(cursor.get("pk"), str) or not cursor["pk"].startswith("POST#")
                    or cursor.get("sk") != "META"
                    or isinstance(cursor.get(sort_key), bool)
                    or not isinstance(cursor.get(sort_key), (int, float))):
                raise ValueError("offset does not match this article category, status, or sort order")
        elif self.offset:
            cursor = decode_query_offset(self.offset)
            if "post_user_status_pk" in cursor:
                valid = (set(cursor) == {"pk", "sk", "post_user_status_pk", "created_at"}
                         and cursor["pk"].startswith("POST#") and cursor["sk"] == "META"
                         and isinstance(cursor["post_user_status_pk"], str)
                         and cursor["post_user_status_pk"].startswith("POST#")
                         and cursor["post_user_status_pk"].endswith(f"#{self.status}")
                         and type(cursor["created_at"]) in (int, float))
            elif self.topics and self.type == ArticleQueryType.LATEST:
                valid = (set(cursor) == {"pk", "sk"}
                         and cursor["pk"] == "POST_TAG_COMBO#" + "#".join(self.topics)
                         and cursor["sk"].startswith("POST#"))
            else:
                sort_key = "rating_sk" if self.type == ArticleQueryType.POPULAR else "created_at"
                valid = (set(cursor) == {"pk", "sk", "post_status_pk", sort_key}
                         and cursor["pk"].startswith("POST#") and cursor["sk"] == "META"
                         and cursor["post_status_pk"] == f"POST#{self.status}"
                         and type(cursor[sort_key]) in (int, float))
            if not valid:
                raise ValueError("offset does not match this article listing or profile")

    def has_params(self):
        return BaseQueryDTO.has_params(self) or bool(
            self.topics) or self.category is not None or self.type != self.DEFAULT_TYPE or self.status != self.DEFAULT_STATUS


@dataclass(slots=True)
class ArticleListingQueryDTO(ArticleQueryDTO):
    """Article feed query, whose cursor must match the selected index."""

    def __post_init__(self):
        ArticleQueryDTO.__post_init__(self)
        if self.offset and self.topics and decode_query_offset(self.offset).get('pk') == 'POST_TAG_COMBO#' + '#'.join(self.topics):
            return
        if not self.offset or self.category:
            return
        try:
            cursor = json.loads(base64.urlsafe_b64decode(self.offset).decode())
        except (ValueError, UnicodeError) as exc:
            raise ValueError("offset must be a valid pagination cursor") from exc
        if self.topics and self.type == ArticleQueryType.LATEST:
            valid = (isinstance(cursor, dict) and set(cursor) == {"pk", "sk"}
                     and cursor.get("pk") == "POST_TAG_COMBO#" + "#".join(self.topics)
                     and isinstance(cursor.get("sk"), str) and cursor["sk"].startswith("POST#"))
        else:
            sort_key = "rating_sk" if self.type == ArticleQueryType.POPULAR else "created_at"
            valid = (isinstance(cursor, dict) and set(cursor) == {"pk", "sk", "post_status_pk", sort_key}
                     and cursor.get("post_status_pk") == f"POST#{self.status}"
                     and isinstance(cursor.get("pk"), str) and cursor["pk"].startswith("POST#")
                     and cursor.get("sk") == "META"
                     and not isinstance(cursor.get(sort_key), bool)
                     and isinstance(cursor.get(sort_key), (int, float)))
        if not valid:
            raise ValueError("offset does not match this article listing, status, or sort order")


@dataclass(slots=True)
class ArticleCommentQueryDTO(BaseQueryDTO):
    def __post_init__(self):
        BaseQueryDTO.__post_init__(self)
        if self.offset is not None:
            cursor = decode_query_offset(self.offset)
            if (set(cursor) != {"pk", "sk"} or not cursor["pk"].startswith("POST#")
                    or not cursor["sk"].startswith("COMMENT#")):
                raise ValueError("offset does not match an article comment listing")
