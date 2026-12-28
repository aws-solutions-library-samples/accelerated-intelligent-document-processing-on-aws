# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every S3 bucket of the main deployment is encrypted with the deployment's key.

Issue #2626: accounts that require every bucket and log group under one customer
managed key, with every exception documented. The log-group half of that is
``test_log_group_encryption.py``; this is the bucket half, over the same templates
(``CMK_TEMPLATES`` there, imported rather than copied, so the two gates cannot
disagree about what the main deployment is).

Rules
-----
1. Every ``AWS::S3::Bucket`` sets ``BucketEncryption`` whose every default rule is
   ``SSEAlgorithm: aws:kms`` with ``KMSMasterKeyID`` naming the deployment's key:
   in ``template.yaml`` the ``Fn::If [UseSuppliedKmsKey, ...]`` form
   (``deployment_key.py``), in a nested template a ``Ref`` to the parameter the
   parent passes the key through. Anything else fails, including an ``Fn::If``
   with an ``AWS::NoValue`` branch, which deploys unencrypted under that condition.
2. The only buckets exempt are in ``BUCKET_KMS_EXEMPT``, each with its own reason,
   and each exemption is checked rather than trusted: the bucket must still exist,
   must still not use the key (an entry that has been fixed is stale and fails),
   and must be the destination of another resource's log delivery in the same
   template, which is the premise every reason there rests on.

Scope: the main deployment only. The installable feature stacks and samples own
their buckets and their encryption decisions, as they do their log groups.
"""

from __future__ import annotations

import functools
import importlib.util
from pathlib import Path
from typing import Any

import deployment_key
import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
BUCKET_TYPE = "AWS::S3::Bucket"
KMS_ALGORITHMS = {"aws:kms", "aws:kms:dsse"}

# The parameters through which a nested template receives the key ARN.
NESTED_KEY_PARAMETERS = {
    "CustomerManagedEncryptionKeyArn",
    "pCustomerManagedEncryptionKeyArn",
}

# Buckets that do not use the deployment's key, one reason per member. Listed
# with the same reason in docs/customer-managed-kms-key.md ("Exceptions").
BUCKET_KMS_EXEMPT: dict[str, dict[str, str]] = {
    "template.yaml": {
        # Receives the S3 server access logs of the stack's other buckets
        # (LoggingConfiguration.DestinationBucketName) and the CloudFront
        # standard logs. Amazon S3 documents that a server access log
        # destination must use SSE-S3, and that with SSE-KMS it might deliver
        # log objects encrypted with a key you cannot access:
        # https://docs.aws.amazon.com/AmazonS3/latest/userguide/enable-server-access-logging.html
        "LoggingBucket": (
            "S3 server access log delivery requires an SSE-S3 destination bucket; "
            "with SSE-KMS it may deliver log objects encrypted with a key the "
            "account cannot use"
        ),
    },
}

_LOG_GATE = REPO_ROOT / "scripts" / "tests" / "test_log_group_encryption.py"


@functools.lru_cache(maxsize=None)
def _log_gate() -> Any:
    spec = importlib.util.spec_from_file_location("_log_gate_for_buckets", _LOG_GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _templates() -> list[str]:
    return list(_log_gate().CMK_TEMPLATES)


def _load(rel_path: str) -> dict:
    return _log_gate()._load(rel_path)


def _load_text(text: str) -> dict:
    return _log_gate()._load_text(text)


def _buckets(doc: dict) -> dict[str, dict]:
    return {
        lid: body
        for lid, body in (doc.get("Resources") or {}).items()
        if isinstance(body, dict) and body.get("Type") == BUCKET_TYPE
    }


def _ref(node: Any) -> Any:
    if isinstance(node, dict) and len(node) == 1:
        ((k, v),) = node.items()
        if k in ("Ref", "!Ref"):
            return v
    return None


def _names_the_key(rel_path: str, node: Any) -> bool:
    if rel_path == "template.yaml":
        return deployment_key.is_deployment_key_id(
            node
        ) or deployment_key.is_deployment_key_arn(node)
    return _ref(node) in NESTED_KEY_PARAMETERS


def _encryption_problem(rel_path: str, body: dict) -> str | None:
    """Why this bucket is not encrypted with the deployment's key, or None."""
    encryption = (body.get("Properties") or {}).get("BucketEncryption")
    if not isinstance(encryption, dict):
        return "no BucketEncryption"
    rules = encryption.get("ServerSideEncryptionConfiguration")
    if not isinstance(rules, list) or not rules:
        return "no ServerSideEncryptionConfiguration rule"
    for rule in rules:
        default = (
            (rule or {}).get("ServerSideEncryptionByDefault")
            if isinstance(rule, dict)
            else None
        )
        if not isinstance(default, dict):
            return "a rule with no ServerSideEncryptionByDefault"
        if default.get("SSEAlgorithm") not in KMS_ALGORITHMS:
            return f"SSEAlgorithm is {default.get('SSEAlgorithm')!r}, not aws:kms"
        if not _names_the_key(rel_path, default.get("KMSMasterKeyID")):
            return (
                f"KMSMasterKeyID is {default.get('KMSMasterKeyID')!r}, not the "
                f"deployment's key"
            )
    return None


def _unencrypted(rel_path: str, doc: dict, exempt: Any) -> dict[str, str]:
    out = {}
    for lid, body in _buckets(doc).items():
        if lid in exempt:
            continue
        problem = _encryption_problem(rel_path, body)
        if problem:
            out[lid] = problem
    return out


def _log_delivery_sources(doc: dict, bucket_lid: str) -> list[str]:
    """Resources in ``doc`` that deliver logs into ``bucket_lid``.

    An S3 bucket's ``LoggingConfiguration.DestinationBucketName`` naming it, or a
    CloudFront distribution's ``Logging.Bucket`` naming its domain name.
    """
    sources = []
    for lid, body in (doc.get("Resources") or {}).items():
        if not isinstance(body, dict):
            continue
        props = body.get("Properties") or {}
        if body.get("Type") == BUCKET_TYPE:
            target = (props.get("LoggingConfiguration") or {}).get(
                "DestinationBucketName"
            )
            if _ref(target) == bucket_lid:
                sources.append(lid)
        elif body.get("Type") == "AWS::CloudFront::Distribution":
            logging = (props.get("DistributionConfig") or {}).get("Logging") or {}
            target = logging.get("Bucket") if isinstance(logging, dict) else None
            name = ""
            if isinstance(target, dict):
                getatt = target.get("!GetAtt") or target.get("Fn::GetAtt")
                sub = target.get("!Sub") or target.get("Fn::Sub")
                if getatt:
                    name = getatt[0] if isinstance(getatt, list) else str(getatt)
                    name = name.split(".")[0]
                elif isinstance(sub, str) and sub.startswith("${"):
                    name = sub[2:].split("}")[0].split(".")[0]
            if name == bucket_lid:
                sources.append(lid)
    return sources


@pytest.mark.parametrize("rel_path", _templates())
def test_every_bucket_is_encrypted_with_the_deployment_key(rel_path: str) -> None:
    exempt = BUCKET_KMS_EXEMPT.get(rel_path, {})
    offenders = _unencrypted(rel_path, _load(rel_path), exempt)
    assert not offenders, (
        f"{rel_path}: bucket(s) not encrypted with the deployment's key: "
        f"{offenders}. Use `SSEAlgorithm: aws:kms` with `KMSMasterKeyID: !If "
        f"[UseSuppliedKmsKey, !GetAtt CustomerManagedKmsKeyCheck.KeyArn, !Ref "
        f"CustomerManagedEncryptionKey]` (template.yaml) or `!Ref "
        f"CustomerManagedEncryptionKeyArn` (a nested template), and grant every "
        f"reader kms:Decrypt and every writer kms:GenerateDataKey. If the bucket "
        f"genuinely cannot use the key, add it to BUCKET_KMS_EXEMPT with its "
        f"reason and list it in docs/customer-managed-kms-key.md."
    )


def test_the_gate_reads_buckets() -> None:
    checked = sum(len(_buckets(_load(rel))) for rel in _templates())
    assert checked, "no bucket found in the main deployment; the gate reads nothing"


@pytest.mark.parametrize("rel_path", sorted(BUCKET_KMS_EXEMPT))
def test_each_exemption_still_holds(rel_path: str) -> None:
    """Not stale, not vacuous, and the premise holds per member."""
    assert rel_path in _templates(), (
        f"{rel_path} is not a template this gate checks; the exemption is dead"
    )
    doc = _load(rel_path)
    buckets = _buckets(doc)
    for lid, reason in sorted(BUCKET_KMS_EXEMPT[rel_path].items()):
        assert reason.strip(), f"{rel_path}: {lid} is exempt with no reason"
        assert lid in buckets, (
            f"{rel_path}: exempt bucket {lid} no longer exists; drop the entry"
        )
        assert _encryption_problem(rel_path, buckets[lid]) is not None, (
            f"{rel_path}: {lid} is exempt but now uses the deployment's key; the "
            f"entry is stale, drop it and its line in the CMK guide"
        )
        assert _log_delivery_sources(doc, lid), (
            f"{rel_path}: {lid} is exempt as a log delivery destination, but no "
            f"bucket or distribution in the template delivers logs to it"
        )


def test_the_exemptions_are_documented() -> None:
    page = (REPO_ROOT / "docs" / "customer-managed-kms-key.md").read_text()
    for members in BUCKET_KMS_EXEMPT.values():
        for lid in members:
            assert f"`{lid}`" in page, f"{lid} is not listed in the CMK guide"
    log_exempt = _log_gate().CUSTOM_RESOURCE_ONLY_EXEMPT
    for members in log_exempt.values():
        for lid in members:
            assert f"`{lid}`" in page, f"{lid} is not listed in the CMK guide"


_SYNTHETIC = """
AWSTemplateFormatVersion: "2010-09-09"
Resources:
  Sse:
    Type: AWS::S3::Bucket
    Properties:
      BucketEncryption:
        ServerSideEncryptionConfiguration:
          - ServerSideEncryptionByDefault:
              SSEAlgorithm: AES256
  Missing:
    Type: AWS::S3::Bucket
    Properties: {}
  Maybe:
    Type: AWS::S3::Bucket
    Properties:
      BucketEncryption:
        ServerSideEncryptionConfiguration:
          - ServerSideEncryptionByDefault:
              SSEAlgorithm: aws:kms
              KMSMasterKeyID: !If [Has, !Ref CustomerManagedEncryptionKeyArn, !Ref AWS::NoValue]
  OtherKey:
    Type: AWS::S3::Bucket
    Properties:
      BucketEncryption:
        ServerSideEncryptionConfiguration:
          - ServerSideEncryptionByDefault:
              SSEAlgorithm: aws:kms
              KMSMasterKeyID: alias/aws/s3
  Cdn:
    Type: AWS::CloudFront::Distribution
    Properties:
      DistributionConfig:
        Logging:
          Bucket: !Sub "${Sse}.s3.${AWS::URLSuffix}"
  Good:
    Type: AWS::S3::Bucket
    Properties:
      LoggingConfiguration:
        DestinationBucketName: !Ref Sse
      BucketEncryption:
        ServerSideEncryptionConfiguration:
          - ServerSideEncryptionByDefault:
              SSEAlgorithm: aws:kms
              KMSMasterKeyID: !Ref CustomerManagedEncryptionKeyArn
"""


def test_the_gate_catches_each_unencrypted_shape() -> None:
    doc = _load_text(_SYNTHETIC)
    offenders = _unencrypted("nested/synthetic.yaml", doc, {})
    assert set(offenders) == {"Sse", "Missing", "Maybe", "OtherKey"}
    assert sorted(_log_delivery_sources(doc, "Sse")) == ["Cdn", "Good"]
    assert _log_delivery_sources(doc, "Missing") == []
