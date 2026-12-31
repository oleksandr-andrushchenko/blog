"""Exercise the deployment-only mail settings and change-set review without contacting AWS."""

import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(os.environ.get('PROJECT_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'scripts'))
import contact_mail


@pytest.fixture
def clients(monkeypatch):
    monkeypatch.chdir(ROOT)
    for name, value in {'DOMAIN_NAME': 'sysdespro.com', 'APP_STAGE': 'prod', 'AWS_STACK': 'sysdespro',
                        'HOSTED_ZONE_ID': 'Z123'}.items():
        monkeypatch.setenv(name, value)
    services = {name: Mock() for name in ('cloudformation', 'route53', 'ses', 'sesv2')}
    monkeypatch.setattr(contact_mail.boto3, 'client', services.__getitem__)
    services['route53'].get_hosted_zone.return_value = {'HostedZone': {'Name': 'sysdespro.com.'}}
    services['route53'].list_resource_record_sets.return_value = {'ResourceRecordSets': []}
    services['sesv2'].get_account.return_value = {'SendingEnabled': True, 'ProductionAccessEnabled': True}
    services['sesv2'].get_email_identity.return_value = {'VerifiedForSendingStatus': True}
    services['ses'].describe_active_receipt_rule_set.return_value = {
        'Metadata': {'Name': 'active'}, 'Rules': [{'Name': 'sysdespro-contact-mail'}],
    }
    cf = services['cloudformation']
    cf.describe_stacks.return_value = {'Stacks': [{'StackStatus': 'CREATE_COMPLETE',
                                                   'Tags': [{'Key': 'Project', 'Value': 'sysdespro'}]}]}
    cf.describe_change_set.return_value = {
        'Status': 'CREATE_COMPLETE', 'ExecutionStatus': 'AVAILABLE', 'ChangeSetId': 'id',
        'Changes': [{'ResourceChange': {
            'Action': 'Modify', 'LogicalResourceId': 'Forwarder', 'ResourceType': 'AWS::Lambda::Function',
            'BeforeContext': json.dumps({'Properties': {'DESTINATION': 'old+alias@gmail.com'}}),
            'AfterContext': json.dumps({'Properties': {'DESTINATION': 'new@gmail.com'}}),
        }}],
    }
    return services


def test_mail_plan_uses_configured_addresses_and_redacts_both_destinations(clients, capsys, monkeypatch):
    settings = Mock(return_value=('support@sysdespro.com', 'new@gmail.com'))
    monkeypatch.setattr(contact_mail, 'contact_mail_settings', settings)
    cf = clients['cloudformation']
    contact_mail.run(SimpleNamespace(plan=True, apply=None))
    plan = cf.create_change_set.call_args.kwargs
    params = {p['ParameterKey']: p['ParameterValue'] for p in plan['Parameters']}
    assert params['ContactEmail'] == 'support@sysdespro.com'
    assert params['Destination'] == 'new@gmail.com'
    output = capsys.readouterr().out
    assert 'support@sysdespro.com' in output and '@gmail.com' not in output
    settings.return_value = ('support@sysdespro.com', 'changed@gmail.com')
    with pytest.raises(ValueError, match='Prepare a new plan'):
        contact_mail.run(SimpleNamespace(plan=False, apply=plan['ChangeSetName']))
    cf.execute_change_set.assert_not_called()


def test_mail_plan_checks_the_configured_recipient_for_conflicts(clients):
    rules = clients['ses'].describe_active_receipt_rule_set.return_value['Rules']
    rules.insert(0, {'Name': 'other', 'Enabled': True, 'Recipients': ['SUPPORT@sysdespro.com']})
    with pytest.raises(ValueError, match='Existing mail route'):
        contact_mail.mail_parameters('sysdespro-contact-mail', 'support@sysdespro.com', 'new@gmail.com', True)
