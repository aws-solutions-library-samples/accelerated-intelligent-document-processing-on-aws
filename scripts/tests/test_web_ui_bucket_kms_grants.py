# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every role that reads or writes the web UI bucket can use the deployment's key.

Issue #2626 encrypts ``WebUIBucket`` with the deployment's KMS key
(``test_bucket_encryption.py`` checks the bucket). From then on, S3 refuses a read
from a role without ``kms:Decrypt`` and a write from a role without
``kms:GenerateDataKey`` on that key. Three kinds of role touch the bucket, and a
missing grant fails each in a different place, none of them offline:

- ``WebUIProxyRole`` (API Gateway hosting): the UI answers 403;
- ``WebUIDeployerRole`` (the ``Custom::IdpWebUIDeployment`` handler, which
  uploads the bundle the publish built): the stack operation fails;
- each extension's ``UiDeployerRole`` (``feature-platform/*/template.yaml``): the
  extension's install or update fails.

Rules
-----
1. The universe is derived, not listed: every IAM role in ``template.yaml``, and in
   every ``feature-platform/*/template.yaml`` that imports ``<main>-WebUIBucketName``,
   holding an ``Allow`` of ``s3:GetObject`` or ``s3:PutObject`` on a resource that
   names the web UI bucket. Inline policies and ``AWS::IAM::Policy`` /
   ``ManagedPolicy`` resources attached to the role by ``Ref`` both count.
2. A reader must also hold ``kms:Decrypt``, and a writer ``kms:GenerateDataKey``, on
   the deployment's key: in ``template.yaml`` the ``Fn::If [UseSuppliedKmsKey, ...]``
   ARN (``deployment_key.py``), in a feature template the
   ``<main>-CustomerManagedEncryptionKeyArn`` import.
3. Non-vacuity, per role: removing that role's KMS statements makes rule 2 report
   it. And the universe must include the roles named in ``ROOT_ROLE_FLOOR`` and a
   role in every importing feature template, so a change to how the bucket is
   spelled cannot shrink the universe to nothing with the gate green.
"""

from __future__ import annotations

import copy
import functools
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import deployment_key
import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN = "template.yaml"
WEB_UI_IMPORT = "-WebUIBucketName"
KEY_IMPORT = "-CustomerManagedEncryptionKeyArn"

# What the root template must contain, at least. The feature templates are covered
# by "at least one role per importing template" instead, because their role names
# are each extension's own.
ROOT_ROLE_FLOOR = {(MAIN, "WebUIProxyRole"), (MAIN, "WebUIDeployerRole")}

_ROOT_BUCKET = re.compile(r"\$\{WebUIBucket(?:\.Arn)?\}")
_LOG_GATE = REPO_ROOT / "scripts" / "tests" / "test_log_group_encryption.py"


@functools.lru_cache(maxsize=None)
def _log_gate() -> Any:
    spec = importlib.util.spec_from_file_location("_log_gate_for_ui_grants", _LOG_GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=None)
def _load(rel_path: str) -> dict:
    return _log_gate()._load(rel_path)


def _templates() -> list[str]:
    out = [MAIN]
    for path in sorted((REPO_ROOT / "feature-platform").glob("*/template.yaml")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"ImportValue.*" + re.escape(WEB_UI_IMPORT), text):
            out.append(str(path.relative_to(REPO_ROOT)))
    return out


def _one(node: Any, *names: str) -> Any:
    if isinstance(node, dict) and len(node) == 1:
        ((k, v),) = node.items()
        if k in names:
            return v
    return None


def _statements(document: Any) -> list[dict]:
    """The statements of a policy document, both branches of a conditional one."""
    raw = (document or {}).get("Statement") if isinstance(document, dict) else None
    if isinstance(raw, dict):
        raw = [raw]
    out: list[dict] = []
    for item in raw or []:
        branches = _one(item, "Fn::If", "!If")
        if isinstance(branches, list) and len(branches) == 3:
            out.extend(b for b in branches[1:] if isinstance(b, dict) and "Effect" in b)
        elif isinstance(item, dict):
            out.append(item)
    return out


def _role_statements(doc: dict) -> dict[str, list[dict]]:
    resources = doc.get("Resources") or {}
    out: dict[str, list[dict]] = {}
    for lid, body in resources.items():
        if isinstance(body, dict) and body.get("Type") == "AWS::IAM::Role":
            statements = out.setdefault(lid, [])
            for policy in (body.get("Properties") or {}).get("Policies") or []:
                if isinstance(policy, dict):
                    statements.extend(_statements(policy.get("PolicyDocument")))
    for body in resources.values():
        if not isinstance(body, dict) or body.get("Type") not in (
            "AWS::IAM::Policy",
            "AWS::IAM::ManagedPolicy",
        ):
            continue
        props = body.get("Properties") or {}
        for role in props.get("Roles") or []:
            name = _one(role, "Ref", "!Ref")
            if name in out:
                out[name].extend(_statements(props.get("PolicyDocument")))
    return out


def _actions(statement: dict) -> set[str]:
    actions = statement.get("Action")
    if isinstance(actions, str):
        actions = [actions]
    return {a.lower() for a in actions or [] if isinstance(a, str)}


def _grants(statement: dict, action: str) -> bool:
    if statement.get("Effect") != "Allow":
        return False
    service = action.split(":")[0]
    actions = _actions(statement)
    return action.lower() in actions or f"{service}:*" in actions or "*" in actions


def _resources(statement: dict) -> list[Any]:
    resource = statement.get("Resource")
    return resource if isinstance(resource, list) else [resource]


def _names_web_ui_bucket(rel_path: str, resource: Any) -> bool:
    text = json.dumps(resource)
    if rel_path == MAIN:
        getatt = _one(resource, "Fn::GetAtt", "!GetAtt")
        return bool(_ROOT_BUCKET.search(text)) or getatt in (
            "WebUIBucket.Arn",
            ["WebUIBucket", "Arn"],
        )
    return "ImportValue" in text and WEB_UI_IMPORT in text


def _names_the_key(rel_path: str, resource: Any) -> bool:
    if rel_path == MAIN:
        return deployment_key.is_deployment_key_arn(resource)
    text = json.dumps(resource)
    return "ImportValue" in text and KEY_IMPORT in text


def _needs(rel_path: str, statements: list[dict]) -> set[str]:
    """The KMS actions this role's web UI bucket access requires."""
    needs: set[str] = set()
    for st in statements:
        if not any(_names_web_ui_bucket(rel_path, r) for r in _resources(st)):
            continue
        if _grants(st, "s3:GetObject"):
            needs.add("kms:Decrypt")
        if _grants(st, "s3:PutObject"):
            needs.add("kms:GenerateDataKey")
    return needs


def _missing(rel_path: str, statements: list[dict]) -> set[str]:
    missing = set()
    for action in _needs(rel_path, statements):
        if not any(
            _grants(st, action)
            and any(_names_the_key(rel_path, r) for r in _resources(st))
            for st in statements
        ):
            missing.add(action)
    return missing


def _is_key_statement(rel_path: str, statement: dict) -> bool:
    return any(a.startswith("kms:") for a in _actions(statement)) and any(
        _names_the_key(rel_path, r) for r in _resources(statement)
    )


@functools.lru_cache(maxsize=None)
def _universe() -> tuple[tuple[str, str], ...]:
    found = []
    for rel_path in _templates():
        for role, statements in _role_statements(_load(rel_path)).items():
            if _needs(rel_path, statements):
                found.append((rel_path, role))
    return tuple(found)


def test_the_universe_holds_every_known_reader_and_writer() -> None:
    universe = set(_universe())
    assert ROOT_ROLE_FLOOR <= universe, (
        f"roles that read or write WebUIBucket were not found: "
        f"{sorted(ROOT_ROLE_FLOOR - universe)}; the gate's bucket matching no longer "
        f"recognises how the template names the bucket"
    )
    for rel_path in _templates()[1:]:
        assert any(r == rel_path for r, _ in universe), (
            f"{rel_path} imports {WEB_UI_IMPORT} but no role there is seen to read "
            f"or write it; the gate's matching no longer recognises the import"
        )


@pytest.mark.parametrize("rel_path, role", _universe())
def test_each_web_ui_bucket_role_can_use_the_deployment_key(
    rel_path: str, role: str
) -> None:
    statements = _role_statements(_load(rel_path))[role]
    missing = _missing(rel_path, statements)
    assert not missing, (
        f"{rel_path}: {role} reads or writes WebUIBucket, which is encrypted with "
        f"the deployment's key, but has no {sorted(missing)} on that key. Add an "
        f"Allow statement for it on the deployment key ("
        f"`!If [UseSuppliedKmsKey, !GetAtt CustomerManagedKmsKeyCheck.KeyArn, "
        f"!GetAtt CustomerManagedEncryptionKey.Arn]` in template.yaml, "
        f"`Fn::ImportValue: !Sub '${{MainStackName}}{KEY_IMPORT}'` in a feature)."
    )


@pytest.mark.parametrize("rel_path, role", _universe())
def test_removing_the_roles_key_grant_is_caught(rel_path: str, role: str) -> None:
    """Non-vacuity per member: each grant above is the one the gate relies on."""
    doc = copy.deepcopy(_load(rel_path))
    statements = _role_statements(doc)[role]
    kept = [st for st in statements if not _is_key_statement(rel_path, st)]
    assert len(kept) < len(statements), (
        f"{rel_path}: {role} has no key statement to remove"
    )
    assert _missing(rel_path, kept) == _needs(rel_path, statements)
