# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What an extension's RegisterFeature resource adds to its registration."""

import pytest

from idp_common.cfn import registration

pytestmark = pytest.mark.unit

STACK = "arn:aws:cloudformation:us-east-1:123456789012:stack/x-feature-y/abc"


class _Cfn:
    def __init__(self, stacks=None, error=None):
        self.stacks = stacks
        self.error = error
        self.asked = []

    def describe_stacks(self, StackName):  # noqa: N803 - boto3's keyword
        self.asked.append(StackName)
        if self.error:
            raise self.error
        return {"Stacks": self.stacks or []}


def test_host_values_are_the_property_sorted_and_distinct():
    properties = {"HostValues": ["WebUIBucketName", "UserPoolId", "UserPoolId"]}
    assert registration.host_values(properties) == ["UserPoolId", "WebUIBucketName"]


@pytest.mark.parametrize("properties", [{}, {"HostValues": "UserPoolId"}, None])
def test_no_list_is_no_host_values(properties):
    assert registration.host_values(properties) == []


def test_the_parameters_are_read_from_this_stack_with_no_echo_by_key_only():
    cfn = _Cfn(
        [
            {
                "Parameters": [
                    {"ParameterKey": "MainStackName", "ParameterValue": "IDP"},
                    {"ParameterKey": "Secret", "ParameterValue": "****"},
                    {"ParameterKey": "Empty"},
                ]
            }
        ]
    )
    assert registration.stack_parameters(STACK, cfn) == {
        "values": {"MainStackName": "IDP", "Empty": ""},
        "noEcho": ["Secret"],
    }
    assert cfn.asked == [STACK]


def test_an_unreadable_stack_records_no_parameters_rather_than_failing():
    assert registration.stack_parameters(STACK, _Cfn(error=RuntimeError("x"))) is None
    assert registration.stack_parameters(STACK, _Cfn([])) is None


def test_the_artifact_names_where_the_stack_came_from():
    cfn = _Cfn([{"Parameters": [{"ParameterKey": "K", "ParameterValue": "v"}]}])
    assert registration.artifact(
        stack_id=STACK,
        bucket="bkt",
        prefix="p/extensions/y/",
        version="1.2.3",
        cloudformation=cfn,
    ) == {
        "bucket": "bkt",
        "prefix": "p/extensions/y",
        "version": "1.2.3",
        "deployer": "cloudformation",
        "parameters": {"values": {"K": "v"}, "noEcho": []},
    }


def test_an_artifact_without_readable_parameters_still_names_its_source():
    record = registration.artifact(
        stack_id=STACK,
        bucket="bkt",
        prefix="p",
        version="1",
        cloudformation=_Cfn(error=RuntimeError("denied")),
    )
    assert record == {
        "bucket": "bkt",
        "prefix": "p",
        "version": "1",
        "deployer": "cloudformation",
    }


def test_a_terraform_install_reads_nothing_from_cloudformation():
    """Under the bridge the stack id names no stack, and the account may deny
    CloudFormation outright: the record says so and no call is made."""
    cfn = _Cfn([{"Parameters": [{"ParameterKey": "K", "ParameterValue": "v"}]}])
    record = registration.artifact(
        stack_id="arn:aws:cloudformation:us-east-1:123456789012:stack/x-feature-y/terraform",
        bucket="bkt",
        prefix="p/",
        version="1",
        cloudformation=cfn,
    )
    assert record == {
        "bucket": "bkt",
        "prefix": "p",
        "version": "1",
        "deployer": "terraform",
    }
    assert cfn.asked == []
