# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Functions that write the reporting bucket can use ``ReportingBucketKmsKeyArn``.

A stack can be given an existing ``ReportingBucketName`` encrypted with a KMS key of
its own, named by ``ReportingBucketKmsKeyArn``. A function that reads Parquet objects
there needs ``kms:Decrypt`` on that key, and one that writes them under the bucket's
default encryption needs ``kms:GenerateDataKey``. The reporting writer had a grant on
the stack's own key only, so on such a bucket its reads and writes were refused.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "template.yaml"

# The functions that write Parquet objects in the reporting bucket. The ones that
# only read it through Athena are not covered here.
REPORTING_WRITERS = (
    "SaveReportingDataFunctionV2",
    "DataMartRollupFunction",
    "MeteringHourMigrationFunction",
)

NEEDED = {"kms:Decrypt", "kms:GenerateDataKey"}


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation short-form tags."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def resources() -> dict:
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)["Resources"]


def _statements(function: dict) -> list[Any]:
    out = []
    for policy in function["Properties"].get("Policies", []):
        if isinstance(policy, dict) and "Statement" in policy:
            out.extend(policy["Statement"])
    return out


def _with_the_key(statement: Any) -> list[dict]:
    """The statement, or its branch under ``HasReportingBucketKmsKey``."""
    if isinstance(statement, dict) and "Fn::If" in statement:
        condition, when_true, _ = statement["Fn::If"]
        return [when_true] if condition == "HasReportingBucketKmsKey" else []
    return [statement] if isinstance(statement, dict) else []


def _names_the_key(resource: Any) -> bool:
    if resource == {"Fn::Ref": "ReportingBucketKmsKeyArn"}:
        return True
    if isinstance(resource, list):
        return any(_names_the_key(r) for r in resource)
    if isinstance(resource, dict) and "Fn::If" in resource:
        condition, when_true, _ = resource["Fn::If"]
        return condition == "HasReportingBucketKmsKey" and _names_the_key(when_true)
    return False


def _covers(actions: list[str], needed: str) -> bool:
    return any(
        a == needed or (a.endswith("*") and needed.startswith(a[:-1])) for a in actions
    )


def _grants(function: dict) -> list[dict]:
    return [
        s
        for statement in _statements(function)
        for s in _with_the_key(statement)
        if s.get("Effect") == "Allow" and _names_the_key(s.get("Resource"))
    ]


@pytest.mark.parametrize("name", REPORTING_WRITERS)
def test_a_reporting_writer_can_use_the_reporting_bucket_key(resources, name):
    grants = _grants(resources[name])
    assert grants, f"{name} has no grant on ReportingBucketKmsKeyArn"
    actions = [
        a
        for g in grants
        for a in (g["Action"] if isinstance(g["Action"], list) else [g["Action"]])
    ]
    for needed in NEEDED:
        assert _covers(actions, needed), (name, needed, actions)


def test_the_reporting_writer_grant_is_least_privilege(resources):
    (grant,) = _grants(resources["SaveReportingDataFunctionV2"])
    assert sorted(grant["Action"]) == sorted(NEEDED)
    assert grant["Resource"] == {"Fn::Ref": "ReportingBucketKmsKeyArn"}
    assert grant["Condition"] == {
        "StringEquals": {
            "kms:ViaService": {"Fn::Sub": "s3.${AWS::Region}.${AWS::URLSuffix}"}
        }
    }
