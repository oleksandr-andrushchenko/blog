"""Reviewed, immutable media and anonymous attribution for scheduled project posts."""
import re
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

from shared_utils import get_static_url
from validation import validate_catalog_text
from web import HTTPException


FORMATS = {
    'facebook-page': 'diagram', 'threads': 'diagram', 'instagram': 'carousel', 'telegram': 'quiz',
    'x': 'diagram', 'pinterest': 'diagram',
}
CAMPAIGN = re.compile(r'(facebook-page|threads|instagram|telegram|x|linkedin|pinterest)-'
                      r'(standard|diagram|carousel|quiz|document)-[0-9a-f]{12}')


def campaign_url(url, campaign):
    if campaign is None:
        return url
    if not isinstance(campaign, str) or not CAMPAIGN.fullmatch(campaign):
        raise HTTPException(422, 'Invalid social campaign')
    parts = urlsplit(url)
    if parts.query or parts.fragment:
        raise HTTPException(422, 'Use a canonical article URL')
    return urlunsplit(parts._replace(query='sdp=' + campaign))


def _text(value, limit, *, multiline=False):
    if not isinstance(value, str):
        raise HTTPException(422, 'Enter plain text for the social post')
    try:
        text = validate_catalog_text(value).strip()
    except ValueError:
        raise HTTPException(422, 'Enter plain text for the social post') from None
    if (not text or text != value or len(text.encode('utf-16-le')) // 2 > limit
            or re.search(r'(?:[a-z][a-z0-9+.-]*://|www\.|</?[a-z][^>]*>|[\u202a-\u202e\u2066-\u2069])', text, re.I)
            or '\r' in text or text.count('\n') > int(multiline)):
        raise HTTPException(422, 'Check the length and formatting of the social post')


def _quiz(data):
    if not isinstance(data, dict) or set(data) != {'question', 'options', 'correct_index', 'explanation'}:
        raise HTTPException(422, 'Review the quiz before scheduling')
    _text(data['question'], 300)
    _text(data['explanation'], 180, multiline=True)
    options, index = data['options'], data['correct_index']
    if not isinstance(options, list) or not 2 <= len(options) <= 10:
        raise HTTPException(422, 'Choose between 2 and 10 options')
    for option in options:
        _text(option, 100)
    if (len({value.casefold() for value in options}) != len(options) or type(index) not in (int, Decimal)
            or not 0 <= index < len(options) or int(index) != index):
        raise HTTPException(422, 'Choose one correct answer from distinct options')
    return {**data, 'correct_index': int(index)}


def validate_creative(provider, creative):
    if creative is None:
        return None
    if not isinstance(creative, dict) or provider not in (*FORMATS, 'linkedin'):
        raise HTTPException(422, 'Invalid scheduled creative')
    campaign, kind = creative.get('campaign'), creative.get('format')
    match = CAMPAIGN.fullmatch(campaign) if isinstance(campaign, str) else None
    if not match or match.groups() != (provider, kind):
        raise HTTPException(422, 'Campaign does not match this post')
    if kind == 'standard' and set(creative) == {'campaign', 'format'}:
        return creative
    fields = {'campaign', 'format', 'images', 'alt_text'}
    if kind == 'quiz':
        fields.add('quiz')
    if kind != FORMATS.get(provider) or set(creative) != fields:
        raise HTTPException(422, 'Choose a supported media format for this destination')
    images, labels = creative['images'], creative['alt_text']
    count = 6 if kind == 'carousel' else 1
    if not all(isinstance(items, list) and len(items) == count for items in (images, labels)):
        raise HTTPException(422, 'Provide each image and its description')
    for url in images:
        filename = url.rsplit('/', 1)[-1] if isinstance(url, str) else ''
        if (not re.fullmatch(r'[a-f0-9]{64}\.jpg', filename)
                or url != get_static_url(None, 'social-lessons/' + filename, absolute=True)
                or not url.startswith('https://')):
            raise HTTPException(422, 'Choose a reviewed project image')
    if len(set(images)) != count:
        raise HTTPException(422, 'Choose distinct carousel slides')
    for label in labels:
        _text(label, 1000)
    if kind == 'quiz':
        return {**creative, 'quiz': _quiz(creative['quiz'])}
    return creative
