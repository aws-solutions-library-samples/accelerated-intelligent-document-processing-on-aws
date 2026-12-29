# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The extension Terraform runner's retirement (0.7.1), held offline.

The runner was an ECS task whose image bundled a Terraform binary. Two things
must stay true now that it is gone:

* **No published image carries Terraform.** No template declares an image with
  the runner's ``python-terraform`` recipe, the image engine no longer knows
  that recipe, no recipe's generated Dockerfile copies a Terraform bundle, no
  image's source directory holds a Terraform binary or CLI configuration, and no
  ECS task definition is built at all.
* **A host that had the runner keeps what it left.** Its extensions' only state
  is in the runner's bucket, so the state bucket and its policy, the boundary
  policy of every role a run created, the two Parameter Store values
  ``idp-feature-cli deploy --terraform --terraform-state runner`` reads, and the
  runs table stay in the template exactly as they were, under the same
  conditions (``fixtures/extension_runner_state_resources.json``), and the
  configuration Lambda keeps naming that bucket. The translated Terraform side of
  the same property is ``terraform/translator/tests/
  test_extension_runner_retirement.py``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import gate_premises
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import image_inventory  # noqa: E402

REPO = gate_premises.REPO_ROOT
HOST_TEMPLATE = "feature-platform/main-stack-extensions/template.yaml"
FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / ("extension_runner_state_resources.json")
)
RUNNER_RECIPE = "python-terraform"
#: File names a Terraform bundle is made of: the binaries and a CLI configuration.
TERRAFORM_FILES = ("terraform", "tofu", "terraformrc", ".terraformrc")


def _recipes():
    from idp_sdk._core.images import recipes

    return recipes


@pytest.fixture(scope="module")
def inventory() -> image_inventory.Inventory:
    return image_inventory.repository_inventory()


@pytest.fixture(scope="module")
def host() -> dict:
    return image_inventory.load_template(HOST_TEMPLATE, REPO)


# ------------------------------------------------------------ no Terraform image
@pytest.mark.unit
def test_no_image_in_the_inventory_uses_the_runner_recipe(inventory) -> None:
    assert inventory.images, "the inventory found no image; this test reads nothing"
    used = {image.key: image.recipe for image in inventory.images}
    assert RUNNER_RECIPE not in used.values(), used
    known = set(_recipes().RECIPES)
    assert {r for r in used.values() if r not in known} == set(), used


@pytest.mark.unit
def test_the_image_engine_has_no_recipe_that_bundles_terraform() -> None:
    recipes = _recipes()
    assert RUNNER_RECIPE not in recipes.RECIPES
    assert not hasattr(recipes, "TERRAFORM_CONTEXT")
    assert importlib.util.find_spec("idp_sdk._core.images.terraform_tools") is None
    for recipe in recipes.RECIPES:
        if recipe in recipes.DOCKERFILE_RECIPES:
            continue
        text = recipes.dockerfile(
            recipe, recipes.Layers(1, True, True, True), ("index.handler",)
        ).lower()
        assert "terraform" not in text, (recipe, text)
    with pytest.raises(recipes.RecipeError, match="unknown recipe"):
        recipes.dockerfile(RUNNER_RECIPE, recipes.Layers(1, True, True), None)


@pytest.mark.unit
def test_no_image_source_holds_a_terraform_bundle(inventory) -> None:
    """What an image copies is its source directory (and, for the dockerfile
    recipe, the descriptor's contexts); none holds a Terraform binary or CLI
    configuration, and none is the runner's directory."""
    sources = {image.source for image in inventory.images if image.source}
    assert sources
    found = []
    for source in sorted(sources):
        assert "terraform_runner" not in source, source
        root = REPO / source
        for path in root.rglob("*"):
            if path.is_file() and path.name.lower() in TERRAFORM_FILES:
                found.append(str(path.relative_to(REPO)))
    assert not found, found


@pytest.mark.unit
def test_no_dockerfile_recipe_downloads_terraform(inventory) -> None:
    for image in inventory.images:
        if image.recipe not in _recipes().DOCKERFILE_RECIPES:
            continue
        root = REPO / str(image.source)
        texts = [p.read_text() for p in root.glob("image.json")]
        texts += [p.read_text() for p in root.glob("Dockerfile*")]
        assert texts, image.source
        for text in texts:
            assert "releases.hashicorp.com" not in text, image.source
            assert "terraform" not in text.lower(), image.source


@pytest.mark.unit
def test_no_template_builds_a_task_definition(inventory) -> None:
    """The runner's task definition was the only built ECS image user."""
    tasks = [
        c.member
        for c in inventory.containers
        if c.resource_type == image_inventory.TASK_DEFINITION_TYPE
    ]
    assert tasks == []
    for rel in image_inventory.inventory_templates(REPO):
        resources = image_inventory.load_template(rel, REPO).get("Resources") or {}
        ecs = sorted(
            lid
            for lid, body in resources.items()
            if str((body or {}).get("Type", "")).startswith("AWS::ECS::")
        )
        assert ecs == [], (rel, ecs)


@pytest.mark.unit
def test_the_lock_pins_no_terraform_for_an_image() -> None:
    lock = json.loads((REPO / "scripts/terraform_binaries.lock.json").read_text())
    assert "runner" not in lock and "providerArchives" not in lock


# -------------------------------------------------- what a runner host keeps
def _fixture() -> dict:
    return json.loads(FIXTURE.read_text())


@pytest.mark.unit
@pytest.mark.parametrize("logical_id", sorted(_fixture()["resources"]))
def test_a_runner_hosts_state_resources_are_kept_unchanged(host, logical_id) -> None:
    """Same type, condition, deletion policies and properties as the host had: a
    removed resource is deleted (the bucket's policy, the SSM values and the
    boundary policy carry no Retain), a changed condition can turn one off, and a
    changed create-only property replaces it."""
    expected = _fixture()["resources"][logical_id]
    assert host["Resources"].get(logical_id) == expected


@pytest.mark.unit
@pytest.mark.parametrize("condition", sorted(_fixture()["conditions"]))
def test_the_conditions_they_hang_on_are_unchanged(host, condition) -> None:
    assert host["Conditions"].get(condition) == _fixture()["conditions"][condition]


@pytest.mark.unit
def test_the_state_bucket_is_retained_on_delete_and_replace(host) -> None:
    bucket = host["Resources"]["ExtensionTerraformStateBucket"]
    assert bucket["DeletionPolicy"] == "Retain"
    assert bucket["UpdateReplacePolicy"] == "Retain"


def _is_if(value, condition, then):
    branches = (
        value.get("Fn::If") or value.get("!If") if isinstance(value, dict) else None
    )
    return bool(branches) and branches[0] == condition and branches[1] == then


@pytest.mark.unit
def test_the_configuration_keeps_naming_the_runners_state(host) -> None:
    """Without STATE_BUCKET the generated configuration falls back to local
    state, and a former runner user who followed it would create every resource
    a second time beside the ones the runner made."""
    function = host["Resources"]["ExtensionTerraformFunction"]["Properties"]
    variables = function["Environment"]["Variables"]
    assert _is_if(
        variables["STATE_BUCKET"],
        "IsExtensionTerraformRunner",
        {"Ref": "ExtensionTerraformStateBucket"},
    ) or _is_if(
        variables["STATE_BUCKET"],
        "IsExtensionTerraformRunner",
        {"!Ref": "ExtensionTerraformStateBucket"},
    ), variables["STATE_BUCKET"]
    assert "PERMISSIONS_BOUNDARY_ARN" in variables
    leftover = sorted(
        v for v in variables if v.startswith("RUNNER") or v == "RUNS_TABLE"
    )
    assert leftover == []


@pytest.mark.unit
def test_the_parameter_stays_and_says_it_was_retired() -> None:
    root = image_inventory.load_template("template.yaml", REPO)
    parameter = root["Parameters"]["EnableExtensionTerraformRunner"]
    assert parameter["Default"] == "false"
    assert "Retired in 0.7.1" in parameter["Description"]
    assert "--terraform-state runner" in parameter["Description"]
    nested = image_inventory.load_template(HOST_TEMPLATE, REPO)["Parameters"]
    assert "Retired in 0.7.1" in nested["EnableExtensionTerraformRunner"]["Description"]
