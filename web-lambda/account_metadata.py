"""Metadata for authentication and private account pages."""
from metadata_common import robots_directive, simple_metadata
from static_pages import is_account_deletion_indexable


def get_login_page_metadata():
    return {"title": "Sign in", "robots": robots_directive(False, nofollow=True)}


def get_email_auth_page_metadata(linking):
    return {"title": "Connect an email login" if linking else "Sign in with email",
            "robots": robots_directive(False, nofollow=True)}


def get_auth_complete_page_metadata():
    return simple_metadata('Completing Sign-In', subtitle='Finish your sign-in action')


def get_account_deletion_page_metadata():
    return simple_metadata('Account Deletion', indexable=is_account_deletion_indexable(), nofollow=False)


def get_account_deletion_status_page_metadata():
    return simple_metadata('Account Deletion')


def get_bookmarks_page_metadata():
    return simple_metadata('Bookmarks', subtitle='Your private saved articles, with the most recently saved first',
                           description='Your private saved articles, ready to revisit.')


def get_notification_center_page_metadata():
    return simple_metadata('Notifications')


def get_direct_messages_page_metadata():
    return simple_metadata('Messages')


def get_direct_conversation_page_metadata(peer):
    names = peer.name.split()
    return simple_metadata(f'Messages with {names[0] if names else "Member"}')
