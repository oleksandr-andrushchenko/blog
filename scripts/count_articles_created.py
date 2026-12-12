"""Count articles created on a UTC date, grouped by their current status."""

import argparse
from datetime import UTC, date, datetime, time, timedelta
import json

from maintenance_storage import configure_storage


def count_articles(table, day, now):
    from boto3.dynamodb.conditions import Key
    from query_dtos import ArticleStatus

    now = now.astimezone(UTC)
    midnight = datetime.combine(day, time.min, tzinfo=UTC)
    start = int(midnight.timestamp() * 1000)
    counts = {status.value: 0 for status in ArticleStatus}
    if day <= now.date():
        end = (int(now.timestamp() * 1000) if day == now.date()
               else int((midnight + timedelta(days=1)).timestamp() * 1000) - 1)
        for status in counts:
            query = {
                "IndexName": "POSTS_BY_STATUS_CREATED_AT_2",
                "KeyConditionExpression": Key("post_status_pk").eq(f"POST#{status}") &
                                          Key("created_at").between(start, end),
                "Select": "COUNT",
            }
            while True:
                page = table.query(**query)
                counts[status] += page["Count"]
                if not page.get("LastEvaluatedKey"):
                    break
                query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return {
        "date_utc": day.isoformat(),
        "queried_at_utc": now.isoformat(timespec="milliseconds"),
        "articles": sum(counts.values()),
        "articles_by_current_status": counts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", nargs="?", type=date.fromisoformat, help="YYYY-MM-DD (default: today in UTC)")
    args = parser.parse_args()
    configure_storage()

    from shared_utils import get_dynamodb_table

    now = datetime.now(UTC)
    print(json.dumps(count_articles(get_dynamodb_table(), args.day or now.date(), now)))


if __name__ == "__main__":
    main()
