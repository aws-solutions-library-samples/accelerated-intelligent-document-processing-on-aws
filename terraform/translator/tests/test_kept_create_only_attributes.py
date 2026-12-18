# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Two create-only attributes the module keeps rather than replacing their resource.

Both were found by a live upgrade of a 0.6.18 Terraform deployment to the release
whose functions are images, where ``idp-cli deploy --terraform`` refused the plan
because it imported each resource and then replaced it:

* ``aws_cognito_user_pool_domain.user_pool_domain``: its ``domain`` is GetDomainG2's
  result, unknown at plan on the upgrade that renamed the custom resource, so the
  plan replaced the domain. A replacement deletes the domain before GetDomainG2 runs,
  which then mints a new prefix and changes the hosted-UI URLs.
* every ``aws_iam_policy``: a changed description forces a new policy, and the module
  keeps the policy's generated name, so the new policy could only be created with the
  name the old one holds.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from idp_tf.cli import main

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def tree(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("kept") / "m"
    assert main([str(REPO / "template.yaml"), "--offline", "--out", str(out)]) == 0
    return out


def _block(module: Path, rtype: str, label: str) -> str:
    text = "\n".join(p.read_text() for p in sorted(module.glob("*.tf")))
    start = text.index(f'resource "{rtype}" "{label}" {{\n')
    return text[start : text.index("\n}", start)]


def _ignored(body: str) -> set[str]:
    found = re.search(r"ignore_changes = \[([^\]]*)\]", body)
    return {a.strip() for a in found.group(1).split(",")} if found else set()


def test_the_user_pool_domain_keeps_its_domain(tree):
    body = _block(tree, "aws_cognito_user_pool_domain", "user_pool_domain")
    # The premise: the domain is a custom resource's result.
    assert re.search(
        r"^\s*domain\s*=\s*jsondecode\(aws_lambda_invocation\.get_domain_g2\.result\)",
        body,
        re.M,
    ), body
    assert "domain" in _ignored(body)
    # A new user pool still replaces the domain.
    assert "user_pool_id" not in _ignored(body)
    assert "replace_triggered_by" not in body


def test_every_managed_policy_keeps_its_description_and_name(tree):
    policies = 0
    for module in [tree, *sorted((tree / "modules").iterdir())]:
        text = "\n".join(p.read_text() for p in sorted(module.glob("*.tf")))
        for label in re.findall(
            r'^resource "aws_iam_policy" "([a-z0-9_]+)"', text, re.M
        ):
            body = _block(module, "aws_iam_policy", label)
            assert {"name", "description"} <= _ignored(body), f"{module.name}/{label}"
            policies += 1
    assert policies, "no aws_iam_policy in the module; the test reads nothing"
