"""Compatibility for saved topic fields, permissions, and older requests."""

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
