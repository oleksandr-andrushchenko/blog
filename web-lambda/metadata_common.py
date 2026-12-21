"""Shared formatting for web page metadata."""
import re

from app_config import config
from shared_utils import html_to_text


def robots_directive(indexable, *, nofollow=False):
    if indexable:
        return "index, follow"
    return "noindex, nofollow" if nofollow else "noindex, follow"


def description_summary(*parts, target=190):
    """Prefer complete sentences; the reading budget is not a search-engine limit."""
    sentences = []
    for part in parts:
        text = ' '.join(html_to_text(part or '').split())
        if not text:
            continue
        if not re.search(r'[.!?…][\"\u201d\u2019\)\]]?$', text):
            text = text.rstrip(' ,;:') + '.'
        for sentence in re.split(r'(?<=[.!?…])\s+', text):
            if sentences and len(' '.join([*sentences, sentence])) > target:
                return ' '.join(sentences)
            sentences.append(sentence)
    return ' '.join(sentences)


def count_prefix(count):
    """Only prefix known matching totals, never a page size or an inferred count."""
    if isinstance(count, (bool, str)) or count is None:
        return ''
    try:
        value = int(count)
        return f'{value:,}+ ' if value == count and value > 15 else ''
    except (ValueError, TypeError, OverflowError):
        return ''


def metadata_title(heading, *, count=None):
    return f"{count_prefix(count)}{heading} | {config['site_name']}"


def simple_metadata(title, *, subtitle='', description=None, indexable=False, nofollow=True):
    return {'title': metadata_title(title), 'heading': title, 'subtitle': subtitle,
            'description': description_summary(subtitle) if description is None else description,
            'robots': robots_directive(indexable, nofollow=nofollow)}
