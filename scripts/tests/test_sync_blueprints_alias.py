# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``syncBlueprints`` is the current name of ``syncBdaIdp``, and the two are one operation.

Blueprint mode (formerly Blueprint mode) runs on Amazon Bedrock Data Automation or Amazon
Textract Insights, so the web UI sends the sync under the service-neutral name, while
``syncBdaIdp`` stays for existing clients. Both must reach the same resolver with the
same arguments, response type and groups: an alias that admitted another group, took
another argument or routed elsewhere would be a second operation wearing the first
one's name. Each surface is read where it is declared — the schema, the expectations
file, the generated manifest and validation spec, and the dispatcher's alias map — so
a change to any one of them alone fails here.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = REPO_ROOT / "nested/api-resolvers/src/lambda/http_api_dispatcher"
SCHEMA = REPO_ROOT / "nested/api-resolvers/src/api/schema.graphql"
EXPECTATIONS = REPO_ROOT / "scripts/api_rbac_expectations.yaml"

OLD, NEW = "syncBdaIdp", "syncBlueprints"


def _field_aliases() -> dict[str, str]:
    """``FIELD_ALIASES`` read from the dispatcher's source, without importing it."""
    tree = ast.parse((DISPATCHER / "index.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "FIELD_ALIASES"
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("FIELD_ALIASES not found in the dispatcher")


def _schema_field(name: str) -> tuple[str, str]:
    """The field's signature and directive, as one line each, from schema.graphql."""
    text = SCHEMA.read_text(encoding="utf-8")
    match = re.search(
        rf"^  {name}\((?P<sig>[^\n]*)\n\s+(?P<directive>@[^\n]+)$", text, re.M
    )
    assert match, f"{name} is not declared in schema.graphql"
    return match["sig"], match["directive"].strip()


@pytest.mark.unit
def test_the_dispatcher_routes_the_new_name_to_the_old_ones_resolver() -> None:
    aliases = _field_aliases()
    assert aliases[NEW] == OLD
    # The old name is the map entry itself: it is routed by HttpApiFieldFunctionMapParam.
    assert OLD not in aliases


@pytest.mark.unit
def test_the_schema_declares_both_with_one_signature_and_one_directive() -> None:
    assert _schema_field(NEW) == _schema_field(OLD)
    assert (
        _schema_field(NEW)[1]
        == '@aws_cognito_user_pools(cognito_groups: ["Admin", "Author"])'
    )


@pytest.mark.unit
def test_the_expectations_and_the_manifest_admit_the_same_groups() -> None:
    expected = yaml.safe_load(EXPECTATIONS.read_text(encoding="utf-8"))["operations"]
    for key in (
        "groups",
        "kind",
        "scope_checked",
        "enforced_in",
        "scope_enforced_in",
        "args",
    ):
        assert expected[NEW][key] == expected[OLD][key], key
    manifest = json.loads(
        (DISPATCHER / "api_rbac_manifest.json").read_text(encoding="utf-8")
    )
    ops = manifest["operations"]
    assert ops[NEW] == ops[OLD] == ["Admin", "Author"]


@pytest.mark.unit
def test_the_validation_spec_checks_the_same_arguments() -> None:
    spec = json.loads(
        (DISPATCHER / "api_validation_spec.json").read_text(encoding="utf-8")
    )
    assert spec["fields"][NEW] == spec["fields"][OLD]
