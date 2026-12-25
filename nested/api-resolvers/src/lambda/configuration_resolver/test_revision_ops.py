# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Configuration Profile revision operations in the configuration resolver.

The security properties under test:

- **Group gate.** Every revision operation re-checks the caller's Cognito group
  server-side, so a missing schema directive cannot make it reachable.
- **Profile-level scope.** Scope is checked at the PROFILE for all five
  operations. A revision is content inside a profile, never its own RBAC object,
  so there is exactly one check to get right — and it must reject an
  out-of-scope profile before any work happens.
- **Reserved names.** A profile may not be named after a sentinel record.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from idp_common.config.configuration_manager import NO_CREATE, ProfileWriteCheck
from idp_common.config.models import CONFIG_FORMAT_VERSION

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_index", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _event(field, args=None, groups=("Admin",), email="admin@example.com"):
    return {
        "info": {"fieldName": field},
        "arguments": args or {},
        "identity": {"claims": {"cognito:groups": list(groups), "email": email}},
    }


@pytest.fixture
def manager(monkeypatch):
    """Stub ConfigurationManager so the handler runs without AWS."""
    fake = MagicMock()
    fake.list_revisions.return_value = [
        {"revision": 2, "createdBy": "a@example.com", "published": True},
        {"revision": 1, "createdBy": "system", "published": False},
    ]
    fake.get_revision.return_value = {"notes": "hello"}
    fake.head_matches_published.return_value = True
    fake.restore_revision.return_value = 3
    fake.label_revision.return_value = True
    fake.delete_revision.return_value = True
    # An ordinary profile an Author may write; which profiles are Admin-only is
    # test_profile_write_rules.py's subject.
    fake.profile_write_check.return_value = ProfileWriteCheck(None, exists=True)
    monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: fake)
    # Default to an unscoped caller unless a test says otherwise.
    monkeypatch.setattr(index, "_get_user_allowed_config_versions", lambda email, sub="": None)
    return fake


@pytest.mark.unit
class TestHappyPath:
    def test_list_returns_revisions(self, manager):
        result = index.handler(_event("listConfigProfileRevisions", {"profileName": "lending"}), None)
        assert result["success"] is True
        assert [r["revision"] for r in result["revisions"]] == [2, 1]
        manager.list_revisions.assert_called_once_with("lending")

    @pytest.mark.parametrize("matches", [True, False, None])
    def test_list_reports_whether_the_profile_is_its_published_revision(
        self, manager, matches
    ):
        # #1778: the editor warns on False, so a profile changed without a
        # revision is never shown as the revision its documents run.
        manager.head_matches_published.return_value = matches
        result = index.handler(_event("listConfigProfileRevisions", {"profileName": "lending"}), None)
        assert result["success"] is True
        assert result["profileMatchesPublished"] is matches
        manager.head_matches_published.assert_called_once_with("lending")

    def test_a_failed_comparison_still_returns_the_history(self, manager):
        manager.head_matches_published.side_effect = RuntimeError("index unreadable")
        result = index.handler(_event("listConfigProfileRevisions", {"profileName": "lending"}), None)
        assert result["success"] is True
        assert [r["revision"] for r in result["revisions"]] == [2, 1]
        assert result["profileMatchesPublished"] is None

    def test_get_returns_the_configuration_as_json(self, manager):
        result = index.handler(
            _event("getConfigProfileRevision", {"profileName": "lending", "revision": 1}), None
        )
        assert result["success"] is True
        assert '"notes": "hello"' in result["config"] or '"notes":"hello"' in result["config"]

    def test_a_pre_0_9_revision_is_returned_in_the_current_format(self, manager):
        """A revision cut before 0.9 holds flat classification keys; returned raw,
        comparing it with a current revision shows every moved setting missing."""
        stored = {
            "config_format_version": "0.8",
            "classification": {"model": "flat-model", "temperature": 0.0},
        }
        manager.get_revision.return_value = stored
        result = index.handler(
            _event("getConfigProfileRevision", {"profileName": "lending", "revision": 1}), None
        )
        assert result["success"] is True
        config = json.loads(result["config"])
        assert config["config_format_version"] == CONFIG_FORMAT_VERSION
        assert "model" not in config["classification"]
        assert config["classification"]["combined"]["llm"]["model"] == "flat-model"
        # The stored body itself is not rewritten.
        assert stored["classification"] == {"model": "flat-model", "temperature": 0.0}
        manager.restore_revision.assert_not_called()

    def test_restore_reports_the_new_revision(self, manager):
        result = index.handler(
            _event(
                "restoreConfigProfileRevision",
                {"profileName": "lending", "revision": 1},
                groups=("Author",),
                email="author@example.com",
            ),
            None,
        )
        assert result["success"] is True
        assert result["revision"] == 3
        manager.restore_revision.assert_called_once()
        args, kwargs = manager.restore_revision.call_args
        assert args == ("lending", 1)
        assert kwargs["created_by"] == "author@example.com"
        # Every restore is guarded: only an Admin may change the routing rules.
        assert callable(kwargs["write_guard"])

    def test_label_passes_label_and_notes_through(self, manager):
        result = index.handler(
            _event(
                "labelConfigProfileRevision",
                {"profileName": "lending", "revision": 1, "label": "known good", "notes": "n"},
                groups=("Author",),
            ),
            None,
        )
        assert result["success"] is True
        # An Author's label follows the profile's write rule, and may not clear
        # or replace an existing label.
        manager.profile_write_check.assert_called_once_with("lending", NO_CREATE)
        manager.label_revision.assert_called_once_with(
            "lending", 1, label="known good", notes="n", may_replace_label=False
        )

    def test_an_admin_label_skips_the_write_rule_and_may_replace(self, manager):
        result = index.handler(
            _event(
                "labelConfigProfileRevision",
                {"profileName": "lending", "revision": 1, "label": "x"},
            ),
            None,
        )
        assert result["success"] is True
        manager.profile_write_check.assert_not_called()
        manager.label_revision.assert_called_once_with(
            "lending", 1, label="x", notes=None, may_replace_label=True
        )

    def test_delete_succeeds_for_admin(self, manager):
        result = index.handler(
            _event("deleteConfigProfileRevision", {"profileName": "lending", "revision": 1}), None
        )
        assert result["success"] is True


@pytest.mark.unit
class TestGroupEnforcement:
    @pytest.mark.parametrize(
        "field,args",
        [
            ("listConfigProfileRevisions", {"profileName": "p"}),
            ("getConfigProfileRevision", {"profileName": "p", "revision": 1}),
            ("restoreConfigProfileRevision", {"profileName": "p", "revision": 1}),
            ("labelConfigProfileRevision", {"profileName": "p", "revision": 1}),
            ("deleteConfigProfileRevision", {"profileName": "p", "revision": 1}),
        ],
    )
    def test_reviewer_is_refused_every_revision_operation(self, manager, field, args):
        with pytest.raises(Exception, match="Unauthorized"):
            index.handler(_event(field, args, groups=("Reviewer",)), None)

    @pytest.mark.parametrize(
        "field", ["restoreConfigProfileRevision", "labelConfigProfileRevision"]
    )
    def test_viewer_cannot_write(self, manager, field):
        with pytest.raises(Exception, match="Unauthorized"):
            index.handler(
                _event(field, {"profileName": "p", "revision": 1}, groups=("Viewer",)), None
            )

    def test_author_cannot_delete_a_revision(self, manager):
        """Deleting history is Admin-only, mirroring deleteDocumentVersion."""
        with pytest.raises(Exception, match="Unauthorized"):
            index.handler(
                _event(
                    "deleteConfigProfileRevision",
                    {"profileName": "p", "revision": 1},
                    groups=("Author",),
                ),
                None,
            )

    def test_viewer_can_read_history(self, manager):
        result = index.handler(
            _event("listConfigProfileRevisions", {"profileName": "p"}, groups=("Viewer",)), None
        )
        assert result["success"] is True


@pytest.mark.unit
class TestProfileScope:
    @pytest.fixture
    def scoped(self, manager, monkeypatch):
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda email, sub="": ["lending"]
        )
        return manager

    @pytest.mark.parametrize(
        "field,args",
        [
            ("listConfigProfileRevisions", {"profileName": "claims"}),
            ("getConfigProfileRevision", {"profileName": "claims", "revision": 1}),
            ("restoreConfigProfileRevision", {"profileName": "claims", "revision": 1}),
            ("labelConfigProfileRevision", {"profileName": "claims", "revision": 1}),
        ],
    )
    def test_out_of_scope_profile_is_denied(self, scoped, field, args):
        result = index.handler(_event(field, args, groups=("Author",)), None)
        assert result["success"] is False
        assert result["error"]["type"] == "Unauthorized"
        scoped.list_revisions.assert_not_called()
        scoped.restore_revision.assert_not_called()

    def test_in_scope_profile_is_allowed(self, scoped):
        result = index.handler(
            _event(
                "listConfigProfileRevisions", {"profileName": "lending"}, groups=("Author",)
            ),
            None,
        )
        assert result["success"] is True

    def test_scope_denial_precedes_argument_validation(self, scoped):
        """An out-of-scope caller must not be able to probe argument handling."""
        result = index.handler(
            _event(
                "getConfigProfileRevision",
                {"profileName": "claims", "revision": "not-a-number"},
                groups=("Author",),
            ),
            None,
        )
        assert result["error"]["type"] == "Unauthorized"

    def test_a_glob_scope_entry_matches_a_lineage(self, manager, monkeypatch):
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda email, sub="": ["usecaseA_*"]
        )
        allowed = index.handler(
            _event(
                "listConfigProfileRevisions", {"profileName": "usecaseA_v2"}, groups=("Author",)
            ),
            None,
        )
        denied = index.handler(
            _event(
                "listConfigProfileRevisions", {"profileName": "usecaseB_v1"}, groups=("Author",)
            ),
            None,
        )
        assert allowed["success"] is True
        assert denied["success"] is False

    def test_admin_scope_is_ignored(self, manager, monkeypatch):
        """Admins are always unrestricted; the scope lookup is skipped for them."""

        def explode(email, sub=""):
            raise AssertionError("admin scope must not be looked up")

        monkeypatch.setattr(index, "_get_user_allowed_config_versions", explode)
        result = index.handler(
            _event("listConfigProfileRevisions", {"profileName": "anything"}), None
        )
        assert result["success"] is True


@pytest.mark.unit
class TestArgumentValidation:
    def test_missing_profile_name_is_rejected(self, manager):
        result = index.handler(_event("listConfigProfileRevisions", {}), None)
        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"

    def test_non_numeric_revision_is_rejected(self, manager):
        result = index.handler(
            _event("getConfigProfileRevision", {"profileName": "p", "revision": "abc"}), None
        )
        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"

    def test_missing_revision_body_is_reported_as_not_found(self, manager):
        manager.get_revision.return_value = None
        result = index.handler(
            _event("getConfigProfileRevision", {"profileName": "p", "revision": 9}), None
        )
        assert result["success"] is False
        assert result["error"]["type"] == "NotFound"

    def test_restoring_a_pruned_revision_returns_a_validation_error(self, manager):
        manager.restore_revision.side_effect = ValueError("no longer available")
        result = index.handler(
            _event("restoreConfigProfileRevision", {"profileName": "p", "revision": 9}), None
        )
        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"

    def test_deleting_the_published_revision_returns_a_validation_error(self, manager):
        manager.delete_revision.side_effect = ValueError("current configuration")
        result = index.handler(
            _event("deleteConfigProfileRevision", {"profileName": "p", "revision": 2}), None
        )
        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"


@pytest.mark.unit
class TestReservedNames:
    def test_reserved_profile_name_is_not_a_valid_version_name(self):
        assert index.validate_version_name("__active") is False
        assert index.validate_version_name("lending") is True

    def test_reserved_profile_name_is_refused_by_revision_operations(self, manager):
        result = index.handler(
            _event("listConfigProfileRevisions", {"profileName": "__active"}), None
        )
        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"


@pytest.mark.unit
class TestInertGatingHookRefusal:
    """A save refused because a pipeline hook could never fire (#982).

    The refusal is a deliberate validation outcome with a specific remedy, so it
    must not reach the generic handler and come back as `UnexpectedError`: an admin
    reading that concludes the product is broken rather than that there is something
    for them to change.
    """

    def test_refusal_is_reported_as_a_validation_error_with_its_message(self, manager):
        message = (
            "Configuration rejected: Hook pii-redactor is registered at postOcr "
            "with onError=fail, but the bda processing mode has no postOcr state"
        )
        manager.handle_update_custom_configuration.side_effect = (
            index.InertGatingHookError(message)
        )

        result = index.handler(
            _event(
                "updateConfiguration",
                {"versionName": "lending", "customConfig": "{}"},
            ),
            None,
        )

        assert result["success"] is False
        assert result["error"]["type"] == "ValidationError"
        assert result["error"]["message"] == message

    def test_a_json_decode_error_still_reports_as_itself(self, manager):
        """The refusal clause must not swallow a malformed payload.

        `InertGatingHookError` and `json.JSONDecodeError` are sibling ValueError
        subclasses, so neither can catch the other — this pins the outcome rather
        than the clause order. Malformed JSON fails in the handler's own `json.loads`
        before the manager is called, which is why the manager is left un-stubbed.
        """
        result = index.handler(
            _event(
                "updateConfiguration",
                {"versionName": "lending", "customConfig": "{not json"},
            ),
            None,
        )
        assert result["success"] is False
        assert result["error"]["type"] == "JSONDecodeError"
        manager.handle_update_custom_configuration.assert_not_called()


@pytest.mark.unit
class TestRevisionNotRecordedRefusal:
    """A save refused because its revision could not be recorded (#1778).

    Like the inert-hook refusal, it is deliberate and its message is the remedy
    (and says whether the save was undone), so it must not come back framed as
    `UnexpectedError`.
    """

    @pytest.mark.parametrize(
        "message",
        [
            "Refusing to save configuration profile 'lending': it has revision "
            "history, and this process cannot record a revision",
            "Could not record a revision for configuration profile 'lending', so "
            "the save was undone. Cause: S3 refused the body",
        ],
    )
    def test_the_refusal_keeps_its_own_type_and_message(self, manager, message):
        manager.handle_update_custom_configuration.side_effect = (
            index.RevisionNotRecordedError(message)
        )

        result = index.handler(
            _event(
                "updateConfiguration",
                {"versionName": "lending", "customConfig": "{}"},
            ),
            None,
        )

        assert result["success"] is False
        assert result["error"]["type"] == "RevisionNotRecorded"
        assert result["error"]["message"] == message

    def test_a_refused_restore_keeps_the_same_type(self, manager):
        message = "Could not record a revision for configuration profile 'lending'"
        manager.restore_revision.side_effect = index.RevisionNotRecordedError(message)

        result = index.handler(
            _event(
                "restoreConfigProfileRevision",
                {"profileName": "lending", "revision": 1},
            ),
            None,
        )

        assert result["success"] is False
        assert result["error"]["type"] == "RevisionNotRecorded"
        assert result["error"]["message"] == message


@pytest.mark.unit
class TestWhoSavedARevision:
    """A revision records the address of the user whose save cut it. Only an Admin,
    who may read the user directory, is shown another user's address."""

    @pytest.fixture
    def history(self, manager):
        manager.list_revisions.return_value = [
            {"revision": 4, "createdBy": "Admin.User@example.com"},
            {"revision": 3, "createdBy": "author@example.com"},
            {"revision": 2, "createdBy": "viewer@example.com"},
            {"revision": 1, "createdBy": "system"},
            {"revision": 0, "createdBy": "feature:idp-monitor"},
        ]
        return manager

    def _authors(self, groups, email):
        result = index.handler(
            _event(
                "listConfigProfileRevisions",
                {"profileName": "lending"},
                groups=groups,
                email=email,
            ),
            None,
        )
        assert result["success"] is True
        return [r["createdBy"] for r in result["revisions"]]

    def test_an_admin_is_shown_every_address(self, history):
        assert self._authors(("Admin",), "admin.user@example.com") == [
            "Admin.User@example.com",
            "author@example.com",
            "viewer@example.com",
            "system",
            "feature:idp-monitor",
        ]

    @pytest.mark.parametrize("group", ["Viewer", "Author"])
    def test_anyone_else_is_shown_only_their_own_address(self, history, group):
        assert self._authors((group,), "viewer@example.com") == [
            None,
            None,
            "viewer@example.com",
            "system",
            "feature:idp-monitor",
        ]

    def test_the_own_address_is_matched_without_case(self, history):
        assert self._authors(("Author",), "admin.user@EXAMPLE.com")[0] == (
            "Admin.User@example.com"
        )
