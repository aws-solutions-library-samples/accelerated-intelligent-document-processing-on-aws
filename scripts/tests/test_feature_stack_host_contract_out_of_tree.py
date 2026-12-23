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
    contract.test_no_extension_template_imports_a_host_export_outside_a_pair,
    contract.test_a_function_that_changes_package_type_takes_a_new_name,
    contract.test_the_template_has_no_dependency_cycle_once_sam_expands_it,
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


# --------------------------------------------------------------------------- #
# Released versions from a zip release, YAML-aware import pairs, refs per template
# --------------------------------------------------------------------------- #

#: A released version from before the extension's functions were images: one
#: custom resource of the old name, and no image bootstrap.
ZIP_RELEASE = """\
AWSTemplateFormatVersion: '2010-09-09'
Resources:
  RegisterFeatureResource:
    Type: AWS::CloudFormation::CustomResource
    Properties:
      ServiceToken: arn
"""


def _release(template: str, text: str, tag: str) -> None:
    """Commit ``text`` as the template at ``tag``, then restore the current one."""
    path = Path(template)
    repo = path.parent.parent.parent
    current = path.read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    subprocess.run([*GIT, "commit", "-qam", tag], cwd=repo, check=True)
    subprocess.run([*GIT, "tag", tag], cwd=repo, check=True)
    path.write_text(current, encoding="utf-8")


def test_the_image_bootstrap_new_since_a_zip_release_need_not_wait(
    template, monkeypatch
):
    """New since the zip release, but the neutraliser's own image arrives through
    it, so requiring it to wait for the neutraliser would be a cycle."""
    _release(template, ZIP_RELEASE, "v0.9.0")
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v0.9.0")
    renamed = contract.renamed_custom_resources(template)
    # New since the zip release, both; ImageBootstrap is exempted by the record.
    assert renamed == {"ImageBootstrap", "RegisterFeatureResourceG2"}
    recorded = contract._resources(template)["UpgradeNeutraliser"]["Metadata"]
    assert recorded["IdpUpgradeNeutraliser"]["CreatedBeforeIt"] == ["ImageBootstrap"]
    assert "ImageBootstrap" in contract.neutraliser_prerequisites(
        contract._resources(template)
    )
    contract.test_the_neutraliser_runs_last_and_finds_functions_by_the_stack_id_tag(
        template
    )


def test_released_refs_take_a_list_per_template(template, monkeypatch, tmp_path):
    _release(template, ZIP_RELEASE, "own/v0.9.0")
    repo = Path(template).parent.parent.parent
    subprocess.run([*GIT, "tag", "own/v0.9.1"], cwd=repo, check=True)
    other = str(tmp_path / "elsewhere" / "template.yaml")
    monkeypatch.setenv(
        contract.RELEASED_REFS_VARIABLE,
        f"v1.0.0; {template}=own/v0.9.0, own/v0.9.1 ;{other}=x",
    )
    assert contract.released_refs(template) == ["own/v0.9.0", "own/v0.9.1"]
    assert contract.released_refs(other) == ["x"]
    assert contract.released_refs(str(tmp_path / "third.yaml")) == ["v1.0.0"]
    # The per-template list is the one the check reads.
    assert contract.renamed_custom_resources(template) == {
        "ImageBootstrap",
        "RegisterFeatureResourceG2",
    }
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v1.0.0,v0.8.0")
    assert contract.released_refs(template) == ["v1.0.0", "v0.8.0"]


def test_a_refs_entry_naming_no_template_under_test_fails(template, monkeypatch):
    monkeypatch.setattr(contract, "OUT_OF_TREE", [template])
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, f"{template}=v1.0.0")
    contract.test_every_released_refs_entry_names_a_template_under_test()
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, f"{template}x=v1.0.0")
    with pytest.raises(AssertionError, match="names templates not in"):
        contract.test_every_released_refs_entry_names_a_template_under_test()


def test_import_pairs_are_counted_on_the_parsed_template(template):
    path = Path(template)
    text = path.read_text(encoding="utf-8")
    described = text.replace(
        "Resources:\n",
        "Resources:\n  Note:\n    Type: AWS::SSM::Parameter\n    Properties:\n"
        "      Description: 'Fn::ImportValue is never used directly here'\n"
        "      Type: String\n      Value: x\n",
        1,
    )
    path.write_text(described, encoding="utf-8")
    contract.test_no_extension_template_imports_a_host_export_outside_a_pair(template)
    for spelled in (
        "!ImportValue NAME",
        "{ 'Fn::ImportValue': NAME }",
    ):
        unpaired = text.replace(
            "Resources:\n",
            "Resources:\n  Direct:\n    Type: AWS::SSM::Parameter\n    Properties:\n"
            "      Type: String\n      Value: "
            + spelled.replace("NAME", "{ 'Fn::Sub': '${MainStackName}-UserPoolId' }")
            + "\n",
            1,
        )
        path.write_text(unpaired, encoding="utf-8")
        with pytest.raises(AssertionError, match="UserPoolId"):
            contract.test_no_extension_template_imports_a_host_export_outside_a_pair(
                template
            )


def test_a_record_the_generator_would_not_write_fails(template, monkeypatch):
    """The record is what lets the image bootstrap skip its wait, so a hand-edited
    one fails: one missing it, one naming a custom resource the neutraliser does not
    need, and one naming a custom resource it does need but may not."""
    _release(template, ZIP_RELEASE, "v0.9.0")
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v0.9.0")
    path = Path(template)
    good = path.read_text(encoding="utf-8")
    record = "        CreatedBeforeIt:\n          - ImageBootstrap\n"
    assert record in good
    for false_record, message in (
        (
            good.replace(record, "        CreatedBeforeIt: []\n"),
            "CreatedBeforeIt records",
        ),
        (
            good.replace(record, record + "          - RegisterFeatureResourceG2\n"),
            "CreatedBeforeIt records",
        ),
    ):
        path.write_text(false_record, encoding="utf-8")
        with pytest.raises(AssertionError, match=message):
            contract.test_the_neutraliser_runs_last_and_finds_functions_by_the_stack_id_tag(
                template
            )
    path.write_text(good, encoding="utf-8")


def test_only_the_image_bootstrap_may_be_recorded(template, monkeypatch):
    """Even a record matching what the neutraliser needs fails when it names another
    custom resource (the generator refuses to write one)."""
    monkeypatch.setattr(
        contract.fun,
        "created_before_it",
        lambda document: ["ImageBootstrap", "RegisterFeatureResourceG2"],
    )
    path = Path(template)
    good = path.read_text(encoding="utf-8")
    record = "        CreatedBeforeIt:\n          - ImageBootstrap\n"
    path.write_text(
        good.replace(record, record + "          - RegisterFeatureResourceG2\n"),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="only \\['ImageBootstrap'\\] may"):
        contract.test_the_neutraliser_runs_last_and_finds_functions_by_the_stack_id_tag(
            template
        )
    path.write_text(good, encoding="utf-8")


#: A released version whose API function was a zip package with a fixed name.
ZIP_NAMED_RELEASE = """\
AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Resources:
  FeatureApiFunction:
    Type: AWS::Serverless::Function
    Properties:
      FunctionName: !Sub '${MainStackName}-docs-by-status-api'
      CodeUri: feature-api/
      Handler: handler.lambda_handler
      Runtime: python3.12
"""


def _name_the_api_function(template: str, name: str) -> None:
    path = Path(template)
    text = path.read_text(encoding="utf-8")
    start = text.index("\n  FeatureApiFunction:\n")
    at = text.index("    Properties:\n", start) + len("    Properties:\n")
    path.write_text(
        text[:at] + f"      FunctionName: !Sub '{name}'\n" + text[at:], encoding="utf-8"
    )


def test_a_function_turned_into_an_image_under_its_released_name_fails(
    template, monkeypatch
):
    _release(template, ZIP_NAMED_RELEASE, "v0.8.0")
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v0.8.0")
    _name_the_api_function(template, "${MainStackName}-docs-by-status-api")
    with pytest.raises(AssertionError, match="docs-by-status-api"):
        contract.test_a_function_that_changes_package_type_takes_a_new_name(template)


def test_a_new_name_lets_the_function_change_package_type(template, monkeypatch):
    _release(template, ZIP_NAMED_RELEASE, "v0.8.0")
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v0.8.0")
    _name_the_api_function(template, "${MainStackName}-docs-by-status-api-g2")
    contract.test_a_function_that_changes_package_type_takes_a_new_name(template)
    # The same package type under the same name is no replacement, and passes too:
    # a release holding this very template, name and all.
    _release(template, Path(template).read_text(encoding="utf-8"), "v1.1.0")
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v1.1.0")
    released = contract.released_documents(template)
    assert len(released) == 1 and contract._function_names(template, released[0][1])
    contract.test_a_function_that_changes_package_type_takes_a_new_name(template)


def _released_named(logical_id: str, code: str) -> str:
    return (
        "AWSTemplateFormatVersion: '2010-09-09'\n"
        "Transform: AWS::Serverless-2016-10-31\n"
        "Resources:\n"
        f"  {logical_id}:\n"
        "    Type: AWS::Serverless::Function\n"
        "    Properties:\n"
        "      FunctionName: !Sub '${MainStackName}-docs-by-status-settings'\n"
        f"      {code}\n"
        "      Handler: index.handler\n"
        "      Runtime: python3.12\n"
    )


def _add_inline_settings_function(template: str) -> None:
    path = Path(template)
    added = (
        "  SettingsFunction:\n"
        "    Type: AWS::Serverless::Function\n"
        "    Properties:\n"
        "      FunctionName: !Sub '${MainStackName}-docs-by-status-settings'\n"
        '      InlineCode: "def handler(event, context): pass"\n'
        "      Handler: index.handler\n"
        "      Runtime: python3.12\n"
    )
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("\nOutputs:", "\n" + added + "\nOutputs:", 1))


def test_inline_code_and_a_code_location_are_the_same_package_type(
    template, monkeypatch
):
    """Both are Zip to Lambda, so the move replaces nothing."""
    _release(
        template, _released_named("SettingsFunction", "CodeUri: settings/"), "v0.8.0"
    )
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v0.8.0")
    _add_inline_settings_function(template)
    contract.test_a_function_that_changes_package_type_takes_a_new_name(template)


def test_a_function_moved_to_a_new_logical_id_under_its_released_name_fails(
    template, monkeypatch
):
    _release(
        template,
        _released_named("OldSettingsFunction", 'InlineCode: "def handler(e, c): pass"'),
        "v0.8.0",
    )
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v0.8.0")
    _add_inline_settings_function(template)
    with pytest.raises(AssertionError, match="under a new logical id"):
        contract.test_a_function_that_changes_package_type_takes_a_new_name(template)


def test_a_template_no_refs_entry_names_fails_and_an_empty_entry_does_not(
    template, monkeypatch, tmp_path
):
    other = tmp_path / "elsewhere" / "template.yaml"
    monkeypatch.setattr(contract, "OUT_OF_TREE", [template, str(other)])
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, f"{template}=v1.0.0")
    with pytest.raises(AssertionError, match="gives no released refs"):
        contract.test_every_template_under_test_has_released_refs_when_they_are_set()
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, f"{template}=v1.0.0;{other}=")
    contract.test_every_template_under_test_has_released_refs_when_they_are_set()
    monkeypatch.setenv(contract.RELEASED_REFS_VARIABLE, "v1.0.0")
    contract.test_every_template_under_test_has_released_refs_when_they_are_set()


def test_an_out_of_tree_template_with_a_cycle_fails_the_cycle_check(tmp_path):
    """Run on the templates IDP_EXTENSION_CONTRACT_TEMPLATES names, where an edge
    the neutraliser's ordering does not model would otherwise show at deploy time."""
    from test_extension_template_cycles import REST_API_CYCLE

    assert contract.test_the_template_has_no_dependency_cycle_once_sam_expands_it in (
        CHECKS
    )
    cyclic = tmp_path / "template.yaml"
    cyclic.write_text(REST_API_CYCLE, encoding="utf-8")
    with pytest.raises(AssertionError, match="UpgradeNeutraliser"):
        contract.test_the_template_has_no_dependency_cycle_once_sam_expands_it(
            str(cyclic.resolve())
        )


def test_imports_a_parser_drops_still_fail_through_the_raw_text(template, monkeypatch):
    """If the parser lost the imports, the pair check would see none and pass; the
    raw-text count beside it disagrees and fails."""
    real = contract.image_inventory.load_template

    def drop_imports(value):
        if isinstance(value, dict):
            return {
                k: drop_imports(v) for k, v in value.items() if "ImportValue" not in k
            }
        if isinstance(value, list):
            return [drop_imports(v) for v in value]
        return value

    monkeypatch.setattr(
        contract.image_inventory,
        "load_template",
        lambda *args, **kwargs: drop_imports(real(*args, **kwargs)),
    )
    with pytest.raises(AssertionError, match="parsed"):
        contract.test_no_extension_template_imports_a_host_export_outside_a_pair(
            template
        )


def test_an_import_in_a_trailing_comment_is_not_counted(template):
    path = Path(template)
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace(
            "\nOutputs:",
            "\n  Note:  # not an Fn::ImportValue: here, nor !ImportValue\n"
            "    Type: AWS::CloudFormation::WaitConditionHandle\n"
            "\nOutputs:",
            1,
        ),
        encoding="utf-8",
    )
    contract.test_no_extension_template_imports_a_host_export_outside_a_pair(template)
