"""Site-wide counters shared by catalog readers and transactional writers."""

from dataclasses import dataclass, fields

KEY = {"pk": "SITE", "sk": "STATISTICS"}


@dataclass(frozen=True, slots=True)
class SiteStatistics:
    published_articles_count: int
    categories_count: int
    topics_count: int
    users_count: int


COUNTERS = tuple(field.name for field in fields(SiteStatistics))


def get_site_statistics() -> SiteStatistics | None:
    """Ignore partial deltas until a guarded rebuild has established the baseline."""
    from shared_utils import get_dynamodb_item

    record = get_dynamodb_item(KEY["pk"], KEY["sk"], consistent_read=True)
    if not record or not record.get("initialized"):
        return None
    return SiteStatistics(**{name: int(record[name]) for name in COUNTERS})


def add_site_counts(writes, **deltas):
    """Merge bulk changes into a single atomic ADD per transaction, including the rebuild guard."""
    from shared_utils import add_dynamodb_update_transact

    if deltas.keys() - COUNTERS:
        raise ValueError("Unknown site counter")
    deltas = {name: delta for name, delta in deltas.items() if delta}
    if not deltas:
        return
    update = next((write["Update"] for write in writes if write.get("Update", {}).get("Key") == KEY), None)
    if update is None:
        add_dynamodb_update_transact(writes, (KEY["pk"], KEY["sk"]), deltas={"revision": 1, **deltas})
        return
    for name, delta in deltas.items():
        alias, token = f"#delta_{name}", f":delta_{name}"
        if alias not in update["ExpressionAttributeNames"]:
            update["ExpressionAttributeNames"][alias] = name
            update["ExpressionAttributeValues"][token] = 0
            update["UpdateExpression"] += f", {alias} {token}"
        update["ExpressionAttributeValues"][token] += delta
