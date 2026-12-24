# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Only an Admin can change a profile's Admin-only settings.

Beside the routing rules (``test_routing_guard.py``), the human-review gate, the
malware-scan policy, the hook-only model policy, the preprocessing and
postprocessing hooks, value protection, every step's ``postHook`` list and every
function or endpoint a step invokes are Admin-only
(``idp_common.config.admin_settings``). An Author can still save every other
setting. The handler runs against the real ``ConfigurationManager`` on moto, so
what is asserted is what is stored.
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
from idp_common.config.models import IDPConfig

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

TABLE = "admin-settings-guard-config"
BUCKET = "admin-settings-guard-config-bucket"
PROFILE = "lending"
HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-preprocess"
OTHER_HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-other"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_admin_settings_guard_index",
        Path(__file__).with_name("index.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_admin_settings_guard_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _event(field, args, group, email="someone@example.com"):
    return {
        "info": {"fieldName": field},
        "arguments": args,
        "identity": {"claims": {"cognito:groups": [group], "email": email}},
    }


def _save(delta, group, version=PROFILE):
    return index.handler(
        _event(
            "updateConfiguration",
            {"versionName": version, "customConfig": json.dumps(delta)},
            group,
        ),
        None,
    )


def _with_hook(arn=HOOK):
    return IDPConfig(
        preprocessing={
            "enabled": True,
            "arn": arn,
            "onError": "fail",
            "featureId": "admin-registered",
        }
    )


@pytest.fixture
def stack(monkeypatch):
    """A configuration table and bucket, with no review table."""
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
        manager.save_configuration(CONFIG_TYPE_CONFIG, _with_hook(), version=PROFILE)
        yield manager


def _stored(manager, version=PROFILE):
    return manager.get_configuration(CONFIG_TYPE_CONFIG, version)


REFUSED_AUTHOR_DELTAS = {
    "preprocessing hook target": (
        {"preprocessing": {"arn": OTHER_HOOK}},
        "preprocessing",
    ),
    "preprocessing hook switched off": (
        {"preprocessing": {"enabled": False}},
        "preprocessing",
    ),
    "postprocessing hook": (
        {"postprocessing": {"enabled": True, "arn": OTHER_HOOK}},
        "postprocessing",
    ),
    "a step's post-step hooks": (
        {"extraction": {"postHook": [{"featureId": "x", "arn": OTHER_HOOK}]}},
        "extraction.postHook",
    ),
    "the human-review gate": ({"hitl": {"enabled": True}}, "hitl"),
    "the malware-scan policy": (
        {"malware_scanning": {"on_unscannable": "allow"}},
        "malware_scanning",
    ),
    "value protection": (
        {"value_protection": {"enabled": True, "arn": OTHER_HOOK}},
        "value_protection",
    ),
    "a LambdaHook model function": (
        {"summarization": {"model_lambda_hook_arn": OTHER_HOOK}},
        "summarization.model_lambda_hook_arn",
    ),
    "a decision-model endpoint": (
        {"extraction": {"confidence": {"decision_model": {"endpoint": OTHER_HOOK}}}},
        "extraction.confidence.decision_model.endpoint",
    ),
}


class TestAnAuthorCannotChangeAdminOnlySettings:
    @pytest.mark.parametrize(
        "delta,path",
        list(REFUSED_AUTHOR_DELTAS.values()),
        ids=list(REFUSED_AUTHOR_DELTAS),
    )
    def test_a_save_that_changes_one_is_refused_and_names_it(self, stack, delta, path):
        before = _stored(stack).model_dump(mode="json")

        with pytest.raises(PermissionError, match="only Admins can change") as raised:
            _save(delta, "Author")

        assert path in str(raised.value)
        assert _stored(stack).model_dump(mode="json") == before

    def test_the_refusal_is_logged_as_a_denial_without_a_trace(self, stack, caplog):
        with caplog.at_level("WARNING"), pytest.raises(PermissionError):
            _save({"preprocessing": {"arn": OTHER_HOOK}}, "Author")

        (record,) = [
            r for r in caplog.records if "Admin-only settings" in r.getMessage()
        ]
        assert record.levelname == "WARNING"
        assert "Rejecting" in record.getMessage()
        assert record.exc_info is None

    def test_a_refusal_with_routing_also_names_the_other_settings(self, stack):
        with pytest.raises(PermissionError) as raised:
            _save(
                {
                    "routing": {"max_consecutive_placements": 7},
                    "hitl": {"enabled": True},
                },
                "Author",
            )

        assert "only Admins can change routing rules" in str(raised.value)
        assert "hitl" in str(raised.value)

    def test_a_new_profile_cannot_register_a_hook(self, stack):
        with pytest.raises(PermissionError, match="preprocessing"):
            _save(
                {
                    "preprocessing": {"enabled": True, "arn": OTHER_HOOK},
                    "saveAsVersion": True,
                },
                "Author",
                version="authored",
            )

        assert stack.get_configuration(CONFIG_TYPE_CONFIG, "authored") is None

    def test_a_copy_that_changes_the_copied_hook_is_refused(self, stack):
        with pytest.raises(PermissionError, match="preprocessing"):
            _save(
                {
                    "preprocessing": {"enabled": True, "arn": OTHER_HOOK},
                    "saveAsVersion": True,
                    "copyOf": PROFILE,
                },
                "Author",
                version="authored",
            )

    def test_a_restore_of_a_revision_with_another_hook_is_refused(self, stack):
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, _with_hook(OTHER_HOOK), version=PROFILE
        )
        other = stack.resolve_published_revision(PROFILE)
        stack.save_configuration(CONFIG_TYPE_CONFIG, _with_hook(), version=PROFILE)

        with pytest.raises(PermissionError, match="preprocessing"):
            index.handler(
                _event(
                    "restoreConfigProfileRevision",
                    {"profileName": PROFILE, "revision": int(other)},
                    "Author",
                ),
                None,
            )

        assert _stored(stack).preprocessing.arn == HOOK

    def test_a_reset_to_default_that_would_drop_the_hook_is_refused(self, stack):
        with pytest.raises(PermissionError, match="preprocessing"):
            _save({"resetToDefault": True}, "Author")

        assert _stored(stack).preprocessing.arn == HOOK


class TestAnAuthorCanChangeTheRest:
    def test_a_save_of_other_settings_keeps_the_admins_hook(self, stack):
        result = _save(
            {"notes": "edited by an author", "summarization": {"enabled": False}},
            "Author",
        )

        assert result["success"] is True
        stored = _stored(stack)
        assert stored.notes == "edited by an author"
        assert stored.preprocessing.arn == HOOK

    def test_a_save_that_sends_the_stored_hook_back_unchanged_passes(self, stack):
        stored = _stored(stack).preprocessing.model_dump(mode="json")

        result = _save({"preprocessing": stored, "notes": "same hook"}, "Author")

        assert result["success"] is True

    def test_a_copy_keeps_the_hook_it_copied(self, stack):
        copied = _stored(stack).model_dump(mode="json")
        copied.update({"saveAsVersion": True, "copyOf": PROFILE})

        result = _save(copied, "Author", version="authored")

        assert result["success"] is True
        assert _stored(stack, "authored").preprocessing.arn == HOOK

    def test_a_class_attribute_named_like_a_function_field_is_not_admin_only(
        self, stack
    ):
        """Class schemas are user-named, so their keys are never read as settings."""
        classes = [
            {
                "$id": "Invoice",
                "x-aws-idp-document-type": "Invoice",
                "type": "object",
                "properties": {
                    "arn": {"type": "string"},
                    "endpoint": {"type": "string"},
                    "account_arn": {"type": "string"},
                },
            }
        ]

        result = _save({"classes": classes}, "Author")

        assert result["success"] is True


class TestAnAdminCanChangeThem:
    @pytest.mark.parametrize(
        "delta,path",
        list(REFUSED_AUTHOR_DELTAS.values()),
        ids=list(REFUSED_AUTHOR_DELTAS),
    )
    def test_a_save_that_changes_one_passes(self, stack, delta, path):
        result = _save(delta, "Admin")

        assert result["success"] is True
