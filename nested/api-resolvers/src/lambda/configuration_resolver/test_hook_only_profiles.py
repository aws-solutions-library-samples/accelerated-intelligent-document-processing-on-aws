# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
The ``updateConfiguration`` API refuses a hook-only profile that selects a model
call with no hook path (#2611), and ``getConfigVersions`` reports which profiles
are hook-only, so the web UI can turn off the features that cannot use a hook.

The handler runs against the real ``ConfigurationManager`` on moto, so what is
asserted is what is stored and what the web UI receives.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.lambda_hook_coverage import HOOKABLE_SETTINGS
from idp_common.config.models import IDPConfig

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

TABLE = "hook-only-resolver-config"
BUCKET = "hook-only-resolver-config-bucket"
PROFILE = "lending"
ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_hook_only_index",
        Path(__file__).with_name("index.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_hook_only_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _call(field, args, group="Admin"):
    return index.handler(
        {
            "info": {"fieldName": field},
            "arguments": args,
            "identity": {
                "claims": {"cognito:groups": [group], "email": "a@example.com"}
            },
        },
        None,
    )


def _save(delta, version=PROFILE):
    return _call(
        "updateConfiguration",
        {"versionName": version, "customConfig": json.dumps(delta)},
    )


def _hooked_delta() -> dict:
    delta: dict = {"model_routing": {"require_lambda_hook": True}}
    for path, setting in HOOKABLE_SETTINGS.items():
        for target, value in ((path, "LambdaHook"), (setting.hook_field, ARN)):
            node = delta
            parts = target.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
    return delta


@pytest.fixture
def stack(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    monkeypatch.delenv("HITL_TABLE_NAME", raising=False)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda email, sub="": None
        )
        monkeypatch.setattr(index, "_REVIEW_STORE", None)
        manager = ConfigurationManager()
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="shipped"), version="default"
        )
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="authored"), version=PROFILE
        )
        yield manager


def _versions():
    result = _call("getConfigVersions", {})
    assert result["success"] is True
    return {v["versionName"]: v for v in result["versions"]}


def test_turning_hook_only_on_over_bedrock_models_is_a_validation_error(stack):
    result = _save({"model_routing": {"require_lambda_hook": True}})

    assert result["success"] is False
    assert result["error"]["type"] == "ValidationError"
    message = result["error"]["message"]
    assert "model_routing.require_lambda_hook" in message
    for path in ("extraction.model", "summarization.model", "chat.model"):
        assert path in message
    stored = stack.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
    assert stored.model_routing.require_lambda_hook is False
    assert _versions()[PROFILE]["requireLambdaHook"] is False


def test_a_compliant_hook_only_profile_saves_and_is_listed(stack):
    result = _save(_hooked_delta())

    assert result["success"] is True, result
    versions = _versions()
    assert versions[PROFILE]["requireLambdaHook"] is True
    assert versions["default"]["requireLambdaHook"] is False


def test_with_the_setting_off_the_same_bedrock_profile_saves(stack):
    result = _save({"extraction": {"model": "us.anthropic.claude-sonnet-4-6"}})

    assert result["success"] is True, result
    assert _versions()[PROFILE]["requireLambdaHook"] is False


def _deep_merge(base, over):
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


@pytest.mark.parametrize("section", [None, {}])
def test_the_page_and_the_server_agree_on_a_profile_saved_before_the_setting(
    stack, section
):
    """A hook-only `default` does not make an older profile hook-only on the
    server, so the Configuration page (Default merged with Custom) must not show
    it as hook-only either."""
    assert _call(
        "updateConfiguration",
        {"versionName": "default", "customConfig": json.dumps(_hooked_delta())},
    )["success"]
    stack.save_configuration(
        CONFIG_TYPE_CONFIG, IDPConfig(notes="older"), version="older"
    )
    # Every write through the models now stores the section, so take it out of
    # the stored item to get the body a profile saved before it existed has.
    item = stack._read_item(CONFIG_TYPE_CONFIG, "older")
    assert item is not None and "model_routing" in item
    item.pop("model_routing")
    if section is not None:
        item["model_routing"] = section
    stack.table.put_item(Item=stack._compress_item(item))
    assert (
        "model_routing"
        not in (stack.get_raw_configuration(CONFIG_TYPE_CONFIG, "older") or {})
        or section is not None
    )

    page = _call("getConfigVersion", {"versionName": "older"})
    shown = _deep_merge(page["Default"], page["Custom"])
    server = stack.get_merged_configuration("older")

    assert page["Default"]["model_routing"]["require_lambda_hook"] is True
    assert shown["model_routing"]["require_lambda_hook"] is False
    assert server.model_routing.require_lambda_hook is False


def test_the_page_shows_a_profile_s_own_hook_only_setting(stack):
    assert _save(_hooked_delta())["success"]
    page = _call("getConfigVersion", {"versionName": PROFILE})
    assert page["Custom"]["model_routing"]["require_lambda_hook"] is True


def _make_default_hook_only():
    assert _call(
        "updateConfiguration",
        {"versionName": "default", "customConfig": json.dumps(_hooked_delta())},
    )["success"]


def _store_empty_record(manager, version):
    """A head with metadata only: the shape an activation of a name that was never
    saved leaves, and the one the batch review found."""
    manager.table.put_item(
        Item={"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}", "IsActive": False}
    )


def _server_state(manager, version):
    from idp_common.config import hook_only

    manager._write_active_pointer(version)
    hook_only.reset_cache()
    try:
        return hook_only.active_profile_hook_only_state()
    finally:
        hook_only.reset_cache()


@pytest.mark.parametrize("shape", ["no record", "empty record"])
def test_a_profile_with_nothing_stored_fails_closed_on_the_page_and_the_server(
    stack, shape
):
    """Nothing stored means nothing of its own: the page shows `default`'s
    hook-only setting, the per-request check reads the same, and a save from the
    page keeps it, checked. Never the reverse, which would let a profile created
    under a hook-only `default` call Bedrock directly."""
    from idp_common.config import hook_only

    _make_default_hook_only()
    if shape == "empty record":
        _store_empty_record(stack, "unsaved")

    page = _call("getConfigVersion", {"versionName": "unsaved"})
    shown = _deep_merge(page["Default"], page["Custom"])

    assert shown["model_routing"]["require_lambda_hook"] is True
    assert _server_state(stack, "unsaved") == hook_only.HOOK_ONLY_ON
    if shape == "empty record":
        # The profile list (the web UI's feature gating) agrees too.
        assert _versions()["unsaved"]["requireLambdaHook"] is True

    # The page's save of an unrelated field: still hook-only, and checked.
    assert _save({"notes": "first save"}, version="unsaved")["success"]
    stored = stack.get_configuration(CONFIG_TYPE_CONFIG, "unsaved")
    assert stored.model_routing.require_lambda_hook is True
    assert _versions()["unsaved"]["requireLambdaHook"] is True


@pytest.mark.parametrize("shape", ["no record", "empty record"])
def test_with_default_not_hook_only_nothing_stored_changes_nothing(stack, shape):
    from idp_common.config import hook_only

    if shape == "empty record":
        _store_empty_record(stack, "unsaved")
    page = _call("getConfigVersion", {"versionName": "unsaved"})
    shown = _deep_merge(page["Default"], page["Custom"])

    assert shown["model_routing"]["require_lambda_hook"] is False
    assert _server_state(stack, "unsaved") == hook_only.HOOK_ONLY_OFF


def test_an_explicit_false_stays_unrestricted_under_a_hook_only_default(stack):
    from idp_common.config import hook_only

    _make_default_hook_only()
    assert _save({"model_routing": {"require_lambda_hook": False}}, version=PROFILE)[
        "success"
    ]
    page = _call("getConfigVersion", {"versionName": PROFILE})
    assert (
        _deep_merge(page["Default"], page["Custom"])["model_routing"][
            "require_lambda_hook"
        ]
        is False
    )
    assert _server_state(stack, PROFILE) == hook_only.HOOK_ONLY_OFF
