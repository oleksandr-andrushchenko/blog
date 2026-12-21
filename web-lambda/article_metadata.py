from article_utils import is_article_indexable, is_articles_indexable
from metadata_common import description_summary, metadata_title, robots_directive, simple_metadata
from query_dtos import ArticleQueryType, ArticleStatus
from shared_utils import html_to_text


def get_article_page_metadata(article):
    return simple_metadata(article.title, description=description_summary(article.preview or article.title),
                           indexable=is_article_indexable(article))


def get_new_article_page_metadata():
    return simple_metadata('New Article', subtitle='Share a technical article with the explanations and examples readers need')


def get_edit_article_page_metadata(article):
    return simple_metadata(f'Edit {article.title}', subtitle='Update your explanations, examples, and article details')


def get_articles_page_metadata(query, articles, *, category=None, topic=None, topic_names=None,
                               sample_count=None, total_count=None):
    names = topic_names or query.topics
    names = [name if name != slug else slug.title() for name, slug in zip(names, query.topics)]
    topic_label = ' and '.join(names)
    category_name = category.name if category else (query.category.title() if query.category else None)
    category_context = category_name if category_name and topic_label else None
    subject = topic_label or category_name
    order = 'Popular' if query.type == ArticleQueryType.POPULAR else None
    status = query.status.title() if query.status != ArticleStatus.PUBLISHED else None
    heading = ' '.join(value for value in (order, subject, status, 'Articles') if value)
    if category_context:
        heading += f' in {category_context}'
    single_entity = (category if category and not query.topics else
                     topic if len(query.topics) == 1 and not query.category else None)
    guide = html_to_text(getattr(single_entity, 'description', ''))
    if not guide and category:
        guide = html_to_text(category.description)
    saved_meta = html_to_text(getattr(single_entity, 'meta_description', ''))
    scope = (f'Articles about {subject}' if subject else
             'System design articles ranked by community feedback' if order else
             'The newest articles about system design, backend engineering, and production systems')
    if category_context:
        scope += f' in {category_context}'
    subtitle = guide or (scope if subject else
                        'Browse system design articles ranked by community feedback' if order else
                        'Explore the newest articles about architecture, databases, distributed systems, and production practices')
    result = simple_metadata(heading, subtitle=subtitle,
                             description=description_summary(saved_meta or scope, guide if not saved_meta else ''))
    count = None
    if query.status == ArticleStatus.PUBLISHED:
        if not query.category and not query.topics:
            count = total_count
        elif category and not query.topics:
            count = getattr(category, 'published_articles_count', None)
        elif topic and len(query.topics) == 1 and not query.category:
            count = getattr(topic, 'articles_count', None)
    indexable = is_articles_indexable(query, len(articles), sample_count=sample_count)
    result["robots"] = robots_directive(indexable, nofollow=query.status != ArticleStatus.PUBLISHED)
    result['title'] = metadata_title(heading, count=count)
    return result
