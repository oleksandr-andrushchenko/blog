"""Draft and validate the editable body of a scheduled project post."""
import re
from datetime import datetime, timezone

from shared_utils import get_article_url, html_to_text
from social_creative import campaign_url
from validation import validate_catalog_text
from web import HTTPException

_LINK = re.compile(r'\b(?:[a-z][a-z0-9+.-]*://|www\.)\S*', re.I)
_INLINE_LIMITS = {'threads': 500, 'instagram': 2200, 'linkedin': 3000}


def _limit(provider, article, campaign=None):
    if provider == 'telegram':
        from telegram_service import article_caption_limit

        if campaign and campaign.startswith('telegram-quiz-'):
            return article_caption_limit(article, quiz=True)
        return article_caption_limit(article)
    if provider in _INLINE_LIMITS:
        link = campaign_url(get_article_url(None, article, absolute=True), campaign)
        return _INLINE_LIMITS[provider] - 2 - len(link.encode('utf-16-le')) // 2
    if provider == 'x':
        return 255  # 280 less a 23-character shortened link and two newlines.
    if provider == 'pinterest':
        return 800  # The Pin has a separate link field.
    if provider == 'facebook-page':
        return 4000
    raise HTTPException(422, 'This destination does not support scheduled captions')


def _units(provider, text):
    if provider == 'x':
        return sum(1 if ord(char) <= 0x10ff else 2 for char in text)
    return len(text.encode('utf-16-le')) // 2


def validate_caption(provider, article, caption, *, campaign=None):
    try:
        body = validate_catalog_text(caption).replace('\r\n', '\n').replace('\r', '\n').strip()
    except ValueError:
        raise HTTPException(422, 'Enter a plain text caption') from None
    if not body or _LINK.search(body):
        raise HTTPException(422, 'Enter a caption without links. The article link is added automatically.')
    if re.search(r'</?[a-z][^>]*>|[\u202a-\u202e\u2066-\u2069]', body, re.I):
        raise HTTPException(422, 'Use plain text without markup or direction overrides')
    limit = _limit(provider, article, campaign)
    if _units(provider, body) > limit:
        raise HTTPException(422, 'Shorten the caption to fit this destination')
    return body


def freshness_warning(article, scheduled_at, caption=''):
    year = datetime.fromtimestamp(int(scheduled_at) / 1000, tz=timezone.utc).year
    text = f'{article.title} {html_to_text(article.preview)} {caption}'
    older = sorted({value for value in re.findall(r'\b20\d{2}\b', text) if int(value) < year})
    if older:
        return f'This post refers to {", ".join(older)}. Check that it still applies in {year}.'
    if re.search(r'\b(today|yesterday|tomorrow|this (week|month|year)|latest|just released|new article)\b', text, re.I):
        return 'Check that time-sensitive wording will still be accurate on the scheduled date.'
    return None


def _question(title, sentences):
    for sentence in sentences:
        if sentence.endswith('?'):
            return sentence
    if '?' in title:
        return title.split('?', 1)[0] + '?'
    if re.search(r'\b(vs|versus|compare|comparison)\b', title, re.I):
        return 'Which constraint would change your choice?'
    if title.lower().startswith('how to '):
        action = title[7:].split(':', 1)[0].rstrip('.')
        if action:
            return f'How would you {action[0].lower() + action[1:]}?'
    if re.search(r'\b(failure|failures|recovery|reliability|outage)\b', title, re.I):
        return 'Which failure would you simulate first?'
    if re.search(r'\b(scale|scaling|latency|performance)\b', title, re.I):
        return 'What would you measure before changing the design?'
    return 'What would make you choose a different approach?'


def caption_preview(provider, article, scheduled_at, *, campaign=None):
    """Suggest copy from the published title and preview only. Reviewed copy is never clipped."""
    limit = _limit(provider, article, campaign)
    if limit <= 0:
        raise HTTPException(422, 'Article details leave no room for a caption on this destination')
    title = _LINK.sub('', article.title).strip()
    preview = _LINK.sub('', html_to_text(article.preview)).strip()
    sentences = re.split(r'(?<=[.!?])\s+', preview)[:2]
    question = _question(title, sentences)
    details = [sentence for sentence in sentences if sentence and sentence != question]
    lead = details[0] if details else title
    summary = ' '.join(details) or title

    if provider == 'linkedin':
        parts = [title, summary, question if question not in title else '']
    elif provider == 'instagram':
        parts = [question, summary, 'Save this for your next design review.']
    elif provider == 'threads':
        parts = [lead, question]
    elif provider == 'x':
        parts = [question, lead]
    elif provider == 'facebook-page':
        parts = [summary, question]
    elif provider == 'pinterest':
        parts = [preview or title]
    else:
        parts = [summary if summary != title else '', question if question not in title else '']

    body = '\n\n'.join(dict.fromkeys(part for part in parts if part))
    if not body or _units(provider, body) > limit:
        body = next((part for part in (lead, title, question) if part and _units(provider, part) <= limit), '')
    return {'caption': body, 'caption_limit': limit, 'freshness_warning': freshness_warning(article, scheduled_at, body)}
