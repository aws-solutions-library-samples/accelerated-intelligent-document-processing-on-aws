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
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from idp_common.config import hook_only
from idp_common.config.hook_only import (
    HOOK_ONLY_OFF,
    HOOK_ONLY_ON,
    HookOnlyFeatureRefused,
    HookOnlyPolicyUnconfirmed,
    refusal_message,
)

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


@pytest.fixture
def real_state(monkeypatch):
    """Requested by a test that drives the shared hook-only check itself. With no
    configuration table name the active-profile check answers "not hook-only"
    without a read, so only the job profile's state is under test."""
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)


@pytest.fixture(autouse=True)
def _state_not_hook_only(analyze_handler, request):
    """The shared check answers "not hook-only" unless a test drives it itself."""
    if "real_state" in request.fixturenames:
        yield
        return
    with (
        patch.object(
            analyze_handler, "_profile_hook_only_state", return_value=HOOK_ONLY_OFF
        ),
        patch.object(hook_only, "refuse_if_active_profile_is_hook_only"),
    ):
        yield


def _unreadable_manager(table: str) -> MagicMock:
    manager = MagicMock()
    manager.table_name = table
    manager.get_raw_configuration.side_effect = RuntimeError("throttled")
    manager.get_merged_configuration.side_effect = RuntimeError("throttled")
    return manager


def test_an_unreadable_profile_with_no_known_state_is_refused_retryably(
    analyze_handler, real_state
):
    """The fail-safe rule (#2765): with no state known for the profile, the
    analysis does not run and the error is the retryable one."""
    manager = _unreadable_manager("mdd-unknown-table")
    reader = MagicMock()
    with (
        patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=manager,
        ),
        patch.object(analyze_handler, "ConfigurationReader", reader),
        patch.object(analyze_handler, "DiscoveryAgent") as agent,
    ):
        with pytest.raises(HookOnlyPolicyUnconfirmed):
            analyze_handler._get_multi_doc_config("unreadable")
    reader.assert_not_called()
    agent.assert_not_called()


def test_an_unreadable_profile_known_not_hook_only_runs_on_defaults(
    analyze_handler, monkeypatch, real_state
):
    """With the last known state "not hook-only", a failed read of the profile and
    of the configuration continues on the defaults, as on every other route."""
    table = "mdd-known-off-table"
    monkeypatch.setitem(hook_only._profile_states, (table, "known"), HOOK_ONLY_OFF)
    reader = MagicMock()
    reader.return_value.get_merged_configuration.side_effect = RuntimeError("throttled")
    with (
        patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=_unreadable_manager(table),
        ),
        patch.object(analyze_handler, "ConfigurationReader", reader),
    ):
        config = analyze_handler._get_multi_doc_config("known")
    assert config == {}


def test_an_unreadable_profile_known_hook_only_is_refused(
    analyze_handler, monkeypatch, real_state
):
    table = "mdd-known-on-table"
    monkeypatch.setitem(hook_only._profile_states, (table, "known"), HOOK_ONLY_ON)
    with patch(
        "idp_common.config.configuration_manager.ConfigurationManager",
        return_value=_unreadable_manager(table),
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            analyze_handler._get_multi_doc_config("known")
    assert not isinstance(excinfo.value, HookOnlyPolicyUnconfirmed)


def test_the_state_machine_retries_an_unconfirmed_policy_before_failing():
    """HookOnlyPolicyUnconfirmed is retryable, so the analyze task retries it
    rather than sending the job straight to its failed state."""
    asl = json.loads(
        (
            _find_repo_root() / "src/lambda/multi_doc_discovery/statemachine.asl.json"
        ).read_text(encoding="utf-8")
    )
    task = asl["States"]["AnalyzeClusters"]["Iterator"]["States"][
        "AnalyzeSingleCluster"
    ]
    retriers = [
        r
        for r in task.get("Retry", [])
        if "HookOnlyPolicyUnconfirmed" in r["ErrorEquals"]
    ]
    assert len(retriers) == 1, task.get("Retry")
    assert retriers[0].get("MaxAttempts", 3) >= 1, retriers[0]


def test_a_profile_that_is_not_hook_only_is_analysed_as_before(analyze_handler):
    reader = MagicMock()
    reader.return_value.get_merged_configuration.return_value = _profile(False)
    with patch.object(analyze_handler, "ConfigurationReader", reader):
        config = analyze_handler._get_multi_doc_config("plain")
    assert config == {"analysis_model_id": "us.amazon.nova-pro"}


@pytest.mark.parametrize(
    ("state", "flag"),
    [
        (hook_only.ACTIVE_PROFILE_UNKNOWN, "pointer_missing"),
        (hook_only.DEFAULT_PROFILE_MISSING, "default_missing"),
        (HOOK_ONLY_ON, None),
    ],
)
def test_every_state_other_than_off_refuses_with_its_own_message(
    analyze_handler, state, flag
):
    """No active-profile record and a missing default profile refuse too, as on
    the other routes, and each says why rather than "the profile is hook-only"."""
    reader = MagicMock()
    with (
        patch.object(analyze_handler, "_profile_hook_only_state", return_value=state),
        patch.object(analyze_handler, "ConfigurationReader", reader),
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            analyze_handler._get_multi_doc_config("job-profile")
    assert not isinstance(excinfo.value, HookOnlyPolicyUnconfirmed)
    if flag:
        assert getattr(excinfo.value, flag) is True
    else:
        assert "'job-profile'" in str(excinfo.value)
    reader.assert_not_called()


def test_an_unconfirmed_active_profile_is_raised_from_the_handler(analyze_handler):
    """The active profile's refusal is raised here, outside analyze_cluster's
    ``except Exception``, so the state machine's retrier sees it."""
    reader = MagicMock()
    with (
        patch.object(
            hook_only,
            "refuse_if_active_profile_is_hook_only",
            side_effect=HookOnlyPolicyUnconfirmed("multi_document_discovery"),
        ),
        patch.object(analyze_handler, "ConfigurationReader", reader),
    ):
        with pytest.raises(HookOnlyPolicyUnconfirmed):
            analyze_handler._get_multi_doc_config("job-profile")
    reader.assert_not_called()


def test_a_job_with_no_profile_checks_the_active_one(analyze_handler, real_state):
    with patch.object(
        hook_only, "active_profile_hook_only_state", return_value=HOOK_ONLY_ON
    ) as active:
        with pytest.raises(HookOnlyFeatureRefused):
            analyze_handler._get_multi_doc_config(None)
    active.assert_called_once_with()
