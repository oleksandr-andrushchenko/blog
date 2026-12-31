"""Only reviewed, immutable project media may be attached to a matching reservation."""
from io import BytesIO
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock

from botocore.exceptions import ClientError
from PIL import Image
import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
for folder in ('shared', 'api-lambda', 'scripts'):
    sys.path.insert(0, str(ROOT / folder))

import app_config
import assign_social_creatives as assigner
import shared_utils
import social_creative
import social_scheduler


@pytest.fixture
def pack(tmp_path, monkeypatch):
    def static(_, key, absolute):
        return 'https://cdn.example/' + key

    monkeypatch.setattr(shared_utils, 'get_static_url', static)
    monkeypatch.setattr(social_creative, 'get_static_url', static)
    monkeypatch.setattr(app_config, 'get_static_s3_bucket', lambda: 'test-site')
    buffer = BytesIO()
    Image.new('RGB', (1080, 1350)).save(buffer, 'JPEG')
    (tmp_path / 'diagram.jpg').write_bytes(buffer.getvalue())
    return {'title': 'DNS', 'url': 'https://example.org/@user/dns', 'captions': {'threads': 'Why wait?'},
            'image': {'file': 'diagram.jpg', 'alt': 'A resolver may still have the old answer.'}}


def test_public_verification_is_required_even_for_an_existing_object(pack, tmp_path):
    creative, assets = assigner.prepare('threads', pack, tmp_path, 'threads-diagram-012345abcdef')
    key, content = next(iter(assets.items()))
    s3, http, verified = Mock(), Mock(), set()
    s3.put_object.side_effect = ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
    response = http.get.return_value
    response.status_code, response.headers, response.content = 200, {'Content-Type': 'image/jpeg'}, b'wrong'
    with pytest.raises(assigner.ReviewError):
        assigner.publish_assets(assets, verified, s3, http)
    assert not verified and s3.put_object.call_args.kwargs['IfNoneMatch'] == '*'
    assert http.get.call_args.args == (creative['images'][0],)
    assert http.get.call_args.kwargs['allow_redirects'] is False
    response.content = content
    assigner.publish_assets(assets, verified, s3, http)
    assigner.publish_assets(assets, verified, s3, http)
    assert verified == {key} and http.get.call_count == 2


def test_assignment_binds_review_to_operator_booking_and_caption(pack, tmp_path, monkeypatch, capsys):
    article, actor = SimpleNamespace(id='article', title='DNS'), SimpleNamespace(id='operator')
    monkeypatch.setattr(shared_utils, 'get_article', lambda _: article)
    monkeypatch.setattr(shared_utils, 'get_article_url', lambda *args, **kwargs: pack['url'])
    monkeypatch.setattr(shared_utils, 'utc_now', lambda: 100)
    monkeypatch.setattr(social_scheduler, '_review_caption', lambda *args: args[3])
    slot = {'job_id': 'job', 'caption_version': 'v1', 'scheduled_at': 200, 'editable': True}
    monkeypatch.setattr(social_scheduler, 'preview', lambda *args: slot)
    edit = Mock()
    monkeypatch.setattr(social_scheduler, 'edit_caption', edit)
    upload = Mock()
    monkeypatch.setattr(assigner, 'publish_assets', upload)
    row = {**slot, 'provider': 'threads', 'article_id': article.id, 'campaign': 'threads-diagram-012345abcdef'}
    args = (row, pack, tmp_path, actor)
    opts = {'verified': set(), 's3': None, 'http': None}
    assert assigner.assign(*args, apply=False, **opts) == 'edit_caption'
    row['review_sha256'] = json.loads(capsys.readouterr().out)['output']['review_sha256']
    for key, value in [(actor.__dict__, 'id'), (row, 'caption_version'), (pack['captions'], 'threads')]:
        original = key[value]
        key[value] = 'changed'
        with pytest.raises(assigner.ReviewError):
            assigner.assign(*args, apply=True, **opts)
        key[value] = original
    edit.assert_not_called()
    upload.assert_not_called()

    def save(*args, **kwargs):
        slot.update(caption_version='v2', caption=args[-1], creative=kwargs['creative'])
        return slot

    edit.side_effect = save
    assert assigner.assign(*args, apply=True, **opts) == 'edit_caption'
    assert assigner.assign(*args, apply=True, **opts) == 'skip'
    edit.assert_called_once()
    upload.assert_called_once()
