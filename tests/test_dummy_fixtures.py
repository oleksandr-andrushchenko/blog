"""Exercise the request-less CLI used by recreate-local-dynamodb."""
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import filetype
import pytest
from PIL import Image

from test_utils import TEST_DYNAMODB_TABLE, dynamodb_table, recreate_dynamodb_table


FIXTURE_IMAGES = {
    'aedecb19-0624-4dc0-a40a-226099cca935_640x640.webp': (640, 640),
    'a7ad8a2f-a10b-42ab-949a-2f0289b51198_640x640.webp': (640, 640),
    'bf170c2e-8569-464e-bd60-52007808d166_540x960.webp': (540, 960),
    'f1f76e3c-1e14-46a5-ac93-4318e28c462c_960x540.webp': (960, 540),
}


def test_dummy_media_set_is_complete_and_valid():
    project_root = Path(os.getenv("PROJECT_ROOT", Path(__file__).parents[1]))
    static = project_root / 'static'
    images = FIXTURE_IMAGES
    videos = {'8e0cfa67-ec77-4175-a26a-5c58f4876959.mp4', '414f4b09-0464-4df9-8909-b509f537d163.mp4'}
    assert not list(static.glob('dummy-*'))
    assert all((static / filename).is_file() for filename in images.keys() | videos)
    for filename, size in images.items():
        with Image.open(static / filename) as image:
            assert image.format == 'WEBP'
            assert image.size == size
            image.verify()
    for filename in videos:
        kind = filetype.guess(str(static / filename))
        assert kind is not None and kind.mime == 'video/mp4'


@pytest.mark.functional
def test_dummy_fixture_cli_completes_without_http_request(tmp_path):
    recreate_dynamodb_table()
    project_root = Path(os.getenv("PROJECT_ROOT", Path(__file__).parents[1]))
    result = subprocess.run(
        [sys.executable, str(project_root / "scripts/generate_dummy_fixtures.py")],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(str(project_root / path) for path in (
                "shared", "api-lambda", "scripts")),
            "DYNAMODB_TABLE": TEST_DYNAMODB_TABLE,
            "APP_STAGE": "local",
            "FUNCTION_TEMPLATES_DIR": str(project_root / "api-lambda/templates"),
            "WEB_BASE_URL": os.environ['WEB_TEST_BASE_URL'],
            "API_BASE_URL": os.environ['API_TEST_BASE_URL'],
            "EMAIL_FILES_DIR": str(tmp_path / "emails"),
            "TELEGRAM_BOT_TOKEN": "",
            "TELEGRAM_CHAT_ID": "",
        },
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    email_failures = [line for line in (result.stdout + result.stderr).splitlines() if 'email failed' in line]
    assert not email_failures, email_failures
    assert list((tmp_path / 'emails').glob('*.eml'))

    statuses = Counter()
    catalog_entities = Counter()
    featured_guides = {}
    guide_fields = ("meta_title", "long_description", "use_cases", "engineering_tips", "faq", "resources", "official_url")
    articles_with_images = 0
    authors, covers, metadata, selections, receipts = set(), set(), set(), set(), set()
    activity = Counter()
    videos = {"8e0cfa67-ec77-4175-a26a-5c58f4876959.mp4", "414f4b09-0464-4df9-8909-b509f537d163.mp4"}
    cursor = {}
    while True:
        page = dynamodb_table.scan(**cursor)
        for item in page.get("Items", []):
            if item['pk'] == 'CATEGORY' or (item['pk'].startswith('POST_TAG#') and item['sk'] == 'META'):
                kind = 'category' if item['pk'] == 'CATEGORY' else 'topic'
                catalog_entities[kind] += 1
                for field in ('description', 'meta_description'):
                    assert item.get(field), (item['pk'], field)
                    assert len(item[field]) <= 1000
                    assert '<' not in item[field] and '>' not in item[field]
                assert item['description'] != item['meta_description']
                assert not item['description'].endswith('.')
                if (item['pk'], item['sk']) in {("CATEGORY", "distributed-systems"), ("POST_TAG#event-driven", "META")}:
                    featured_guides[kind] = item

            for field in ('avatar_filename', 'image_filename'):
                if item.get(field):
                    assert item[field] in FIXTURE_IMAGES, (item['pk'], field, item[field])
                    assert (project_root / 'static' / item[field]).is_file()
            if item["pk"].startswith("ACCOUNT_DELETE#"):
                receipts.add(item["state"])
            if item["pk"].startswith("USER#") and item["sk"] == "META":
                activity["creator"] += bool(item.get("support_links") and item.get("crypto_wallets"))
                activity["banned"] += item["status"] == "banned"
            for prefix in ("BOOKMARK#", "MESSAGE#", "DM_READ#"):
                activity[prefix] += item["sk"].startswith(prefix)
            activity["reply"] += bool(item.get("reply_to_id"))
            if item["pk"].startswith("POST#") and item["sk"] == "META":
                if item["status"] == "published":
                    authors.add(item["user_id"])
                    covers.add(item.get("image_filename"))
                    metadata.add((bool(item.get("source")), bool(item.get("generation"))))
                    videos = {name for name in videos if name not in item["content"]}
                    for field in ("support_providers", "support_wallets"):
                        value = item.get(field)
                        selections.add((field, None if value is None else bool(value)))
                    activity["share"] += bool(item.get("shares_counts"))
                    activity["support"] += bool(item.get("support_link_click_counts"))
                statuses[item["status"]] += 1
                if '<img ' in item.get('content', ''):
                    assert item.get('image_filename'), item['pk']
                    articles_with_images += 1
        if not page.get("LastEvaluatedKey"):
            break
        cursor = {"ExclusiveStartKey": page["LastEvaluatedKey"]}
    assert statuses == {"published": 96, "unpublished": 3, "rejected": 3}
    statistics = dynamodb_table.get_item(Key={"pk": "SITE", "sk": "STATISTICS"}, ConsistentRead=True)["Item"]
    assert statistics["initialized"] is True
    assert statistics["published_articles_count"] == statuses["published"]
    assert statistics["categories_count"] == catalog_entities["category"]
    assert statistics["topics_count"] == catalog_entities["topic"]
    assert statistics["users_count"] == len(authors)
    assert len(authors) == 8
    assert covers == set(FIXTURE_IMAGES) | {None}
    assert not videos
    assert metadata == {(False, False), (True, False), (False, True), (True, True)}
    assert selections == {(field, state) for field in ("support_providers", "support_wallets")
                          for state in (None, False, True)}
    assert receipts == {"pending", "complete"}
    assert activity["banned"] == 4
    assert all(activity[key] for key in ("creator", "BOOKMARK#", "MESSAGE#", "DM_READ#", "reply", "share", "support"))
    assert articles_with_images > 0
    assert catalog_entities == {"category": 16, "topic": 24}
    assert set(featured_guides) == {"category", "topic"}
    for kind, item in featured_guides.items():
        assert all(item.get(field) for field in guide_fields)
        assert item.get("image_filename") in FIXTURE_IMAGES
        count_field = "published_articles_count" if kind == "category" else "posts_count"
        assert item[count_field] >= 3
