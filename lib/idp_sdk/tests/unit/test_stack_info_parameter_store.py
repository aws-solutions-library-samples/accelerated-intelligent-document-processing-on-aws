# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``StackInfo`` resolves a host through its Parameter Store contract (issue #2880).

A host of contract version 1 revision 2 or later publishes every value
``get_resources`` returns under ``/idp/<host>/``. ``StackInfo`` reads them with
``ssm:GetParameters`` and makes no CloudFormation call for them, so a Terraform
deployment without its label stack can be addressed and the caller needs no
``cloudformation:DescribeStacks``. Every other case resolves through
CloudFormation exactly as before, and always whole: a contract that is absent,
older, of another version, unreadable or incomplete is set aside, never mixed
with CloudFormation's answer. The tests put *different* values in the two sources
so that a mixed answer is visible.

moto serves both services, so the Parameter Store reads go through the real
``GetParameters`` request shape (ten names at most, missing names reported apart).
Two cases need a scripted client: an ``AccessDenied`` from each service, which
moto does not produce.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk._core import stack_info as si
from idp_sdk._core.stack_info import StackInfo

pytestmark = pytest.mark.unit

HOST = "b71h-host"
REGION = "us-west-2"

#: contract name -> value, for a complete revision-2 host.
CONTRACT_VALUES = {
    "InputBucketName": "ssm-input",
    "OutputBucketName": "ssm-output",
    "ConfigurationBucketName": "ssm-configuration",
    "EvaluationBaselineBucketName": "ssm-baseline",
    "TestSetBucketName": "ssm-testset",
    "DocumentQueueUrl": "https://sqs.us-west-2.amazonaws.com/123456789012/ssm-queue",
    "LookupFunctionName": "ssm-lookup",
    "StateMachineArn": "arn:aws:states:us-west-2:123456789012:stateMachine:ssm",
    "TrackingTableName": "ssm-tracking",
    "HITLTableName": "ssm-hitl",
}

#: The same host's CloudFormation outputs, each value different from the contract's.
OUTPUTS = {
    "S3InputBucketName": "cfn-input",
    "S3OutputBucketName": "cfn-output",
    "S3ConfigurationBucketName": "cfn-configuration",
    "S3EvaluationBaselineBucketName": "cfn-baseline",
    "S3TestSetBucketName": "cfn-testset",
    "SQSDocumentQueueUrl": "https://sqs.us-west-2.amazonaws.com/123456789012/cfn-queue",
    "LambdaLookupFunctionName": "cfn-lookup",
    "StateMachineArn": "arn:aws:states:us-west-2:123456789012:stateMachine:cfn",
    "HITLTableName": "cfn-hitl",
}
CFN_TABLE = "cfn-tracking"

SSM_ANSWER = {
    "InputBucket": "ssm-input",
    "OutputBucket": "ssm-output",
    "ConfigurationBucket": "ssm-configuration",
    "EvaluationBaselineBucket": "ssm-baseline",
    "TestSetBucket": "ssm-testset",
    "DocumentQueueUrl": CONTRACT_VALUES["DocumentQueueUrl"],
    "LookupFunctionName": "ssm-lookup",
    "StateMachineArn": CONTRACT_VALUES["StateMachineArn"],
    "DocumentsTable": "ssm-tracking",
    "HITLTable": "ssm-hitl",
    "SettingsParameter": f"{HOST}-Settings",
}
CFN_ANSWER = {
    "InputBucket": "cfn-input",
    "OutputBucket": "cfn-output",
    "ConfigurationBucket": "cfn-configuration",
    "EvaluationBaselineBucket": "cfn-baseline",
    "TestSetBucket": "cfn-testset",
    "DocumentQueueUrl": OUTPUTS["SQSDocumentQueueUrl"],
    "LookupFunctionName": "cfn-lookup",
    "StateMachineArn": OUTPUTS["StateMachineArn"],
    "DocumentsTable": CFN_TABLE,
    "HITLTable": "cfn-hitl",
    "SectionVectorIndex": "",
    "DmnEngineFunction": "",
    "SettingsParameter": f"{HOST}-Settings",
}


@pytest.fixture
def aws(aws_credentials):
    with mock_aws():
        yield aws_credentials


def publish(
    *,
    version: Optional[str] = "1",
    revision: Optional[str] = "2",
    leave_out: tuple = (),
) -> None:
    ssm = boto3.client("ssm", region_name=REGION)
    if version is not None:
        ssm.put_parameter(
            Name=f"/idp/{HOST}/ContractVersion", Value=version, Type="String"
        )
    if revision is not None:
        ssm.put_parameter(
            Name=f"/idp/{HOST}/ContractRevision", Value=revision, Type="String"
        )
    for name, value in CONTRACT_VALUES.items():
        if name not in leave_out:
            ssm.put_parameter(Name=f"/idp/{HOST}/{name}", Value=value, Type="String")


def create_stack() -> None:
    body = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Resources": {
            "TrackingTable": {
                "Type": "AWS::DynamoDB::Table",
                "Properties": {
                    "TableName": CFN_TABLE,
                    "KeySchema": [{"AttributeName": "PK", "KeyType": "HASH"}],
                    "AttributeDefinitions": [
                        {"AttributeName": "PK", "AttributeType": "S"}
                    ],
                    "BillingMode": "PAY_PER_REQUEST",
                },
            }
        },
        "Outputs": {key: {"Value": value} for key, value in OUTPUTS.items()},
    }
    boto3.client("cloudformation", region_name=REGION).create_stack(
        StackName=HOST, TemplateBody=json.dumps(body)
    )


def count_cfn_calls(info: StackInfo) -> Dict[str, int]:
    calls: Dict[str, int] = {}

    def record(event_name: str, **_kwargs: Any) -> None:
        operation = event_name.rsplit(".", 1)[-1]
        calls[operation] = calls.get(operation, 0) + 1

    info.cfn.meta.events.register("before-call.cloudformation", record)
    return calls


def denied(operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "not authorized"}}, operation
    )


# --------------------------------------------------------------------------- #
# The contract answers
# --------------------------------------------------------------------------- #


def test_a_terraform_host_without_its_label_stack_is_addressable(aws):
    """Only the contract exists: no CloudFormation stack of the host's name."""
    publish()
    info = StackInfo(HOST, REGION)
    calls = count_cfn_calls(info)

    assert info.get_resources() == SSM_ANSWER
    assert info.source == si.SOURCE_PARAMETER_STORE
    assert calls == {}, "get_resources made a CloudFormation call"
    assert info.validate_stack() is True


def test_the_contract_is_preferred_to_the_stack_when_both_answer(aws):
    publish()
    create_stack()
    info = StackInfo(HOST, REGION)
    calls = count_cfn_calls(info)

    assert info.get_resources() == SSM_ANSWER
    assert calls == {}
    assert info.validate_stack() is True


def test_a_caller_denied_describe_stacks_still_resolves_and_validates(aws):
    """The principal may read the contract and nothing in CloudFormation."""
    publish()
    info = StackInfo(HOST, REGION)
    cfn = MagicMock()
    cfn.describe_stacks.side_effect = denied("DescribeStacks")
    cfn.get_paginator.side_effect = AssertionError("no CloudFormation listing")
    info.cfn = cfn

    assert info.validate_stack() is True
    assert info.get_resources() == SSM_ANSWER


def test_a_published_contract_does_not_validate_a_stack_in_a_failed_state(aws):
    publish()
    info = StackInfo(HOST, REGION)
    info.cfn = MagicMock()
    info.cfn.describe_stacks.return_value = {
        "Stacks": [{"StackStatus": "ROLLBACK_COMPLETE"}]
    }
    assert info.validate_stack() is False


def test_a_terraform_host_is_valid_without_reading_its_label(aws):
    """A contract that says Terraform deployed the host is enough: a label stack's
    status says nothing about the deployment, and reading it is a CloudFormation
    call that a caller denied ``cloudformation:*`` makes for nothing (#2965)."""
    publish()
    boto3.client("ssm", region_name=REGION).put_parameter(
        Name=f"/idp/{HOST}/HostDeploymentTool", Value="terraform", Type="String"
    )
    info = StackInfo(HOST, REGION)
    info.cfn = MagicMock()
    info.cfn.describe_stacks.side_effect = AssertionError("read the label stack")

    assert info.validate_stack() is True
    assert info.get_resources() == SSM_ANSWER


def test_a_cloudformation_host_still_has_its_status_checked(aws):
    publish()
    boto3.client("ssm", region_name=REGION).put_parameter(
        Name=f"/idp/{HOST}/HostDeploymentTool", Value="cloudformation", Type="String"
    )
    info = StackInfo(HOST, REGION)
    info.cfn = MagicMock()
    info.cfn.describe_stacks.return_value = {
        "Stacks": [{"StackStatus": "ROLLBACK_COMPLETE"}]
    }
    assert info.validate_stack() is False


def test_the_contract_is_read_once_per_instance(aws):
    publish()
    info = StackInfo(HOST, REGION)
    reads = [0]

    def record(**_kwargs: Any) -> None:
        reads[0] += 1

    info.ssm.meta.events.register("before-call.ssm.GetParameters", record)
    info.validate_stack()
    info.get_resources()
    info.get_resources()
    # Twelve names, ten to a call.
    assert reads[0] == 2


def test_which_source_answered_is_logged(aws, caplog):
    publish()
    with caplog.at_level(logging.INFO, logger=si.__name__):
        StackInfo(HOST, REGION).get_resources()
    assert "through its Parameter Store contract" in caplog.text


# --------------------------------------------------------------------------- #
# The contract does not answer: CloudFormation does, whole
# --------------------------------------------------------------------------- #


def test_a_cloudformation_host_with_an_older_contract_resolves_through_cloudformation(
    aws, caplog
):
    """A 0.7.0 host: ContractVersion 1 and no ContractRevision, and none of the
    client values. Its contract host values are ignored too."""
    publish(
        revision=None,
        leave_out=(
            "EvaluationBaselineBucketName",
            "DocumentQueueUrl",
            "LookupFunctionName",
            "StateMachineArn",
            "HITLTableName",
        ),
    )
    create_stack()
    with caplog.at_level(logging.INFO, logger=si.__name__):
        info = StackInfo(HOST, REGION)
        assert info.validate_stack() is True
        assert info.get_resources() == CFN_ANSWER
    assert info.source == si.SOURCE_CLOUDFORMATION
    assert "contract revision 1" in caplog.text


def test_a_host_with_no_contract_resolves_through_cloudformation(aws):
    create_stack()
    info = StackInfo(HOST, REGION)
    assert info.get_resources() == CFN_ANSWER
    assert info.source == si.SOURCE_CLOUDFORMATION


def test_a_partial_contract_is_set_aside_whole_and_named(aws, caplog):
    publish(leave_out=("HITLTableName",))
    create_stack()
    with caplog.at_level(logging.WARNING, logger=si.__name__):
        resources = StackInfo(HOST, REGION).get_resources()
    assert resources == CFN_ANSWER, "a partial contract was mixed in"
    assert f"/idp/{HOST}/HITLTableName" in caplog.text


def test_a_terraform_host_without_a_label_and_a_partial_contract_is_not_valid(aws):
    """Nothing can answer: the partial set is not used, and there is no stack."""
    publish(leave_out=("StateMachineArn",))
    assert StackInfo(HOST, REGION).validate_stack() is False


@pytest.mark.parametrize("version", ["2", ""])
def test_another_contract_version_resolves_through_cloudformation(aws, version):
    ssm = boto3.client("ssm", region_name=REGION)
    publish(version=None)
    if version:
        ssm.put_parameter(
            Name=f"/idp/{HOST}/ContractVersion", Value=version, Type="String"
        )
    create_stack()
    assert StackInfo(HOST, REGION).get_resources() == CFN_ANSWER


@pytest.mark.parametrize("revision", ["1", "two"])
def test_an_older_or_unreadable_revision_resolves_through_cloudformation(aws, revision):
    publish(revision=revision)
    create_stack()
    assert StackInfo(HOST, REGION).get_resources() == CFN_ANSWER


def test_an_unreadable_contract_resolves_through_cloudformation(aws, caplog):
    publish()
    create_stack()
    info = StackInfo(HOST, REGION)
    info.ssm = MagicMock()
    info.ssm.get_parameters.side_effect = denied("GetParameters")
    with caplog.at_level(logging.INFO, logger=si.__name__):
        assert info.get_resources() == CFN_ANSWER
    assert "AccessDenied" in caplog.text


def test_a_later_revision_still_resolves_through_the_contract(aws):
    """Revisions only add names, so a later one still carries this set."""
    publish(revision="7")
    assert StackInfo(HOST, REGION).get_resources() == SSM_ANSWER


def test_a_contract_host_with_no_stack_listed_is_valid(aws):
    publish()
    info = StackInfo(HOST, REGION)
    info.cfn = MagicMock()
    info.cfn.describe_stacks.return_value = {"Stacks": []}
    assert info.validate_stack() is True


def test_any_other_stack_read_failure_does_not_validate_the_host(aws):
    """Only a refusal or "does not exist" lets the contract stand in for the status."""
    publish()
    info = StackInfo(HOST, REGION)
    info.cfn = MagicMock()
    info.cfn.describe_stacks.side_effect = ClientError(
        {"Error": {"Code": "Throttling", "Message": "slow down"}}, "DescribeStacks"
    )
    assert info.validate_stack() is False


def test_a_contract_read_failing_without_an_error_code_uses_cloudformation(aws, caplog):
    publish()
    create_stack()
    info = StackInfo(HOST, REGION)
    info.ssm = MagicMock()
    info.ssm.get_parameters.side_effect = RuntimeError("no endpoint")
    with caplog.at_level(logging.INFO, logger=si.__name__):
        assert info.get_resources() == CFN_ANSWER
    assert "RuntimeError" in caplog.text


def test_malformed_parameter_entries_are_ignored(aws):
    """Entries without a string name and value are not values; the set is then
    incomplete and CloudFormation answers."""
    create_stack()
    info = StackInfo(HOST, REGION)
    info.ssm = MagicMock()
    info.ssm.get_parameters.return_value = {
        "Parameters": [
            "not-a-dict",
            {"Name": f"/idp/{HOST}/ContractVersion", "Value": 1},
        ]
    }
    assert info.get_resources() == CFN_ANSWER


def test_api_resolver_function_without_a_nested_stack_id_is_none():
    """A nested-stack entry with no physical id yet (still being created) names no
    function, so the second lookup is not made."""
    cfn = MagicMock()
    cfn.describe_stack_resource.return_value = {"StackResourceDetail": {}}
    no_contract = MagicMock()
    no_contract.get_parameters.return_value = {"Parameters": []}
    assert (
        si.api_resolver_function(cfn, HOST, "TestRunnerFunction", ssm=no_contract)
        is None
    )
    assert cfn.describe_stack_resource.call_count == 1


def _engine_info(known=None, outputs=None, error=None) -> StackInfo:
    info = StackInfo.__new__(StackInfo)
    info.stack_name = HOST
    info._resources_cache = known
    info._get_stack_outputs = MagicMock(return_value=outputs, side_effect=error)
    return info


@pytest.mark.parametrize(
    "known, outputs, error, expected",
    [
        # Resolved through CloudFormation: the resources hold the answer.
        ({"DmnEngineFunction": "arn:engine"}, {}, None, "arn:engine"),
        ({"DmnEngineFunction": ""}, {"DmnEngineFunctionArn": "x"}, None, ""),
        # Resolved through the contract, which does not publish it.
        (
            {"HITLTable": "t"},
            {"DmnEngineFunctionArn": "arn:engine"},
            None,
            "arn:engine",
        ),
        ({"HITLTable": "t"}, {}, None, ""),
        # Unknown is not "no engine".
        ({"HITLTable": "t"}, None, ValueError("Stack not found"), None),
    ],
)
def test_the_dmn_engine_is_told_apart_from_an_unreadable_stack(
    known, outputs, error, expected
):
    assert _engine_info(known, outputs, error).dmn_engine_function() == expected
