# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Multi-document discovery's cluster analysis refuses a hook-only profile (#2739).

The analysis agent calls Bedrock and has no hook path. ``startMultiDocDiscovery``
refuses a hook-only target profile before the job starts, and the shared agent
factory refuses while the *active* profile is hook-only; the analysis step reads
the job's own profile, so a profile made hook-only while the job runs, and not
active, is refused there before any agent is built.
"""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from idp_common.config.hook_only import HookOnlyFeatureRefused, refusal_message

pytestmark = pytest.mark.unit


def _find_repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "src" / "lambda" / "multi_doc_discovery").is_dir():
            return parent
    raise RuntimeError("repo root not found")


@pytest.fixture
def analyze_handler():
    path = _find_repo_root() / "src/lambda/multi_doc_discovery/analyze_handler.py"
    spec = importlib.util.spec_from_file_location("mdd_analyze_handler", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _profile(require: object) -> dict:
    return {
        "model_routing": {"require_lambda_hook": require},
        "discovery": {"multi_document": {"analysis_model_id": "us.amazon.nova-pro"}},
    }


@pytest.mark.parametrize("require", [True, "true"])
def test_a_hook_only_profile_is_refused_before_the_agent_is_built(
    analyze_handler, require
):
    reader = MagicMock()
    reader.return_value.get_merged_configuration.return_value = _profile(require)
    with (
        patch.object(analyze_handler, "ConfigurationReader", reader),
        patch.object(analyze_handler, "DiscoveryAgent") as agent,
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            analyze_handler._get_multi_doc_config("hooked")
    assert str(excinfo.value) == refusal_message("multi_document_discovery")
    reader.return_value.get_merged_configuration.assert_called_once_with(
        version="hooked"
    )
    agent.assert_not_called()


def test_a_failed_profile_read_proceeds_on_defaults_without_refusing(
    analyze_handler,
):
    """The documented policy for every hook-only refusal: a read that fails runs
    as if the setting were absent. Pinned so a change to it is a decision."""
    reader = MagicMock()
    reader.return_value.get_merged_configuration.side_effect = RuntimeError("throttled")
    with patch.object(analyze_handler, "ConfigurationReader", reader):
        config = analyze_handler._get_multi_doc_config("unreadable")
    assert config == {}


def test_a_profile_that_is_not_hook_only_is_analysed_as_before(analyze_handler):
    reader = MagicMock()
    reader.return_value.get_merged_configuration.return_value = _profile(False)
    with patch.object(analyze_handler, "ConfigurationReader", reader):
        config = analyze_handler._get_multi_doc_config("plain")
    assert config == {"analysis_model_id": "us.amazon.nova-pro"}
