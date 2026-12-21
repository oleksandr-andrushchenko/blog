from app_config import config
from metadata_common import count_prefix, description_summary, metadata_title, robots_directive, simple_metadata
from query_dtos import ArticleStatus, UserQueryType, UserStatus
from user_utils import is_user_indexable, is_users_indexable


def get_users_page_metadata(query, users):
    robots = robots_directive(is_users_indexable(query, users), nofollow=query.status != UserStatus.ACTIVE)
    if query.status != UserStatus.ACTIVE:
        result = simple_metadata('Banned Users', subtitle='Browse banned user profiles', description='Browse banned user profiles.')
        result['robots'] = robots
        return result
    popular = query.type == UserQueryType.POPULAR
    result = simple_metadata('Popular Users' if popular else 'Latest Users',
        subtitle=('Explore popular community members, visit their profiles, and discover the articles they share'
                  if popular else 'Meet the newest members and explore their profiles and shared articles'),
        description=('Discover popular members of the system design community and explore their public profiles and articles.'
                     if popular else 'Meet the newest members of the system design community and explore their public profiles and articles.'))

    result['robots'] = robots
    result['title'] = metadata_title('Popular System Design Community Members' if popular else 'System Design Community')
    return result


def get_user_page_metadata(user, query):
    identity = user.name + (f' (@{user.username})' if user.username else '')
    count = user.published_articles_count if query.status == ArticleStatus.PUBLISHED else None
    intro = f'{count_prefix(count)}Articles by {identity}' if count else f"View {identity} on {config['site_name']}"
    result = simple_metadata(user.name, description=description_summary(intro, user.headline, user.about))
    result['title'] = metadata_title(f'Articles by {user.name}' if count else user.name, count=count)
    private = user.status != UserStatus.ACTIVE or query.status != ArticleStatus.PUBLISHED
    result['robots'] = robots_directive(is_user_indexable(user, query), nofollow=private)
    return result


def get_edit_user_page_metadata(user):
    return simple_metadata(f'Edit {user.name}', subtitle='Manage public profile details and account settings')
