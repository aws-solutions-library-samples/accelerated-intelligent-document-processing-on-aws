# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The template properties the tokenize-mode threat entries rest on (PII.T06)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

pytestmark = pytest.mark.unit

TEMPLATE = Path(__file__).resolve().parents[2] / "template.yaml"


class _CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation short-form tags as plain ``{tag: value}`` nodes."""


def _construct(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Dict[str, Any]:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]
    return {f"!{suffix}": value}


_CfnLoader.add_multi_constructor("!", _construct)


@pytest.fixture(scope="module")
def resources() -> Dict[str, Any]:
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)["Resources"]  # noqa: S506


def _imports_cmk(value: Any) -> bool:
    return "CustomerManagedEncryptionKeyArn" in str(value)


def test_the_restricted_stores_are_encrypted_expiring_and_tls_only(resources):
    vault = resources["TokenVaultTable"]["Properties"]
    assert vault["SSESpecification"]["SSEType"] == "KMS"
    assert _imports_cmk(vault["SSESpecification"]["KMSMasterKeyId"])
    assert vault["TimeToLiveSpecification"] == {
        "AttributeName": "expiresAt",
        "Enabled": True,
    }
    assert "PointInTimeRecoverySpecification" not in vault, (
        "point-in-time recovery would keep expired re-identification values restorable"
    )

    bucket = resources["RestrictedBucket"]["Properties"]
    sse = bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
    assert sse["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "aws:kms"
    assert _imports_cmk(sse["ServerSideEncryptionByDefault"]["KMSMasterKeyID"])
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    rule = bucket["LifecycleConfiguration"]["Rules"][0]
    assert rule["ExpirationInDays"] == {"!Ref": "TokenizeRetentionDays"}
    assert rule["NoncurrentVersionExpiration"]["NoncurrentDays"] == 1

    statements = resources["RestrictedBucketPolicy"]["Properties"]["PolicyDocument"][
        "Statement"
    ]
    assert any(
        s["Effect"] == "Deny"
        and s["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
        for s in statements
    )


def test_only_the_tokenizer_role_is_granted_the_restricted_stores(resources):
    granted = []
    for name, resource in resources.items():
        if resource.get("Type") != "AWS::Serverless::Function":
            continue
        text = str(resource["Properties"].get("Policies"))
        if "TokenVaultTable" in text or "RestrictedBucket" in text:
            granted.append(name)
    assert granted == ["PiiTokenizerFunction"]


def test_the_tokenizer_is_tagged_for_the_dispatcher_and_logs_under_the_cmk(resources):
    function = resources["PiiTokenizerFunction"]["Properties"]
    assert function["Tags"] == {"idp:feature-id": {"!Ref": "FeatureId"}}
    assert function["Timeout"] < 900
    log_group = resources["PiiTokenizerFunctionLogGroup"]["Properties"]
    assert _imports_cmk(log_group["KmsKeyId"])


def _grants(resources) -> Dict[str, set]:
    """``{resource pattern: actions}`` of the tokenizer's Allow statements."""
    out: Dict[str, set] = {}
    for policy in resources["PiiTokenizerFunction"]["Properties"]["Policies"]:
        for statement in policy.get("Statement", []):
            if statement.get("Effect") != "Allow":
                continue
            actions = statement["Action"]
            actions = {actions} if isinstance(actions, str) else set(actions)
            resource = statement["Resource"]
            if isinstance(resource, dict) and "!Sub" in resource:
                sub = resource["!Sub"]
                resource = sub[0] if isinstance(sub, list) else sub
            out.setdefault(str(resource), set()).update(actions)
    return out


def test_the_tokenizer_can_read_what_earlier_runs_pin(resources):
    """The purge keeps a tokenized version a run manifest pins (service.PinnedVersions):
    it reads the manifests and a noncurrent version's metadata."""
    grants = _grants(resources)
    pages = "arn:${AWS::Partition}:s3:::${Bucket}/*/pages/*"
    manifests = "arn:${AWS::Partition}:s3:::${Bucket}/*/runs/*/manifest.json"
    assert "s3:GetObjectVersion" in grants[pages]
    assert grants[manifests] == {"s3:GetObject"}
