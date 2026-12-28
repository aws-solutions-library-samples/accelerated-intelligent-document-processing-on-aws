# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every DynamoDB table the deployment's key can reach is encrypted with it.

The rule is the one #2626 set for the deployment: one key, the stack's own or the
one ``CustomerManagedKmsKeyArn`` supplies, encrypts everything it can. The
Feature Platform's ``InstalledFeaturesTable`` was the one table of the deployment
left on the AWS managed DynamoDB key, under CloudFormation and so under Terraform
too, and nothing caught it: the CMK tests covered log groups and the main
template's own references to the key, not the tables of the nested stacks.

The templates in scope are derived, not listed: every tracked template that owns
the key (declares ``CustomerManagedEncryptionKey``) or takes its ARN as the
``CustomerManagedEncryptionKeyArn`` parameter. In each, every
``AWS::DynamoDB::Table`` must set ``SSEType: KMS`` and a ``KMSMasterKeyId`` naming
that key. Where the parameter has a default of ``''`` (a stack that can be
deployed on its own without a key) the key id may sit under an ``Fn::If`` on a
condition that tests the parameter, with ``AWS::NoValue`` (the AWS managed key)
on the other branch.

Feature extension stacks that read the key through an export, rather than taking
it as a parameter, are outside this rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import deployment_key as dk
import pytest
from repo_files import tracked_paths

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
TABLE_TYPE = "AWS::DynamoDB::Table"
KEY_PARAMETER = "CustomerManagedEncryptionKeyArn"
NO_VALUE = {"Ref": "AWS::NoValue"}


def _load(path: Path) -> dict:
    from idp_sdk._core.cfn_yaml import load_cfn_template

    return load_cfn_template(str(path))


def _plain(node: Any) -> Any:
    """``!Ref``/``!If`` short forms as their long forms, so one shape is matched."""
    if isinstance(node, dict) and len(node) == 1:
        ((k, v),) = node.items()
        long = {
            "!Ref": "Ref",
            "!If": "Fn::If",
            "!Not": "Fn::Not",
            "!Equals": "Fn::Equals",
            "!GetAtt": "Fn::GetAtt",
            "!Sub": "Fn::Sub",
        }
        return {long.get(k, k): _plain(v)}
    if isinstance(node, list):
        return [_plain(v) for v in node]
    return node


def templates_in_scope(root: Path = REPO_ROOT) -> list[str]:
    out = []
    root = root.resolve()
    for path in tracked_paths(root, "*.yaml", "*.yml"):
        text = path.read_text(errors="replace")
        if "AWSTemplateFormatVersion" not in text or TABLE_TYPE not in text:
            continue
        template = _load(path)
        owns = dk.KEY in (template.get("Resources") or {})
        takes = KEY_PARAMETER in (template.get("Parameters") or {})
        if owns or takes:
            out.append(path.relative_to(root).as_posix())
    return sorted(out)


def _key_conditions(template: dict) -> set[str]:
    """The conditions that are true exactly when the key parameter is non-empty."""
    out = set()
    for name, body in (template.get("Conditions") or {}).items():
        body = _plain(body)
        if body in (
            {"Fn::Not": [{"Fn::Equals": [{"Ref": KEY_PARAMETER}, ""]}]},
            {"Fn::Not": [{"Fn::Equals": ["", {"Ref": KEY_PARAMETER}]}]},
        ):
            out.add(name)
    return out


def _names_key(node: Any) -> bool:
    plain = _plain(node)
    return (
        dk.is_deployment_key_id(node)
        or dk.is_deployment_key_arn(node)
        or plain == {"Ref": KEY_PARAMETER}
    )


def table_findings(template: dict) -> list[str]:
    conditions = _key_conditions(template)
    findings = []
    for name, res in (template.get("Resources") or {}).items():
        if res.get("Type") != TABLE_TYPE:
            continue
        sse = (res.get("Properties") or {}).get("SSESpecification") or {}
        sse_type = _plain(sse.get("SSEType"))
        key = _plain(sse.get("KMSMasterKeyId"))
        if sse_type == "KMS" and _names_key(sse.get("KMSMasterKeyId")):
            continue
        branch_key = (key or {}).get("Fn::If") if isinstance(key, dict) else None
        if (
            sse_type == "KMS"
            and branch_key
            and branch_key[0] in conditions
            and _names_key(branch_key[1])
            and branch_key[2] == NO_VALUE
        ):
            continue
        findings.append(
            f"{name}: SSESpecification {sse!r} does not name the deployment key"
        )
    return findings


SCOPE = templates_in_scope()


def test_the_scope_is_not_vacuous():
    # The main template and the Feature Platform's extensions are both in it; a
    # discovery that found neither would pass every table check below.
    assert "template.yaml" in SCOPE
    assert "feature-platform/main-stack-extensions/template.yaml" in SCOPE


@pytest.mark.parametrize("rel", SCOPE)
def test_every_table_is_encrypted_with_the_deployment_key(rel):
    assert table_findings(_load(REPO_ROOT / rel)) == []


@pytest.mark.parametrize(
    "sse, ok",
    [
        ({"SSEEnabled": True}, False),
        ({"SSEEnabled": True, "SSEType": "KMS"}, False),
        (
            {
                "SSEEnabled": True,
                "SSEType": "KMS",
                "KMSMasterKeyId": "alias/aws/dynamodb",
            },
            False,
        ),
        (
            {
                "SSEEnabled": True,
                "SSEType": "KMS",
                "KMSMasterKeyId": {"Ref": KEY_PARAMETER},
            },
            True,
        ),
        (
            {
                "SSEEnabled": True,
                "SSEType": "KMS",
                "KMSMasterKeyId": {
                    "Fn::If": ["HasKey", {"Ref": KEY_PARAMETER}, NO_VALUE]
                },
            },
            True,
        ),
        # A condition that does not test the key parameter is not accepted.
        (
            {
                "SSEEnabled": True,
                "SSEType": "KMS",
                "KMSMasterKeyId": {
                    "Fn::If": ["Other", {"Ref": KEY_PARAMETER}, NO_VALUE]
                },
            },
            False,
        ),
    ],
)
def test_the_check_tells_the_key_from_anything_else(sse, ok):
    template = {
        "Parameters": {KEY_PARAMETER: {"Type": "String", "Default": ""}},
        "Conditions": {
            "HasKey": {"Fn::Not": [{"Fn::Equals": [{"Ref": KEY_PARAMETER}, ""]}]},
            "Other": {"Fn::Equals": ["a", "b"]},
        },
        "Resources": {
            "T": {"Type": TABLE_TYPE, "Properties": {"SSESpecification": sse}}
        },
    }
    assert (table_findings(template) == []) is ok


# ------------------------------------------------- the table's readers use the key

EXTENSIONS = "feature-platform/main-stack-extensions/template.yaml"


def _policies(role: dict) -> list[list[dict]]:
    """Each inline policy's statements, a conditional statement or policy read as
    its true branch."""
    out = []
    for policy in (role.get("Properties") or {}).get("Policies") or []:
        policy = _plain(policy)
        if isinstance(policy, dict) and "Fn::If" in policy:
            policy = policy["Fn::If"][1]
        statements = []
        for st in ((policy or {}).get("PolicyDocument") or {}).get("Statement") or []:
            st = _plain(st)
            if isinstance(st, dict) and "Fn::If" in st:
                st = st["Fn::If"][1]
            if isinstance(st, dict):
                statements.append(st)
        out.append(statements)
    return out


def _actions(st: dict) -> set:
    actions = st.get("Action")
    return set(actions if isinstance(actions, list) else [actions])


def table_roles_without_the_key(template: dict, table: str) -> list[str]:
    """Roles of ``template`` with a policy granting DynamoDB actions on ``table``
    that does not also grant ``kms:Decrypt`` on the key parameter. The grant has to
    be in the same policy: one in another policy can sit under another condition
    (the catalog read's, ``HasConfigurationBucket``), and the table does not."""
    targets = ({"Fn::GetAtt": [table, "Arn"]}, {"Fn::GetAtt": f"{table}.Arn"})
    key = {"Ref": KEY_PARAMETER}
    missing = []
    for name, res in (template.get("Resources") or {}).items():
        if res.get("Type") != "AWS::IAM::Role":
            continue
        for statements in _policies(res):
            on_table = any(
                _plain(st.get("Resource")) in targets
                and any(str(a).startswith("dynamodb:") for a in _actions(st))
                for st in statements
            )
            uses_key = any(
                "kms:Decrypt" in _actions(st) and _plain(st.get("Resource")) == key
                for st in statements
            )
            if on_table and not uses_key:
                missing.append(name)
    return missing


def test_the_installed_features_tables_roles_may_use_its_key():
    """The table is encrypted with the deployment's key, and DynamoDB uses the key
    with the caller's credentials: a role that reads or writes the table without
    kms:Decrypt on the key is refused."""
    template = _load(REPO_ROOT / EXTENSIONS)
    roles = [
        n
        for n, r in template["Resources"].items()
        if r.get("Type") == "AWS::IAM::Role"
        and "InstalledFeaturesTable" in str(r.get("Properties"))
    ]
    assert len(roles) >= 2, roles
    assert table_roles_without_the_key(template, "InstalledFeaturesTable") == []
