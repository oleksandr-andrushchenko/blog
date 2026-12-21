"""Inspect local publishing jobs or explicitly dispatch one due job."""
import argparse
import json
import os

os.environ['TELEGRAM_LOG_LEVEL'] = 'OFF'


def main():
    from app_config import config
    from background_handler import handler
    from shared_utils import utc_now
    from social_scheduler import PUBLISHERS, TASK, _query

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('provider', choices=PUBLISHERS)
    parser.add_argument('job_id', nargs='?')
    parser.add_argument('--apply', action='store_true', help='Dispatch a due job to the connected account')
    args = parser.parse_args()
    if config.get('app_stage') != 'local':
        parser.error('Local development only')
    if args.apply and not args.job_id:
        parser.error('Choose one job ID to dispatch')
    for job in _query(args.provider, 'PENDING#'):
        if args.job_id and args.job_id != job['sk']:
            continue
        due = job['state'] == 'scheduled' and int(job['run_at']) <= utc_now()
        event = {'task': TASK, 'provider': args.provider, 'job_id': job['sk'], 'revision': job['revision']}
        print(json.dumps({'input': job, 'output': {'event': event, 'due': due}}, default=str))
        if args.apply:
            if not due:
                parser.error('Choose a due scheduled job')
            handler(event, None)
        if args.job_id:
            return
    if args.job_id:
        parser.error('Unknown job ID')


if __name__ == '__main__':
    main()
