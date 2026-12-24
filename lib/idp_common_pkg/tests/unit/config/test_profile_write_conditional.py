# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A profile head write is conditional on the head it replaces.

Every profile save reads the stored configuration, applies a change and writes
the whole item back, copying the fields other writers maintain (the revision
counters, the BDA link, ``IsActive``). Written unconditionally, a save that
overlapped another one put back the configuration it read, and a revision cut
landing between the copy and the put had its counter rolled back, so the next
cut reused the number. These tests drive the real manager on moto.
"""

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common.config.configuration_manager import (
    ConfigurationConflictError,
    ConfigurationManager,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION
from idp_common.config.models import IDPConfig
from idp_common.config.prefix_mappings import PrefixMappingStore

TABLE = "conditional-write-config-table"
BUCKET = "conditional-write-config-bucket"
PROFILE = "lending"


@pytest.mark.unit
@mock_aws
class TestConditionalProfileWrites:
    def setup_method(self, method):
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)

    def _manager(self, monkeypatch):
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
        monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
        manager = ConfigurationManager()
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="default"), version=DEFAULT_VERSION
        )
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="first"), version=PROFILE
        )
        return manager

    def _notes(self, manager):
        return manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE).notes

    def test_a_save_computed_from_a_superseded_read_is_refused(self, monkeypatch):
        manager = self._manager(monkeypatch)
        token = manager.read_profile_token(PROFILE)
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="concurrent"), version=PROFILE
        )

        with pytest.raises(ConfigurationConflictError):
            manager.save_configuration(
                CONFIG_TYPE_CONFIG,
                IDPConfig(notes="stale"),
                version=PROFILE,
                expected_head=token,
            )

        assert self._notes(manager) == "concurrent"

    def test_creating_a_profile_that_appeared_meanwhile_is_refused(self, monkeypatch):
        manager = self._manager(monkeypatch)
        token = manager.read_profile_token("brand-new")
        assert token.exists is False
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="theirs"), version="brand-new"
        )

        with pytest.raises(ConfigurationConflictError):
            manager.save_configuration(
                CONFIG_TYPE_CONFIG,
                IDPConfig(notes="mine"),
                version="brand-new",
                expected_head=token,
            )

    def test_an_update_overlapping_another_save_is_reapplied_to_it(self, monkeypatch):
        """The delta lands on the newer configuration; the other save is kept."""
        manager = self._manager(monkeypatch)
        other = ConfigurationManager()
        original = ConfigurationManager._get_full_config_for_version
        state = {"interleaved": False}

        def read_then_let_another_save_land(self, version):
            config = original(self, version)
            if self is manager and not state["interleaved"]:
                state["interleaved"] = True
                other.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    IDPConfig(notes="theirs", use_aws_blueprints=True),
                    version=PROFILE,
                )
            return config

        monkeypatch.setattr(
            ConfigurationManager,
            "_get_full_config_for_version",
            read_then_let_another_save_land,
        )
        guard_calls = []

        def guard(before, after, profile):
            guard_calls.append(before.use_aws_blueprints)

        manager.handle_update_custom_configuration(
            {"notes": "mine"}, version=PROFILE, write_guard=guard
        )

        stored = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert stored.notes == "mine"
        assert stored.use_aws_blueprints is True
        # The guard judged the configuration the save actually replaced.
        assert guard_calls[-1] is True

    def test_a_revision_cut_during_a_head_write_keeps_its_number(self, monkeypatch):
        """The head put does not roll back a counter a concurrent cut advanced."""
        manager = self._manager(monkeypatch)
        table = manager.table
        real_put = table.put_item
        state: dict[str, object] = {"cut": None}

        def put_after_a_concurrent_cut(**kwargs):
            item = kwargs.get("Item", {})
            if (
                state["cut"] is None
                and item.get("Configuration") == f"{CONFIG_TYPE_CONFIG}#{PROFILE}"
            ):
                state["cut"] = ConfigurationManager().revisions.next_number(PROFILE)
            return real_put(**kwargs)

        monkeypatch.setattr(table, "put_item", put_after_a_concurrent_cut)
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
        )
        monkeypatch.setattr(table, "put_item", real_put)

        head = table.get_item(Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{PROFILE}"})[
            "Item"
        ]
        concurrent = state["cut"]
        assert isinstance(concurrent, int)
        assert int(head["LatestRevision"]) > concurrent
        numbers = [r["revision"] for r in manager.list_revisions(PROFILE)]
        # The concurrent cut never recorded its entry; its number must not be
        # handed out again to this save's revision.
        assert concurrent not in numbers
        assert len(numbers) == len(set(numbers))

    def test_an_activation_during_a_save_is_kept(self, monkeypatch):
        manager = self._manager(monkeypatch)
        table = manager.table
        real_put = table.put_item
        state = {"done": False}

        def put_after_an_activation(**kwargs):
            if (
                not state["done"]
                and kwargs.get("Item", {}).get("Configuration")
                == f"{CONFIG_TYPE_CONFIG}#{PROFILE}"
            ):
                state["done"] = True
                table.update_item(
                    Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{PROFILE}"},
                    UpdateExpression="SET IsActive = :t",
                    ExpressionAttributeValues={":t": True},
                )
            return real_put(**kwargs)

        monkeypatch.setattr(table, "put_item", put_after_an_activation)
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
        )
        monkeypatch.setattr(table, "put_item", real_put)

        head = table.get_item(Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{PROFILE}"})[
            "Item"
        ]
        assert head["IsActive"] is True
        assert self._notes(manager) == "second"

    @pytest.mark.parametrize("enabled", [True, False])
    def test_a_revision_a_prefix_mapping_pins_is_not_deleted(
        self, monkeypatch, enabled
    ):
        """A disabled mapping too: enabling it again would route to nothing."""
        manager = self._manager(monkeypatch)
        pinned = manager.resolve_published_revision(PROFILE)
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
        )
        PrefixMappingStore(manager.table).put(
            "acme/", PROFILE, config_revision=pinned, enabled=enabled
        )

        with pytest.raises(ValueError, match="acme/"):
            manager.delete_revision(PROFILE, pinned)

        assert manager.get_revision(PROFILE, pinned) is not None

    def test_which_profiles_only_an_admin_writes(self, monkeypatch):
        manager = self._manager(monkeypatch)
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(managed=True), version="preset"
        )

        assert manager.profile_write_refusal(PROFILE) is None
        assert "Admin only" in (manager.profile_write_refusal(DEFAULT_VERSION) or "")
        assert "stack-managed" in (manager.profile_write_refusal("preset") or "")
        assert "does not exist" in (manager.profile_write_refusal("missing") or "")

    def test_the_admin_only_decision_reads_the_profile_consistently(self, monkeypatch):
        """A copy older than the write that marked a profile stack-managed must
        not decide who may write it."""
        manager = self._manager(monkeypatch)
        real_get = manager.table.get_item
        reads = []

        def get_item(**kwargs):
            reads.append(kwargs)
            return real_get(**kwargs)

        monkeypatch.setattr(manager.table, "get_item", get_item)
        manager.profile_write_refusal(PROFILE)

        assert reads, "the decision read nothing"
        assert all(read.get("ConsistentRead") is True for read in reads)

    def _always_conflicting_put(self, monkeypatch, manager):
        """Every head put fails its condition, as under a head that never settles."""
        real_put = manager.table.put_item

        def put(**kwargs):
            key = kwargs.get("Item", {}).get("Configuration", "")
            if key.startswith(f"{CONFIG_TYPE_CONFIG}#"):
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"
                )
            return real_put(**kwargs)

        monkeypatch.setattr(manager.table, "put_item", put)

    def _failing_put(self, monkeypatch, manager):
        def put(**kwargs):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException"}},
                "PutItem",
            )

        monkeypatch.setattr(manager.table, "put_item", put)

    def test_a_put_failing_for_another_reason_is_not_retried(self, monkeypatch):
        manager = self._manager(monkeypatch)
        self._failing_put(monkeypatch, manager)

        with pytest.raises(ClientError, match="ProvisionedThroughput"):
            manager.save_configuration(
                CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
            )

    def test_an_undo_whose_put_fails_reports_it_was_not_undone(self, monkeypatch):
        manager = self._manager(monkeypatch)
        key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{PROFILE}"}
        previous = manager.table.get_item(Key=key)["Item"]
        self._failing_put(monkeypatch, manager)

        assert not manager._restore_head(PROFILE, previous, str(previous["UpdatedAt"]))

    def test_a_head_that_never_settles_is_refused_not_written(self, monkeypatch):
        manager = self._manager(monkeypatch)
        self._always_conflicting_put(monkeypatch, manager)

        with pytest.raises(ConfigurationConflictError, match="kept changing"):
            manager.save_configuration(
                CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
            )

    def test_an_update_gives_up_after_its_attempts_and_drops_their_warnings(
        self, monkeypatch
    ):
        manager = self._manager(monkeypatch)
        self._always_conflicting_put(monkeypatch, manager)
        warnings = ["from an earlier step"]

        with pytest.raises(ConfigurationConflictError):
            manager.handle_update_custom_configuration(
                {"notes": "mine"}, version=PROFILE, warnings=warnings
            )

        assert warnings == ["from an earlier step"]
        assert self._notes(manager) == "first"

    def test_an_update_that_must_find_the_profile_does_not_create_it(self, monkeypatch):
        manager = self._manager(monkeypatch)

        with pytest.raises(PermissionError, match="does not exist"):
            manager.handle_update_custom_configuration(
                {"notes": "new"}, version="brand-new", must_exist=True
            )

        assert manager.get_configuration(CONFIG_TYPE_CONFIG, "brand-new") is None

    def test_an_update_that_must_create_the_profile_does_not_overwrite_it(
        self, monkeypatch
    ):
        manager = self._manager(monkeypatch)

        with pytest.raises(PermissionError, match="may only create it"):
            manager.handle_update_custom_configuration(
                {"notes": "replaced", "saveAsVersion": True},
                version=PROFILE,
                must_be_new=True,
            )

        assert self._notes(manager) == "first"

    def test_an_update_that_must_create_the_profile_creates_it(self, monkeypatch):
        manager = self._manager(monkeypatch)

        manager.handle_update_custom_configuration(
            {"notes": "new", "saveAsVersion": True},
            version="brand-new",
            must_be_new=True,
        )

        assert manager.get_configuration(CONFIG_TYPE_CONFIG, "brand-new").notes == "new"

    def test_the_create_check_reports_existence(self, monkeypatch):
        manager = self._manager(monkeypatch)

        assert manager.profile_write_check(PROFILE, None).exists is True
        missing = manager.profile_write_check("brand-new", None)
        assert missing.exists is False
        assert missing.refusal is None
        assert "only an Admin" in (manager.profile_write_refusal("brand-new") or "")

    def test_a_restore_overlapping_another_save_is_redone_against_it(self, monkeypatch):
        manager = self._manager(monkeypatch)
        first = manager.resolve_published_revision(PROFILE)
        assert first is not None
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
        )
        other = ConfigurationManager()
        original = ConfigurationManager._get_full_config_for_version
        state = {"interleaved": False}

        def read_then_let_another_save_land(self, version):
            config = original(self, version)
            if self is manager and not state["interleaved"]:
                state["interleaved"] = True
                other.save_configuration(
                    CONFIG_TYPE_CONFIG, IDPConfig(notes="third"), version=PROFILE
                )
            return config

        monkeypatch.setattr(
            ConfigurationManager,
            "_get_full_config_for_version",
            read_then_let_another_save_land,
        )
        befores = []

        def guard(before, after, profile):
            befores.append(before.notes)

        cut = manager.restore_revision(PROFILE, first, write_guard=guard)

        # The second attempt judged the configuration the restore replaced.
        assert befores == ["second", "third"]
        assert self._notes(manager) == "first"
        assert cut == manager.resolve_published_revision(PROFILE)

    def test_a_restore_that_keeps_conflicting_gives_up(self, monkeypatch):
        manager = self._manager(monkeypatch)
        first = manager.resolve_published_revision(PROFILE)
        assert first is not None
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="second"), version=PROFILE
        )
        self._always_conflicting_put(monkeypatch, manager)

        with pytest.raises(ConfigurationConflictError):
            manager.restore_revision(PROFILE, first)

    def test_restoring_what_the_profile_already_runs_returns_its_revision(
        self, monkeypatch
    ):
        manager = self._manager(monkeypatch)
        published = manager.resolve_published_revision(PROFILE)
        assert published is not None

        assert manager.restore_revision(PROFILE, published) == published

    def test_a_failed_save_is_not_undone_over_a_later_write(self, monkeypatch):
        """The undo puts back the old head only while the head is still the one
        the failed save wrote."""
        manager = self._manager(monkeypatch)
        key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{PROFILE}"}
        previous = manager.table.get_item(Key=key)["Item"]
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="later"), version=PROFILE
        )

        assert not manager._restore_head(PROFILE, previous, "not-what-is-stored")
        assert self._notes(manager) == "later"

    def test_an_undo_whose_head_never_settles_gives_up(self, monkeypatch):
        manager = self._manager(monkeypatch)
        key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{PROFILE}"}
        previous = manager.table.get_item(Key=key)["Item"]
        self._always_conflicting_put(monkeypatch, manager)

        assert not manager._restore_head(PROFILE, previous, str(previous["UpdatedAt"]))
