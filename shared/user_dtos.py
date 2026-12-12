import re
from dataclasses import dataclass
from enum import StrEnum

from basic_dtos import BaseDTO, UNSET
from query_dtos import UserStatus
from validation import validate_http_url
from crypto_wallets import validate_crypto_wallets
from support_links import validate_support_links


@dataclass(slots=True)
class UpdateUserDTO(BaseDTO):
    name: str | None | object = UNSET
    username: str | None | object = UNSET
    avatar_action: str | None | object = UNSET
    avatar_filename: str | None | object = UNSET
    headline: str | None | object = UNSET
    about: str | None | object = UNSET
    website: str | None | object = UNSET
    address: str | None | object = UNSET
    github_username: str | None | object = UNSET
    crypto_wallets: list | object = UNSET
    support_links: list | object = UNSET
    telegram_show_on_user_page: bool | object = UNSET
    telegram_show_on_articles_pages: bool | object = UNSET
    threads_show_on_user_page: bool | object = UNSET
    threads_show_on_articles_pages: bool | object = UNSET
    pinterest_show_on_user_page: bool | object = UNSET
    pinterest_show_on_articles_pages: bool | object = UNSET
    notify_direct_messages: bool | object = UNSET
    notify_article_status: bool | object = UNSET
    notify_user_impressions: bool | object = UNSET
    notify_article_impressions: bool | object = UNSET
    notify_topic_articles: bool | object = UNSET
    notify_article_comments: bool | object = UNSET
    notify_comment_impressions: bool | object = UNSET
    notify_article_shares: bool | object = UNSET
    notify_article_bookmarks: bool | object = UNSET

    def __post_init__(self):
        from integration_profiles import VISIBILITY_FIELDS
        for name in VISIBILITY_FIELDS:
            value = getattr(self, name)
            if value is not UNSET and type(value) is not bool:
                raise ValueError(f'{name} must be true or false')

        if self.crypto_wallets is not UNSET:
            self.crypto_wallets = validate_crypto_wallets(self.crypto_wallets)
        if self.support_links is not UNSET:
            self.support_links = validate_support_links(self.support_links)
        for field in ('notify_direct_messages', 'notify_article_status', 'notify_user_impressions', 'notify_article_impressions', 'notify_topic_articles', 'notify_article_comments', 'notify_comment_impressions', 'notify_article_shares', 'notify_article_bookmarks'):
            value = getattr(self, field)
            if value is not UNSET and type(value) is not bool:
                raise ValueError(f'{field} must be true or false')
        if self.name is not UNSET:
            if self.name is None or not 1 <= len(self.name) <= 100:
                raise ValueError("invalid name length")
        if self.username is not UNSET and self.username is not None:
            self.username = self.username.strip()
            if not 3 <= len(self.username) <= 30 or not re.fullmatch(r"[a-z0-9-]+", self.username):
                raise ValueError("invalid username")
            if self.username.startswith("-") or self.username.endswith("-") or "--" in self.username:
                raise ValueError("invalid username")
        if self.avatar_action is not UNSET and self.avatar_action not in (None, "delete", "replace", "keep"):
            raise ValueError("invalid avatar action")
        for value, maximum in ((self.headline, 150), (self.about, 2000), (self.website, 255), (self.address, 255),
                               (self.github_username, 39)):
            if value is not UNSET and value is not None and len(value) > maximum:
                raise ValueError("value is too long")
        if self.website is not UNSET:
            self.website = validate_http_url(self.website)
        if self.github_username is not UNSET and self.github_username is not None:
            value = self.github_username.split("github.com/", 1)[-1].strip("/").split("/")[0].lower()
            if not re.fullmatch(r"[a-z0-9-]+", value) or value.startswith("-") or value.endswith("-") or "--" in value:
                raise ValueError("invalid GitHub username")
            self.github_username = value


class UserImpressionAction(StrEnum):
    FOLLOW = "follow"
    BLOCK = "block"


BAN_DURATIONS_MS = {'1h': 3_600_000, '1d': 86_400_000, '1w': 604_800_000, 'forever': None}


@dataclass(slots=True)
class UpdateUserStatusDTO(BaseDTO):
    status: UserStatus
    comment: str | None = None
    ban_duration: str | object = UNSET

    def __post_init__(self):
        self.status = UserStatus(self.status)
        if self.status == UserStatus.BANNED:
            if not isinstance(self.comment, str) or not self.comment.strip():
                raise ValueError("Comment is required when banning a user")
            self.comment = self.comment.strip()
        if self.ban_duration is not UNSET and (
            self.status != UserStatus.BANNED or not isinstance(self.ban_duration, str)
            or self.ban_duration not in BAN_DURATIONS_MS
        ):
            raise ValueError("Choose a ban duration of 1 hour, 1 day, 1 week, or forever")


@dataclass(slots=True)
class UpdateUserImpressionDTO(BaseDTO):
    action: UserImpressionAction

    def __post_init__(self):
        self.action = UserImpressionAction(self.action)
