"""Compatibility for saved topic fields, older requests, and bookmarkable URLs."""

from urllib.parse import quote


TOPICS_STORAGE_FIELD = "tags"
TOPIC_NOTIFICATION_STORAGE_FIELD = "notify_tag_articles"
TOPIC_STORAGE_NAMES = {
    "topics": TOPICS_STORAGE_FIELD,
    "notify_topic_articles": TOPIC_NOTIFICATION_STORAGE_FIELD,
}
LEGACY_TOPIC_PERMISSIONS = {
    "read_post_tag": "read_post_topic",
    "update_post_tag": "update_post_topic",
}


def legacy_topic_location(request):
    path = request.url.path
    for old, canonical in (
        ("/post-tags", "/topics"),
        ("/tags-fragment", "/topics-fragment"),
        ("/tag-subscriptions", "/topic-subscriptions"),
        ("/tags", "/topics"),
    ):
        if path == old or path.startswith(old + "/"):
            target = quote(canonical + path[len(old):], safe="/:@-._~!$&'()*+,;=")
            return target + (f"?{request.url.query}" if request.url.query else "")
    return None
