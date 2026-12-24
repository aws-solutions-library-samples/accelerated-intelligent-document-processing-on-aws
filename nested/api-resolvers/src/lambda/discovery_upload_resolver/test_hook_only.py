# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""startMultiDocDiscovery is refused for a hook-only profile (#2611).

Multi-document discovery's analysis agent and embeddings call Bedrock directly,
so it cannot run while the active profile is hook-only, nor save into a profile
that is. The real ``idp_common.config.hook_only`` rule decides; the active
profile's reading and the target profile's read are what is replaced. A refusal
must clear, record and start nothing, and must be a plain ``ValueError``, because
the dispatcher maps a resolver error to a status by class name and only that name
is a 400.
"""

import importlib
import sys
from pathlib import Path
from unittest import mock

import pytest

pytestmark = pytest.mark.unit

DISCOVERY_BUCKET = "discovery-bucket"
_OWN_SUB = "11111111-2222-3333-4444-555555555555"

sys.path.insert(0, str(Path(__file__).resolve().parent))

from idp_common.config import hook_only  # noqa: E402
from idp_common.config.configuration_manager import (  # noqa: E402
    ConfigurationManager,
)


def _event(arguments):
    return {
        "info": {"fieldName": "startMultiDocDiscovery"},
        "arguments": arguments,
        "identity": {
            "claims": {
                "cognito:groups": ["Author"],
                "email": "author@example.com",
                "sub": "11111111-2222-3333-4444-555555555555",
            }
        },
    }


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_BUCKET", DISCOVERY_BUCKET)
    monkeypatch.setenv("DISCOVERY_TRACKING_TABLE", "tracking")
    monkeypatch.setenv(
        "MULTI_DOC_DISCOVERY_STATE_MACHINE_ARN",
        "arn:aws:states:us-east-1:123456789012:stateMachine:multi-doc",
    )
    import index as module

    importlib.reload(module)
    monkeypatch.setattr(
        module, "_profile_write_refusal", lambda version, creator_scope=None: None
    )
    monkeypatch.setattr(module, "_active_version", lambda: "production")
    monkeypatch.setattr(module, "resolve_allowed_config_versions", lambda *a, **k: None)
    sfn = mock.MagicMock()
    sfn.start_execution.return_value = {"executionArn": "arn:x"}
    monkeypatch.setattr(module, "sfn_client", sfn)
    monkeypatch.setattr(module, "dynamodb", mock.MagicMock())
    clear = mock.MagicMock()
    monkeypatch.setattr(module, "_clear_version_schema", clear)
    monkeypatch.setattr(module, "_assert_replace_allowed", lambda version: None)

    hook_only.reset_cache()
    # Profile bodies as stored, by name; `default` is not hook-only unless a test
    # makes it so. A name with no entry has no record.
    state = {
        "active": False,
        "target": {"default": {"model_routing": {"require_lambda_hook": False}}},
    }
    monkeypatch.setattr(
        hook_only,
        "active_profile_requires_lambda_hook",
        lambda config_table_name=None: state["active"],
    )
    # The target profile's merged configuration, read for real by the resolver.
    monkeypatch.setattr(ConfigurationManager, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(
        ConfigurationManager,
        "get_merged_configuration",
        lambda self, version, revision=None: state["target"].get(version),
    )
    monkeypatch.setattr(
        ConfigurationManager,
        "get_raw_configuration",
        lambda self, config_type, version: state["target"].get(version),
    )

    def start(version="mine"):
        return module.handler(
            _event(
                {
                    "configVersion": version,
                    "s3Bucket": DISCOVERY_BUCKET,
                    "s3Prefix": f"discovery-uploads/{_OWN_SUB}/batch/",
                    "saveMode": "replace",
                }
            ),
            None,
        )

    state.update(module=module, sfn=sfn, clear=clear, start=start)
    yield state
    hook_only.reset_cache()


def _nothing_happened(world):
    world["sfn"].start_execution.assert_not_called()
    world["clear"].assert_not_called()
    world["module"].dynamodb.Table.return_value.put_item.assert_not_called()


def test_a_hook_only_active_profile_refuses_the_start_as_a_400(world):
    world["active"] = True
    with pytest.raises(ValueError) as refused:
        world["start"]()
    assert type(refused.value) is ValueError
    assert str(refused.value) == hook_only.refusal_message("multi_document_discovery")
    _nothing_happened(world)


def test_a_hook_only_target_profile_refuses_the_start_as_a_400(world):
    world["target"]["mine"] = {"model_routing": {"require_lambda_hook": True}}
    with pytest.raises(ValueError) as refused:
        world["start"]("mine")
    assert type(refused.value) is ValueError
    assert "'mine'" in str(refused.value)
    assert "model_routing.require_lambda_hook: true" in str(refused.value)
    _nothing_happened(world)


def test_with_neither_profile_hook_only_the_pipeline_starts(world):
    world["target"]["mine"] = {"model_routing": {"require_lambda_hook": False}}
    result = world["start"]("mine")
    assert result["status"] == "QUEUED"
    world["sfn"].start_execution.assert_called_once()
    world["clear"].assert_called_once()


def _unreadable(self, version, revision=None):
    raise RuntimeError("throttled")


def test_an_unreadable_target_profile_with_no_known_state_is_a_retryable_refusal(
    world, monkeypatch
):
    """#2765: the target cannot be read and nothing is known of it, so the start
    is refused under the name the dispatcher maps to 503, saying to retry."""
    world["target"]["mine"] = {"model_routing": {"require_lambda_hook": False}}
    monkeypatch.setattr(ConfigurationManager, "get_merged_configuration", _unreadable)
    with pytest.raises(hook_only.HookOnlyPolicyUnconfirmed) as refused:
        world["start"]("mine")
    assert type(refused.value).__name__ == "HookOnlyPolicyUnconfirmed"
    assert "could not confirm the model-routing policy" in str(refused.value)
    _nothing_happened(world)


@pytest.mark.parametrize("hooked", [False, True])
def test_an_unreadable_target_profile_uses_its_last_known_state(
    world, monkeypatch, hooked
):
    world["target"]["mine"] = {"model_routing": {"require_lambda_hook": hooked}}
    module = world["module"]
    assert module._target_profile_hook_only_state("mine") == (
        hook_only.HOOK_ONLY_ON if hooked else hook_only.HOOK_ONLY_OFF
    )
    monkeypatch.setattr(ConfigurationManager, "get_merged_configuration", _unreadable)
    if hooked:
        with pytest.raises(ValueError) as refused:
            world["start"]("mine")
        assert type(refused.value) is ValueError
        assert "'mine'" in str(refused.value)
        _nothing_happened(world)
    else:
        assert world["start"]("mine")["status"] == "QUEUED"


def test_an_unconfirmed_active_profile_is_a_retryable_refusal(world, monkeypatch):
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "config-table")

    def throttled(self):
        raise RuntimeError("throttled")

    monkeypatch.setattr(ConfigurationManager, "active_version_from_pointer", throttled)
    hook_only.reset_cache()
    with pytest.raises(hook_only.HookOnlyPolicyUnconfirmed):
        world["start"]("mine")
    _nothing_happened(world)


@pytest.mark.parametrize("stored", [None, {}, {"config_format_version": "0.10"}])
def test_a_target_with_nothing_stored_follows_a_hook_only_default(world, stored):
    """The reviewer's case: a hook-only `default`, an unrestricted active
    profile, and a target profile with no record or an empty one. The target is
    `default` in every respect, so the start is refused, as the Configuration
    page shows it."""
    world["target"]["default"] = {"model_routing": {"require_lambda_hook": True}}
    if stored is not None:
        world["target"]["new"] = stored
    with pytest.raises(ValueError) as refused:
        world["start"]("new")
    assert type(refused.value) is ValueError
    assert "'new'" in str(refused.value)
    _nothing_happened(world)


def test_a_target_with_nothing_stored_starts_under_an_ordinary_default(world):
    result = world["start"]("new")
    assert result["status"] == "QUEUED"


def test_a_refused_replace_mode_clear_is_a_400_with_its_message(monkeypatch):
    """The clear's save can be refused (a hook-only profile that already breaks
    the check). The dispatcher maps a resolver error by class name, so the
    refusal must leave as a plain ValueError (400, message kept), not as
    ConfigurationValidationError (a generic 500)."""
    from idp_common.config.configuration_manager import ConfigurationValidationError

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    import index as module

    importlib.reload(module)
    refusal = "Configuration profile 'mine' was not saved: This profile is hook-only"
    monkeypatch.setattr(ConfigurationManager, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(
        ConfigurationManager, "read_profile_token", lambda self, v: None
    )
    monkeypatch.setattr(
        ConfigurationManager,
        "get_raw_configuration",
        lambda self, config_type, version: {"classes": [{"$id": "Invoice"}]},
    )

    def refuse(self, *args, **kwargs):
        raise ConfigurationValidationError(refusal)

    monkeypatch.setattr(ConfigurationManager, "save_raw_configuration", refuse)

    with pytest.raises(ValueError) as refused:
        module._clear_version_schema("mine", "classes")
    assert type(refused.value) is ValueError
    assert str(refused.value) == refusal


# ---------------------------------------------------------------------------
# LambdaHook as the analysis model (#2778), with the profile not hook-only
# ---------------------------------------------------------------------------


def _multi_doc(analysis, embedding="us.cohere.embed-v4:0"):
    return {
        "model_routing": {"require_lambda_hook": False},
        "discovery": {
            "multi_document": {
                "analysis_model_id": analysis,
                "embedding_model_id": embedding,
            }
        },
    }


def test_lambdahook_as_the_analysis_model_refuses_the_start_as_a_400(world):
    from idp_common.config.lambda_hook_coverage import MULTI_DOC_ANALYSIS_HOOK_MESSAGE

    world["target"]["mine"] = _multi_doc("LambdaHook")
    with pytest.raises(ValueError) as refused:
        world["start"]("mine")
    assert type(refused.value) is ValueError
    assert "'mine'" in str(refused.value)
    assert MULTI_DOC_ANALYSIS_HOOK_MESSAGE in str(refused.value)
    _nothing_happened(world)


@pytest.mark.parametrize("embedding", ["us.cohere.embed-v4:0", "LambdaHook"])
def test_a_bedrock_analysis_model_starts_whatever_the_embedding_model(world, embedding):
    world["target"]["mine"] = _multi_doc("us.amazon.nova-pro-v1:0", embedding)
    result = world["start"]("mine")
    assert result["status"] == "QUEUED"
    world["sfn"].start_execution.assert_called_once()


def test_an_unreadable_profile_does_not_block_the_analysis_model_check(
    world, monkeypatch
):
    """Not a policy check: when the profile cannot be read for it, the job starts
    as before (the hook-only check, which is one, is replaced here)."""
    monkeypatch.setattr(
        world["module"], "_refuse_multi_doc_if_hook_only", lambda v: None
    )
    monkeypatch.setattr(ConfigurationManager, "get_merged_configuration", _unreadable)
    result = world["start"]("mine")
    assert result["status"] == "QUEUED"
