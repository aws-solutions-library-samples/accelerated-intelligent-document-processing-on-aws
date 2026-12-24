# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Which profiles a caller who is not an Admin may write, and how a save that
overlaps another one is resolved.

Writing ``default`` or a stack-managed profile is Admin-only, whichever operation
writes it: Save as Default is refused to an Author by its flag, and an unflagged
save or a restore reaches the same state, so the rule is decided from the stored
profile. A profile that does not exist yet may be created by an Author within
their configuration scope (an unscoped Author any new name, a scoped Author a
name one of their pattern entries matches), by Save as Profile or by a save that
names it; a restore or a label never creates one (#2366). A save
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


def _label(profile, revision, group, label=None, notes=None):
    args = {"profileName": profile, "revision": int(revision)}
    if label is not None:
        args["label"] = label
    if notes is not None:
        args["notes"] = notes
    return index.handler(_event("labelConfigProfileRevision", args, group), None)


def _entry(manager, profile, revision):
    return manager.revisions.get_entry(profile, int(revision))


class TestLabellingARevision:
    """A label exempts a revision from retention, and deleting a revision is
    Admin-only, so labelling follows the profile's write rule and only an Admin
    may clear or replace an existing label."""

    @pytest.mark.parametrize("version", ["default", MANAGED])
    def test_an_author_label_on_an_admin_only_profile_is_refused(self, stack, version):
        revision = stack.resolve_published_revision(version)
        before = _entry(stack, version, revision)

        with pytest.raises(PermissionError, match="ROLE:"):
            _label(version, revision, "Author", label="keep")

        assert _entry(stack, version, revision) == before

    def test_an_author_label_on_a_profile_that_does_not_exist_is_refused(self, stack):
        with pytest.raises(PermissionError, match="ROLE:"):
            _label("no-such-profile", 1, "Author", label="keep")

        assert stack.revisions.list("no-such-profile") == []

    @pytest.mark.parametrize("version", ["default", MANAGED])
    def test_an_admin_labels_an_admin_only_profile(self, stack, version):
        revision = stack.resolve_published_revision(version)

        assert _label(version, revision, "Admin", label="keep")["success"] is True
        assert _entry(stack, version, revision)["label"] == "keep"

    def test_an_author_labels_an_unlabelled_revision(self, stack):
        revision = stack.resolve_published_revision(PROFILE)

        assert _label(PROFILE, revision, "Author", label="mine")["success"] is True
        assert _entry(stack, PROFILE, revision)["label"] == "mine"

    @pytest.mark.parametrize("requested", ["", "another label"])
    def test_an_author_cannot_clear_or_replace_an_existing_label(
        self, stack, requested
    ):
        revision = stack.resolve_published_revision(PROFILE)
        assert _label(PROFILE, revision, "Admin", label="audit")["success"] is True

        with pytest.raises(PermissionError, match="ROLE: .*only an Admin"):
            _label(PROFILE, revision, "Author", label=requested)

        assert _entry(stack, PROFILE, revision)["label"] == "audit"
        # The label is what keeps the revision: it outlives more saves than the
        # retention cap keeps.
        for n in range(stack.revisions.cap + 1):
            stack.save_configuration(
                CONFIG_TYPE_CONFIG, IDPConfig(notes=f"save {n}"), version=PROFILE
            )
        assert int(revision) in [r["revision"] for r in stack.list_revisions(PROFILE)]

    def test_an_author_may_resend_the_label_and_change_the_notes(self, stack):
        revision = stack.resolve_published_revision(PROFILE)
        assert _label(PROFILE, revision, "Admin", label="audit")["success"] is True

        result = _label(PROFILE, revision, "Author", label="audit", notes="why")

        assert result["success"] is True
        entry = _entry(stack, PROFILE, revision)
        assert (entry["label"], entry["notes"]) == ("audit", "why")

    @pytest.mark.parametrize("requested", ["", "replaced"])
    def test_an_admin_clears_or_replaces_a_label(self, stack, requested):
        revision = stack.resolve_published_revision(PROFILE)
        assert _label(PROFILE, revision, "Author", label="mine")["success"] is True

        assert _label(PROFILE, revision, "Admin", label=requested)["success"] is True
        assert _entry(stack, PROFILE, revision).get("label") == (requested or None)


class TestValidateVersionName:
    @pytest.mark.parametrize(
        "name", ["__active\n", "lending\n", ".", "..", "...", "a" * 51, "a b", ""]
    )
    def test_refused(self, name):
        assert not index.validate_version_name(name)

    @pytest.mark.parametrize("name", ["sample-v0.1.6", "lending", "v1.", "a" * 50])
    def test_accepted(self, name):
        assert index.validate_version_name(name)


def _scoped(monkeypatch, scope):
    """Resolve every caller's configuration scope to ``scope``."""
    monkeypatch.setattr(
        index, "_get_user_allowed_config_versions", lambda email, sub="": scope
    )


def _profile_names(manager):
    return {v["versionName"] for v in manager.list_config_versions()}


class TestAuthorsCreateProfilesWithinScope:
    """Who may create a configuration profile (#2366).

    An Admin may create any profile. An Author with no scope may create any new
    name; a scoped Author only a name one of their pattern entries matches. An
    exact scope entry grants no create. ``default`` and the stack-managed names
    stay Admin-only, and a created profile is neither active nor mapped.
    """

    def test_an_unscoped_author_creates_a_profile_with_save_as(self, stack):
        active_before = stack.active_version_from_pointer()

        result = _save(
            {"notes": "new use case", "saveAsVersion": True},
            "Author",
            version="claims-auto",
        )

        assert result["success"] is True
        assert _notes(stack, "claims-auto") == "new use case"
        assert stack.active_version_from_pointer() == active_before
        assert index.PrefixMappingStore(stack.table).list() == []

    def test_an_unscoped_author_creates_a_profile_by_naming_it(self, stack):
        result = _save({"notes": "new"}, "Author", version="brand-new")

        assert result["success"] is True
        assert _notes(stack, "brand-new") == "new"

    def test_a_scoped_author_creates_a_name_their_pattern_matches(
        self, stack, monkeypatch
    ):
        _scoped(monkeypatch, ["claims-*", PROFILE])

        result = _save(
            {"notes": "auto claims", "saveAsVersion": True},
            "Author",
            version="claims-auto",
        )

        assert result["success"] is True
        assert _notes(stack, "claims-auto") == "auto claims"

    def test_a_scoped_author_is_refused_a_name_outside_their_scope(
        self, stack, monkeypatch
    ):
        _scoped(monkeypatch, ["claims-*"])

        result = _save(
            {"notes": "x", "saveAsVersion": True}, "Author", version="lending-auto"
        )

        assert result["success"] is False
        assert result["error"]["type"] == "Unauthorized"
        assert "claims-*" in result["error"]["message"]
        assert "Ask an Admin" in result["error"]["message"]
        assert "lending-auto" not in _profile_names(stack)

    def test_the_out_of_scope_refusal_does_not_say_whether_the_profile_exists(
        self, stack, monkeypatch
    ):
        _scoped(monkeypatch, ["claims-*"])

        existing = _save({"notes": "x"}, "Author", version=PROFILE)
        missing = _save({"notes": "x"}, "Author", version="lending-nope")

        assert existing["error"]["message"].replace(PROFILE, "NAME") == missing[
            "error"
        ]["message"].replace("lending-nope", "NAME")

    def test_an_exact_scope_entry_grants_no_create(self, stack, monkeypatch):
        _scoped(monkeypatch, ["claims-auto"])

        with pytest.raises(PermissionError, match="names profiles exactly"):
            _save(
                {"notes": "x", "saveAsVersion": True}, "Author", version="claims-auto"
            )

        assert "claims-auto" not in _profile_names(stack)

    @pytest.mark.parametrize("name", ["fake-w2", "lending-package-bda"])
    def test_a_stack_managed_name_is_admin_only_even_when_absent(self, stack, name):
        with pytest.raises(PermissionError, match="stack-managed"):
            _save({"notes": "x", "saveAsVersion": True}, "Author", version=name)

        assert name not in _profile_names(stack)

    def test_an_admin_creates_a_stack_managed_name(self, stack):
        result = _save(
            {"notes": "x", "saveAsVersion": True}, "Admin", version="fake-w2"
        )

        assert result["success"] is True

    def test_save_as_default_stays_admin_only(self, stack):
        result = _save({"saveAsDefault": True}, "Author", version=PROFILE)

        assert result["success"] is False
        assert result["error"]["type"] == "Unauthorized"
        assert _notes(stack, "default") == "shipped"

    def test_an_author_save_as_onto_an_existing_profile_is_refused(self, stack):
        result = _save({"notes": "replaced", "saveAsVersion": True}, "Author")

        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"
        assert _notes(stack, PROFILE) == "authored"

    def test_a_reader_cannot_create(self, stack):
        with pytest.raises(Exception, match="Unauthorized: operation"):
            _save({"notes": "x", "saveAsVersion": True}, "Viewer", version="new-one")

        assert "new-one" not in _profile_names(stack)

    def test_deleting_a_profile_stays_admin_only(self, stack):
        _save({"notes": "x", "saveAsVersion": True}, "Author", version="mine")

        with pytest.raises(Exception, match="Unauthorized: operation"):
            index.handler(
                _event("deleteConfigVersion", {"versionName": "mine"}, "Author"),
                None,
            )

        assert "mine" in _profile_names(stack)


class TestCopyOfIsScopeChecked:
    """The profile a Save as copies must be within the caller's scope."""

    def test_a_copy_of_an_out_of_scope_profile_is_refused_before_reading_it(
        self, stack, monkeypatch
    ):
        _scoped(monkeypatch, ["claims-*"])
        reads = []
        real = ConfigurationManager._get_full_config_for_version

        def spy(self, version):
            reads.append(version)
            return real(self, version)

        monkeypatch.setattr(ConfigurationManager, "_get_full_config_for_version", spy)

        result = _save(
            {"notes": "copy", "saveAsVersion": True, "copyOf": PROFILE},
            "Author",
            version="claims-copy",
        )

        assert result["success"] is False
        assert result["error"]["type"] == "Unauthorized"
        assert PROFILE not in reads
        assert "claims-copy" not in _profile_names(stack)

    def test_a_copy_names_its_source_as_a_string(self, stack):
        result = _save(
            {"notes": "copy", "saveAsVersion": True, "copyOf": ["lending"]},
            "Author",
            version="claims-copy",
        )

        assert result["success"] is False
        assert result["error"]["type"] == "Unauthorized"

    def test_a_copy_of_an_in_scope_profile_keeps_its_routing_rules(
        self, stack, monkeypatch
    ):
        stack.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(notes="claims", routing=_routing()),
            version="claims-base",
        )
        _scoped(monkeypatch, ["claims-*"])

        result = _save(
            {
                "notes": "copied",
                "routing": _routing(),
                "saveAsVersion": True,
                "copyOf": "claims-base",
            },
            "Author",
            version="claims-copy",
        )

        assert result["success"] is True
        copied = stack.get_configuration(CONFIG_TYPE_CONFIG, "claims-copy")
        assert copied.routing.model_dump() == RoutingConfig(**_routing()).model_dump()

    def test_a_copy_that_changes_the_routing_rules_is_refused(self, stack, monkeypatch):
        stack.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(notes="claims", routing=_routing()),
            version="claims-base",
        )

        with pytest.raises(PermissionError, match="only Admins can change routing"):
            _save(
                {
                    "routing": _routing(queue="elsewhere"),
                    "saveAsVersion": True,
                    "copyOf": "claims-base",
                },
                "Author",
                version="claims-copy",
            )

        assert "claims-copy" not in _profile_names(stack)
