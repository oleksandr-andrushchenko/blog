"""Review or deploy only cf-contact-mail.yml through make contact-mail.

The deployment bootstrap supplies CONTACT_EMAIL and CONTACT_FORWARD_TO.
Use --plan and review the change set before running --apply NAME.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

import boto3
from botocore.exceptions import BotoCoreError, ClientError, WaiterError

from production_config import contact_mail_settings
from production_lock import production_lock


def mail_parameters(stack, mailbox, destination, updating):
    domain = os.environ['DOMAIN_NAME']
    zone = os.environ['HOSTED_ZONE_ID']
    dns = boto3.client('route53')
    if dns.get_hosted_zone(Id=zone)['HostedZone']['Name'] != domain + '.':
        raise ValueError('Hosted zone mismatch')
    records = dns.list_resource_record_sets(HostedZoneId=zone, StartRecordName=domain + '.',
                                            StartRecordType='MX', MaxItems='1')['ResourceRecordSets']
    for record in records:
        if record['Name'] == domain + '.' and record['Type'] == 'MX' and not updating:
            raise ValueError('Existing MX record requires separate review')
    ses = boto3.client('sesv2')
    account = ses.get_account()
    if not account['SendingEnabled'] or not account['ProductionAccessEnabled']:
        raise ValueError('Production sending is unavailable')
    if not ses.get_email_identity(EmailIdentity=domain)['VerifiedForSendingStatus']:
        raise ValueError('Domain is not verified')
    rules = boto3.client('ses').describe_active_receipt_rule_set()
    previous = ''
    for rule in rules['Rules']:
        if rule['Name'] == stack:
            if not updating:
                raise ValueError('Receipt rule already exists')
            break
        recipients = [address.lower() for address in rule.get('Recipients', [])]
        if rule['Enabled'] and (not recipients or {domain, mailbox}.intersection(recipients)):
            raise ValueError('Existing mail route requires separate review')
        previous = rule['Name']
    return {'DomainName': domain, 'HostedZoneId': zone, 'ContactEmail': mailbox, 'Destination': destination,
            'RuleSet': rules['Metadata']['Name'], 'PreviousRule': previous}


def review(cf, stack, name):
    request = dict(StackName=stack, ChangeSetName=name, IncludePropertyValues=True)
    while True:
        page = cf.describe_change_set(**request)
        if page['Status'] != 'CREATE_COMPLETE' or page['ExecutionStatus'] != 'AVAILABLE':
            raise ValueError('Change set is not ready')
        for item in page['Changes']:
            change = item['ResourceChange']
            print(change['Action'], change['LogicalResourceId'], change['ResourceType'],
                  'replacement:', change.get('Replacement', 'none'))
            for side in ('BeforeContext', 'AfterContext'):
                if change.get(side):
                    context = json.loads(change[side])
                    props = context.get('Properties', context)
                    if change['LogicalResourceId'] == 'Forwarder':
                        props.pop('Code', None)
                    # Both the previous and replacement Gmail address can appear in IAM and Lambda properties.
                    print(side, re.sub(r'[A-Za-z0-9._+-]+@gmail\.com', '[private destination]',
                                       json.dumps(props, sort_keys=True), flags=re.I))
            if change['Action'] not in ('Add', 'Modify') or change.get('Replacement', 'False') != 'False':
                raise ValueError('Refusing removal or replacement')
        if not page.get('NextToken'):
            return page['ChangeSetId']
        request['NextToken'] = page['NextToken']


def run(args):
    if os.environ['APP_STAGE'] != 'prod' or os.environ['DOMAIN_NAME'] != 'sysdespro.com':
        raise ValueError('Expected the SysDesPro production environment')
    mailbox, destination = contact_mail_settings(os.environ)
    stack = os.environ['AWS_STACK'] + '-contact-mail'
    template = Path('cf-contact-mail.yml').read_text()
    cf = boto3.client('cloudformation')
    cf.validate_template(TemplateBody=template)
    try:
        current = cf.describe_stacks(StackName=stack)['Stacks'][0]
    except ClientError as error:
        if error.response['Error']['Code'] != 'ValidationError' or 'does not exist' not in str(error):
            raise
        current = {}
    updating = current.get('StackStatus') in ('CREATE_COMPLETE', 'UPDATE_COMPLETE', 'UPDATE_ROLLBACK_COMPLETE')
    if current and not updating and current['StackStatus'] != 'REVIEW_IN_PROGRESS':
        raise ValueError('Mail stack is not ready for deployment')
    params = mail_parameters(stack, mailbox, destination, updating)
    fingerprint = hashlib.sha256((template + json.dumps(params, sort_keys=True)).encode()).hexdigest()[:24]
    prefix = 'mail-' + fingerprint + '-'
    operation = 'UPDATE' if updating else 'CREATE'
    print(operation, stack, 'for', params['ContactEmail'])
    if args.plan:
        name = prefix + uuid.uuid4().hex[:12]
        tags = current.get('Tags') or [
            {'Key': key, 'Value': os.environ[env]} for key, env in
            [('Project', 'AWS_PROJECT'), ('Owner', 'AWS_OWNER'), ('Stage', 'APP_STAGE'), ('Region', 'AWS_REGION')]
        ]
        cf.create_change_set(StackName=stack, ChangeSetName=name, ChangeSetType=operation,
                             TemplateBody=template, Capabilities=['CAPABILITY_IAM'], Tags=tags,
                             Parameters=[{'ParameterKey': k, 'ParameterValue': v} for k, v in params.items()])
        try:
            cf.get_waiter('change_set_create_complete').wait(StackName=stack, ChangeSetName=name,
                                                            WaiterConfig={'Delay': 3, 'MaxAttempts': 60})
        except WaiterError as error:
            result = error.last_response or {}
            if (updating and result.get('Status') == 'FAILED'
                    and "didn't contain changes" in result.get('StatusReason', '')):
                print('No mail changes to apply.')
                return
            raise
        review(cf, stack, name)
        print('Review before applying:', name)
    elif args.apply:
        if not re.fullmatch(prefix + '[0-9a-f]{12}', args.apply):
            raise ValueError('Mail routing or template changed. Prepare a new plan')
        change_set = review(cf, stack, args.apply)
        cf.execute_change_set(ChangeSetName=change_set, StackName=stack)
        cf.get_waiter('stack_' + operation.lower() + '_complete').wait(
            StackName=stack, WaiterConfig={'Delay': 6, 'MaxAttempts': 120})
        print('Mail stack deployment complete')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--apply', metavar='CHANGE_SET')
    options = parser.parse_args()
    with production_lock(Path('/production') / os.environ.get('PROD_CONFIG_FILENAME', '.env.prod')):
        try:
            run(options)
        except (BotoCoreError, ClientError) as error:
            # Provider messages can echo personal addresses in template or policy validation failures.
            code = error.response['Error']['Code'] if isinstance(error, ClientError) else type(error).__name__
            raise SystemExit(f'Mail deployment failed ({code}). Check CloudFormation in the target account.') from None
