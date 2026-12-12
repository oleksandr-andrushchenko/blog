"""Verify UTC day boundaries and paginated status counts."""

from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import sys

project_root = Path(os.environ.get("PROJECT_ROOT", Path(__file__).resolve().parents[1]))
for directory in ("shared", "scripts"):
    sys.path.insert(0, str(project_root / directory))

from count_articles_created import count_articles


def test_counts_all_pages_and_uses_utc_creation_bounds():
    now = datetime(2026, 12, 11, 18, 30, tzinfo=UTC)
    day = now.date() - timedelta(days=1)
    cursor = {"pk": "POST#one"}

    class Table:
        def query(self, *, IndexName, Select, KeyConditionExpression, ExclusiveStartKey=None):
            assert IndexName == "POSTS_BY_STATUS_CREATED_AT_2" and Select == "COUNT"
            partition, bounds = KeyConditionExpression.get_expression()["values"]
            status = partition.get_expression()["values"][1]
            _, start, end = bounds.get_expression()["values"]
            assert start == int(datetime(2026, 12, 10, tzinfo=UTC).timestamp() * 1000)
            assert end == start + 86_400_000 - 1
            if status == "POST#published":
                if ExclusiveStartKey is None:
                    return {"Count": 2, "LastEvaluatedKey": cursor}
                assert ExclusiveStartKey == cursor
                return {"Count": 3}
            assert ExclusiveStartKey is None
            return {"Count": int(status == "POST#unpublished")}

    result = count_articles(Table(), day, now)
    assert result["date_utc"] == day.isoformat()
    assert result["articles"] == 6
    assert result["articles_by_current_status"] == {"published": 5, "unpublished": 1, "rejected": 0}
    assert count_articles(None, now.date() + timedelta(days=1), now)["articles"] == 0
