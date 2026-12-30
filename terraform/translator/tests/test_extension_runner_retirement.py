# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A Terraform host that had the extension Terraform runner keeps its state on
the 0.7.1 upgrade, in the translated module.

The runner (an ECS task, removed in 0.7.1) kept each extension's state in a
bucket of the host's ``feature_platform_stack`` module. A Terraform upgrade
deletes every address the new configuration no longer declares, and
``idp-cli deploy --terraform`` refuses a plan deleting an address the installed
module's manifest lists as stateful or retained, so a dropped address would
either delete the bucket's companions, the boundary policy and the SSM values
outright, or block the upgrade. Every address below is what the 0.7.0 module,
translated by the 0.7.0 translator, declares for those resources (plus the two
SSM values, which 0.7.1 adds). Each must still be declared, under the same
count expression on the same condition local, and no ``moved`` or ``removed``
block may name one. The template side is
``scripts/tests/test_extension_runner_retirement.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from idp_tf.cli import main

REPO = Path(__file__).resolve().parents[3]
MODULE = "module.feature_platform_stack."
RUNNER = "local.c_is_extension_terraform_runner"
WITHOUT_BOUNDARY = "local.c_is_extension_terraform_runner_without_boundary"

#: Address (module-relative) -> the condition local its count reads.
KEPT = {
    "aws_s3_bucket.extension_terraform_state_bucket": RUNNER,
    "aws_s3_bucket_lifecycle_configuration.extension_terraform_state_bucket_lifecycle": RUNNER,
    "aws_s3_bucket_logging.extension_terraform_state_bucket_logging": RUNNER,
    "aws_s3_bucket_ownership_controls.extension_terraform_state_bucket_ownership": RUNNER,
    "aws_s3_bucket_public_access_block.extension_terraform_state_bucket_public_access": RUNNER,
    "aws_s3_bucket_server_side_encryption_configuration.extension_terraform_state_bucket_encryption": RUNNER,
    "aws_s3_bucket_versioning.extension_terraform_state_bucket_versioning": RUNNER,
    "aws_s3_bucket_policy.extension_terraform_state_bucket_policy": RUNNER,
    "aws_iam_policy.extension_role_boundary_policy": WITHOUT_BOUNDARY,
    "aws_dynamodb_table.extension_terraform_runs_table": RUNNER,
    "aws_ssm_parameter.extension_terraform_state_bucket_name_parameter": RUNNER,
    "aws_ssm_parameter.extension_terraform_permissions_boundary_arn_parameter": RUNNER,
}
#: What the 0.7.0 manifest protects among them, so its plan guard reads a
#: deletion of one as data loss: the bucket and the table are stateful types, and
#: the bucket and its companions are retained (DeletionPolicy Retain).
STATEFUL_IN_070 = (
    "aws_s3_bucket.extension_terraform_state_bucket",
    "aws_dynamodb_table.extension_terraform_runs_table",
)
RETAINED_IN_070 = tuple(
    a
    for a in KEPT
    if a.startswith("aws_s3_bucket") and not a.startswith("aws_s3_bucket_policy")
)
#: The two conditions as the translator renders them (locals.tf).
CONDITION_LOCALS = {
    "c_is_extension_terraform_runner": (
        "(true && (tostring((var.enable_extension_terraform_runner__cond != null ? "
        "var.enable_extension_terraform_runner__cond : "
        'var.enable_extension_terraform_runner)) == tostring("true")) && '
        "local.c_has_configuration_bucket)"
    ),
    "c_is_extension_terraform_runner_without_boundary": (
        "(local.c_is_extension_terraform_runner && !(local.c_has_permissions_boundary))"
    ),
}


@pytest.fixture(scope="module")
def tree(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("retire") / "m"
    assert main([str(REPO / "template.yaml"), "--offline", "--out", str(out)]) == 0
    return out


@pytest.fixture(scope="module")
def module_text(tree) -> str:
    module = tree / "modules" / "feature_platform_stack"
    return "\n".join(p.read_text() for p in sorted(module.glob("*.tf")))


@pytest.fixture(scope="module")
def manifest(tree) -> dict:
    return json.loads((tree / "idp-terraform.json").read_text())


def _block(text: str, address: str) -> str:
    rtype, label = address.split(".", 1)
    start = text.index(f'resource "{rtype}" "{label}" {{\n')
    return text[start : text.index("\n}\n", start)]


@pytest.mark.unit
@pytest.mark.parametrize("address", sorted(KEPT))
def test_every_address_a_runner_host_holds_is_still_declared(manifest, address):
    declared = {a for r in manifest["resources"] for a in r.get("addresses") or []}
    assert MODULE + address in declared


@pytest.mark.unit
@pytest.mark.parametrize("address", sorted(KEPT))
def test_each_keeps_its_count_on_the_runner_condition(module_text, address):
    body = _block(module_text, address)
    found = re.search(r"^\s*count\s*=\s*(.+)$", body, re.M)
    assert found, body
    count = found.group(1)
    # The bucket's companions also carry their own property conditions.
    assert re.search(rf"\b{re.escape(KEPT[address])}\b(?!_)", count), count
    assert count.endswith("? 1 : 0"), count


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(CONDITION_LOCALS))
def test_the_condition_locals_are_unchanged(module_text, name):
    found = re.search(rf"^\s*{name}\s*=\s*(.+)$", module_text, re.M)
    assert found, name
    assert found.group(1).strip() == CONDITION_LOCALS[name]


@pytest.mark.unit
def test_the_bucket_stays_protected_by_the_plan_guard(manifest):
    """So an upgrade to a later release that drops one is refused, as 0.7.0's
    manifest refuses one now."""
    stateful = set(manifest["statefulAddresses"])
    retained = set(manifest["retainedAddresses"])
    assert {MODULE + a for a in STATEFUL_IN_070} <= stateful
    assert len(RETAINED_IN_070) == 7
    assert {MODULE + a for a in RETAINED_IN_070} <= retained


@pytest.mark.unit
def test_no_moved_or_removed_block_names_a_kept_address(tree):
    text = "\n".join(
        p.read_text()
        for p in [*tree.glob("*.tf"), *(tree / "modules").glob("*/*.tf")]
        if p.name in ("moved.tf", "removed.tf")
    )
    for address in KEPT:
        assert address not in text, address


@pytest.mark.unit
def test_the_runners_compute_is_gone(module_text, manifest):
    declared = {a for r in manifest["resources"] for a in r.get("addresses") or []}
    assert not [a for a in declared if a.startswith(MODULE + "aws_ecs_")]
    assert not [a for a in declared if "extension_terraform_runner_" in a]
    assert "aws_ecs_task_definition" not in module_text
