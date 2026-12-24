"""Provider-specific links for confirmed article shares."""

import re


_URL_PATTERNS = {
    'facebook': re.compile(r'https://www\.facebook\.com/[0-9]+(?:_[0-9]+)?'),
    'telegram': re.compile(r'https://t\.me/(?:[A-Za-z0-9_]+|c/[0-9]+)/[0-9]+'),
    'threads': re.compile(r'https://(?:www\.)?threads\.(?:com|net)/@[A-Za-z0-9._]+/post/[A-Za-z0-9_-]+/?'),
    'instagram': re.compile(r'https://(?:www\.)?instagram\.com/(?:p|reel)/[A-Za-z0-9_-]+/?'),
    'pinterest': re.compile(r'https://www\.pinterest\.com/pin/[0-9]+/?'),
    'x': re.compile(r'https://x\.com/i/status/[0-9]+'),
    'tiktok': re.compile(r'https://www\.tiktok\.com/@[A-Za-z0-9._]+/(?:photo|video)/[0-9]+'),
    'linkedin': re.compile(r'https://www\.linkedin\.com/feed/update/urn:li:(?:share|ugcPost):[0-9]+/?'),
}


def confirmed_social_post_url(provider, url):
    pattern = _URL_PATTERNS.get(provider)
    if pattern and isinstance(url, str) and len(url) <= 512 and pattern.fullmatch(url):
        return url
    return None


def read_share_history(records, *, owner_id=None):
    if not isinstance(records, dict):
        return {}
    return {
        provider: {**record, 'post_url': confirmed_social_post_url(provider, record.get('post_url'))}
        for provider, record in records.items()
        if isinstance(record, dict) and (owner_id is None or record.get('owner_id') == owner_id)
    }
