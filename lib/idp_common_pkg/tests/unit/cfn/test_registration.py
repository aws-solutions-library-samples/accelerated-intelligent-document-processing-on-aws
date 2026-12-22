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


def test_the_default_client_is_the_contracts_bounded_one(monkeypatch):
    """The contract's client has short timeouts, so a CloudFormation that cannot be
    reached is a prompt omission instead of a hang; it is asked for the stack's
    Region."""
    from idp_common.cfn import custom_resource

    cfn = _Cfn([{"Parameters": [{"ParameterKey": "K", "ParameterValue": "v"}]}])
    asked = []

    def client(service, region=""):
        asked.append((service, region))
        return cfn

    monkeypatch.setattr(custom_resource, "client", client)
    assert registration.stack_parameters(STACK) == {"values": {"K": "v"}, "noEcho": []}
    assert asked == [("cloudformation", "us-east-1")]


def test_a_client_that_cannot_be_built_is_an_omission_not_a_failure(monkeypatch):
    from idp_common.cfn import custom_resource

    def client(service, region=""):
        raise RuntimeError("no endpoint")

    monkeypatch.setattr(custom_resource, "client", client)
    assert registration.stack_parameters(STACK) is None


def test_a_terraform_bridge_stack_id_is_never_read(monkeypatch):
    """The bridge's stack id names no stack, and the account may deny every
    cloudformation: action, so not even a client is built for it."""
    from idp_common.cfn import custom_resource

    def client(service, region=""):
        raise AssertionError("no CloudFormation client may be built")

    monkeypatch.setattr(custom_resource, "client", client)
    cfn = _Cfn([{"Parameters": [{"ParameterKey": "K", "ParameterValue": "v"}]}])
    terraform = (
        "arn:aws:cloudformation:us-east-1:123456789012:stack/x-feature-y/terraform"
    )
    assert registration.stack_parameters(terraform) is None
    assert registration.stack_parameters(terraform, cfn) is None
    assert cfn.asked == []


def _long_stack(count, length):
    return _Cfn(
        [
            {
                "Parameters": [
                    {"ParameterKey": f"P{i:03d}", "ParameterValue": "v" * length}
                    for i in range(count)
                ]
                + [
                    {"ParameterKey": "MainStackName", "ParameterValue": "IDP"},
                    {"ParameterKey": "Secret", "ParameterValue": "****"},
                ]
            }
        ]
    )


def test_parameters_within_the_bound_are_recorded_whole():
    record = registration.stack_parameters(STACK, _long_stack(10, 4096))
    assert record is not None
    assert "omitted" not in record
    assert len(record["values"]) == 11


def test_parameters_past_the_bound_are_omitted_by_key_never_shortened():
    """200 values of 4,096 characters, CloudFormation's own limits, are about 800 KB.
    The record stays within the bound, keeps every value it records exactly as the
    stack holds it, and names each value it left out."""
    record = registration.stack_parameters(STACK, _long_stack(199, 4096))
    assert record is not None
    values, omitted = record["values"], record["omitted"]
    total = sum(len(k) + len(v) for k, v in values.items())

    assert total <= registration.MAX_RECORDED_CHARACTERS
    assert all(v == "v" * 4096 for k, v in values.items() if k.startswith("P"))
    assert values["MainStackName"] == "IDP"
    assert record["noEcho"] == ["Secret"]
    assert set(values) | set(omitted) == {f"P{i:03d}" for i in range(199)} | {
        "MainStackName"
    }
    assert not set(values) & set(omitted)
    assert omitted == sorted(omitted)


def test_the_longest_values_are_omitted_first():
    cfn = _Cfn(
        [
            {
                "Parameters": [
                    {"ParameterKey": f"L{i}", "ParameterValue": "x" * 4096}
                    for i in range(12)
                ]
                + [
                    {"ParameterKey": f"S{i}", "ParameterValue": "y" * 100}
                    for i in range(20)
                ]
            }
        ]
    )
    record = registration.stack_parameters(STACK, cfn)
    assert record is not None
    assert all(k.startswith("L") for k in record["omitted"])
    assert all(f"S{i}" in record["values"] for i in range(20))
