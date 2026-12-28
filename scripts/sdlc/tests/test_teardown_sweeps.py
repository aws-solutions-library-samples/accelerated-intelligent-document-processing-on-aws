# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The teardown sweep for what a stack delete leaves behind (teardown_sweeps).

Two kinds of resource outlive a successful IDP stack delete: the two Knowledge
Base helper roles `nested/bedrockkb/template.yaml` keeps (`DeletionPolicy: Retain`,
issue #315) and the `available` VPC network interfaces of the stack's Lambda
functions. Pinned here:

* the set of roles the sweep deletes is the set the product templates retain,
  apart from the one role whose retention keeps an account-level setting working;
* the record is read from the stack tree (root and nested stacks, every page) and
  holds only those two roles and the stack's own functions;
* roles are deleted only once every recorded stack is `DELETE_COMPLETE`, and only
  the recorded ones: a same-prefixed role of another run survives;
* only `available` ENIs whose description names a recorded function are deleted;
* every driver's teardown runs the sweep: `cleanup_stack` (integration run, stack
  tests, transform tests), the Terraform teardown (ENIs) and the Continuum run.

IAM and EC2 run under moto; CloudFormation is a stub, because the record is read
from nested-stack resource lists moto does not produce from these templates.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
import teardown_sweeps as ts
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
STACK = "idp-1201-101010-waf"
ROOT_ID = f"arn:aws:cloudformation:us-west-2:111122223333:stack/{STACK}/aaa"
KB_ID = f"arn:aws:cloudformation:us-west-2:111122223333:stack/{STACK}-DOCUMENTKB-X1/bbb"
INGEST_ROLE = f"{STACK}-DOCUMENTKB-StartIngestionJobFunction-AbCdEf123456"
SCHED_ROLE = f"{STACK}-DOCUMENTKB-DataSourceSchedulerRole-ZyXwVu654321"
# Another run's role whose name opens with this stack's name: a prefix match on
# the stack name would select it.
OTHER_RUN_ROLE = f"{STACK}2-DOCUMENTKB-StartIngestionJobFunction-Other0000000"
FUNCTION = f"{STACK}-DashboardMergerFunction-Qq1Ww2Ee3Rr4"
OTHER_FUNCTION = f"{STACK}2-DashboardMergerFunction-Zz9Xx8Cc7Vv6"
CRAWLER = f"{STACK}-document-sections-crawler"
# Not in today's nested templates: here to prove the record reads nested stacks.
NESTED_CRAWLER = f"{STACK}-DOCUMENTKB-X1-crawler"
UUID = "14364d8c-1c65-4fab-a760-f00000000001"
UUID2 = "14364d8c-1c65-4fab-a760-f00000000002"


def _eni_description(function, uuid=UUID):
    return f"AWS Lambda VPC ENI-{function}-{uuid}"


# --------------------------------------------------------------------------- #
# The retained-role set is the templates' own.
# --------------------------------------------------------------------------- #

#: Every `AWS::IAM::Role` a product template keeps on deletion, and what the
#: teardown sweep does with it. `ApiGatewayCloudWatchRole` is the account's API
#: Gateway logging role (`AWS::ApiGateway::Account`), kept on deletion so other
#: stacks' logging keeps working (docs/aws-services-and-roles.md), so the sweep
#: must leave it.
RETAINED_ROLE_DISPOSITION = {
    "StartIngestionJobFunctionRole": "swept",
    "DataSourceSchedulerRole": "swept",
    "ApiGatewayCloudWatchRole": "kept",
}


def _retained_roles_in_product_templates():
    class Loader(_YamlLoaderBase):
        pass

    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    paths = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    found = set()
    for rel in paths:
        if rel.startswith("scripts/"):
            continue  # the CI harness's own templates are not the product's
        doc = yaml.load((REPO / rel).read_text(encoding="utf-8"), Loader) or {}
        for logical, res in (doc.get("Resources") or {}).items():
            if (
                isinstance(res, dict)
                and res.get("Type") == "AWS::IAM::Role"
                and str(res.get("DeletionPolicy", "")).startswith("Retain")
            ):
                found.add(logical)
    return found


def test_the_swept_roles_are_exactly_the_retained_kb_helper_roles():
    found = _retained_roles_in_product_templates()
    assert found, "no retained role found: the template read is broken"
    assert found == set(RETAINED_ROLE_DISPOSITION), (
        "a product template retains an IAM role this table does not decide: "
        f"{sorted(found ^ set(RETAINED_ROLE_DISPOSITION))}"
    )
    swept = {k for k, v in RETAINED_ROLE_DISPOSITION.items() if v == "swept"}
    assert ts.RETAINED_ROLE_LOGICAL_IDS == swept


# --------------------------------------------------------------------------- #
# Recording the stack tree.
# --------------------------------------------------------------------------- #


def _error(code, op):
    return ClientError({"Error": {"Code": code, "Message": f"{code} msg"}}, op)


class _Cfn:
    """A root stack with one nested Knowledge Base stack; the root's resource list
    comes back in two pages. `status` is what describe_stacks answers after the
    delete, per stack id."""

    def __init__(self):
        self.status = {ROOT_ID: "CREATE_COMPLETE", KB_ID: "CREATE_COMPLETE"}
        self.absent = False

    def describe_stacks(self, StackName):  # noqa: N803
        if self.absent and StackName == STACK:
            raise _error("ValidationError", "DescribeStacks")
        stack_id = ROOT_ID if StackName in (STACK, ROOT_ID) else StackName
        return {
            "Stacks": [
                {
                    "StackName": STACK,
                    "StackId": stack_id,
                    "StackStatus": self.status[stack_id],
                }
            ]
        }

    def list_stack_resources(self, StackName, NextToken=None):  # noqa: N803
        if StackName == ROOT_ID and NextToken is None:
            return {
                "StackResourceSummaries": [
                    {
                        "LogicalResourceId": "DOCUMENTKB",
                        "ResourceType": "AWS::CloudFormation::Stack",
                        "PhysicalResourceId": KB_ID,
                    },
                    {
                        "LogicalResourceId": "DashboardMergerRole",
                        "ResourceType": "AWS::IAM::Role",
                        "PhysicalResourceId": f"{STACK}-DashboardMergerRole-1",
                    },
                ],
                "NextToken": "page2",
            }
        if StackName == ROOT_ID:
            assert NextToken == "page2"
            return {
                "StackResourceSummaries": [
                    {
                        "LogicalResourceId": "DashboardMergerFunction",
                        "ResourceType": "AWS::Lambda::Function",
                        "PhysicalResourceId": FUNCTION,
                    },
                    {
                        "LogicalResourceId": "DocumentSectionsCrawler",
                        "ResourceType": "AWS::Glue::Crawler",
                        "PhysicalResourceId": CRAWLER,
                    },
                ]
            }
        assert StackName == KB_ID
        return {
            "StackResourceSummaries": [
                {
                    "LogicalResourceId": "StartIngestionJobFunctionRole",
                    "ResourceType": "AWS::IAM::Role",
                    "PhysicalResourceId": INGEST_ROLE,
                },
                {
                    "LogicalResourceId": "DataSourceSchedulerRole",
                    "ResourceType": "AWS::IAM::Role",
                    "PhysicalResourceId": SCHED_ROLE,
                },
                {
                    "LogicalResourceId": "NestedCrawler",
                    "ResourceType": "AWS::Glue::Crawler",
                    "PhysicalResourceId": NESTED_CRAWLER,
                },
                {
                    "LogicalResourceId": "Unfinished",
                    "ResourceType": "AWS::IAM::Role",
                    "PhysicalResourceId": "",
                },
            ]
        }

    def deleted(self):
        self.status = {ROOT_ID: "DELETE_COMPLETE", KB_ID: "DELETE_COMPLETE"}


def test_the_record_walks_nested_stacks_and_every_page():
    record = ts.record_stack(_Cfn(), STACK)
    assert record.stack_ids == [ROOT_ID, KB_ID]
    assert sorted(record.retained_roles) == sorted([INGEST_ROLE, SCHED_ROLE])
    assert record.functions == [FUNCTION]
    assert record.crawlers == [CRAWLER, NESTED_CRAWLER]
    assert not record.absent


def test_an_absent_stack_records_nothing_to_sweep():
    cfn = _Cfn()
    cfn.absent = True
    record = ts.record_stack(cfn, STACK)
    assert record.absent and not record.retained_roles


def test_an_unreadable_stack_raises_rather_than_reading_as_empty():
    class _Denied(_Cfn):
        def describe_stacks(self, StackName):  # noqa: N803
            raise _error("AccessDenied", "DescribeStacks")

    with pytest.raises(ClientError):
        ts.record_stack(_Denied(), STACK)


# --------------------------------------------------------------------------- #
# Deleting the retained roles.
# --------------------------------------------------------------------------- #


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        iam = boto3.client("iam")
        trust = (
            '{"Version":"2012-10-17","Statement":[{"Effect":"Allow",'
            '"Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
        )
        permissions = (
            '{"Version":"2012-10-17","Statement":[{"Effect":"Allow",'
            '"Action":"bedrock:StartIngestionJob","Resource":"*"}]}'
        )
        policy_arn = iam.create_policy(PolicyName="p", PolicyDocument=permissions)[
            "Policy"
        ]["Arn"]
        for role in (INGEST_ROLE, SCHED_ROLE, OTHER_RUN_ROLE):
            iam.create_role(RoleName=role, AssumeRolePolicyDocument=trust)
            iam.put_role_policy(
                RoleName=role,
                PolicyName="inline",
                PolicyDocument=permissions,
            )
        iam.attach_role_policy(RoleName=INGEST_ROLE, PolicyArn=policy_arn)
        ec2 = boto3.client("ec2")
        vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
        subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.0.0.0/24")["Subnet"][
            "SubnetId"
        ]
        yield SimpleNamespace(iam=iam, ec2=ec2, subnet=subnet)


def _roles(iam):
    return {r["RoleName"] for r in iam.list_roles()["Roles"]}


def test_the_recorded_roles_are_deleted_once_the_stack_is_gone(aws):
    cfn = _Cfn()
    record = ts.record_stack(cfn, STACK)
    cfn.deleted()
    findings = ts.sweep_retained_roles(record, cfn, aws.iam, log=lambda _m: None)
    assert findings == []
    assert _roles(aws.iam) == {OTHER_RUN_ROLE}


def test_a_standing_stack_keeps_its_roles_and_says_so(aws):
    cfn = _Cfn()
    record = ts.record_stack(cfn, STACK)
    cfn.status[KB_ID] = "DELETE_FAILED"
    findings = ts.sweep_retained_roles(record, cfn, aws.iam, log=lambda _m: None)
    assert len(findings) == 1 and "DELETE_FAILED" in findings[0]
    assert _roles(aws.iam) == {INGEST_ROLE, SCHED_ROLE, OTHER_RUN_ROLE}


def test_a_role_already_gone_is_not_a_finding(aws):
    cfn = _Cfn()
    record = ts.record_stack(cfn, STACK)
    cfn.deleted()
    ts.delete_role(aws.iam, INGEST_ROLE)
    assert ts.sweep_retained_roles(record, cfn, aws.iam, log=lambda _m: None) == []
    assert _roles(aws.iam) == {OTHER_RUN_ROLE}


# --------------------------------------------------------------------------- #
# Deleting the detached Lambda ENIs.
# --------------------------------------------------------------------------- #


def _eni(aws, description):
    return aws.ec2.create_network_interface(
        SubnetId=aws.subnet, Description=description
    )["NetworkInterface"]["NetworkInterfaceId"]


def _enis(aws):
    return {
        n["NetworkInterfaceId"]
        for n in aws.ec2.describe_network_interfaces()["NetworkInterfaces"]
    }


def test_only_the_recorded_functions_available_enis_are_deleted(aws):
    mine = _eni(aws, _eni_description(FUNCTION))
    mine2 = _eni(aws, _eni_description(FUNCTION, UUID2))
    other = _eni(aws, _eni_description(OTHER_FUNCTION))
    unrelated = _eni(aws, f"ELB app/{STACK}/abc")
    record = ts.StackRecord(stack_name=STACK, functions=[FUNCTION])
    findings = ts.sweep_lambda_enis(record, aws.ec2, log=lambda _m: None)
    assert findings == []
    left = _enis(aws)
    assert mine not in left and mine2 not in left
    assert {other, unrelated} <= left


@pytest.mark.parametrize(
    "description, function",
    [
        (f"AWS Lambda VPC ENI-{STACK}-Fn-{UUID}", f"{STACK}-Fn"),
        # The shape Lambda wrote for a Terraform deployment's ImageBootstrapFunction
        # in us-west-2: the function name, whose own suffix is hex, and no UUID.
        (
            "AWS Lambda VPC ENI-xv-1222-191849-ImageBootstrapFunction-102dca6f",
            "xv-1222-191849-ImageBootstrapFunction-102dca6f",
        ),
        (f"AWS Lambda VPC ENI-{STACK}-Fn", f"{STACK}-Fn"),
    ],
)
def test_a_lambda_eni_description_names_its_function_with_or_without_a_uuid(
    description, function
):
    match = ts.LAMBDA_ENI_DESCRIPTION_RE.match(description)
    assert match and match.group("function") == function


def test_an_available_eni_with_no_uuid_in_its_description_is_deleted(aws):
    mine = _eni(aws, f"AWS Lambda VPC ENI-{FUNCTION}")
    other = _eni(aws, f"AWS Lambda VPC ENI-{OTHER_FUNCTION}")
    record = ts.StackRecord(stack_name=STACK, functions=[FUNCTION])
    findings = ts.sweep_lambda_enis(record, aws.ec2, log=lambda _m: None)
    assert findings == []
    left = _enis(aws)
    assert mine not in left and other in left


class _Ec2:
    """Lambda ENIs that detach after `polls` reads."""

    def __init__(self, polls):
        self.polls = polls
        self.deleted = []

    def describe_network_interfaces(self, Filters, NextToken=None):  # noqa: N803
        self.polls -= 1
        status = "available" if self.polls <= 0 else "in-use"
        return {
            "NetworkInterfaces": [
                {
                    "NetworkInterfaceId": "eni-1",
                    "Status": status,
                    "Description": _eni_description(FUNCTION),
                }
            ]
        }

    def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
        self.deleted.append(NetworkInterfaceId)


def test_an_attached_eni_is_waited_on_then_deleted():
    ec2 = _Ec2(polls=3)
    sleeps = []
    record = ts.StackRecord(stack_name=STACK, functions=[FUNCTION])
    findings = ts.sweep_lambda_enis(
        record, ec2, log=lambda _m: None, wait_seconds=600, sleep=sleeps.append
    )
    assert findings == [] and ec2.deleted == ["eni-1"] and len(sleeps) == 2


class _RefusingEc2(_Ec2):
    """One interface that stays available and whose delete is always refused,
    beside one that stays attached, so the sweep keeps polling."""

    def describe_network_interfaces(self, Filters, NextToken=None):  # noqa: N803
        return {
            "NetworkInterfaces": [
                {
                    "NetworkInterfaceId": "eni-refused",
                    "Status": "available",
                    "Description": _eni_description(FUNCTION),
                },
                {
                    "NetworkInterfaceId": "eni-held",
                    "Status": "in-use",
                    "Description": _eni_description(FUNCTION),
                },
            ]
        }

    def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
        raise ClientError(
            {"Error": {"Code": "UnauthorizedOperation", "Message": "denied"}},
            "DeleteNetworkInterface",
        )


def test_a_refused_eni_delete_is_one_finding_however_many_polls():
    """The refused interface is listed again on every poll while the other one is
    waited for; each poll used to add the same finding again."""
    now = [0.0]
    sleeps = []

    def _sleep(s):
        sleeps.append(s)
        now[0] += s

    record = ts.StackRecord(stack_name=STACK, functions=[FUNCTION])
    findings = ts.sweep_lambda_enis(
        record,
        _RefusingEc2(polls=0),
        log=lambda _m: None,
        wait_seconds=300,
        poll_seconds=30,
        sleep=_sleep,
        clock=lambda: now[0],
    )
    assert len(sleeps) >= 5, "the sweep must have polled several times"
    refused = [f for f in findings if "eni-refused" in f]
    assert len(refused) == 1, findings


def test_an_eni_still_attached_at_the_deadline_is_a_finding():
    ec2 = _Ec2(polls=10**6)
    now = [0.0]

    def _sleep(s):
        now[0] += s

    record = ts.StackRecord(stack_name=STACK, functions=[FUNCTION])
    findings = ts.sweep_lambda_enis(
        record,
        ec2,
        log=lambda _m: None,
        wait_seconds=90,
        sleep=_sleep,
        clock=lambda: now[0],
    )
    assert ec2.deleted == []
    assert len(findings) == 1 and "eni-1" in findings[0]


class _StuckEc2:
    """One Lambda-described interface that never detaches, of a chosen shape."""

    def __init__(self, interface_type, attachment=None):
        self.eni = {
            "NetworkInterfaceId": "eni-1",
            "Status": "in-use",
            "Description": _eni_description(FUNCTION),
            "InterfaceType": interface_type,
            "VpcId": "vpc-1",
            "SubnetId": "subnet-1",
        }
        if attachment is not None:
            self.eni["Attachment"] = attachment
        self.deleted = []

    def describe_network_interfaces(self, Filters, NextToken=None):  # noqa: N803
        return {"NetworkInterfaces": [dict(self.eni)]}

    def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
        self.deleted.append(NetworkInterfaceId)


def _sweep_until_the_deadline(ec2, deferred):
    now = [0.0]

    def _sleep(s):
        now[0] += s

    return ts.sweep_lambda_enis(
        ts.StackRecord(stack_name=STACK, functions=[FUNCTION]),
        ec2,
        log=lambda _m: None,
        wait_seconds=90,
        sleep=_sleep,
        clock=lambda: now[0],
        deferred=deferred,
    )


@pytest.mark.parametrize(
    "interface_type, attachment",
    [
        # Lambda still manages it: the documented release is under way.
        ("lambda", {"AttachmentId": "ela-attach-1"}),
        # Orphaned (its function's execution role went first): Lambda will not
        # delete it, and it comes free on its own. The shape the weekly Terraform
        # VPC run's two interfaces had once detached (us-east-1, 2026-12-24).
        ("interface", None),
        ("interface", {"AttachmentId": "ela-attach-1"}),
    ],
)
def test_a_lambda_eni_still_attached_at_the_deadline_is_handed_over_not_failed(
    interface_type, attachment
):
    ec2 = _StuckEc2(interface_type, attachment)
    deferred = []
    findings = _sweep_until_the_deadline(ec2, deferred)
    assert findings == []
    assert [d["id"] for d in deferred] == ["eni-1"]
    assert deferred[0]["description"] == _eni_description(FUNCTION)
    assert deferred[0]["interface_type"] == interface_type
    assert ec2.deleted == []


@pytest.mark.parametrize(
    "interface_type, attachment",
    [
        ("interface", {"AttachmentId": "eni-attach-1", "InstanceId": "i-0abc"}),
        ("efa", None),
        ("", None),
    ],
)
def test_an_attached_eni_lambda_does_not_hold_is_still_a_finding(
    interface_type, attachment
):
    ec2 = _StuckEc2(interface_type, attachment)
    deferred = []
    findings = _sweep_until_the_deadline(ec2, deferred)
    assert deferred == []
    assert len(findings) == 1 and "eni-1" in findings[0]
    assert "not held by Lambda" in findings[0]


def test_without_a_hand_over_a_lambda_eni_at_the_deadline_is_a_finding():
    findings = _sweep_until_the_deadline(_StuckEc2("lambda"), None)
    assert len(findings) == 1 and "still attached after 90s: eni-1" in findings[0]


def test_the_default_wait_covers_lambdas_documented_release_time():
    # The Lambda Developer Guide: "up to 20 minutes to delete the attached
    # Hyperplane ENI". The run that failed waited 600s.
    assert ts.LAMBDA_ENI_RELEASE_SECONDS == 20 * 60
    assert ts.DEFAULT_ENI_WAIT_SECONDS > ts.LAMBDA_ENI_RELEASE_SECONDS
    assert ts.DEFAULT_ENI_WAIT_SECONDS <= 30 * 60


def test_sweep_after_delete_passes_the_hand_over_through(monkeypatch):
    seen = {}

    def _sweep(record, ec2, log, wait_seconds, sleep, deferred):
        seen["deferred"] = deferred
        return []

    monkeypatch.setattr(ts, "sweep_lambda_enis", _sweep)
    monkeypatch.setattr(ts, "sweep_retained_roles", lambda *a: [])
    handover = []
    record = ts.StackRecord(stack_name=STACK, functions=[FUNCTION])
    assert ts.sweep_after_delete(record, None, None, None, deferred_enis=handover) == []
    assert seen["deferred"] is handover


# --------------------------------------------------------------------------- #
# Every driver's teardown runs the sweep.
# --------------------------------------------------------------------------- #


def test_cleanup_stack_records_before_the_delete_and_sweeps_before_iam(
    cbd, monkeypatch
):
    """cleanup_stack serves the integration run, the stack tests
    (`_run_probe_attempt`) and the transform tests."""
    order = []
    record = ts.StackRecord(stack_name=STACK, stack_ids=[ROOT_ID])
    monkeypatch.setattr(cbd, "_read_stack_kms_key", lambda s: (None, []))
    monkeypatch.setattr(cbd, "_schedule_stack_kms_key", lambda s, k: [])
    monkeypatch.setattr(cbd, "cancel_bedrock_ingestion_jobs", lambda s: None)
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **k: (
            order.append("delete" if "idp-cli delete" in cmd else "read")
            or SimpleNamespace(returncode=0, stdout="CREATE_COMPLETE", stderr="")
        ),
    )
    monkeypatch.setattr(
        cbd,
        "_record_stack_for_sweep",
        lambda s: order.append(("record", s)) or (record, []),
    )
    monkeypatch.setattr(
        cbd,
        "_sweep_stack_after_delete",
        lambda r: order.append(("sweep", r)) or ["role finding"],
    )
    monkeypatch.setattr(
        cbd, "cleanup_iam_resources", lambda s: order.append("iam") or []
    )
    monkeypatch.setattr(
        cbd,
        "_stop_crawlers_before_delete",
        lambda s, r=None, crawlers=None: order.append(("stop", s, r)) or ["x"],
    )

    findings = cbd.cleanup_stack({"stack_name": STACK})

    # A crawler that would not stop is logged, not a teardown finding.
    assert findings == ["role finding"]
    assert order == [
        ("record", STACK),
        "read",
        ("stop", STACK, record),
        "delete",
        ("sweep", record),
        "iam",
    ]


def test_the_terraform_teardown_sweeps_enis_of_its_state_functions(
    cbd, monkeypatch, tmp_path
):
    swept = []
    terraform = SimpleNamespace(
        directory=str(tmp_path), state_bucket="", role_arn="arn:role"
    )
    monkeypatch.setattr(cbd, "cancel_bedrock_ingestion_jobs", lambda s: None)
    monkeypatch.setattr(cbd, "_terraform_retained_resources", lambda t: {})
    monkeypatch.setattr(cbd, "_terraform_lambda_functions", lambda t: [FUNCTION])
    monkeypatch.setattr(cbd, "build_terraform_delete_command", lambda s, t: "x")
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **k: SimpleNamespace(args=cmd, returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(cbd, "_assumed_role_default_session", _null_context)
    monkeypatch.setattr(cbd, "_sweep_terraform_retained", lambda s, r: [])
    monkeypatch.setattr(
        cbd, "_sweep_lambda_enis_of", lambda s, f: swept.append((s, f)) or []
    )
    monkeypatch.setattr(cbd, "cleanup_iam_resources", lambda s: [])
    cbd.cleanup_terraform_deployment({"stack_name": STACK}, terraform)
    assert swept == [(STACK, [FUNCTION])]


class _null_context:
    def __init__(self, *_a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def test_the_terraform_functions_are_read_from_the_state(cbd, monkeypatch, tmp_path):
    from idp_sdk._core import terraform_deploy as tf

    state = {
        "values": {
            "root_module": {
                "child_modules": [
                    {
                        "resources": [
                            {
                                "type": "aws_lambda_function",
                                "values": {"function_name": FUNCTION},
                            },
                            {"type": "aws_iam_role", "values": {"name": "r"}},
                        ]
                    }
                ]
            }
        }
    }

    class _Runner:
        def __init__(self, binary, directory):
            pass

        def show_state(self):
            return state

    monkeypatch.setattr(tf, "TerraformRunner", _Runner)
    run = SimpleNamespace(binary="terraform", directory=str(tmp_path))
    assert cbd._terraform_lambda_functions(run) == [FUNCTION]


def test_the_continuum_teardown_records_then_sweeps(monkeypatch):
    import continuum_pentest as cp

    calls = []

    class _Aws:
        def run(self, service, operation, *args, **kw):
            calls.append((service, operation, args))
            if (service, operation) == ("cloudformation", "describe-stacks"):
                status = (
                    "DELETE_COMPLETE"
                    if ("cloudformation", "delete-stack", ("--stack-name", STACK))
                    in calls
                    else "CREATE_COMPLETE"
                )
                return {
                    "Stacks": [
                        {"StackName": STACK, "StackId": ROOT_ID, "StackStatus": status}
                    ]
                }
            if (service, operation) == ("cloudformation", "list-stack-resources"):
                return {
                    "StackResourceSummaries": [
                        {
                            "LogicalResourceId": "DataSourceSchedulerRole",
                            "ResourceType": "AWS::IAM::Role",
                            "PhysicalResourceId": SCHED_ROLE,
                        }
                    ]
                }
            return {}

        def try_run(self, *a, **k):
            return self.run(*a, **k)

    state = SimpleNamespace(
        get=lambda k: {"idp_stack_owned": True, "idp_stack": STACK}.get(k)
    )
    cfg = SimpleNamespace(keep_agent_space=True)
    monkeypatch.setattr(cp, "say", lambda _m: None)
    errors = cp.teardown(cfg, _Aws(), None, state)
    assert errors == []
    ops = [(s, o) for s, o, _a in calls]
    assert ops.index(("cloudformation", "list-stack-resources")) < ops.index(
        ("cloudformation", "delete-stack")
    )
    assert ("iam", "delete-role", ("--role-name", SCHED_ROLE)) in calls


def test_the_cli_client_maps_keywords_to_cli_options():
    import continuum_pentest as cp

    seen = []
    aws = SimpleNamespace(run=lambda *a: seen.append(a) or {})
    cp.CliClient(aws, "ec2").describe_network_interfaces(
        Filters=[{"Name": "description", "Values": ["x"]}]
    )
    cp.CliClient(aws, "iam").detach_role_policy(RoleName="r", PolicyArn="arn")
    assert seen == [
        (
            "ec2",
            "describe-network-interfaces",
            "--filters",
            '[{"Name": "description", "Values": ["x"]}]',
        ),
        ("iam", "detach-role-policy", "--role-name", "r", "--policy-arn", "arn"),
    ]
