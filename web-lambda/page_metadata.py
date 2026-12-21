"""Metadata for the homepage, informational pages and site utilities."""
from app_config import config, get_publisher_enabled
from metadata_common import metadata_title, robots_directive, simple_metadata
from static_pages import (
    is_contacts_indexable, is_earn_indexable, is_homepage_indexable, is_policy_indexable,
    is_rules_indexable, is_terms_indexable,
)


def get_index_page_metadata(published_article_count=None):
    result = simple_metadata('System Design Articles', subtitle=config.get('site_desc', ''),
                             indexable=is_homepage_indexable())
    result['title'] = metadata_title(result['heading'], count=published_article_count)
    return result


def get_earn_page_metadata():
    platforms = [name for name in ('Telegram', 'Threads', 'LinkedIn', 'Pinterest', 'Instagram', 'X', 'TikTok')
                 if get_publisher_enabled(name.lower())]
    if get_publisher_enabled('facebook_page'):
        platforms.append('Facebook Pages')
    audience = ' Share your work on ' + ', '.join(platforms) + '.' if platforms else ''
    return simple_metadata('For Creators', indexable=is_earn_indexable(), description=(
        f"Publish articles on {config['site_name']}, grow your audience, and invite reader support." + audience))


def get_contacts_page_metadata():
    return simple_metadata(
        'Contacts', indexable=is_contacts_indexable(),
        subtitle='Ask a question, report a problem, or share an idea with the team',
        description=f"Contact {config['site_name']} to ask questions, share feedback, discuss partnerships, or request support. Use our contact form to report issues and reach the team.",
    )


def get_policy_page_metadata():
    return simple_metadata(
        'Privacy Policy', indexable=is_policy_indexable(),
        description=f"Read the {config['site_name']} privacy policy to learn how account information, cookies, analytics, and submitted content are handled.",
    )


def get_rules_page_metadata():
    return simple_metadata(
        'Community Rules & Content Publishing Guidelines', indexable=is_rules_indexable(),
        description=f"Read the {config['site_name']} community rules for technical articles and discussions, including accuracy, AI use, source credit, privacy, reporting, and moderation.",
    )


def get_terms_page_metadata():
    return simple_metadata(
        'Terms of Service', indexable=is_terms_indexable(),
        description=f"Review the {config['site_name']} terms of service, including account responsibilities, publishing rules, content ownership, and content reuse.",
    )


def get_utils_page_metadata():
    return simple_metadata('Utils', subtitle='Manage social accounts, sitemaps, cached assets, and redirects')


def get_error_page_metadata(status):
    return {"title": status.phrase, "robots": robots_directive(False, nofollow=True)}
