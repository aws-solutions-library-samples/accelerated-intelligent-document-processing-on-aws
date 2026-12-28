# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The three managed lending-package profiles stay copies of the lending preset."""

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "generate_lending_managed_configs",
    REPO / "scripts" / "generate_lending_managed_configs.py",
)
gen = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gen
spec.loader.exec_module(gen)


@pytest.mark.unit
def test_the_committed_files_are_what_the_generator_writes():
    assert gen.main(["--check"]) == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "name, blueprints, service",
    [
        ("lending-package-pipeline", False, None),
        ("lending-package-bda", True, "bedrock-data-automation"),
        ("lending-package-textract-insights", True, "textract-insights"),
    ],
)
def test_each_profile_differs_from_the_preset_only_in_mode_and_metadata(
    name, blueprints, service
):
    preset = yaml.safe_load(gen.PRESET.read_text())
    managed = yaml.safe_load((gen.MANAGED / name / "config.yaml").read_text())
    assert managed.pop("managed") is True
    assert managed.pop("description")
    assert managed.pop("use_aws_blueprints") is blueprints
    assert managed.pop("blueprint_service", None) == service
    managed.pop("notes")
    preset.pop("notes")
    preset.pop("use_aws_blueprints")
    assert managed == preset


@pytest.mark.unit
def test_the_stack_deploys_every_managed_lending_profile_in_the_commercial_partition():
    """Each is loaded by UpdateDefaultConfigG2, behind the commercial-partition
    condition: the profiles name commercial model ids and one names a service
    the other partitions do not offer."""
    template = (REPO / "patterns" / "unified" / "template.yaml").read_text()
    assert (
        'DeployLendingComparisonProfiles: !Equals [!Ref "AWS::Partition", "aws"]'
        in template
    )
    for name in gen.PROFILES:
        assert (
            f"      {name}: !If\n"
            "        - DeployLendingComparisonProfiles\n"
            f'        - !Sub "s3://${{ConfigurationBucket}}/config_library/'
            f'managed_config/{name}/config.yaml"\n'
            "        - !Ref AWS::NoValue\n" in template
        ), name


@pytest.mark.unit
def test_a_stale_file_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(gen, "MANAGED", tmp_path)
    monkeypatch.setattr(gen, "REPO", tmp_path)
    assert gen.main(["--check"]) == 1
    assert gen.main([]) == 0
    assert gen.main(["--check"]) == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "preset",
    [
        "use_aws_blueprints: false\nnotes: >-\n  folded\n",
        'use_aws_blueprints: false\nnotes: "x"\ndescription: "y"\n',
        'notes: "x"\n',
        'use_aws_blueprints: false\nnotes: "two\n  lines"\n',
        'notes: "x"\nclasses:\n  use_aws_blueprints: false\n',
        "use_aws_blueprints: false\n",
        'notes: "x"\nuse_aws_blueprints: false',
    ],
    ids=[
        "block-scalar-notes",
        "preset-description",
        "no-mode-line",
        "multi-line-quoted",
        "nested-mode-line-only",
        "no-notes",
        "mode-line-without-newline",
    ],
)
def test_a_preset_the_generator_cannot_rewrite_safely_is_refused(preset):
    with pytest.raises(ValueError):
        gen.render("lending-package-bda", preset)
