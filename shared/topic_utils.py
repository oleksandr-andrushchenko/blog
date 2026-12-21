from catalog_indexing import has_indexable_article_count


def is_topic_indexable(topic):
    return has_indexable_article_count(topic.articles_count)


def is_topics_indexable(query, topics):
    return bool(topics) and query.type == query.DEFAULT_TYPE and not query.prefix and not query.offset
