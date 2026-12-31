"""Dispatch API-owned work that must outlive an HTTP request."""

def handler(event, context):
    if not isinstance(event, dict):
        raise ValueError('Invalid background task')
    if isinstance(event.get('Records'), list):
        from moderation_email import run_stream_event
        return run_stream_event(event)
    task = event.get('task')
    if task == 'youtube-upload':
        from youtube_upload import run
        return run(event, context)
    if task == 'publish-scheduled-article':
        from social_scheduler import run_event
        return run_event(event)
    if task == 'expire-user-ban':
        from user_ban_scheduler import run_event
        return run_event(event)
    if task == 'sync-category':
        from category_snapshots import run_category_sync_event
        return run_category_sync_event(event)
    if task == 'sync-comments':
        from comment_snapshots import run_comment_sync_event
        return run_comment_sync_event(event)
    if task == 'sync-profile':
        from profile_sync_service import run_profile_sync_event
        return run_profile_sync_event(event)
    if task == 'creator-link-click':
        from creator_click_worker import run_creator_click_event
        return run_creator_click_event(event)
    if task == 'delete-account':
        from account_deletion_service import run_event
        return run_event(event)
    if task == 'recover-account-deletions':
        from account_deletion_service import recover_event
        return recover_event(event)
    raise ValueError('Unknown background task')
