# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
A save that names a function the pipeline cannot invoke is refused, and the
editor's schema marks the Admin-only settings.

The LambdaHook and decision-model functions must be named with the ``GENAIIDP-``
prefix (``idp_common.config.hook_function_names``); a save that sets or changes
one to any other name is refused with a message naming the setting, for an Admin
as for an Author, and a Save as Profile is refused while the profile it creates
names such a function, even one copied unchanged with ``copyOf``. ``getConfigVersion`` returns the editor's schema with
``adminOnly`` on each Admin-only setting (``idp_common.config.admin_settings``).
The handler runs against the real ``ConfigurationManager`` on moto.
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
from idp_common.config.constants import CONFIG_TYPE_CONFIG, CONFIG_TYPE_SCHEMA
from idp_common.config.models import IDPConfig, SchemaConfig

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

TABLE = "hook-function-names-config"
BUCKET = "hook-function-names-config-bucket"
PROFILE = "lending"
GOOD = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-summarize"
BAD = "arn:aws:lambda:us-east-1:123456789012:function:other-summarize"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_hook_function_names_index",
        Path(__file__).with_name("index.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_hook_function_names_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _event(field, args, group):
    return {
        "info": {"fieldName": field},
        "arguments": args,
        "identity": {
            "claims": {"cognito:groups": [group], "email": "someone@example.com"}
        },
    }


def _save(delta, group="Admin", version=PROFILE):
    return index.handler(
        _event(
            "updateConfiguration",
            {"versionName": version, "customConfig": json.dumps(delta)},
            group,
        ),
        None,
    )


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
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        yield manager


def _stored(manager):
    return manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)


class TestFunctionNamesAreCheckedOnSave:
    @pytest.mark.parametrize(
        "delta,path",
        [
            (
                {"summarization": {"model_lambda_hook_arn": BAD}},
                "summarization.model_lambda_hook_arn",
            ),
            (
                {"summarization": {"model_lambda_hook_arn": "other-summarize:PROD"}},
                "summarization.model_lambda_hook_arn",
            ),
            (
                {"extraction": {"confidence": {"decision_model": {"endpoint": BAD}}}},
                "extraction.confidence.decision_model.endpoint",
            ),
        ],
        ids=["hook arn", "bare hook name with alias", "decision model function"],
    )
    def test_an_admin_save_naming_another_function_is_refused(self, stack, delta, path):
        result = _save(delta, "Admin")

        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"
        message = result["error"]["message"]
        assert path in message
        assert "GENAIIDP-" in message
        assert _stored(stack).model_dump(mode="json") == IDPConfig().model_dump(
            mode="json"
        )

    def test_a_genaiidp_function_is_accepted(self, stack):
        result = _save({"summarization": {"model_lambda_hook_arn": GOOD}}, "Admin")

        assert result["success"] is True
        assert _stored(stack).summarization.model_lambda_hook_arn == GOOD

    def test_a_stored_name_does_not_block_an_unrelated_save(self, stack):
        """A value saved before the rule existed is left to the call-time check."""
        stored = IDPConfig()
        stored.summarization.model_lambda_hook_arn = BAD
        stack.save_configuration(CONFIG_TYPE_CONFIG, stored, version=PROFILE)

        result = _save({"notes": "unrelated"}, "Author")

        assert result["success"] is True
        assert _stored(stack).notes == "unrelated"

    def test_save_as_default_refuses_a_stored_name_it_would_spread(self, stack):
        """Save as Default compares with the stored default, so the value is new there."""
        stored = IDPConfig()
        stored.summarization.model_lambda_hook_arn = BAD
        stack.save_configuration(CONFIG_TYPE_CONFIG, stored, version=PROFILE)

        # The editor sends the profile's whole configuration to become the default.
        promoted = stored.model_dump(mode="json")
        promoted["saveAsDefault"] = True
        result = _save(promoted, "Admin")

        assert result["success"] is False
        assert "summarization.model_lambda_hook_arn" in result["error"]["message"]
        default = stack.get_configuration(CONFIG_TYPE_CONFIG, "default")
        assert default.summarization.model_lambda_hook_arn != BAD

    def test_save_as_profile_without_a_source_compares_with_default(self, stack):
        """With no copyOf the copy is compared with default, so the value is new there."""
        stored = IDPConfig()
        stored.summarization.model_lambda_hook_arn = BAD
        copied = stored.model_dump(mode="json")
        copied["saveAsVersion"] = True

        result = _save(copied, "Admin", version="copied")

        assert result["success"] is False
        assert "summarization.model_lambda_hook_arn" in result["error"]["message"]
        assert stack.get_configuration(CONFIG_TYPE_CONFIG, "copied") is None

    @pytest.mark.parametrize("group", ["Admin", "Author"])
    def test_save_as_profile_refuses_a_stored_name_it_copies_unchanged(
        self, stack, group
    ):
        """A new profile is checked in full, so a copied value cannot spread."""
        stored = IDPConfig()
        stored.summarization.model_lambda_hook_arn = BAD
        stack.save_configuration(CONFIG_TYPE_CONFIG, stored, version=PROFILE)
        # The editor's Save as Profile sends the whole configuration and copyOf.
        copied = stored.model_dump(mode="json")
        copied["saveAsVersion"] = True
        copied["copyOf"] = PROFILE

        result = _save(copied, group, version="copied")

        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"
        message = result["error"]["message"]
        assert "summarization.model_lambda_hook_arn" in message
        assert "copied unchanged" in message
        assert stack.get_configuration(CONFIG_TYPE_CONFIG, "copied") is None

    def test_save_as_profile_of_a_valid_copy_is_accepted(self, stack):
        stored = IDPConfig()
        stored.summarization.model_lambda_hook_arn = GOOD
        stack.save_configuration(CONFIG_TYPE_CONFIG, stored, version=PROFILE)
        copied = stored.model_dump(mode="json")
        copied["saveAsVersion"] = True
        copied["copyOf"] = PROFILE

        result = _save(copied, "Author", version="copied")

        assert result["success"] is True, result
        copy = stack.get_configuration(CONFIG_TYPE_CONFIG, "copied")
        assert copy.summarization.model_lambda_hook_arn == GOOD

    def test_a_restore_of_a_revision_holding_another_function_is_allowed(self, stack):
        """A restore is a way out of a bad profile, so it is not held to the rule."""
        stored = IDPConfig()
        stored.summarization.model_lambda_hook_arn = BAD
        stack.save_configuration(CONFIG_TYPE_CONFIG, stored, version=PROFILE)
        bad_revision = stack.resolve_published_revision(PROFILE)
        stack.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)

        result = index.handler(
            _event(
                "restoreConfigProfileRevision",
                {"profileName": PROFILE, "revision": int(bad_revision)},
                "Admin",
            ),
            None,
        )

        assert result["success"] is True, result
        assert _stored(stack).summarization.model_lambda_hook_arn == BAD

    def test_a_reset_to_default_holding_another_function_is_allowed(self, stack):
        """Reset to default is the escape from a bad profile."""
        default = IDPConfig()
        default.summarization.model_lambda_hook_arn = BAD
        stack.save_configuration(CONFIG_TYPE_CONFIG, default, version="default")
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="mine"), version=PROFILE
        )

        result = _save({"resetToDefault": True}, "Admin")

        assert result["success"] is True, result


class TestTheEditorSchemaMarksAdminOnlySettings:
    def test_get_config_version_marks_them(self, stack):
        stack.save_configuration(
            CONFIG_TYPE_SCHEMA,
            SchemaConfig(
                properties={
                    "hitl": {"type": "object", "properties": {"enabled": {}}},
                    "summarization": {
                        "type": "object",
                        "properties": {
                            "model": {"type": "string"},
                            "model_lambda_hook_arn": {"type": "string"},
                        },
                    },
                    "notes": {"type": "string", "adminOnly": True},
                }
            ),
        )

        result = index.handler(
            _event("getConfigVersion", {"versionName": PROFILE}, "Author"), None
        )

        properties = result["Schema"]["properties"]
        assert properties["hitl"]["adminOnly"] is True
        summarization = properties["summarization"]["properties"]
        assert summarization["model_lambda_hook_arn"]["adminOnly"] is True
        assert "adminOnly" not in summarization["model"]
        assert "adminOnly" not in properties["notes"]
