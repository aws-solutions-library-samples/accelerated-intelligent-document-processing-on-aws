# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The plan check in docs/terraform.md sees a deletion only the old manifest names.

"Reviewing a plan before it is applied" gives a `jq` command that prints every
planned deletion of a protected resource, and the plug-in section sends deployers
applying from their own root configuration to it. A switch onto a plug-in, or a
rename with no `moved` block, changes a bucket's address, so the old address is
protected only in the deployed module's manifest. The command used to read the new
manifest alone and printed nothing while the plan deleted the bucket; `idp-cli`
checks the union (`terraform_deploy.protected_addresses`).

This extracts the documented command and runs it with the real `jq` over that case.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
DOC = REPO / "docs" / "terraform.md"


def _documented_jq() -> str:
    text = DOC.read_text(encoding="utf-8")
    section = text[text.index("#### Reviewing a plan before it is applied") :]
    block = re.search(r"```bash\n(.*?)```", section, re.S)
    assert block, "the plan-review section has no bash block"
    match = re.search(r"^jq -r .*?idp-plan\.json$", block.group(1), re.S | re.M)
    assert match, "the plan-review block has no jq command ending in idp-plan.json"
    return match.group(0)


def _manifest(stateful=(), retained=()):
    return {"statefulAddresses": list(stateful), "retainedAddresses": list(retained)}


@pytest.fixture
def run(tmp_path):
    if not shutil.which("jq"):
        pytest.skip("jq is not installed")

    def go(previous, new, changes):
        (tmp_path / ".terraform" / "modules" / "idp").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".terraform/modules/idp/idp-terraform.json").write_text(
            json.dumps(new)
        )
        (tmp_path / "idp-terraform.previous.json").write_text(json.dumps(previous))
        (tmp_path / "idp-plan.json").write_text(
            json.dumps({"resource_changes": changes})
        )
        script = tmp_path / "check.sh"
        script.write_text(_documented_jq() + "\n")
        result = subprocess.run(  # noqa: S603 - fixed argv
            ["bash", str(script)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.split("\n")[:-1]

    return go


def test_a_deletion_only_the_deployed_manifest_protects_is_printed(run):
    """The reviewer's case: the plug-in module protects module.input_bucket...,
    the deployed one protects aws_s3_bucket.input_bucket, and the plan deletes it."""
    previous = _manifest(stateful=["aws_s3_bucket.input_bucket"])
    new = _manifest(stateful=["module.input_bucket.aws_s3_bucket.this"])
    changes = [
        {
            "address": "module.idp.aws_s3_bucket.input_bucket",
            "change": {"actions": ["delete"]},
        },
        {
            "address": "module.idp.module.input_bucket.aws_s3_bucket.this",
            "change": {"actions": ["create"]},
        },
    ]
    assert run(previous, new, changes) == [
        "delete module.idp.aws_s3_bucket.input_bucket"
    ]


def test_a_replacement_the_new_manifest_protects_is_printed(run):
    m = _manifest(retained=["aws_kms_key.key"])
    changes = [
        {
            "address": "module.idp.aws_kms_key.key[0]",
            "change": {"actions": ["delete", "create"]},
        }
    ]
    assert run(_manifest(), m, changes) == [
        "delete,create module.idp.aws_kms_key.key[0]"
    ]


def test_a_clean_plan_prints_nothing(run):
    m = _manifest(stateful=["aws_s3_bucket.input_bucket"])
    changes = [
        {
            "address": "module.idp.aws_s3_bucket.input_bucket",
            "change": {"actions": ["update"]},
        },
        {
            "address": "module.idp.aws_lambda_function.f",
            "change": {"actions": ["delete"]},
        },
    ]
    assert run(m, m, changes) == []


def test_a_manifest_without_stateful_addresses_still_counts(run):
    """Version-1 manifests record only retainedAddresses."""
    previous = {"retainedAddresses": ["aws_s3_bucket.logs"]}
    changes = [
        {"address": "module.idp.aws_s3_bucket.logs", "change": {"actions": ["delete"]}}
    ]
    assert run(previous, _manifest(), changes) == [
        "delete module.idp.aws_s3_bucket.logs"
    ]
