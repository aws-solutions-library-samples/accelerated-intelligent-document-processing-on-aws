# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every principal that uses the reporting bucket can use ``ReportingBucketKmsKeyArn``.

A stack can be given an existing ``ReportingBucketName`` encrypted with a KMS key of
its own, named by ``ReportingBucketKmsKeyArn``. A principal that reads Parquet objects
there needs ``kms:Decrypt`` on that key, and one that writes objects under the
bucket's default encryption needs ``kms:GenerateDataKey``. Athena reads the data and
writes a query's results with the caller's credentials, so a function that queries
the bucket through Athena needs both, since its results go under ``athena-results/``
in the same bucket.

The reporting writer had a grant on the stack's own key only (#3091), and the
functions that query the bucket had none (#3093), so on such a bucket their reads,
writes and queries were refused. ``test_every_reporting_bucket_principal_is_covered``
derives the principals from ``template.yaml`` and ``nested/api-resolvers/template.yaml``,
the two templates that receive ``ReportingBucketKmsKeyArn``, so a new principal there
holding S3 access to the bucket fails until it is given the key or added to a list
below. Conditional policy entries are read in both arms, and a standalone
``AWS::IAM::Policy`` or ``AWS::IAM::ManagedPolicy`` resource that grants S3 access to
the bucket is reported as well. The other nested stacks are not passed the key; a principal in one of them
that read the bucket directly would need the parameter wired to that stack first. The
pattern stack, whose functions hand their reporting rows to the reporting writer
rather than writing them, is held to having no such principal at all
(``test_the_pattern_stack_holds_no_grant_on_the_reporting_bucket``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "template.yaml"
API_RESOLVERS = REPO_ROOT / "nested" / "api-resolvers" / "template.yaml"
PATTERN = REPO_ROOT / "patterns" / "unified" / "template.yaml"
FEATURE_PLATFORM = (
    REPO_ROOT / "feature-platform" / "main-stack-extensions" / "template.yaml"
)

KEY_PARAMETER = "ReportingBucketKmsKeyArn"
KEY_CONDITION = "HasReportingBucketKmsKey"

# (template, logical id) of the principals that need kms:Decrypt and
# kms:GenerateDataKey: the writers of the bucket's Parquet objects, and the
# functions whose Athena queries read it and write their results into it.
READ_WRITE = (
    (TEMPLATE, "SaveReportingDataFunctionV2"),
    (TEMPLATE, "DataMartRollupFunction"),
    (TEMPLATE, "MeteringHourMigrationFunction"),
    (TEMPLATE, "AgentProcessorFunction"),
    (TEMPLATE, "AgentChatProcessorFunction"),
    (TEMPLATE, "ChatStreamProcessorFunction"),
    (TEMPLATE, "AgentCoreMCPHandlerFunction"),
    (API_RESOLVERS, "TestResultsResolverFunction"),
)

# Principals that only read the bucket: kms:Decrypt and nothing else. Delete
# Tests reads an object's rows before deleting it, and a delete needs no key.
READ_ONLY = (
    (TEMPLATE, "DocumentSectionsCrawlerRole"),
    (API_RESOLVERS, "DeleteTestsResolverFunction"),
)

# The grants added for #3091 and #3093 carry exactly these actions and this
# condition. The data-mart rollup and the MeteringHour migration name the key in
# a wider statement written before them, and are checked for coverage only.
LEAST_PRIVILEGE = (
    (TEMPLATE, "SaveReportingDataFunctionV2"),
    (TEMPLATE, "AgentProcessorFunction"),
    (TEMPLATE, "AgentChatProcessorFunction"),
    (TEMPLATE, "ChatStreamProcessorFunction"),
    (TEMPLATE, "AgentCoreMCPHandlerFunction"),
    (API_RESOLVERS, "TestResultsResolverFunction"),
    (TEMPLATE, "DocumentSectionsCrawlerRole"),
    (API_RESOLVERS, "DeleteTestsResolverFunction"),
)

VIA_S3 = {
    "StringEquals": {
        "kms:ViaService": {"Fn::Sub": "s3.${AWS::Region}.${AWS::URLSuffix}"}
    }
}

# A standalone policy resource is read too: one that grants S3 access to the
# bucket is reported by the coverage test, so its principals can be given the key.
PRINCIPAL_TYPES = {
    "AWS::Serverless::Function",
    "AWS::IAM::Role",
    "AWS::IAM::Policy",
    "AWS::IAM::ManagedPolicy",
}


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


_DOCS: dict[Path, dict] = {}


def _doc(path: Path) -> dict:
    if path not in _DOCS:
        _DOCS[path] = yaml.load(path.read_text(), Loader=_CfnLoader)
    return _DOCS[path]


def _resource(path: Path, name: str) -> dict:
    return _doc(path)["Resources"][name]


def _arms(entry: Any) -> list[Any]:
    """The entry, or both arms of an ``Fn::If`` around it, flattened."""
    if isinstance(entry, dict) and "Fn::If" in entry:
        _, when_true, when_false = entry["Fn::If"]
        return _arms(when_true) + _arms(when_false)
    if isinstance(entry, list):
        return [a for e in entry for a in _arms(e)]
    return [entry]


def _policies(resource: dict) -> list[Any]:
    """Policy entries of a function or role, both arms of a conditional entry
    included, plus the document of a standalone IAM policy resource."""
    properties = resource.get("Properties") or {}
    entries = _arms(properties.get("Policies", []) or [])
    if "PolicyDocument" in properties:
        entries.append({"PolicyDocument": properties["PolicyDocument"]})
    return [e for e in entries if isinstance(e, dict)]


def _statements(resource: dict) -> list[Any]:
    """Statements of a SAM function's inline policies, an IAM role's policies or
    an IAM policy resource's document."""
    out: list[Any] = []
    for policy in _policies(resource):
        if "Statement" in policy:
            out.extend(policy["Statement"])
        elif "PolicyDocument" in policy:
            out.extend(policy["PolicyDocument"].get("Statement", []))
    return out


def _with_the_key(statement: Any) -> list[dict]:
    """The statement, or its branch under ``HasReportingBucketKmsKey``."""
    if isinstance(statement, dict) and "Fn::If" in statement:
        condition, when_true, _ = statement["Fn::If"]
        return [when_true] if condition == KEY_CONDITION else []
    return [statement] if isinstance(statement, dict) else []


def _names_the_key(resource: Any) -> bool:
    if resource == {"Fn::Ref": KEY_PARAMETER}:
        return True
    if isinstance(resource, list):
        return any(_names_the_key(r) for r in resource)
    if isinstance(resource, dict) and "Fn::If" in resource:
        condition, when_true, _ = resource["Fn::If"]
        return condition == KEY_CONDITION and _names_the_key(when_true)
    return False


def _actions(statement: dict) -> list[str]:
    action = statement["Action"]
    return action if isinstance(action, list) else [action]


def _covers(actions: list[str], needed: str) -> bool:
    return any(
        a == needed or (a.endswith("*") and needed.startswith(a[:-1])) for a in actions
    )


def _grants(resource: dict) -> list[dict]:
    return [
        s
        for statement in _statements(resource)
        for s in _with_the_key(statement)
        if s.get("Effect") == "Allow" and _names_the_key(s.get("Resource"))
    ]


def _id(case: tuple[Path, str]) -> str:
    return f"{case[0].relative_to(REPO_ROOT)}:{case[1]}"


@pytest.mark.parametrize("case", READ_WRITE + READ_ONLY, ids=_id)
def test_a_reporting_bucket_principal_can_use_the_key(case):
    path, name = case
    grants = _grants(_resource(path, name))
    assert grants, f"{name} has no grant on {KEY_PARAMETER}"
    actions = [a for g in grants for a in _actions(g)]
    needed = {"kms:Decrypt"}
    if case in READ_WRITE:
        needed.add("kms:GenerateDataKey")
    for action in needed:
        assert _covers(actions, action), (name, action, actions)


@pytest.mark.parametrize("case", LEAST_PRIVILEGE, ids=_id)
def test_the_grant_is_least_privilege(case):
    path, name = case
    (grant,) = _grants(_resource(path, name))
    expected = {"kms:Decrypt"}
    if case in READ_WRITE:
        expected.add("kms:GenerateDataKey")
    assert sorted(_actions(grant)) == sorted(expected)
    assert grant["Resource"] == {"Fn::Ref": KEY_PARAMETER}
    assert grant["Condition"] == VIA_S3


def _branches(statement: Any) -> list[dict]:
    """The statement, or both branches of an ``Fn::If`` under any condition."""
    if isinstance(statement, dict) and "Fn::If" in statement:
        _, when_true, when_false = statement["Fn::If"]
        return _branches(when_true) + _branches(when_false)
    return [statement] if isinstance(statement, dict) else []


def _touches_the_reporting_bucket(resource: dict) -> bool:
    """Whether a policy of the resource grants S3 access to the reporting bucket."""
    for policy in _policies(resource):
        if "Statement" in policy or "PolicyDocument" in policy:
            continue
        # SAM policy templates: S3ReadPolicy / S3CrudPolicy / S3WritePolicy.
        for template_name, body in policy.items():
            if template_name.startswith("S3") and "ReportingBucket" in json.dumps(body):
                return True
    for statement in _statements(resource):
        for s in _branches(statement):
            if "Action" not in s:
                continue
            if not any(str(a).startswith("s3:") for a in _actions(s)):
                continue
            text = json.dumps(s.get("Resource"))
            text = text.replace("ShouldCreateReportingBucket", "")
            if "ReportingBucket" in text:
                return True
    return False


@pytest.mark.parametrize("path", (TEMPLATE, API_RESOLVERS), ids=lambda p: p.name)
def test_every_reporting_bucket_principal_is_covered(path):
    """A principal with S3 access to the reporting bucket is in one of the lists."""
    listed = {name for p, name in READ_WRITE + READ_ONLY if p == path}
    found = {
        name
        for name, resource in _doc(path)["Resources"].items()
        if resource.get("Type") in PRINCIPAL_TYPES
        and _touches_the_reporting_bucket(resource)
    }
    assert found, f"no principal in {path.name} reaches the reporting bucket"
    assert found - listed == set(), (
        f"{sorted(found - listed)} reach the reporting bucket but have no grant on "
        f"{KEY_PARAMETER}: add the grant and list them in READ_WRITE or READ_ONLY"
    )
    assert listed - found == set(), f"listed but no longer reach it: {listed - found}"


def test_the_api_resolver_stack_receives_the_key():
    nested = _doc(API_RESOLVERS)
    assert nested["Parameters"][KEY_PARAMETER].get("Default") == ""
    assert nested["Conditions"][KEY_CONDITION] == {
        "Fn::Not": [{"Fn::Equals": [{"Fn::Ref": KEY_PARAMETER}, ""]}]
    }
    passed = _resource(TEMPLATE, "APIRESOLVERSTACK")["Properties"]["Parameters"]
    assert passed[KEY_PARAMETER] == {"Fn::Ref": KEY_PARAMETER}


def test_the_pattern_stack_holds_no_grant_on_the_reporting_bucket():
    """The pattern stack receives the reporting bucket's name but not its key.

    Its functions that produce reporting rows (evaluation, rule validation) pass the
    bucket's name to the reporting writer (``SaveReportingFunctionName``), which
    writes there under its own role and its own grant on the key. A grant on the
    bucket here is one nothing uses, and on a bucket with a key of its own it would
    not work either. ``RuleValidationPolicyClassificationFunction`` held
    ``S3CrudPolicy`` on it.
    """
    found = sorted(
        name
        for name, resource in _doc(PATTERN)["Resources"].items()
        if resource.get("Type") in PRINCIPAL_TYPES
        and _touches_the_reporting_bucket(resource)
    )
    assert found == [], (
        f"{found} hold S3 access to the reporting bucket in the pattern stack, "
        "which is not passed ReportingBucketKmsKeyArn: write through the "
        "reporting writer instead"
    )


def test_the_feature_platform_publishes_the_key_to_extensions():
    """An extension that reads reporting data has the bucket's name and ARN as host
    values, and from contract revision 6 the key that encrypts its objects. The
    parent resolves it as it resolves the bucket: its own key for the bucket it
    creates (``ReportingBucket``'s ``KMSMasterKeyID``), the given
    ``ReportingBucketKmsKeyArn`` for an existing bucket, and blank for an existing
    bucket given without one, whose key the host does not know, so no value is
    published then rather than the host's own key under a name that says it
    encrypts the bucket.
    """
    root = _doc(TEMPLATE)
    stack_key = {
        "Fn::If": [
            "UseSuppliedKmsKey",
            {"Fn::GetAtt": "CustomerManagedKmsKeyCheckG2.KeyArn"},
            {"Fn::GetAtt": "CustomerManagedEncryptionKey.Arn"},
        ]
    }
    bucket = root["Resources"]["ReportingBucket"]
    encryption = bucket["Properties"]["BucketEncryption"][
        "ServerSideEncryptionConfiguration"
    ][0]["ServerSideEncryptionByDefault"]
    created_key = encryption["KMSMasterKeyID"]
    # The created bucket's key, spelled with !Ref for the stack-owned key.
    assert created_key["Fn::If"][0] == stack_key["Fn::If"][0]
    assert created_key["Fn::If"][1] == stack_key["Fn::If"][1]
    assert created_key["Fn::If"][2] == {"Fn::Ref": "CustomerManagedEncryptionKey"}

    passed = _resource(TEMPLATE, "FeaturePlatformStack")["Properties"]["Parameters"]
    assert passed[KEY_PARAMETER] == {
        "Fn::If": ["ShouldCreateReportingBucket", stack_key, {"Fn::Ref": KEY_PARAMETER}]
    }

    platform = _doc(FEATURE_PLATFORM)
    assert platform["Parameters"][KEY_PARAMETER].get("Default") == ""
    assert platform["Conditions"]["HasReportingBucketKmsKey"] == {
        "Fn::And": [
            {"Fn::Condition": "HasReportingBucket"},
            {"Fn::Not": [{"Fn::Equals": [{"Fn::Ref": KEY_PARAMETER}, ""]}]},
        ]
    }
    parameter = platform["Resources"]["HostValueReportingBucketKmsKeyArnParameter"]
    assert parameter["Condition"] == "HasReportingBucketKmsKey"
    assert parameter["Properties"]["Name"] == {
        "Fn::Sub": "/idp/${MainStackName}/ReportingBucketKmsKeyArn"
    }
    assert parameter["Properties"]["Value"] == {"Fn::Ref": KEY_PARAMETER}
    output = platform["Outputs"][KEY_PARAMETER]
    assert output["Condition"] == "HasReportingBucketKmsKey"
    assert output["Value"] == {"Fn::Ref": KEY_PARAMETER}
    assert output["Export"]["Name"] == {
        "Fn::Sub": "${MainStackName}-ReportingBucketKmsKeyArn"
    }


def test_the_feature_platform_publishes_the_index_backfill_state_machine():
    """``caller_context.studio_run_submissions`` refuses unless
    ``TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN`` names the host's backfill state
    machine, so an extension that calls it needs that ARN: the host value
    ``TrackingIndexBackfillStateMachineArn`` (contract revision 6) carries the
    value the host sets on its own functions.
    """
    root = _doc(TEMPLATE)
    own = {
        name: resource["Properties"]["Environment"]["Variables"][
            "TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN"
        ]
        for name, resource in root["Resources"].items()
        if "TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN"
        in json.dumps(
            ((resource.get("Properties") or {}).get("Environment") or {}).get(
                "Variables", {}
            )
        )
    }
    assert own and set(map(json.dumps, own.values())) == {
        json.dumps({"Fn::Ref": "BackfillStateMachine"})
    }
    passed = _resource(TEMPLATE, "FeaturePlatformStack")["Properties"]["Parameters"]
    assert passed["TrackingIndexBackfillStateMachineArn"] == {
        "Fn::Ref": "BackfillStateMachine"
    }

    platform = _doc(FEATURE_PLATFORM)
    name = "TrackingIndexBackfillStateMachineArn"
    assert platform["Parameters"][name].get("Default") == ""
    parameter = platform["Resources"][f"HostValue{name}Parameter"]
    assert parameter["Properties"]["Name"] == {
        "Fn::Sub": f"/idp/${{MainStackName}}/{name}"
    }
    assert parameter["Properties"]["Value"] == {"Fn::Ref": name}
    output = platform["Outputs"][name]
    assert output["Value"] == {"Fn::Ref": name}
    assert output["Condition"] == parameter["Condition"]
    assert output["Export"]["Name"] == {"Fn::Sub": f"${{MainStackName}}-{name}"}
