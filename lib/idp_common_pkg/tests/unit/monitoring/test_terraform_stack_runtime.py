# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Run-time stack lookups inside a Terraform deployment.

A function the generated module marks as a stack-tree reader carries
IDP_TF_RESOURCE_DIRECTORY. With it set, the hook answers ListStackResources for
the deployment and its nested stacks from that directory, without calling
DescribeStacks; without it, nothing is installed and CloudFormation is used.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import boto3
import pytest

from idp_common.utils import terraform_stack as ts

DIRECTORY = {
    "root": {
        "resources": [
            {
                "LogicalResourceId": "PATTERNSTACK",
                "ResourceType": "AWS::CloudFormation::Stack",
                "PhysicalResourceId": "arn:aws:cloudformation:us-west-2:111122223333:stack/stk-PATTERNSTACK/terraform",
            }
        ],
        "outputs": {},
        "nested": {
            "PATTERNSTACK": {
                "resources": [
                    {
                        "LogicalResourceId": "DocumentProcessingWorkflow",
                        "ResourceType": "AWS::StepFunctions::StateMachine",
                        "PhysicalResourceId": "arn:aws:states:us-west-2:111122223333:stateMachine:stk-DocumentProcessingWorkflow",
                    }
                ],
                "outputs": {},
                "nested": {},
            }
        },
    }
}


class _FakeS3:
    def get_object(self, Bucket, Key):  # noqa: N803
        assert (Bucket, Key) == ("bridge", "terraform/cfn-resource-directory.json")
        return {"Body": SimpleNamespace(read=lambda: json.dumps(DIRECTORY).encode())}


class _NoDescribe:
    def describe_stacks(self, **_):
        raise AssertionError("inside the deployment the directory comes from the env")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    )
    monkeypatch.setenv("STACK_NAME", "stk")
    monkeypatch.setattr(
        ts, "_raw_clients", lambda region, factory=None: (_NoDescribe(), _FakeS3())
    )
    ts.reset_cache()
    installed_before = ts._installed
    yield monkeypatch
    ts.reset_cache()
    # The hook patches botocore's Session.create_client process-wide; leaving
    # it in place would hook every CloudFormation client later tests create.
    # One installed before this test (importing idp_sdk installs it) stays.
    if not installed_before:
        ts.uninstall()


@pytest.mark.unit
def test_reader_function_resolves_the_stack_tree_from_the_directory(env):
    env.setenv(ts.DIRECTORY_ENV, "s3://bridge/terraform/cfn-resource-directory.json")
    ts.install_if_terraform()
    cfn = boto3.client("cloudformation", region_name="us-west-2")
    root = cfn.list_stack_resources(StackName="stk")["StackResourceSummaries"]
    nested_arn = root[0]["PhysicalResourceId"]
    nested = cfn.list_stack_resources(StackName=nested_arn)["StackResourceSummaries"]
    assert nested[0]["LogicalResourceId"] == "DocumentProcessingWorkflow"


@pytest.mark.unit
def test_nothing_is_installed_without_the_directory_env(env, monkeypatch):
    calls = []
    monkeypatch.setattr(ts, "install", lambda: calls.append(1))
    env.delenv(ts.DIRECTORY_ENV, raising=False)
    ts.install_if_terraform()
    assert calls == []


@pytest.mark.unit
def test_uninstall_restores_botocore(env):
    import botocore.session

    if ts._installed:
        pytest.skip("installed by an earlier import of idp_sdk in this process")
    original = botocore.session.Session.create_client
    env.setenv(ts.DIRECTORY_ENV, "s3://bridge/terraform/cfn-resource-directory.json")
    ts.install_if_terraform()
    assert botocore.session.Session.create_client is not original
    ts.uninstall()
    assert botocore.session.Session.create_client is original


class _S3Error:
    """An S3 client whose get_object fails with ``code``."""

    def __init__(self, code: str):
        self.code = code

    def get_object(self, Bucket, Key):  # noqa: N803
        from botocore.exceptions import ClientError

        raise ClientError({"Error": {"Code": self.code, "Message": "x"}}, "GetObject")


def _no_cloudformation_endpoint(env):
    """Point CloudFormation at a closed port: a call that is sent on fails with
    a connection error instead of anything the assertions accept."""
    env.setenv("AWS_ENDPOINT_URL_CLOUDFORMATION", "http://127.0.0.1:9")
    env.setenv("AWS_MAX_ATTEMPTS", "1")


@pytest.mark.unit
def test_a_directory_not_written_yet_reads_as_no_such_stack_without_cloudformation(
    env,
):
    """A scheduled reader can run during the first apply, before the module
    writes its directory. It gets CloudFormation's own answer for a missing
    stack, which callers already treat as nothing to list, and no call is sent
    to CloudFormation, which a service control policy may deny."""
    from botocore.exceptions import ClientError

    env.setattr(
        ts,
        "_raw_clients",
        lambda region, factory=None: (_NoDescribe(), _S3Error("NoSuchKey")),
    )
    _no_cloudformation_endpoint(env)
    env.setenv(ts.DIRECTORY_ENV, "s3://bridge/terraform/cfn-resource-directory.json")
    ts.install_if_terraform()
    cfn = boto3.client("cloudformation", region_name="us-west-2")
    with pytest.raises(ClientError) as raised:
        cfn.list_stack_resources(StackName="stk")
    error = raised.value.response["Error"]
    assert error["Code"] == "ValidationError"
    assert error["Message"] == "Stack with id stk does not exist"


@pytest.mark.unit
def test_any_other_directory_failure_is_raised_and_not_sent_to_cloudformation(env):
    from botocore.exceptions import ClientError

    env.setattr(
        ts,
        "_raw_clients",
        lambda region, factory=None: (_NoDescribe(), _S3Error("AccessDenied")),
    )
    _no_cloudformation_endpoint(env)
    env.setenv(ts.DIRECTORY_ENV, "s3://bridge/terraform/cfn-resource-directory.json")
    ts.install_if_terraform()
    cfn = boto3.client("cloudformation", region_name="us-west-2")
    with pytest.raises(ClientError) as raised:
        cfn.list_stack_resources(StackName="stk")
    assert raised.value.response["Error"]["Code"] == "AccessDenied"
