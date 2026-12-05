# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Policies and accumulators: validation, policy years, all-or-none and idempotent deltas.

moto does not serialise concurrent DynamoDB writers (it has no lock on a conditional
update), so a race cannot be reproduced against it. What is tested instead is that the
write carries the conditions that make a race fail: a stale expected version, and a
version that moves between the read and the write, both raise AccumulatorConflict and
change nothing.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows.policies import (
    AccumulatorConflict,
    PolicyError,
    PolicyNotFound,
    PolicyStore,
    period_start,
)

pytestmark = pytest.mark.unit
BY = {"kind": "user", "id": "sub-1"}
POLICY = {
    "policyNumber": "HPM-1001",
    "insured": {"id": "pet-1", "name": "Biscuit"},
    "startDate": "2026-01-15",
    "endDate": "2027-01-14",
    "status": "active",
    "policyFormId": "HPM-COMPLETE-2026",
    "declarations": {"deductible_annual": "100.00"},
    "ruleSet": {"id": "hpm-complete"},
}


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        table = boto3.resource("dynamodb").create_table(
            TableName="policies",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s = PolicyStore(table)
        s.put_policy(POLICY, by=BY)
        yield s


@pytest.mark.parametrize(
    ("start", "on", "expected"),
    [
        ("2026-01-15", "2026-03-10", "2026-01-15"),
        ("2026-01-15", "2027-01-14", "2026-01-15"),
        ("2026-01-15", "2027-01-15", "2027-01-15"),
        ("2024-02-29", "2025-03-01", "2025-02-28"),
        ("2024-02-29", "2028-02-29", "2028-02-29"),
    ],
)
def test_policy_years_start_on_the_anniversary(start, on, expected):
    assert period_start(start, on) == expected


def test_a_date_before_the_policy_is_refused():
    with pytest.raises(PolicyError, match="before the policy"):
        period_start("2026-01-15", "2026-01-14")


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("policyNumber", "A#B", "policyNumber"),
        ("startDate", "15/01/2026", "startDate"),
        ("endDate", "2025-01-01", "before startDate"),
        ("status", "maybe", "status"),
        ("declarations", {"deductible_annual": 100.0}, "float"),
    ],
)
def test_an_invalid_policy_is_refused(store, field, value, match):
    with pytest.raises(PolicyError, match=match):
        store.put_policy({**POLICY, field: value}, by=BY)


def test_a_policy_round_trips(store):
    got = store.get_policy("HPM-1001", as_of="2026-06-01")
    assert got["policyFormId"] == "HPM-COMPLETE-2026"
    assert got["declarations"] == {"deductible_annual": "100.00"}
    with pytest.raises(PolicyNotFound):
        store.get_policy("nope")


def test_deltas_apply_all_together_and_once_per_case(store):
    before = store.read("HPM-1001", "2026-03-10", ["deductible_used", "limit_used"])
    assert before["values"] == {"deductible_used": "0", "limit_used": "0"}
    first = store.apply(
        "HPM-1001",
        "2026-03-10",
        "c-1",
        {"deductible_used": "100.00", "limit_used": "486.00"},
        expected_versions=before["versions"],
    )
    assert first == {
        "periodStart": "2026-01-15",
        "after": {"deductible_used": "100.00", "limit_used": "486.00"},
        "applied": True,
    }
    again = store.apply(
        "HPM-1001",
        "2026-03-10",
        "c-1",
        {"deductible_used": "100.00", "limit_used": "486.00"},
        expected_versions={"deductible_used": 1, "limit_used": 1},
    )
    assert again["applied"] is False and again["after"]["limit_used"] == "486.00"
    now = store.read("HPM-1001", "2026-08-01", ["limit_used"])
    second = store.apply(
        "HPM-1001",
        "2026-08-01",
        "c-2",
        {"limit_used": "3780.00"},
        expected_versions=now["versions"],
    )
    assert second["after"] == {"limit_used": "4266.00"}


def test_a_stale_read_conflicts_and_changes_nothing(store):
    read = store.read("HPM-1001", "2026-03-10", ["limit_used"])
    store.apply(
        "HPM-1001",
        "2026-03-10",
        "c-1",
        {"limit_used": "10"},
        expected_versions=read["versions"],
    )
    with pytest.raises(AccumulatorConflict):
        store.apply(
            "HPM-1001",
            "2026-03-10",
            "c-2",
            {"limit_used": "20"},
            expected_versions=read["versions"],
        )
    assert store.read("HPM-1001", "2026-03-10", ["limit_used"])["values"] == {
        "limit_used": "10"
    }


def test_a_version_that_moves_between_read_and_write_conflicts(store, monkeypatch):
    read = store.read("HPM-1001", "2026-03-10", ["limit_used"])
    store.apply(
        "HPM-1001",
        "2026-03-10",
        "c-1",
        {"limit_used": "10"},
        expected_versions=read["versions"],
    )
    real_get = store.table.get_item

    def get_then_race(**kwargs):
        item = real_get(**kwargs)
        if kwargs["Key"]["PK"].startswith("ACC#"):
            # Another writer lands after this read and before the transaction.
            store.table.update_item(
                Key=kwargs["Key"],
                UpdateExpression="SET version = version + :one",
                ExpressionAttributeValues={":one": 1},
            )
        return item

    monkeypatch.setattr(store.table, "get_item", get_then_race)
    with pytest.raises(AccumulatorConflict):
        store.apply(
            "HPM-1001",
            "2026-03-10",
            "c-2",
            {"limit_used": "5"},
            expected_versions={"limit_used": 1},
        )
    monkeypatch.setattr(store.table, "get_item", real_get)
    assert store.read("HPM-1001", "2026-03-10", ["limit_used"])["values"] == {
        "limit_used": "10"
    }


def test_reverse_removes_one_case_and_is_idempotent(store):
    v = store.read("HPM-1001", "2026-03-10", ["limit_used"])["versions"]
    store.apply(
        "HPM-1001", "2026-03-10", "c-1", {"limit_used": "486.00"}, expected_versions=v
    )
    v = store.read("HPM-1001", "2026-03-10", ["limit_used"])["versions"]
    store.apply(
        "HPM-1001", "2026-03-10", "c-2", {"limit_used": "100.00"}, expected_versions=v
    )
    assert (
        store.reverse("HPM-1001", "2026-03-10", "c-1", ["limit_used"])["reversed"]
        is True
    )
    assert (
        store.reverse("HPM-1001", "2026-03-10", "c-1", ["limit_used"])["reversed"]
        is False
    )
    assert store.read("HPM-1001", "2026-03-10", ["limit_used"])["values"] == {
        "limit_used": "100.00"
    }


def _apply(store, case_id, amount, visit=""):
    v = store.read("HPM-1001", "2026-03-10", ["limit_used"])["versions"]
    return store.apply(
        "HPM-1001",
        "2026-03-10",
        case_id,
        {"limit_used": amount},
        expected_versions=v,
        visit=visit,
    )


def test_each_visit_of_a_case_is_its_own_entry_and_applies_once(store):
    assert _apply(store, "c-1", "10", "apply#t1")["applied"] is True
    assert _apply(store, "c-1", "20", "apply#t2")["applied"] is True
    assert _apply(store, "c-1", "20", "apply#t2")["applied"] is False  # a retry
    read = store.read("HPM-1001", "2026-03-10", ["limit_used"], case_id="c-1")
    assert read["values"] == {"limit_used": "30"}
    assert read["entries"]["limit_used"] == {"c-1#apply#t1": "10", "c-1#apply#t2": "20"}


def test_reverse_removes_every_visit_and_a_legacy_entry_of_the_case_only(store):
    _apply(store, "c-1", "30")  # as the per-case code stored it: the bare case id
    _apply(store, "c-1", "10", "apply#t1")
    _apply(store, "c-1", "5", "again#t2")
    _apply(store, "c-12", "7", "apply#t1")  # a case id that c-1 is a prefix of
    _apply(store, "c-2", "100")
    out = store.reverse("HPM-1001", "2026-03-10", "c-1", ["limit_used", "never"])
    assert out["reversed"] is True
    assert out["totals"] == {
        "limit_used": {
            "amount": "45",
            "entries": ["c-1", "c-1#again#t2", "c-1#apply#t1"],
        }
    }
    read = store.read("HPM-1001", "2026-03-10", ["limit_used"], case_id="c-12")
    assert read["values"] == {"limit_used": "107"}
    assert read["entries"]["limit_used"] == {"c-12#apply#t1": "7"}
    again = store.reverse("HPM-1001", "2026-03-10", "c-1", ["limit_used"])
    assert again == {"periodStart": "2026-01-15", "reversed": False, "totals": {}}


def test_a_case_id_with_a_separator_is_refused(store):
    with pytest.raises(PolicyError, match="not usable"):
        _apply(store, "c#1", "1", "apply#t1")


def test_a_float_delta_is_refused(store):
    with pytest.raises(PolicyError, match="decimal text"):
        store.apply(
            "HPM-1001", "2026-03-10", "c-1", {"limit_used": 486.0}, expected_versions={}
        )


def test_display_fields_are_kept_and_bounded(store):
    insured = {
        "id": "pet-1",
        "name": "Biscuit",
        "details": {"species": "dog", "breed": "corgi"},
    }
    store.put_policy(
        {**POLICY, "holder": {"name": "Sam Lee"}, "insured": insured}, by=BY
    )
    got = store.get_policy("HPM-1001")
    assert got["holder"] == {"name": "Sam Lee"}
    assert got["insured"]["details"] == {"species": "dog", "breed": "corgi"}
    with pytest.raises(PolicyError, match="1 KB"):
        store.put_policy(
            {**POLICY, "insured": {"id": "pet-1", "details": {"notes": "x" * 2000}}},
            by=BY,
        )
    with pytest.raises(PolicyError, match="text"):
        store.put_policy(
            {**POLICY, "insured": {"id": "pet-1", "details": {"age": 3}}}, by=BY
        )
