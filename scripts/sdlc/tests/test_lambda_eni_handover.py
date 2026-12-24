# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A Lambda ENI still being released at the end of a teardown is handed to the
next run instead of failing this one.

The weekly Terraform VPC run of 2026-12-24 deployed, passed every suite step and
then failed its teardown: two of its ImageBootstrapFunction's interfaces were
still attached when the 600 s ENI wait ended. Lambda deleted the function at
12:17:24 and its execution role went at 12:17:31, which is the case the Lambda
Developer Guide names for an interface Lambda can no longer delete (it becomes
an orphaned `interface` ENI). Both were detached and `available` later that day.

What is pinned here: the teardown records such an interface in the source bucket
(record_lambda_enis_for_later) and is not failed for it; a record it cannot write
leaves the interface a finding; and the next run's cleanup_stale_lambda_enis
deletes a recorded interface only once it is detached and still carries the
description its run recorded, then the record. The generic Step 0 contract (a
failed listing is a finding, a per-item failure is not) is driven for this sweep
with the others in test_startup_sweep_outcomes.py.
"""

import io
import json

import pytest
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit

STACK = "idp-1224-110621"
DESCRIPTION = f"AWS Lambda VPC ENI-{STACK}-ImageBootstrapFunction-fd0618dd"
BUCKET = "a-source-bucket"


def _not_found(eni_id):
    return ClientError(
        {
            "Error": {
                "Code": "InvalidNetworkInterfaceID.NotFound",
                "Message": f"The networkInterface ID '{eni_id}' does not exist",
            }
        },
        "DescribeNetworkInterfaces",
    )


class _Aws:
    """S3 objects and EC2 interfaces, standing in for every client asked for."""

    def __init__(self, enis=None, put_error=None):
        self.objects = {}
        self.enis = dict(enis or {})
        self.put_error = put_error
        self.deleted_enis = []
        self.regions = []

    # s3
    def put_object(self, Bucket, Key, Body, ContentType):  # noqa: N803
        if self.put_error:
            raise self.put_error
        self.objects[Key] = Body

    def get_paginator(self, api):
        assert api == "list_objects_v2"
        objects = self.objects

        class _Pages:
            def paginate(self, Bucket, Prefix):  # noqa: N803
                return [
                    {"Contents": [{"Key": k} for k in objects if k.startswith(Prefix)]}
                ]

        return _Pages()

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key):  # noqa: N803
        del self.objects[Key]

    # ec2
    def describe_network_interfaces(self, NetworkInterfaceIds):  # noqa: N803
        (eni_id,) = NetworkInterfaceIds
        if eni_id not in self.enis:
            raise _not_found(eni_id)
        return {"NetworkInterfaces": [dict(self.enis[eni_id])]}

    def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
        self.deleted_enis.append(NetworkInterfaceId)
        del self.enis[NetworkInterfaceId]


def _install(cbd, monkeypatch, aws, bucket=BUCKET):
    def _client(service, region_name=None, config=None):
        aws.regions.append((service, region_name))
        return aws

    monkeypatch.setattr(cbd.boto3, "client", _client)
    if bucket:
        monkeypatch.setenv("SOURCE_BUCKET", bucket)
    else:
        monkeypatch.delenv("SOURCE_BUCKET", raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _handed_over(eni_id="eni-1"):
    return {
        "id": eni_id,
        "description": DESCRIPTION,
        "interface_type": "lambda",
        "status": "in-use",
        "vpc_id": "vpc-1",
        "subnet_id": "subnet-1",
    }


def _interface(eni_id="eni-1", status="available", description=DESCRIPTION):
    return {
        "NetworkInterfaceId": eni_id,
        "Status": status,
        "InterfaceType": "interface",
        "Description": description,
    }


def _record_key(cbd):
    return f"{cbd.LAMBDA_ENI_RECORD_S3_PREFIX}/{STACK}.json"


# --------------------------------------------------------------------------- #
# The teardown's half: record, or report.
# --------------------------------------------------------------------------- #


def test_a_recorded_hand_over_is_not_a_finding(cbd, monkeypatch):
    aws = _Aws()
    _install(cbd, monkeypatch, aws)
    assert cbd.record_lambda_enis_for_later(STACK, [_handed_over()]) == []
    record = json.loads(aws.objects[_record_key(cbd)])
    assert record["stack_name"] == STACK
    assert record["region"] == "us-east-1"
    assert [e["id"] for e in record["enis"]] == ["eni-1"]


def test_nothing_to_hand_over_writes_nothing(cbd, monkeypatch):
    aws = _Aws()
    _install(cbd, monkeypatch, aws)
    assert cbd.record_lambda_enis_for_later(STACK, []) == []
    assert aws.objects == {}


@pytest.mark.parametrize(
    "bucket, put_error", [("", None), (BUCKET, RuntimeError("no"))]
)
def test_a_hand_over_that_cannot_be_recorded_stays_a_finding(
    cbd, monkeypatch, bucket, put_error
):
    aws = _Aws(put_error=put_error)
    _install(cbd, monkeypatch, aws, bucket=bucket)
    findings = cbd.record_lambda_enis_for_later(STACK, [_handed_over()])
    assert len(findings) == 1 and "eni-1" in findings[0] and STACK in findings[0]


def test_the_terraform_teardown_records_what_the_sweep_handed_over(cbd, monkeypatch):
    aws = _Aws()
    _install(cbd, monkeypatch, aws)

    def _sweep(record, ec2, deferred):
        deferred.append(_handed_over())
        return []

    monkeypatch.setattr(cbd.teardown_sweeps, "sweep_lambda_enis", _sweep)
    assert cbd._sweep_lambda_enis_of(STACK, [f"{STACK}-ImageBootstrapFunction"]) == []
    assert _record_key(cbd) in aws.objects


def test_the_cloudformation_teardown_records_what_the_sweep_handed_over(
    cbd, monkeypatch
):
    aws = _Aws()
    _install(cbd, monkeypatch, aws)

    def _sweep(record, cf, iam, ec2, deferred_enis):
        deferred_enis.append(_handed_over())
        return []

    monkeypatch.setattr(cbd.teardown_sweeps, "sweep_after_delete", _sweep)
    record = cbd.teardown_sweeps.StackRecord(stack_name=STACK, functions=["f"])
    assert cbd._sweep_stack_after_delete(record) == []
    assert _record_key(cbd) in aws.objects


# --------------------------------------------------------------------------- #
# The next run's half: delete once detached, then the record.
# --------------------------------------------------------------------------- #


def _recorded(cbd, aws, enis, region="eu-central-1"):
    aws.objects[_record_key(cbd)] = json.dumps(
        {
            "stack_name": STACK,
            "region": region,
            "recorded_at": "2026-12-24T12:28:39+00:00",
            "enis": enis,
        }
    ).encode()


def test_a_detached_recorded_eni_is_deleted_and_then_its_record(cbd, monkeypatch):
    aws = _Aws(enis={"eni-1": _interface()})
    _install(cbd, monkeypatch, aws)
    _recorded(cbd, aws, [_handed_over()])
    assert cbd.cleanup_stale_lambda_enis() == []
    assert aws.deleted_enis == ["eni-1"]
    assert aws.objects == {}
    # The interface is looked up in the Region its run recorded.
    assert ("ec2", "eu-central-1") in aws.regions


def test_an_eni_still_attached_keeps_its_record(cbd, monkeypatch, capsys):
    aws = _Aws(enis={"eni-1": _interface(status="in-use")})
    _install(cbd, monkeypatch, aws)
    _recorded(cbd, aws, [_handed_over()])
    assert cbd.cleanup_stale_lambda_enis() == []
    assert aws.deleted_enis == []
    assert _record_key(cbd) in aws.objects
    assert "kept for the next run" in capsys.readouterr().out


def test_an_eni_already_gone_counts_as_done(cbd, monkeypatch):
    aws = _Aws(enis={"eni-2": _interface("eni-2")})
    _install(cbd, monkeypatch, aws)
    _recorded(cbd, aws, [_handed_over("eni-1"), _handed_over("eni-2")])
    assert cbd.cleanup_stale_lambda_enis() == []
    assert aws.deleted_enis == ["eni-2"]
    assert aws.objects == {}


@pytest.mark.parametrize(
    "description",
    [
        "AWS Lambda VPC ENI-idp-0101-000000-ImageBootstrapFunction-fd0618dd",
        "Interface for NAT Gateway nat-0e40d23811c8aa334",
    ],
)
def test_an_eni_whose_description_changed_is_left_alone(cbd, monkeypatch, description):
    aws = _Aws(enis={"eni-1": _interface(description=description)})
    _install(cbd, monkeypatch, aws)
    recorded = dict(_handed_over(), description=description)
    _recorded(cbd, aws, [_handed_over() if "NAT" in description else recorded])
    assert cbd.cleanup_stale_lambda_enis() == []
    assert aws.deleted_enis == []
    assert _record_key(cbd) in aws.objects


def test_no_bucket_means_the_sweep_did_not_run(cbd, monkeypatch):
    _install(cbd, monkeypatch, _Aws(), bucket="")
    assert cbd.cleanup_stale_lambda_enis() is None
