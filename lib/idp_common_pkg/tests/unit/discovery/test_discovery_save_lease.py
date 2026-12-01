# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The per-profile discovery save lease, as class discovery takes it.

Class-discovery jobs saving into one profile take the profile's discovery save
lease (``idp_common.discovery.save_lease``), the one rules discovery takes, so their
read-modify-writes run one at a time instead of colliding on the conditional write.
These run against moto's DynamoDB, so the lease's condition expressions are
evaluated by moto's expression engine, not by DynamoDB's. The rules-discovery side
is covered in ``test_rules_discovery_policy_group.py``.

The lease polls with ``time.sleep``; the tests that wait swap the module's ``time``
for one whose ``sleep`` is ``Event.wait``, because the suite budgets real sleeps.
"""

from __future__ import annotations

import threading
import time
import types
from typing import Any, Dict, List, Tuple
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import (
    ConfigurationConflictError,
    ConfigurationManager,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.models import IDPConfig
from idp_common.discovery import save_lease
from idp_common.discovery.classes_discovery import ClassesDiscovery
from idp_common.discovery.save_lease import (
    discovery_save_lease,
    discovery_save_lease_key,
)

pytestmark = pytest.mark.unit

TABLE = "class-lease-config-table"
BUCKET = "class-lease-config-bucket"
PROFILE = "class-lease-profile"
LEASE_KEY = {"Configuration": f"DiscoverySaveLease#{PROFILE}"}


@pytest.fixture
def table(monkeypatch):
    for k, v in {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "CONFIGURATION_TABLE_NAME": TABLE,
        "CONFIGURATION_BUCKET": BUCKET,
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        ConfigurationManager().save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE
        )
        yield resource.Table(TABLE)


@pytest.fixture
def event_wait_sleep(monkeypatch):
    """The lease's polling sleep, served by Event.wait and recorded."""
    waits: List[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        threading.Event().wait(seconds)

    monkeypatch.setattr(
        save_lease,
        "time",
        types.SimpleNamespace(sleep=sleep, monotonic=time.monotonic, time=time.time),
    )
    return waits


def _classes_service() -> ClassesDiscovery:
    with (
        patch("idp_common.bedrock.BedrockClient"),
        patch("idp_common.discovery.classes_discovery.ConfigurationReader") as reader,
    ):
        reader.return_value.get_merged_configuration.return_value = IDPConfig()
        svc = ClassesDiscovery(
            input_bucket="b", input_prefix="d.pdf", region="us-east-1", version=PROFILE
        )
    svc.config_manager = ConfigurationManager()
    return svc


def _new_class(name: str) -> Dict[str, Any]:
    return {"$id": name, "type": "object", "properties": {}}


def _saved_class_ids() -> List[str]:
    raw = ConfigurationManager().get_raw_configuration(
        CONFIG_TYPE_CONFIG, version=PROFILE
    )
    return sorted(c["$id"] for c in (raw or {}).get("classes", []))


class TestAcquireAndRelease:
    def test_a_class_save_holds_the_lease_while_it_writes(self, table):
        svc = _classes_service()
        seen: List[Any] = []
        real_save = svc.config_manager.save_raw_configuration

        def save(*args, **kwargs):
            seen.append(table.get_item(Key=LEASE_KEY).get("Item"))
            return real_save(*args, **kwargs)

        svc.config_manager.save_raw_configuration = save  # type: ignore[method-assign]
        svc._merge_and_save_class(_new_class("Invoice"))

        (held,) = seen
        assert held is not None
        assert held["LeaseExpiresAt"] > int(time.time())
        assert _saved_class_ids() == ["Invoice"]

    def test_the_lease_is_released_after_the_save(self, table):
        _classes_service()._merge_and_save_class(_new_class("Invoice"))
        assert table.get_item(Key=LEASE_KEY).get("Item") is None
        # Released, so the next save takes it at once.
        _classes_service()._merge_and_save_class(_new_class("Receipt"))
        assert _saved_class_ids() == ["Invoice", "Receipt"]

    def test_the_lease_is_released_when_the_save_fails(self, table, monkeypatch):
        svc = _classes_service()
        held: List[Any] = []

        def conflict(*_a, **_k):
            held.append(table.get_item(Key=LEASE_KEY).get("Item"))
            raise ConfigurationConflictError("Configuration profile changed")

        svc.config_manager.save_raw_configuration = conflict  # type: ignore[method-assign]
        monkeypatch.setattr(
            "idp_common.discovery.classes_discovery.sleep_before_conflict_retry",
            lambda attempt: None,
        )
        with pytest.raises(ConfigurationConflictError):
            svc._merge_and_save_class(_new_class("Invoice"))
        # Held through every attempt, one lease for the whole retry loop.
        assert len(held) > 1 and all(held)
        assert len({item["LeaseToken"] for item in held}) == 1
        assert table.get_item(Key=LEASE_KEY).get("Item") is None

    @pytest.mark.parametrize("version", [None, ""])
    def test_a_save_with_no_profile_named_is_refused_before_any_lease(
        self, table, version
    ):
        """As in rules discovery: no fallback to the active profile, and no lease
        keyed on a profile nobody named."""
        svc = _classes_service()
        svc.version = version
        with pytest.raises(ValueError, match="pass version="):
            svc._merge_and_save_class(_new_class("Invoice"))
        leases = [
            item["Configuration"]
            for item in table.scan()["Items"]
            if "SaveLease#" in item["Configuration"]
        ]
        assert leases == []
        assert _saved_class_ids() == []

    def test_class_and_rules_discovery_share_one_lease_per_profile(self):
        assert discovery_save_lease_key(PROFILE) == LEASE_KEY

    def test_the_lease_item_is_not_listed_as_a_profile(self, table):
        with discovery_save_lease(table, PROFILE, "Class Discovery"):
            names = {
                v["versionName"] for v in ConfigurationManager().list_config_versions()
            }
        assert names == {PROFILE}


class TestWaiting:
    def test_concurrent_class_saves_into_one_profile_run_one_at_a_time(
        self, table, monkeypatch, event_wait_sleep
    ):
        """Each merge reads, then pauses before writing, so unguarded merges overlap."""
        real_get = ConfigurationManager.get_raw_configuration
        spans: List[Tuple[float, float]] = []
        conflicts: List[int] = []
        lock = threading.Lock()

        def slow_get(self, *a, **k):
            result = real_get(self, *a, **k)
            threading.Event().wait(0.3)
            return result

        monkeypatch.setattr(ConfigurationManager, "get_raw_configuration", slow_get)
        monkeypatch.setattr(
            "idp_common.discovery.classes_discovery.sleep_before_conflict_retry",
            lambda attempt: conflicts.append(attempt),
        )
        real_merge = ClassesDiscovery._merge_class_once

        def timed_merge(self, *a, **k):
            start = time.monotonic()
            try:
                return real_merge(self, *a, **k)
            finally:
                with lock:
                    spans.append((start, time.monotonic()))

        monkeypatch.setattr(ClassesDiscovery, "_merge_class_once", timed_merge)
        services = [_classes_service() for _ in range(2)]
        errors: List[BaseException] = []

        def save(svc: ClassesDiscovery, name: str) -> None:
            try:
                svc._merge_and_save_class(_new_class(name))
            except BaseException as e:  # noqa: BLE001 - surfaced by the assert below
                errors.append(e)

        threads = [
            threading.Thread(target=save, args=(svc, name))
            for svc, name in zip(services, ("Invoice", "Receipt"))
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)

        assert errors == []
        assert _saved_class_ids() == ["Invoice", "Receipt"]
        # Serialised by the lease: no conditional-write conflict was retried, and
        # the two read-modify-writes did not overlap.
        assert conflicts == []
        first, second = sorted(spans)
        assert first[1] <= second[0]
        # The second save waited for the lease rather than taking it at once.
        assert event_wait_sleep

    def test_a_held_lease_fails_the_save_rather_than_writing_unguarded(
        self, table, monkeypatch, event_wait_sleep
    ):
        table.put_item(
            Item={
                **LEASE_KEY,
                "LeaseToken": "someone-else",
                "LeaseExpiresAt": int(time.time()) + 600,
            }
        )
        monkeypatch.setattr(save_lease, "DISCOVERY_SAVE_LEASE_WAIT_SECONDS", 0.5)

        with pytest.raises(RuntimeError, match="this Class Discovery job's result"):
            _classes_service()._merge_and_save_class(_new_class("Invoice"))

        assert event_wait_sleep
        assert _saved_class_ids() == []
        # Not released by a save that never held it.
        assert table.get_item(Key=LEASE_KEY)["Item"]["LeaseToken"] == "someone-else"

    def test_a_class_save_waits_for_a_rules_save_holding_the_lease(
        self, table, event_wait_sleep
    ):
        released = threading.Event()
        holding = threading.Event()
        svc = _classes_service()

        def rules_save() -> None:
            with discovery_save_lease(table, PROFILE, "Policy Discovery"):
                holding.set()
                # Held until the class save has been refused the lease at least
                # once, so the test cannot pass without the class save waiting.
                deadline = time.monotonic() + 10
                while not event_wait_sleep and time.monotonic() < deadline:
                    threading.Event().wait(0.01)
                released.set()

        holder = threading.Thread(target=rules_save)
        holder.start()
        assert holding.wait(10)
        svc._merge_and_save_class(_new_class("Invoice"))
        saved_after_release = released.is_set()
        holder.join(timeout=10)

        assert event_wait_sleep
        assert saved_after_release
        assert _saved_class_ids() == ["Invoice"]


class TestExpiry:
    def test_an_expired_lease_is_taken_over(self, table):
        table.put_item(Item={**LEASE_KEY, "LeaseToken": "crashed", "LeaseExpiresAt": 1})
        _classes_service()._merge_and_save_class(_new_class("Invoice"))
        assert _saved_class_ids() == ["Invoice"]
        assert table.get_item(Key=LEASE_KEY).get("Item") is None

    def test_a_save_whose_lease_was_taken_over_leaves_the_new_holders_lease(
        self, table
    ):
        with discovery_save_lease(table, PROFILE, "Class Discovery"):
            # This holder outlived its lease and another save took it over.
            table.put_item(
                Item={**LEASE_KEY, "LeaseToken": "new-holder", "LeaseExpiresAt": 2**40}
            )
        assert table.get_item(Key=LEASE_KEY)["Item"]["LeaseToken"] == "new-holder"
