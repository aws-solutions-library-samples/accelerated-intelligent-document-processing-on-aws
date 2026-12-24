# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Blueprint-mode document that cannot fall back to Pipeline mode fails with its cause.

A profile that selects Blueprint mode with no blueprint project linked runs in
Pipeline mode instead. A Blueprint-mode profile is merged with defaults that carry
no classification block, so unless the profile holds Pipeline prompts of its own
that fallback reached classification and failed with "No system_prompt found",
which says nothing about the missing project (#2891). ``blueprint_fallback_error``
names the profile, the service and the remedy, and the first Pipeline step raises
it. A profile that does carry Pipeline prompts still falls back and completes.

The predicate behind it mirrors the classification service's prompt resolution, so
it is held equal to the service's own answer on every configuration here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from idp_common.classification.service import ClassificationService
from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.config.models import IDPConfig
from idp_common.run_plan.mode import (
    BlueprintProjectNotLinkedError,
    blueprint_fallback_error,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[5]
MANAGED = REPO / "config_library" / "managed_config"


def _profile(name: str) -> Dict[str, Any]:
    return yaml.safe_load((MANAGED / name / "config.yaml").read_text())


def _merged(profile: Dict[str, Any], pattern: str) -> IDPConfig:
    return IDPConfig(**merge_config_with_defaults(profile, pattern))


def _blueprint_with(classification: Dict[str, Any]) -> IDPConfig:
    profile = _profile("lending-package-textract-insights")
    profile["classification"] = classification
    return _merged(profile, "pattern-1")


CONFIGS = {
    # The reported case: a managed Blueprint-mode profile, as a host merges it.
    "textract-insights": lambda: _merged(
        _profile("lending-package-textract-insights"), "pattern-1"
    ),
    "bedrock-data-automation": lambda: _merged(
        _profile("lending-package-bda"), "pattern-1"
    ),
    # A Pipeline profile switched to Blueprint mode keeps its prompts.
    "pipeline-prompts": lambda: _merged(
        {**_profile("lending-package-pipeline"), "use_aws_blueprints": True},
        "pattern-2",
    ),
    # Every prompt but the combined page prompts falls back to the shipped one.
    "packet-granularity": lambda: _blueprint_with(
        {"combined": {"granularity": "packet"}}
    ),
    "split-then-classify": lambda: _blueprint_with({"strategy": "split_then_classify"}),
    "page-system-prompt-only": lambda: _blueprint_with(
        {"combined": {"page": {"system_prompt": "classify"}}}
    ),
}

EXPECTED_REFUSED = {
    "textract-insights",
    "bedrock-data-automation",
    "page-system-prompt-only",
}


def test_every_expected_refusal_names_a_configuration_here():
    """Staleness: a name in EXPECTED_REFUSED that no configuration carries any more
    would make the expectation vacuous for it."""
    stale = EXPECTED_REFUSED - set(CONFIGS)
    assert not stale, f"stale EXPECTED_REFUSED entries: {sorted(stale)}"


def _service_refuses(config: IDPConfig) -> bool:
    service = ClassificationService(region="us-west-2", config=config)
    try:
        service._get_classification_config(service._reader_stage())
    except ValueError:
        return True
    return False


@pytest.mark.parametrize("name", sorted(CONFIGS))
def test_the_predicate_agrees_with_the_classification_service(name):
    config = CONFIGS[name]()
    assert config.use_aws_blueprints is True
    refused = blueprint_fallback_error(config, "my-profile") is not None
    assert refused == _service_refuses(config), name
    assert refused == (name in EXPECTED_REFUSED), name


@pytest.mark.parametrize(
    "name, service_name",
    [
        ("textract-insights", "Amazon Textract Insights"),
        ("bedrock-data-automation", "Bedrock Data Automation"),
    ],
)
def test_the_error_names_the_profile_the_service_and_the_remedy(name, service_name):
    error = blueprint_fallback_error(CONFIGS[name](), "my-copy")
    assert isinstance(error, BlueprintProjectNotLinkedError)
    message = str(error)
    assert "'my-copy'" in message
    assert service_name in message and f"blueprint_service: {name}" in message
    assert "Sync blueprints" in message and "config-sync-blueprints" in message
    assert "system_prompt" not in message


def test_a_pipeline_profile_is_never_refused():
    profile = _profile("lending-package-pipeline")
    profile["use_aws_blueprints"] = False
    assert blueprint_fallback_error(_merged(profile, "pattern-2"), "p") is None
    assert blueprint_fallback_error(None, "p") is None


def test_a_configuration_with_no_classification_block_is_refused():
    """A Blueprint-mode configuration read without any classification block has
    no prompt to fall back to either."""
    from types import SimpleNamespace

    config = SimpleNamespace(
        use_aws_blueprints=True, blueprint_service="textract-insights"
    )
    assert isinstance(
        blueprint_fallback_error(config, "p"), BlueprintProjectNotLinkedError
    )
