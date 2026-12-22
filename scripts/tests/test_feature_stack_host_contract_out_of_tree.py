# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The host contract, run on an extension template outside the checkout.

``test_feature_stack_host_contract.py`` checks the bundled extensions, and an
out-of-tree one when ``IDP_EXTENSION_CONTRACT_TEMPLATES`` names it. This file runs
the same checks on a fixture: ``sample-feature`` copied into a git repository of its
own, with its paths in the out-of-tree form and its neutraliser written by
``feature_upgrade_neutraliser.py --template``. What differs from a bundled template,
and is pinned here:

* the bootstrap's ``Stacks`` is the project-relative ``template.yaml``;
* the neutraliser's source is ``${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser``;
* the custom resources that must wait for the neutraliser are those new since the
  released refs of the extension's own repository;
* the UI deployer is granted exactly the host functions its code calls: a narrower
  grant than the scaffold's three passes, and a grant beyond what it calls fails.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import feature_upgrade_neutraliser as fun  # noqa: E402
import test_feature_stack_host_contract as contract  # noqa: E402

SAMPLE = REPO / "feature-platform" / "sample-feature"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]


def _copy(destination: Path) -> Path:
    """sample-feature in the out-of-tree form; returns its template."""
    shutil.copytree(
        SAMPLE,
        destination,
        ignore=shutil.ignore_patterns(
            "node_modules", "dist", ".aws-sam", "__pycache__"
        ),
    )
    template = destination / "template.yaml"
    prefix = "feature-platform/sample-feature/"
    text = template.read_text(encoding="utf-8")
    text = text.replace(f"- {prefix}template.yaml", "- template.yaml")
    template.write_text(text.replace(f"source: {prefix}", "source: "), encoding="utf-8")
    assert fun.main(["--write", "--template", str(template)]) == 0
    return template


@pytest.fixture
def template(tmp_path_factory, monkeypatch) -> str:
    monkeypatch.delenv("IDP_PLATFORM_CHECKOUT", raising=False)
    repo = tmp_path_factory.mktemp("ext-repo")
    path = _copy(repo / "features" / "sample-feature")
    subprocess.run([*GIT, "init", "-q", "."], cwd=repo, check=True)
    subprocess.run([*GIT, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*GIT, "commit", "-qm", "v1"], cwd=repo, check=True)
    subprocess.run([*GIT, "tag", "v1.0.0"], cwd=repo, check=True)
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v1.0.0")
    return str(path.resolve())


CHECKS = [
    contract.test_no_extension_template_imports_an_export_this_release_changes,
    contract.test_every_import_is_exported_by_this_host_and_the_previous_one,
    contract.test_the_extension_copies_its_own_images_before_anything_pulls_one,
    contract.test_the_bootstrap_role_reaches_only_this_stack,
    contract.test_the_ui_deployer_finds_the_host_functions_at_run_time,
    contract.test_the_ui_deployer_code_resolves_rather_than_reading_an_arn,
    contract.test_the_neutraliser_runs_last_and_finds_functions_by_the_stack_id_tag,
    contract.test_the_neutraliser_may_change_only_this_stacks_target_functions,
]


@pytest.mark.parametrize("check", CHECKS, ids=lambda c: c.__name__)
def test_an_out_of_tree_template_meets_the_contract(template, check):
    check(template)


def test_the_out_of_tree_paths_are_the_project_relative_ones(template):
    assert contract.stacks_entry(template) == "template.yaml"
    assert contract.stacks_entry("feature-platform/x/template.yaml") == (
        "feature-platform/x/template.yaml"
    )


def test_a_custom_resource_new_since_the_release_must_wait(template, monkeypatch):
    path = Path(template)
    text = path.read_text(encoding="utf-8")
    added = (
        "  LateRegistration:\n"
        "    Type: Custom::LateRegistration\n"
        "    Properties:\n"
        "      ServiceToken: !GetAtt UiDeployerFunction.Arn\n"
    )
    path.write_text(text.replace("\nOutputs:", "\n" + added + "\nOutputs:", 1))
    assert fun.main(["--write", "--template", template]) == 0
    assert contract.renamed_custom_resources(template) == {"LateRegistration"}
    with pytest.raises(AssertionError, match="LateRegistration"):
        contract.test_the_neutraliser_runs_last_and_finds_functions_by_the_stack_id_tag(
            template
        )


def _grant(template: str, *functions: str) -> None:
    """Grant the UI deployer the fixed names (and logical ids) of ``functions``."""
    path = Path(template)
    text = path.read_text(encoding="utf-8")
    for name in functions:
        logical = contract.HOST_FUNCTION_LOGICAL_IDS[name]
        text = re.sub(
            r"(^ *)(- !Sub '.*:function:\$\{MainStackName\}-fp-register-feature')\n",
            lambda m: (
                f"{m.group(1)}{m.group(2)}\n{m.group(1)}"
                f"{m.group(2).replace('fp-register-feature', f'fp-{name}')}\n"
            ),
            text,
            count=1,
            flags=re.M,
        )
        text = re.sub(
            r"(^ *)- RegisterFeatureFunction\n",
            lambda m: f"{m.group(0)}{m.group(1)}- {logical}\n",
            text,
            count=1,
            flags=re.M,
        )
    path.write_text(text, encoding="utf-8")


def test_a_grant_beyond_what_the_deployer_calls_fails(template):
    _grant(template, "register-feature-hooks")
    with pytest.raises(AssertionError, match="grant exactly the functions it calls"):
        contract.test_the_ui_deployer_finds_the_host_functions_at_run_time(template)


def test_a_grant_that_matches_a_wider_deployer_passes(template):
    handler = Path(template).parent / "ui-deployer" / "handler.py"
    handler.write_text(
        handler.read_text(encoding="utf-8")
        + '\n_PRESET = "apply-feature-config-preset"\n',
        encoding="utf-8",
    )
    with pytest.raises(AssertionError):
        contract.test_the_ui_deployer_finds_the_host_functions_at_run_time(template)
    _grant(template, "apply-feature-config-preset")
    contract.test_the_ui_deployer_finds_the_host_functions_at_run_time(template)
