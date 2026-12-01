# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Which profiles a caller who is not an Admin may write, and how a save that
overlaps another one is resolved.

Writing ``default``, a stack-managed profile or a profile that does not exist yet
is Admin-only, whichever operation writes it: Save as Default and Save as Profile
are refused to an Author by their flags, and an unflagged save or a restore
reaches the same state, so the rule is decided from the stored profile. A save
that overlaps another is applied to the configuration it actually replaces, so
the routing guard judges that configuration and the other save is kept. A
revision a configuration prefix mapping pins cannot be deleted.

The handler runs against the real ``ConfigurationManager`` on moto, so what is
asserted is what is stored.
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
from idp_common.config.routing_models import RoutingConfig

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

TABLE = "profile-write-rules-config"
BUCKET = "profile-write-rules-config-bucket"
PROFILE = "lending"
MANAGED = "stack-preset"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_profile_write_rules_index",
        Path(__file__).with_name("index.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_profile_write_rules_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _routing(queue="approvals"):
    return {
        "tables": [
            {
                "rules": [
                    {
                        "id": "everything",
                        "conditions": [],
                        "actions": [{"type": "review_queue", "queue": queue}],
                    }
                ]
            }
        ]
    }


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


def _restore(profile, revision, group):
    return index.handler(
        _event(
            "restoreConfigProfileRevision",
            {"profileName": profile, "revision": int(revision)},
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
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="shipped"), version="default"
        )
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="authored"), version=PROFILE
        )
        manager.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(notes="preset", managed=True),
            version=MANAGED,
        )
        yield manager


def _notes(manager, version):
    cfg = manager.get_configuration(CONFIG_TYPE_CONFIG, version)
    return cfg.notes if cfg else None


class TestProfilesOnlyAnAdminWrites:
    @pytest.mark.parametrize(
        "version, stored",
        [("default", "shipped"), (MANAGED, "preset")],
    )
    def test_an_author_save_to_it_is_refused(self, stack, version, stored):
        with pytest.raises(PermissionError, match="Admin only"):
            _save({"notes": "changed by an author"}, "Author", version=version)

        assert _notes(stack, version) == stored

    def test_an_author_reset_to_default_of_a_managed_profile_is_refused(self, stack):
        with pytest.raises(PermissionError, match="Admin only"):
            _save({"resetToDefault": True}, "Author", version=MANAGED)

        assert _notes(stack, MANAGED) == "preset"

    def test_an_author_save_cannot_create_a_profile(self, stack):
        with pytest.raises(PermissionError, match="only an Admin can create"):
            _save({"notes": "new"}, "Author", version="brand-new")

        assert stack.get_configuration(CONFIG_TYPE_CONFIG, "brand-new") is None

    def test_an_author_restore_on_a_managed_profile_is_refused(self, stack):
        first = stack.resolve_published_revision(MANAGED)
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="preset v2"), version=MANAGED
        )

        with pytest.raises(PermissionError, match="Admin only"):
            _restore(MANAGED, first, "Author")

        assert _notes(stack, MANAGED) == "preset v2"

    def test_the_refusal_is_logged_as_a_denial_without_a_trace(self, stack, caplog):
        with caplog.at_level("WARNING"), pytest.raises(PermissionError):
            _save({"notes": "x"}, "Author", version="default")

        (record,) = [r for r in caplog.records if "Rejecting a write" in r.getMessage()]
        assert record.levelname == "WARNING"
        assert record.exc_info is None

    def test_an_author_still_saves_and_restores_an_ordinary_profile(self, stack):
        first = stack.resolve_published_revision(PROFILE)
        assert _save({"notes": "edited"}, "Author")["success"] is True
        assert _notes(stack, PROFILE) == "edited"

        result = _restore(PROFILE, first, "Author")
        assert result["success"] is True
        assert _notes(stack, PROFILE) == "authored"

    @pytest.mark.parametrize("version", ["default", MANAGED, "admin-new"])
    def test_an_admin_save_is_unchanged(self, stack, version):
        assert (
            _save({"notes": "by an admin"}, "Admin", version=version)["success"] is True
        )
        assert _notes(stack, version) == "by an admin"


class TestOverlappingSaves:
    def test_an_admin_routing_change_survives_an_overlapping_author_save(
        self, stack, monkeypatch
    ):
        """The Author's save read the profile before the Admin's save landed.

        Written back unconditionally, it would re-publish the routing it read:
        the routing guard compared that stale copy with itself and passed.
        """
        original = ConfigurationManager._get_full_config_for_version
        state = {"interleaved": False}

        def read_then_let_the_admin_save(self, version):
            config = original(self, version)
            if not state["interleaved"]:
                state["interleaved"] = True
                assert _save({"routing": _routing()}, "Admin")["success"] is True
            return config

        monkeypatch.setattr(
            ConfigurationManager,
            "_get_full_config_for_version",
            read_then_let_the_admin_save,
        )

        result = _save({"notes": "edited by an author"}, "Author")

        assert result["success"] is True
        stored = stack.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert stored.routing == RoutingConfig.model_validate(_routing())
        assert stored.notes == "edited by an author"
        numbers = [r["revision"] for r in stack.list_revisions(PROFILE)]
        assert len(numbers) == len(set(numbers))

    def test_a_restore_returns_the_revision_it_cut(self, stack):
        first = stack.resolve_published_revision(PROFILE)
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
        )

        result = _restore(PROFILE, first, "Author")

        assert result["success"] is True
        assert result["revision"] == stack.resolve_published_revision(PROFILE)


class TestDeletingAPinnedRevision:
    def _pin(self, revision, prefix="acme/"):
        result = index.handler(
            _event(
                "putConfigPrefixMapping",
                {
                    "prefix": prefix,
                    "configProfile": PROFILE,
                    "configRevision": int(revision),
                },
                "Admin",
            ),
            None,
        )
        assert result["success"] is True, result

    def _delete(self, revision):
        return index.handler(
            _event(
                "deleteConfigProfileRevision",
                {"profileName": PROFILE, "revision": int(revision)},
                "Admin",
            ),
            None,
        )

    def test_a_revision_a_mapping_pins_is_not_deleted(self, stack):
        pinned = stack.resolve_published_revision(PROFILE)
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="newer"), version=PROFILE
        )
        self._pin(pinned)

        result = self._delete(pinned)

        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"
        assert "acme/" in result["error"]["message"]
        assert stack.get_revision(PROFILE, int(pinned)) is not None

    def test_a_revision_no_mapping_pins_is_deleted(self, stack):
        old = stack.resolve_published_revision(PROFILE)
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="newer"), version=PROFILE
        )
        newer = stack.resolve_published_revision(PROFILE)
        stack.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="newest"), version=PROFILE
        )
        self._pin(newer)

        result = self._delete(old)

        assert result["success"] is True, result
        assert stack.get_revision(PROFILE, int(old)) is None
