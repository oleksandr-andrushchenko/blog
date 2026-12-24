from app_config import config
from category_utils import is_categories_indexable, is_category_indexable
from metadata_common import metadata_title, robots_directive, simple_metadata
from query_dtos import TopicQueryType
from topic_utils import is_topic_indexable, is_topics_indexable


def get_category_page_metadata(category):
    return _catalog_metadata(category, is_category_indexable(category))


def get_topic_page_metadata(topic):
    return _catalog_metadata(topic, is_topic_indexable(topic))


def get_new_guide_page_metadata(kind):
    return simple_metadata(f'New {kind}', subtitle=f'The {kind} name determines its permanent URL.')


def get_edit_category_page_metadata(category):
    return simple_metadata(f'Edit {category.name}', subtitle='Set the category name, description, and search summary')


def get_edit_topic_page_metadata(topic):
    return simple_metadata(f'Edit {topic.name}', subtitle='Update the topic name, description, and search summary')


def _catalog_metadata(entity, indexable):
    return {
        "title": f"{entity.meta_title or entity.name + ' — System Design'} | {config['site_name']}",
        "description": entity.meta_description or entity.description or f"Explore system design articles about {entity.name}.",
        "robots": robots_directive(indexable),
    }


def get_topics_page_metadata(query, topics=()):
    robots = robots_directive(is_topics_indexable(query, topics))
    if query is not None and query.prefix:
        result = simple_metadata('Search Topics',
            subtitle='Find topics by prefix, in alphabetical order',
            description='Search system design topics by prefix to find engineering concepts and related articles.')
        result['title'] = metadata_title('Search System Design Topics')
        result["robots"] = robots
        return result
    popular = query is not None and query.type == TopicQueryType.POPULAR
    heading = 'Popular Topics' if popular else 'Topics'
    result = simple_metadata(heading,
        subtitle=('Explore popular topics to find articles about the systems and engineering decisions that interest you'
                  if popular else 'Explore topics to find articles about the systems and engineering decisions that interest you'),
        description=('Explore popular system design topics and discover articles about backend engineering, architecture, and production systems.'
                     if popular else 'Explore system design topics and discover articles about backend engineering, architecture, and production systems.'))

    result['title'] = metadata_title('Popular System Design Topics' if popular else 'System Design Topics')
    result["robots"] = robots
    return result


def get_categories_page_metadata(query, categories):
    robots = robots_directive(is_categories_indexable(query, categories))
    if query and query.type == "popular":
        result = simple_metadata("Popular Categories",
            subtitle="Browse engineering areas ranked by published article count",
            description="Find the most active system design categories by the number of published articles in each area.")
        result["title"] = metadata_title("Popular System Design Categories")
        result["robots"] = robots
        return result
    result = simple_metadata('Categories',
        subtitle='Choose an engineering area to explore architecture, databases, distributed systems, and production practices',
        description='Find system design articles by category, including architecture, databases, distributed systems, cloud infrastructure, and reliability.')

    result['title'] = metadata_title('System Design Articles by Category')
    result["robots"] = robots
    return result
