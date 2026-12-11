# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Attribute lookup items and the generic lookup index (#1851).

The tracking table here is created from ``template.yaml``'s own ``TrackingTable``
definition (key schema, attribute definitions and every GSI), so the index the
module queries is the one the stack deploys. Engine: moto, which implements GSI
queries, sparse indexes and BatchGetItem, not DynamoDB itself.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
import yaml
from moto import mock_aws

from idp_common import attribute_lookup as al

REPO = Path(__file__).resolve().parents[4]


def _cfn(path: Path) -> dict:
    class _Loader(yaml.SafeLoader):
        pass

    def _tag(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return {f"Fn::{suffix}": loader.construct_scalar(node)}
        if isinstance(node, yaml.SequenceNode):
            return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
        return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}

    _Loader.add_multi_constructor("!", _tag)
    return yaml.load(path.read_text(), Loader=_Loader)


TRACKING = _cfn(REPO / "template.yaml")["Resources"]["TrackingTable"]["Properties"]


def _lookup_index() -> dict:
    found = [
        g
        for g in TRACKING["GlobalSecondaryIndexes"]
        if g["IndexName"] == al.LOOKUP_INDEX_NAME
    ]
    assert len(found) == 1
    return found[0]


# --- the index the stack deploys --------------------------------------------------


def test_the_template_declares_the_one_generic_lookup_index():
    index = _lookup_index()
    assert index["KeySchema"] == [
        {"AttributeName": al.LOOKUP_KEY_ATTRIBUTE, "KeyType": "HASH"},
        {"AttributeName": "PK", "KeyType": "RANGE"},
    ]
    # A projection cannot be changed once the index exists; KEYS_ONLY is the
    # deliberate choice, and anything wider must be a new index.
    assert index["Projection"] == {"ProjectionType": "KEYS_ONLY"}
    defined = {
        d["AttributeName"]: d["AttributeType"] for d in TRACKING["AttributeDefinitions"]
    }
    assert defined[al.LOOKUP_KEY_ATTRIBUTE] == "S"


def _previous_release(changelog: str, version: str) -> str:
    """The tag of the release before ``version``: the first release heading in the
    CHANGELOG, which lists releases newest first, that is not ``version``'s own
    release. A ``.dev`` stamp counts as its release, so it reads the same on develop,
    at a release cut before or after ``VERSION`` is stamped, and at a release tag."""
    release = re.match(r"\d+\.\d+\.\d+", version.strip())
    own = release.group(0) if release else version.strip()
    for found in re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE):
        if found != own:
            return f"v{found}"
    raise AssertionError("CHANGELOG.md names no release before this one")


@pytest.mark.parametrize(
    ("changelog", "version", "expected"),
    [
        ("## [Unreleased]\n\n## [0.6.16]\n\n## [0.6.15]\n", "0.6.17.dev1", "v0.6.16"),
        ("## [0.6.16]\n\n## [0.6.15]\n", "0.6.16\n", "v0.6.15"),
        ("## [0.6.17]\n\n## [0.6.16]\n", "0.6.17.dev1", "v0.6.16"),
    ],
)
def test_the_previous_release_is_read_from_the_changelog(changelog, version, expected):
    assert _previous_release(changelog, version) == expected


def test_the_previous_release_lacks_only_this_index():
    """CloudFormation adds at most one GSI per table update, so an in-place
    upgrade from the previous release must add exactly one. The release is named
    by the CHANGELOG, so a checkout holding only some tags skips rather than
    comparing against an older release."""
    import subprocess

    tag = _previous_release(
        (REPO / "CHANGELOG.md").read_text(), (REPO / "VERSION").read_text()
    )
    shown = subprocess.run(
        ["git", "-C", str(REPO), "show", f"{tag}:template.yaml"],
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode != 0:
        pytest.skip(f"{tag} is not in this checkout (git fetch --tags)")

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    previous = yaml.load(shown.stdout, Loader=_Loader)
    before = {
        g["IndexName"]
        for g in previous["Resources"]["TrackingTable"]["Properties"][
            "GlobalSecondaryIndexes"
        ]
    }
    after = {g["IndexName"] for g in TRACKING["GlobalSecondaryIndexes"]}
    assert after - before <= {al.LOOKUP_INDEX_NAME}
    assert len(after - before) <= 1 and before <= after


@pytest.fixture
def tables():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        gsis = []
        for g in TRACKING["GlobalSecondaryIndexes"]:
            gsis.append(
                {
                    "IndexName": g["IndexName"],
                    "KeySchema": g["KeySchema"],
                    "Projection": g["Projection"],
                }
            )
        tracking = ddb.create_table(
            TableName="Tracking",
            KeySchema=TRACKING["KeySchema"],
            AttributeDefinitions=TRACKING["AttributeDefinitions"],
            GlobalSecondaryIndexes=gsis,
            BillingMode="PAY_PER_REQUEST",
        )
        config = ddb.create_table(
            TableName="Config",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield tracking, config


def _put_document(table, key, attributes=None, profile="acme", expires=None):
    item = {
        "PK": f"doc#{key}",
        "SK": "none",
        "ObjectKey": key,
        "ObjectStatus": "COMPLETED",
    }
    if attributes is not None:
        from idp_common.dynamodb.service import convert_floats_to_decimal

        item["DocumentAttributes"] = convert_floats_to_decimal(attributes)
    if profile:
        item["ConfigVersion"] = profile
    if expires:
        item["ExpiresAfter"] = expires
    table.put_item(Item=item)


def _lookup_items(table, key):
    return sorted(al.existing_lookup_keys(table, key))


# --- normalisation ----------------------------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [
        ("ACME-0042", "s:ACME-0042"),
        ("1", "s:1"),
        (1, "n:1"),
        (1.0, "n:1"),
        (Decimal("1"), "n:1"),
        (Decimal("1.0"), "n:1"),
        (12.5, "n:12.5"),
        (Decimal("12.5"), "n:12.5"),
        (-3, "n:-3"),
        (True, "b:true"),
        (False, "b:false"),
        ("é", "s:é"),
        ("é", "s:é"),  # NFC: a decomposed é looks up as the composed one
        ("Acme", "s:Acme"),  # case is kept
    ],
)
def test_normalise_value(value, expected):
    assert al.normalise_value(value) == expected


def test_one_string_one_number_and_one_boolean_never_collide():
    assert len({al.normalise_value(v) for v in ("1", 1, True, "true")}) == 4


@pytest.mark.parametrize("value", [None, {"a": 1}, [1], float("nan"), float("inf")])
def test_unsupported_values_are_refused(value):
    with pytest.raises(al.LookupValueError):
        al.normalise_value(value)


def test_a_value_too_long_to_index_is_refused_without_quoting_it():
    secret = "x" * al.MAX_INDEXED_VALUE_BYTES
    with pytest.raises(al.LookupValueError) as e:
        al.normalise_value(secret)
    assert secret not in str(e.value)


def test_desired_lookups_index_only_listed_keys_and_each_list_element():
    desired = al.desired_lookups(
        {"account_id": "A1", "tags": ["x", "y", "x"], "other": "z"},
        ["account_id", "tags"],
    )
    assert desired.keys == [
        "attr#account_id#s:A1",
        "attr#tags#s:x",
        "attr#tags#s:y",
    ]
    assert desired.skipped == []


def test_desired_lookups_are_bounded_per_document():
    many = {f"k{i:03d}": [f"v{j}" for j in range(50)] for i in range(3)}
    desired = al.desired_lookups(many, list(many))
    assert len(desired.keys) == al.MAX_LOOKUP_ITEMS_PER_DOCUMENT
    assert len(desired.skipped) == 150 - al.MAX_LOOKUP_ITEMS_PER_DOCUMENT


# --- sync, delete, reprocess --------------------------------------------------------


def test_sync_does_nothing_at_all_when_no_key_is_indexed():
    table = MagicMock()
    result = al.sync_document_lookups(table, "a.pdf", {"account_id": "A"}, [])
    assert result.written == result.deleted == 0
    assert table.mock_calls == []


def test_sync_writes_one_item_per_indexed_value_with_the_documents_ttl(tables):
    tracking, _ = tables
    _put_document(tracking, "a.pdf", {"account_id": "A", "n": 3})
    al.sync_document_lookups(
        tracking,
        "a.pdf",
        {"account_id": "A", "n": 3},
        ["account_id", "n"],
        expires_after=99,
    )
    assert _lookup_items(tracking, "a.pdf") == ["attr#account_id#s:A", "attr#n#n:3"]
    item = tracking.get_item(Key={"PK": "doc#a.pdf", "SK": "attr#account_id#s:A"})[
        "Item"
    ]
    assert item[al.LOOKUP_KEY_ATTRIBUTE] == "attr#account_id#s:A"
    assert item["ItemType"] == al.LOOKUP_ITEM_TYPE
    assert item["ExpiresAfter"] == 99


def test_a_repeated_sync_leaves_no_duplicates_and_removes_stale_items(tables):
    tracking, _ = tables
    keys = ["account_id", "tags"]
    al.sync_document_lookups(
        tracking, "a.pdf", {"account_id": "A", "tags": ["x", "y"]}, keys
    )
    al.sync_document_lookups(
        tracking, "a.pdf", {"account_id": "A", "tags": ["x", "y"]}, keys
    )
    assert len(_lookup_items(tracking, "a.pdf")) == 3
    # A re-upload of the same key with different attributes.
    al.sync_document_lookups(tracking, "a.pdf", {"account_id": "B"}, keys)
    assert _lookup_items(tracking, "a.pdf") == ["attr#account_id#s:B"]
    # A key removed from the index.
    al.sync_document_lookups(tracking, "a.pdf", {"account_id": "B"}, ["tags"])
    assert _lookup_items(tracking, "a.pdf") == []


def test_sync_never_touches_the_document_or_its_run_items(tables):
    tracking, _ = tables
    _put_document(tracking, "a.pdf", {"account_id": "A"})
    tracking.put_item(Item={"PK": "doc#a.pdf", "SK": "run#1", "RecordType": "run"})
    al.sync_document_lookups(tracking, "a.pdf", {"account_id": "A"}, ["account_id"])
    al.sync_document_lookups(tracking, "a.pdf", {}, ["account_id"])
    remaining = tracking.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("PK").eq("doc#a.pdf")
    )["Items"]
    assert sorted(i["SK"] for i in remaining) == ["none", "run#1"]


def test_delete_removes_every_lookup_item_of_the_document(tables):
    tracking, _ = tables
    al.sync_document_lookups(
        tracking, "a.pdf", {"account_id": "A", "t": ["x"]}, ["account_id", "t"]
    )
    al.sync_document_lookups(tracking, "b.pdf", {"account_id": "A"}, ["account_id"])
    assert al.delete_document_lookups(tracking, "a.pdf") == 2
    assert _lookup_items(tracking, "a.pdf") == []
    assert _lookup_items(tracking, "b.pdf") == ["attr#account_id#s:A"]
    assert al.delete_document_lookups(tracking, "a.pdf") == 0


# --- lookup ------------------------------------------------------------------------


def _seed(tracking):
    for key, attrs, profile in (
        ("a.pdf", {"account_id": "ACME-0042"}, "acme"),
        ("b.pdf", {"account_id": "ACME-0042", "tags": ["x"]}, "other"),
        ("c.pdf", {"account_id": "ACME-9999"}, "acme"),
        ("d.pdf", {"account_id": 42}, "acme"),
        ("e.pdf", {"account_id": "ACME-0042"}, None),
    ):
        _put_document(tracking, key, attrs, profile=profile)
        al.sync_document_lookups(tracking, key, attrs, ["account_id", "tags"])


def _found(page):
    return sorted(d["ObjectKey"] for d in page.documents)


def test_lookup_returns_every_matching_document_through_the_index(tables):
    tracking, _ = tables
    _seed(tracking)
    page = al.lookup_documents(
        tracking, "account_id", "ACME-0042", indexed_keys=["account_id"]
    )
    assert _found(page) == ["a.pdf", "b.pdf", "e.pdf"]
    assert page.documents[0]["DocumentAttributes"]["account_id"] == "ACME-0042"
    # Typed: the number 42 is not the string "42".
    assert _found(
        al.lookup_documents(tracking, "account_id", 42, indexed_keys=["account_id"])
    ) == ["d.pdf"]
    assert (
        _found(
            al.lookup_documents(
                tracking, "account_id", "42", indexed_keys=["account_id"]
            )
        )
        == []
    )


def test_a_list_attribute_matches_any_element(tables):
    tracking, _ = tables
    _seed(tracking)
    page = al.lookup_documents(tracking, "tags", "x", indexed_keys=["tags"])
    assert _found(page) == ["b.pdf"]


def test_a_scoped_caller_sees_only_documents_in_scope(tables):
    tracking, _ = tables
    _seed(tracking)
    page = al.lookup_documents(
        tracking,
        "account_id",
        "ACME-0042",
        indexed_keys=["account_id"],
        allowed_config_versions=["acme"],
    )
    # b.pdf is in another profile; e.pdf records no profile, so it fails closed.
    assert _found(page) == ["a.pdf"]
    # Strict tenant isolation's scope for an unscoped caller matches nothing.
    from idp_common.config_scope import STRICT_UNSCOPED_DENY

    assert (
        al.lookup_documents(
            tracking,
            "account_id",
            "ACME-0042",
            indexed_keys=["account_id"],
            allowed_config_versions=[STRICT_UNSCOPED_DENY],
        ).documents
        == []
    )


def test_a_key_that_is_not_indexed_is_refused_rather_than_answered_empty(tables):
    tracking, _ = tables
    _seed(tracking)
    with pytest.raises(al.AttributeNotIndexed):
        al.lookup_documents(tracking, "account_id", "ACME-0042", indexed_keys=["tags"])


def test_a_stale_lookup_item_never_produces_a_wrong_answer(tables):
    """Left behind while the index was switched off, then the document changed."""
    tracking, _ = tables
    _put_document(tracking, "a.pdf", {"account_id": "NEW"})
    tracking.put_item(
        Item={
            "PK": "doc#a.pdf",
            "SK": "attr#account_id#s:OLD",
            al.LOOKUP_KEY_ATTRIBUTE: "attr#account_id#s:OLD",
        }
    )
    tracking.put_item(
        Item={
            "PK": "doc#gone.pdf",
            "SK": "attr#account_id#s:OLD",
            al.LOOKUP_KEY_ATTRIBUTE: "attr#account_id#s:OLD",
        }
    )
    page = al.lookup_documents(
        tracking, "account_id", "OLD", indexed_keys=["account_id"]
    )
    assert page.documents == []


def test_lookup_pages_through_every_match(tables):
    tracking, _ = tables
    for i in range(7):
        key = f"p{i}.pdf"
        _put_document(tracking, key, {"account_id": "A"})
        al.sync_document_lookups(tracking, key, {"account_id": "A"}, ["account_id"])
    seen, start = [], None
    while True:
        page = al.lookup_documents(
            tracking,
            "account_id",
            "A",
            indexed_keys=["account_id"],
            limit=3,
            exclusive_start_key=start,
        )
        seen += [d["ObjectKey"] for d in page.documents]
        start = page.last_key
        if not start:
            break
    assert sorted(seen) == [f"p{i}.pdf" for i in range(7)]


def test_a_start_key_for_another_lookup_is_refused(tables):
    tracking, _ = tables
    forged = {
        "AttributeLookup": "attr#other#s:B",
        "PK": "doc#x",
        "SK": "attr#other#s:B",
    }
    with pytest.raises(al.LookupValueError):
        al.lookup_documents(
            tracking,
            "account_id",
            "A",
            indexed_keys=["account_id"],
            exclusive_start_key=forged,
        )


def test_unsealed_tokens_round_trip():
    key = {"AttributeLookup": "attr#k#s:v", "PK": "doc#x", "SK": "attr#k#s:v"}
    assert al.decode_unsealed_token(al.encode_unsealed_token(key)) == key
    assert al.encode_unsealed_token(None) is None
    with pytest.raises(al.LookupValueError):
        al.decode_unsealed_token("not base64 json!")


# --- the stack-wide setting ------------------------------------------------------------


def test_nothing_is_indexed_by_default(tables):
    _, config = tables
    assert al.IndexedKeysStore(config).get() == []


def test_the_indexed_keys_round_trip_validated_and_sorted(tables):
    _, config = tables
    store = al.IndexedKeysStore(config)
    assert store.put(["tags", "account_id", "tags"], updated_by="me") == [
        "account_id",
        "tags",
    ]
    assert store.get() == ["account_id", "tags"]
    with pytest.raises(al.LookupValueError):
        store.put(["Bad Key"])
    with pytest.raises(al.LookupValueError):
        store.put([f"k{i}" for i in range(al.MAX_INDEXED_KEYS + 1)])
    with pytest.raises(al.LookupValueError):
        store.put("account_id")


def test_the_setting_is_not_read_as_a_configuration_profile():
    """Profile listings and the rollback detector read keys beginning `Config`."""
    assert not al.SETTINGS_CONFIGURATION_KEY.startswith("Config")


def test_a_hand_edited_bad_entry_does_not_stop_intake(tables):
    _, config = tables
    config.put_item(
        Item={
            "Configuration": al.SETTINGS_CONFIGURATION_KEY,
            "IndexedKeys": ["ok", "Bad Key", 3],
        }
    )
    assert al.IndexedKeysStore(config).get() == ["ok"]


# --- backfill --------------------------------------------------------------------------


def test_backfill_indexes_old_documents_and_removes_orphans(tables):
    tracking, _ = tables
    _put_document(tracking, "old.pdf", {"account_id": "A"}, expires=1234)
    _put_document(tracking, "plain.pdf", None)
    # An orphan: its document no longer has the attribute.
    tracking.put_item(
        Item={
            "PK": "doc#plain.pdf",
            "SK": "attr#account_id#s:Z",
            al.LOOKUP_KEY_ATTRIBUTE: "attr#account_id#s:Z",
        }
    )
    dry = al.backfill_lookups(tracking, ["account_id"], dry_run=True)
    assert (dry.written, dry.deleted) == (1, 1)
    assert _lookup_items(tracking, "old.pdf") == []

    result = al.backfill_lookups(tracking, ["account_id"])
    assert (result.written, result.deleted) == (1, 1)
    assert _lookup_items(tracking, "old.pdf") == ["attr#account_id#s:A"]
    assert _lookup_items(tracking, "plain.pdf") == []
    item = tracking.get_item(Key={"PK": "doc#old.pdf", "SK": "attr#account_id#s:A"})[
        "Item"
    ]
    assert item["ExpiresAfter"] == 1234

    # Clearing every key and backfilling removes every lookup item.
    al.backfill_lookups(tracking, [])
    assert _lookup_items(tracking, "old.pdf") == []


# --- the tracking-table service: intake and reprocess write through it ------------


def _service(tracking):
    from idp_common.dynamodb.client import DynamoDBClient
    from idp_common.dynamodb.service import DocumentDynamoDBService

    return DocumentDynamoDBService(
        dynamodb_client=DynamoDBClient(table_name=tracking.name, region="us-east-1")
    )


def _document(key="a.pdf", attributes=None):
    from idp_common.models import Document, Status

    return Document(
        id=key,
        input_key=key,
        status=Status.QUEUED,
        queued_time="2026-12-01T00:00:00+00:00",
        initial_event_time="2026-12-01T00:00:00+00:00",
        attributes=dict(attributes or {}),
    )


def _partition(tracking, key):
    return sorted(
        i["SK"]
        for i in tracking.query(
            KeyConditionExpression=boto3.dynamodb.conditions.Key("PK").eq(f"doc#{key}")
        )["Items"]
    )


def test_create_document_writes_lookup_items_for_the_indexed_keys(tables):
    tracking, _ = tables
    _service(tracking).create_document(
        _document(attributes={"account_id": "A", "x": "y"}),
        expires_after=77,
        indexed_attribute_keys=["account_id"],
    )
    assert _partition(tracking, "a.pdf") == ["attr#account_id#s:A", "none"]
    page = al.lookup_documents(tracking, "account_id", "A", indexed_keys=["account_id"])
    assert [d["ObjectKey"] for d in page.documents] == ["a.pdf"]


def test_with_nothing_indexed_create_document_writes_only_what_it_always_did(tables):
    tracking, _ = tables
    service = _service(tracking)
    service.create_document(_document(attributes={"account_id": "A"}))
    service.create_document(
        _document("b.pdf", {"account_id": "A"}), indexed_attribute_keys=[]
    )
    assert _partition(tracking, "a.pdf") == ["none"]
    assert _partition(tracking, "b.pdf") == ["none"]


def test_a_failed_lookup_sync_does_not_fail_the_create(tables, monkeypatch, caplog):
    tracking, _ = tables

    def broken(*_a, **_k):
        raise RuntimeError("throttled ACME-0042")

    monkeypatch.setattr(al, "sync_document_lookups", broken)
    key = _service(tracking).create_document(
        _document(attributes={"account_id": "ACME-0042"}),
        indexed_attribute_keys=["account_id"],
    )
    assert key == "a.pdf"
    assert _partition(tracking, "a.pdf") == ["none"]
    # The log names the error class, never the message (it could echo a value).
    assert "RuntimeError" in caplog.text and "ACME-0042" not in caplog.text


def test_a_failed_lookup_sync_is_reported_to_the_caller(tables, monkeypatch):
    """The callback is how intake and reprocess publish `AttributeLookupSyncFailed`."""
    tracking, _ = tables

    def broken(*_a, **_k):
        raise RuntimeError("throttled")

    monkeypatch.setattr(al, "sync_document_lookups", broken)
    reported = []
    key = _service(tracking).create_document(
        _document(attributes={"account_id": "A"}),
        indexed_attribute_keys=["account_id"],
        on_lookup_sync_failure=lambda: reported.append(True),
    )
    assert key == "a.pdf"
    assert reported == [True]


def test_a_successful_lookup_sync_is_not_reported(tables):
    tracking, _ = tables
    reported = []
    _service(tracking).create_document(
        _document(attributes={"account_id": "A"}),
        indexed_attribute_keys=["account_id"],
        on_lookup_sync_failure=lambda: reported.append(True),
    )
    assert reported == []
    assert _partition(tracking, "a.pdf") == ["attr#account_id#s:A", "none"]


def test_a_raising_failure_callback_does_not_fail_the_create(tables, monkeypatch):
    tracking, _ = tables

    def broken(*_a, **_k):
        raise RuntimeError("throttled")

    def callback():
        raise RuntimeError("cloudwatch down")

    monkeypatch.setattr(al, "sync_document_lookups", broken)
    key = _service(tracking).create_document(
        _document(attributes={"account_id": "A"}),
        indexed_attribute_keys=["account_id"],
        on_lookup_sync_failure=callback,
    )
    assert key == "a.pdf"
