"""Establish site totals after all counter-aware writers are deployed."""
import argparse
import json

from rebuild_bookmark_counts import bootstrap, scan


def rebuild(table, *, apply=False):
    from shared_utils import utc_now
    from site_statistics import COUNTERS, KEY

    before = table.get_item(Key=KEY, ConsistentRead=True).get("Item", {})
    totals = dict.fromkeys(COUNTERS, 0)
    for item in scan(table, "pk, sk, post_status_pk, tag_type_pk, user_status_pk"):
        pk = item["pk"]
        if pk == "CATEGORY":
            totals["categories_count"] += 1
        elif item["sk"] == "META":
            if pk.startswith("POST#") and item.get("post_status_pk") == "POST#published":
                totals["published_articles_count"] += 1
            elif pk.startswith("POST_TAG#") and item.get("tag_type_pk") == "POST_TAG":
                totals["topics_count"] += 1
            elif pk.startswith("USER#") and item.get("user_status_pk") == "USER#active":
                totals["users_count"] += 1

    current = {name: int(before.get(name, 0)) for name in COUNTERS}
    changed = not before.get("initialized") or current != totals
    if apply and changed:
        values = {":" + name: count for name, count in totals.items()}
        values.update({":ready": True, ":now": utc_now(), ":one": 1})
        guard = "attribute_not_exists(#revision)"
        if "revision" in before:
            guard = "#revision = :previous"
            values[":previous"] = before["revision"]
        assignments = ", ".join(f"{name} = :{name}" for name in totals)
        table.update_item(
            Key=KEY, ConditionExpression=guard,
            UpdateExpression=f"SET {assignments}, initialized = :ready, updated_at = :now ADD #revision :one",
            ExpressionAttributeNames={"#revision": "revision"}, ExpressionAttributeValues=values,
        )
    return {"before": current, "totals": totals, "changed": changed, "applied": apply and changed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.production:
        target = bootstrap(production=True)
    else:
        from app_config import is_prod
        if is_prod():
            parser.error("Production requires --production")
        from shared_utils import get_dynamodb_table
        target = get_dynamodb_table()
    print(json.dumps(rebuild(target, apply=args.apply)))
