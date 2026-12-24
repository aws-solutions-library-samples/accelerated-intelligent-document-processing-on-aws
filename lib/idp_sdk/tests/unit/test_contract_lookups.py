# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The config, Test Studio, chat, attributes and tenancy lookups read the host's
Parameter Store contract first (issue #2963).

Each lookup that used to read a resource, a parameter or an output of the stack
tree by logical id now reads the contract name that carries the same value when
the host publishes it, and needs no ``cloudformation:`` permission there; on a host
that does not, it reads CloudFormation exactly as before, whole. The host values
(the table and bucket names, the user pool) are in every revision; the client
values the Test Studio, chat and tenancy lookups add are in revision 3.

moto serves Parameter Store, so the reads take the real ``GetParameters`` shape.
CloudFormation is a client that records each call and either refuses it, which is
what a caller denied ``cloudformation:*`` sees, or answers from fixed lists, so a
test shows both that the contract answered and that CloudFormation was not asked.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk._core import stack_info as si
from idp_sdk._core import ui_api
from idp_sdk._core.resolver_invoke import api_resolver_stack_output
from idp_sdk._core.stack_info import StackInfo

pytestmark = pytest.mark.unit

HOST = "b71c-host"
REGION = "us-west-2"
ACCOUNT = "123456789012"

#: Revision 1 host values and revision 3 client values, each different from what
#: the CloudFormation path answers below, so a mixed answer is visible.
CONTRACT = {
    "ConfigurationTableName": "ssm-config",
    "ConfigurationBucketName": "ssm-config-bucket",
    "TrackingTableName": "ssm-tracking",
    "UsersTableName": "ssm-users",
    "UserPoolId": "us-west-2_ssm",
    "UserPoolClientId": "ssm-client",
    "InputBucketName": "ssm-input",
    "OutputBucketName": "ssm-output",
    "ReportingBucketName": "ssm-reporting",
    "TestRunnerFunctionName": "ssm-test-runner",
    "TestSetResolverFunctionName": "ssm-test-set-resolver",
    "TestResultsResolverFunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:ssm-results",  # arn-partition-ok: test fixture
    "AbortTestRunsResolverFunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:ssm-abort",  # arn-partition-ok: test fixture
    "ReprocessDocumentResolverFunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:ssm-reprocess",  # arn-partition-ok: test fixture
    "ReviewQueuesResolverFunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:ssm-review",  # arn-partition-ok: test fixture
    "HttpApiEndpoint": f"https://ssm.execute-api.{REGION}.amazonaws.com/api/",
    "IdHelperChatMemoryTableName": "ssm-memory",
    "ReportingDatabaseName": "ssm_reporting",
    "TenantIsolationMode": "Strict",
    "TenantGrantSource": "Api",
    "AllowedSignUpEmailDomain": "example.org,example.net",
}
REVISION_3_ONLY = {
    "TestRunnerFunctionName",
    "TestSetResolverFunctionName",
    "TestResultsResolverFunctionArn",
    "AbortTestRunsResolverFunctionArn",
    "ReprocessDocumentResolverFunctionArn",
    "ReviewQueuesResolverFunctionArn",
    "HttpApiEndpoint",
    "IdHelperChatMemoryTableName",
    "ReportingDatabaseName",
    "TenantIsolationMode",
    "TenantGrantSource",
    "AllowedSignUpEmailDomain",
}
#: What CloudFormation answers, by logical id.
CFN_RESOURCES = {
    "ConfigurationTable": "cfn-config",
    "ConfigurationBucket": "cfn-config-bucket",
    "TrackingTable": "cfn-tracking",
    "UsersTable": "cfn-users",
    "UserPool": "us-west-2_cfn",
    "UserPoolClient": "cfn-client",
    "InputBucket": "cfn-input",
    "OutputBucket": "cfn-output",
    "IdHelperChatMemoryTable": "cfn-memory",
    "APIRESOLVERSTACK": "cfn-api-stack",
}
CFN_PARAMETERS = {
    "TenantIsolationMode": "Off",
    "TenantGrantSource": "Manual",
    "AllowedSignUpEmailDomain": "cfn.example",
}


class RecordingCfn:
    """CloudFormation that records every call and refuses each when ``denied``."""

    def __init__(self, denied: bool):
        self.denied = denied
        self.calls: List[str] = []
        self.meta = type("Meta", (), {"region_name": REGION})()

    def _call(self, operation: str) -> None:
        self.calls.append(operation)
        if self.denied:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "explicit deny"}},
                operation,
            )

    def get_paginator(self, name: str):
        assert name == "list_stack_resources"
        cfn = self

        class Paginator:
            def paginate(self, StackName: str):
                cfn._call("ListStackResources")
                return [
                    {
                        "StackResourceSummaries": [
                            {"LogicalResourceId": k, "PhysicalResourceId": v}
                            for k, v in CFN_RESOURCES.items()
                        ]
                    }
                ]

        return Paginator()

    def describe_stacks(self, StackName: str) -> Dict[str, Any]:
        self._call("DescribeStacks")
        return {
            "Stacks": [
                {
                    "StackStatus": "UPDATE_COMPLETE",
                    "Parameters": [
                        {"ParameterKey": k, "ParameterValue": v}
                        for k, v in CFN_PARAMETERS.items()
                    ],
                    "Outputs": [
                        {
                            "OutputKey": "HttpApiEndpoint",
                            "OutputValue": "https://cfn/api",
                        }
                    ],
                }
            ]
        }

    def describe_stack_resource(self, StackName: str, LogicalResourceId: str):
        self._call("DescribeStackResource")
        physical = {
            "APIRESOLVERSTACK": "cfn-api-stack",
            "TestRunnerFunction": "cfn-test-runner",
            "TestSetResolverFunction": "cfn-test-set-resolver",
        }[LogicalResourceId]
        return {"StackResourceDetail": {"PhysicalResourceId": physical}}


@pytest.fixture
def ssm(aws_credentials):
    with mock_aws():
        yield boto3.client("ssm", region_name=REGION)


def publish(ssm, revision: Optional[str], leave_out=()) -> None:
    ssm.put_parameter(Name=f"/idp/{HOST}/ContractVersion", Value="1", Type="String")
    if revision is not None:
        ssm.put_parameter(
            Name=f"/idp/{HOST}/ContractRevision", Value=revision, Type="String"
        )
    for name, value in CONTRACT.items():
        if name in leave_out:
            continue
        if name in REVISION_3_ONLY and (revision is None or int(revision) < 3):
            continue
        ssm.put_parameter(Name=f"/idp/{HOST}/{name}", Value=value, Type="String")


# ----- stack_resources (config-*, attributes, tenancy) -----------------------


def test_a_host_value_is_read_from_any_revision_with_no_cloudformation_call(ssm):
    """The tables and buckets are host values, which 0.7.0 (revision 1) already
    publishes, so the config and tenancy lookups work there too."""
    publish(ssm, revision=None)
    cfn = RecordingCfn(denied=True)

    found = si.stack_resources(
        HOST,
        REGION,
        {"ConfigurationTable", "ConfigurationBucket", "UsersTable"},
        cfn=cfn,
        ssm=ssm,
    )

    assert found == {
        "ConfigurationTable": "ssm-config",
        "ConfigurationBucket": "ssm-config-bucket",
        "UsersTable": "ssm-users",
    }
    assert cfn.calls == []


def test_a_revision_3_name_on_an_older_host_reads_cloudformation_whole(ssm):
    publish(ssm, revision="2")
    cfn = RecordingCfn(denied=False)

    found = si.stack_resources(
        HOST,
        REGION,
        {"ConfigurationTable", "IdHelperChatMemoryTable"},
        cfn=cfn,
        ssm=ssm,
    )

    assert found == {
        "ConfigurationTable": "cfn-config",
        "IdHelperChatMemoryTable": "cfn-memory",
    }
    assert cfn.calls == ["ListStackResources"]


def test_a_logical_id_the_contract_does_not_carry_reads_cloudformation(ssm):
    publish(ssm, revision="3")
    cfn = RecordingCfn(denied=False)

    found = si.stack_resources(
        HOST, REGION, {"ConfigurationTable", "APIRESOLVERSTACK"}, cfn=cfn, ssm=ssm
    )

    assert found["ConfigurationTable"] == "cfn-config"
    assert cfn.calls == ["ListStackResources"]


def test_a_host_with_no_contract_reads_cloudformation(ssm):
    cfn = RecordingCfn(denied=False)
    found = si.stack_resources(HOST, REGION, {"ConfigurationTable"}, cfn=cfn, ssm=ssm)
    assert found == {"ConfigurationTable": "cfn-config"}


def test_stack_info_reads_one_resource_from_the_contract(ssm, monkeypatch):
    """``attributes`` reads the configuration table through ``stack_resource``."""
    publish(ssm, revision=None)
    info = StackInfo(HOST, REGION)
    info.ssm = ssm
    monkeypatch.setattr(
        info, "_get_table_name", lambda lid: pytest.fail(f"read {lid} from the stack")
    )
    assert info.stack_resource("ConfigurationTable") == "ssm-config"


# ----- stack_parameter (tenancy) ---------------------------------------------


def test_a_stack_parameter_is_read_from_revision_3(ssm):
    publish(ssm, revision="3")
    cfn = RecordingCfn(denied=True)

    assert si.stack_parameter(HOST, REGION, "TenantGrantSource", cfn=cfn, ssm=ssm) == (
        "Api"
    )
    assert (
        si.stack_parameter(HOST, REGION, "AllowedSignUpEmailDomain", cfn=cfn, ssm=ssm)
        == "example.org,example.net"
    )
    assert cfn.calls == []


def test_an_empty_domain_list_is_published_as_no_parameter(ssm):
    """A parameter value cannot be empty, so the host leaves the name out; on a
    revision 3 host its absence is the empty value, not a missing contract."""
    publish(ssm, revision="3", leave_out={"AllowedSignUpEmailDomain"})
    cfn = RecordingCfn(denied=True)

    assert (
        si.stack_parameter(HOST, REGION, "AllowedSignUpEmailDomain", cfn=cfn, ssm=ssm)
        == ""
    )
    assert cfn.calls == []


def test_a_missing_required_revision_3_name_reads_cloudformation(ssm):
    publish(ssm, revision="3", leave_out={"TenantGrantSource"})
    cfn = RecordingCfn(denied=False)

    assert (
        si.stack_parameter(HOST, REGION, "TenantGrantSource", cfn=cfn, ssm=ssm)
        == "Manual"
    )
    assert cfn.calls == ["DescribeStacks"]


def test_a_stack_parameter_on_an_older_host_reads_cloudformation(ssm):
    publish(ssm, revision="2")
    cfn = RecordingCfn(denied=False)
    assert (
        si.stack_parameter(HOST, REGION, "TenantIsolationMode", cfn=cfn, ssm=ssm)
        == "Off"
    )


# ----- the API resolver stack (process --test-set, Test Studio, reprocess) ---


@pytest.mark.parametrize(
    "logical_id, name",
    sorted(si.CONTRACT_API_RESOLVER_FUNCTIONS.items()),
)
def test_a_test_function_is_read_from_revision_3(ssm, logical_id, name):
    publish(ssm, revision="3")
    cfn = RecordingCfn(denied=True)

    assert si.api_resolver_function(cfn, HOST, logical_id, ssm=ssm) == CONTRACT[name]
    assert cfn.calls == []


def test_a_test_function_on_an_older_host_reads_the_nested_stack(ssm):
    publish(ssm, revision="2")
    cfn = RecordingCfn(denied=False)

    assert (
        si.api_resolver_function(cfn, HOST, "TestRunnerFunction", ssm=ssm)
        == "cfn-test-runner"
    )
    assert cfn.calls == ["DescribeStackResource", "DescribeStackResource"]


@pytest.mark.parametrize("output", sorted(si.CONTRACT_API_RESOLVER_OUTPUTS))
def test_a_resolver_output_is_read_from_revision_3(ssm, output):
    publish(ssm, revision="3")
    info = StackInfo(HOST, REGION)
    info.ssm = ssm
    info.cfn = RecordingCfn(denied=True)

    assert api_resolver_stack_output(info, output) == CONTRACT[output]
    assert info.cfn.calls == []


def test_a_resolver_output_on_an_older_host_reads_the_nested_stack(ssm, monkeypatch):
    publish(ssm, revision="2")
    info = StackInfo(HOST, REGION)
    info.ssm = ssm
    asked = []
    monkeypatch.setattr(
        info,
        "get_nested_stack_output",
        lambda nested_stack_pattern, output_key: asked.append(output_key) or "cfn",
    )

    assert api_resolver_stack_output(info, "TestResultsResolverFunctionArn") == "cfn"
    assert asked == ["TestResultsResolverFunctionArn"]


# ----- tenancy verify ----------------------------------------------------------


def test_the_ui_context_is_read_from_revision_3(ssm):
    publish(ssm, revision="3")
    cfn = RecordingCfn(denied=True)

    ctx = ui_api.resolve_ui_context(HOST, REGION, cfn=cfn, ssm=ssm)

    assert (ctx.user_pool, ctx.client, ctx.users_table) == (
        "us-west-2_ssm",
        "ssm-client",
        "ssm-users",
    )
    assert ctx.api_base == f"https://ssm.execute-api.{REGION}.amazonaws.com/api"
    assert cfn.calls == []


def test_the_ui_context_on_an_older_host_reads_cloudformation(ssm):
    publish(ssm, revision="2")
    cfn = RecordingCfn(denied=False)

    ctx = ui_api.resolve_ui_context(HOST, REGION, cfn=cfn, ssm=ssm)

    assert ctx.user_pool == "us-west-2_cfn"
    assert ctx.api_base == "https://cfn/api"
    assert "ListStackResources" in cfn.calls


# ----- the operations, end to end ----------------------------------------------


def test_the_config_and_tenancy_operations_need_no_cloudformation(ssm, monkeypatch):
    """``config-*`` and ``tenancy`` through the SDK's own operations, with every
    CloudFormation call refused."""
    from idp_sdk import IDPClient

    publish(ssm, revision="3")
    client = IDPClient(stack_name=HOST, region=REGION)
    denied = RecordingCfn(denied=True)
    monkeypatch.setattr(client.config, "_cloudformation_client", lambda: denied)
    monkeypatch.setattr(
        client.tenancy,
        "_boto",
        lambda service: denied if service == "cloudformation" else ssm,
    )

    assert client.config._lookup_stack_resources(
        HOST, {"ConfigurationTable", "ConfigurationBucket"}
    ) == {
        "ConfigurationTable": "ssm-config",
        "ConfigurationBucket": "ssm-config-bucket",
    }
    assert client.tenancy.grant_source() == "Api"
    assert client.tenancy.isolation_mode() == "Strict"
    assert client.tenancy.verify_email_domain() == "example.org"
    assert client.tenancy._buckets(HOST) == {
        "InputBucket": "ssm-input",
        "OutputBucket": "ssm-output",
    }
    assert denied.calls == []


def test_no_parameter_store_client_reads_the_nested_stack(monkeypatch):
    """Building the SSM client is part of the contract read: a failure there (no
    Region, say) reads the stack, as any other contract failure does."""

    def no_client(region):
        raise RuntimeError("NoRegionError")

    monkeypatch.setattr(si, "_ssm_client", no_client)
    cfn = RecordingCfn(denied=False)

    assert si.api_resolver_function(cfn, HOST, "TestRunnerFunction") == (
        "cfn-test-runner"
    )
