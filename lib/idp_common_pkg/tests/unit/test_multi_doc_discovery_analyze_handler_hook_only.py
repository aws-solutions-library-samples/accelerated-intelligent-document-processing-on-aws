# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Multi-document discovery's model-calling steps refuse a hook-only profile.

The analysis agent calls Bedrock and has no hook path, so the whole feature is
turned off for a hook-only profile. ``startMultiDocDiscovery`` refuses a hook-only
target profile before the job starts, and the shared agent factory refuses while
the *active* profile is hook-only. The two steps that call a model, embedding
(#2777) and cluster analysis (#2739), read the job's own profile through the
shared check, so a profile made hook-only while the job runs, and not active, is
refused there. The save step checks too, before its reflection call, so a
profile made hook-only after the last cluster analysis is refused there.

Every test here runs against both steps (the ``step`` fixture), so a step that
loses its check fails the same assertions the other passes.
"""

import importlib.util
import json
import sys
import types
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


#: The steps whose ``_get_multi_doc_config`` carries the check, by handler file.
STEPS = {
    "analyze": "analyze_handler.py",
    "embed": "embed_handler.py",
}
#: Every step whose task must retry an unconfirmed policy.
RETRYING_STEPS = ["analyze", "embed", "save"]


def _load(name: str, monkeypatch):
    status = types.ModuleType("appsync_status")
    status.update_status = MagicMock()
    status.job_was_deleted = MagicMock(return_value=False)
    monkeypatch.setitem(sys.modules, "appsync_status", status)
    files = {**STEPS, "save": "save_handler.py"}
    path = _find_repo_root() / "src/lambda/multi_doc_discovery" / files[name]
    spec = importlib.util.spec_from_file_location(f"mdd_{name}_handler", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(params=sorted(STEPS))
def step(request, monkeypatch):
    """The handler module of each step that loads the profile."""
    return _load(request.param, monkeypatch)


def _profile(require: object) -> dict:
    return {
        "model_routing": {"require_lambda_hook": require},
        "discovery": {"multi_document": {"analysis_model_id": "us.amazon.nova-pro"}},
    }


@pytest.mark.parametrize("require", [True, "true"])
def test_a_hook_only_profile_is_refused_before_the_agent_is_built(step, require):
    module = step
    reader = MagicMock()
    reader.return_value.get_merged_configuration.return_value = _profile(require)
    with (
        patch.object(module, "ConfigurationReader", reader),
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            module._get_multi_doc_config("hooked")
    assert str(excinfo.value) == refusal_message("multi_document_discovery")
    reader.return_value.get_merged_configuration.assert_called_once_with(
        version="hooked"
    )


@pytest.fixture
def real_state(monkeypatch):
    """Requested by a test that drives the shared hook-only check itself. With no
    configuration table name the active-profile check answers "not hook-only"
    without a read, so only the job profile's state is under test."""
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)


@pytest.fixture(autouse=True)
def _state_not_hook_only(request):
    """The shared check answers "not hook-only" unless a test drives it itself."""
    if "real_state" in request.fixturenames:
        yield
        return
    with (
        patch.object(
            hook_only, "job_profile_hook_only_state", return_value=HOOK_ONLY_OFF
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
    step, real_state
):
    """The fail-safe rule (#2765): with no state known for the profile, the
    step does not run and the error is the retryable one."""
    module = step
    manager = _unreadable_manager("mdd-unknown-table")
    reader = MagicMock()
    with (
        patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=manager,
        ),
        patch.object(module, "ConfigurationReader", reader),
    ):
        with pytest.raises(HookOnlyPolicyUnconfirmed):
            module._get_multi_doc_config("unreadable")
    reader.assert_not_called()


def test_an_unreadable_profile_known_not_hook_only_runs_on_defaults(
    step, monkeypatch, real_state
):
    """With the last known state "not hook-only", a failed read of the profile and
    of the configuration continues on the defaults, as on every other route."""
    module = step
    table = "mdd-known-off-table"
    monkeypatch.setitem(hook_only._profile_states, (table, "known"), HOOK_ONLY_OFF)
    reader = MagicMock()
    reader.return_value.get_merged_configuration.side_effect = RuntimeError("throttled")
    with (
        patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=_unreadable_manager(table),
        ),
        patch.object(module, "ConfigurationReader", reader),
    ):
        config = module._get_multi_doc_config("known")
    assert config == {}


def test_an_unreadable_profile_known_hook_only_is_refused(
    step, monkeypatch, real_state
):
    module = step
    table = "mdd-known-on-table"
    monkeypatch.setitem(hook_only._profile_states, (table, "known"), HOOK_ONLY_ON)
    with patch(
        "idp_common.config.configuration_manager.ConfigurationManager",
        return_value=_unreadable_manager(table),
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            module._get_multi_doc_config("known")
    assert not isinstance(excinfo.value, HookOnlyPolicyUnconfirmed)


def _task(asl: dict, name: str) -> dict:
    if name == "analyze":
        return asl["States"]["AnalyzeClusters"]["Iterator"]["States"][
            "AnalyzeSingleCluster"
        ]
    if name == "save":
        return asl["States"]["SaveResults"]
    return asl["States"]["GenerateEmbeddings"]


@pytest.mark.parametrize("name", RETRYING_STEPS)
def test_the_state_machine_retries_an_unconfirmed_policy_before_failing(name):
    """HookOnlyPolicyUnconfirmed is retryable, so each step's task retries it
    rather than sending the job straight to its failed state."""
    asl = json.loads(
        (
            _find_repo_root() / "src/lambda/multi_doc_discovery/statemachine.asl.json"
        ).read_text(encoding="utf-8")
    )
    task = _task(asl, name)
    retriers = [
        r
        for r in task.get("Retry", [])
        if "HookOnlyPolicyUnconfirmed" in r["ErrorEquals"]
    ]
    assert len(retriers) == 1, task.get("Retry")
    assert retriers[0].get("MaxAttempts", 3) >= 1, retriers[0]


def test_a_profile_that_is_not_hook_only_is_analysed_as_before(step):
    module = step
    reader = MagicMock()
    reader.return_value.get_merged_configuration.return_value = _profile(False)
    with patch.object(module, "ConfigurationReader", reader):
        config = module._get_multi_doc_config("plain")
    assert config == {"analysis_model_id": "us.amazon.nova-pro"}


@pytest.mark.parametrize(
    ("state", "flag"),
    [
        (hook_only.ACTIVE_PROFILE_UNKNOWN, "pointer_missing"),
        (hook_only.DEFAULT_PROFILE_MISSING, "default_missing"),
        (HOOK_ONLY_ON, None),
    ],
)
def test_every_state_other_than_off_refuses_with_its_own_message(step, state, flag):
    """No active-profile record and a missing default profile refuse too, as on
    the other routes, and each says why rather than "the profile is hook-only"."""
    module = step
    reader = MagicMock()
    with (
        patch.object(hook_only, "job_profile_hook_only_state", return_value=state),
        patch.object(module, "ConfigurationReader", reader),
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            module._get_multi_doc_config("job-profile")
    assert not isinstance(excinfo.value, HookOnlyPolicyUnconfirmed)
    if flag:
        assert getattr(excinfo.value, flag) is True
    else:
        assert "'job-profile'" in str(excinfo.value)
    reader.assert_not_called()


def test_an_unconfirmed_active_profile_is_raised_from_the_handler(step):
    """The active profile's refusal is raised here, outside analyze_cluster's
    ``except Exception``, so the state machine's retrier sees it."""
    module = step
    reader = MagicMock()
    with (
        patch.object(
            hook_only,
            "refuse_if_active_profile_is_hook_only",
            side_effect=HookOnlyPolicyUnconfirmed("multi_document_discovery"),
        ),
        patch.object(module, "ConfigurationReader", reader),
    ):
        with pytest.raises(HookOnlyPolicyUnconfirmed):
            module._get_multi_doc_config("job-profile")
    reader.assert_not_called()


def test_a_job_with_no_profile_checks_the_active_one(step, real_state):
    module = step
    with patch.object(
        hook_only, "active_profile_hook_only_state", return_value=HOOK_ONLY_ON
    ) as active:
        with pytest.raises(HookOnlyFeatureRefused):
            module._get_multi_doc_config(None)
    # The Lambda step passes no region, so the active profile is read in the
    # function's own region.
    active.assert_called_once_with(region=None)


# ---------------------------------------------------------------------------
# The embedding step's handler as a whole (#2777)
# ---------------------------------------------------------------------------


def _embed_event() -> dict:
    return {
        "jobId": "job-1",
        "bucket": "docs",
        "s3Keys": ["a.png", "b.png"],
        "configVersion": "job-profile",
    }


def test_the_embed_handler_refuses_before_any_status_update_or_model_call(
    monkeypatch,
):
    """A profile made hook-only mid-job stops the embedding step before it says
    it is embedding and before Bedrock or the hook is called."""
    module = _load("embed", monkeypatch)
    with (
        patch.object(
            hook_only, "job_profile_hook_only_state", return_value=HOOK_ONLY_ON
        ),
        patch.object(module, "update_status") as status,
        patch.object(module, "BedrockClient") as client,
        patch.object(module, "EmbeddingService") as service,
        patch.object(module, "ConfigurationReader") as reader,
    ):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            module.handler(_embed_event(), None)
    assert "'job-profile'" in str(excinfo.value)
    status.assert_not_called()
    client.assert_not_called()
    service.assert_not_called()
    reader.assert_not_called()


def test_the_embed_handler_embeds_for_a_profile_that_is_not_hook_only(monkeypatch):
    """The other direction: with the profile not hook-only the step embeds and
    stores the result, as before."""
    import numpy as np

    module = _load("embed", monkeypatch)
    result = MagicMock()
    result.embeddings = np.zeros((2, 3))
    result.valid_keys = ["a.png", "b.png"]
    result.failed_keys = []
    result.embedding_dim = 3
    reader = MagicMock()
    reader.return_value.get_merged_configuration.return_value = {
        "discovery": {"multi_document": {"embedding_model_id": "us.cohere.embed-v4:0"}}
    }
    with (
        patch.object(module, "update_status") as status,
        patch.object(module, "BedrockClient"),
        patch.object(module, "EmbeddingService") as service,
        patch.object(module, "ConfigurationReader", reader),
        patch.object(module.boto3, "client") as s3,
    ):
        service.return_value.embed_document_images.return_value = result
        out = module.handler(_embed_event(), None)
    service.assert_called_once()
    assert service.call_args.kwargs["model_id"] == "us.cohere.embed-v4:0"
    status.assert_called_once()
    s3.return_value.put_object.assert_called_once()
    assert out["numValid"] == 2 and out["embeddingDim"] == 3


# ---------------------------------------------------------------------------
# The save step's reflection call
# ---------------------------------------------------------------------------


def _save_event() -> dict:
    return {
        "jobId": "job-1",
        "bucket": "docs",
        "configVersion": "job-profile",
        "analyzeResults": [
            {
                "clusterId": 0,
                "classification": "Invoice",
                "jsonSchema": {"type": "object"},
                "documentCount": 2,
            }
        ],
    }


@pytest.mark.parametrize(
    "refusal",
    [
        HookOnlyFeatureRefused("multi_document_discovery"),
        HookOnlyPolicyUnconfirmed("multi_document_discovery"),
    ],
    ids=["hook_only", "unconfirmed"],
)
def test_the_save_step_refuses_before_reflecting_or_saving(monkeypatch, refusal):
    """A profile made hook-only after the last cluster analysis: the reflection
    call, which goes to Bedrock unless the profile names the hook, is not made,
    and nothing is written to the profile."""
    module = _load("save", monkeypatch)
    with (
        patch.object(
            hook_only, "refuse_if_job_profile_is_hook_only", side_effect=refusal
        ) as check,
        patch.object(module, "BedrockClient") as client,
        patch.object(module, "DiscoveryAgent") as agent,
        patch.object(module.boto3, "client") as s3,
    ):
        with pytest.raises(type(refusal)):
            module.handler(_save_event(), None)
    check.assert_called_once_with("multi_document_discovery", "job-profile")
    client.assert_not_called()
    agent.assert_not_called()
    s3.assert_not_called()


def test_the_save_step_reflects_for_a_profile_that_is_not_hook_only(monkeypatch):
    module = _load("save", monkeypatch)
    agent = MagicMock()
    agent.reflect.return_value = "report"
    event = _save_event()
    event.pop("configVersion")
    with (
        patch.object(module, "BedrockClient"),
        patch.object(module, "DiscoveryAgent", return_value=agent),
        patch.object(module.boto3, "client"),
    ):
        out = module.handler(event, None)
    agent.reflect.assert_called_once()
    assert out["reflectionReport"] == "report"
