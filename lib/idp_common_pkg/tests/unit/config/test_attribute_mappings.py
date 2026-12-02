# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Configuration attribute mappings (#1851): the precedence table and the store.

An attribute mapping makes the producer's profile claim when upload metadata names
none, and every later rule weighs that claim as it weighs metadata. These tests
drive the real ``resolve_config_assignment``; the store runs against moto.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common.config.attribute_mappings import (
    AttributeMappingStore,
    find_matches,
    mapping_rejection_reason,
)
from idp_common.config.prefix_mappings import (
    PRECEDENCE_METADATA,
    PRECEDENCE_REJECT,
    SOURCE_ACTIVE_PROFILE,
    SOURCE_ATTRIBUTE_MAPPING,
    SOURCE_METADATA,
    SOURCE_PREFIX_MAPPING,
    SOURCE_REJECTED,
    PrefixMappingStore,
    resolve_config_assignment,
)

pytestmark = pytest.mark.unit

BORDEREAU = {
    "attributeKey": "document_type",
    "attributeValue": "bordereau",
    "configProfile": "bordereaux",
}


def _resolve(key="in/x.pdf", **kwargs):
    kwargs.setdefault("active_profile", lambda: "active")
    return resolve_config_assignment(key, **kwargs)


# --- the precedence table ----------------------------------------------------------


def test_with_no_attributes_or_no_mappings_nothing_changes():
    for attrs, maps in (
        (None, [BORDEREAU]),
        ({"document_type": "bordereau"}, None),
        ({}, []),
    ):
        plain = _resolve()
        assert _resolve(attributes=attrs, attribute_mappings=maps) == plain
        assert plain.source == SOURCE_ACTIVE_PROFILE


def test_an_attribute_mapping_assigns_the_profile_when_nothing_else_does():
    a = _resolve(
        attributes={"document_type": "bordereau"}, attribute_mappings=[BORDEREAU]
    )
    assert (a.profile, a.source, a.mapping_attribute) == (
        "bordereaux",
        SOURCE_ATTRIBUTE_MAPPING,
        "document_type",
    )
    # The value is document data: the reason names the key only.
    assert "bordereau'" not in a.reason and "'document_type'" in a.reason


def test_upload_metadata_naming_a_profile_beats_an_attribute_mapping():
    a = _resolve(
        metadata_profile="claims",
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
    )
    assert (a.profile, a.source) == ("claims", SOURCE_METADATA)


def test_values_are_typed_and_a_list_matches_on_any_element():
    numeric = {**BORDEREAU, "attributeKey": "tier", "attributeValue": 1}
    assert find_matches({"tier": "1"}, [numeric]) == []
    assert len(find_matches({"tier": 1}, [numeric])) == 1
    assert len(find_matches({"document_type": ["x", "bordereau"]}, [BORDEREAU])) == 1
    assert find_matches({"document_type": "Bordereau"}, [BORDEREAU]) == []


def test_a_disabled_attribute_mapping_never_matches():
    off = {**BORDEREAU, "enabled": False}
    assert (
        _resolve(
            attributes={"document_type": "bordereau"}, attribute_mappings=[off]
        ).source
        == SOURCE_ACTIVE_PROFILE
    )


def test_a_prefix_mapping_keeps_its_profile_over_an_attribute_claim_by_default():
    """The escape this design closes: an attribute cannot move a document out from
    under a prefix mapping that does not defer to its producer."""
    a = _resolve(
        "finance/x.pdf",
        mappings=[{"prefix": "finance/", "configProfile": "finance"}],
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
    )
    assert (a.profile, a.source, a.conflict) == ("finance", SOURCE_PREFIX_MAPPING, True)


def test_a_prefix_mapping_that_defers_to_metadata_defers_to_the_attribute_claim():
    a = _resolve(
        "finance/x.pdf",
        mappings=[
            {
                "prefix": "finance/",
                "configProfile": "finance",
                "metadataPrecedence": PRECEDENCE_METADATA,
            }
        ],
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
    )
    assert (a.profile, a.source, a.mapping_prefix) == (
        "bordereaux",
        SOURCE_ATTRIBUTE_MAPPING,
        "finance/",
    )


def test_a_reject_mode_prefix_mapping_refuses_a_disagreeing_attribute_claim():
    a = _resolve(
        "finance/x.pdf",
        mappings=[
            {
                "prefix": "finance/",
                "configProfile": "finance",
                "metadataPrecedence": PRECEDENCE_REJECT,
            }
        ],
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
    )
    assert a.rejected and a.source == SOURCE_REJECTED
    assert "attribute mapping on 'document_type'" in a.reason


def test_an_agreeing_attribute_claim_is_not_a_conflict():
    a = _resolve(
        "b/x.pdf",
        mappings=[
            {
                "prefix": "b/",
                "configProfile": "bordereaux",
                "metadataPrecedence": PRECEDENCE_REJECT,
            }
        ],
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
        published_revision=lambda p: None,
    )
    assert (a.profile, a.rejected, a.conflict) == ("bordereaux", False, False)


def test_matches_naming_different_profiles_are_refused_not_guessed():
    other = {
        "attributeKey": "region",
        "attributeValue": "eu",
        "configProfile": "eu-docs",
    }
    a = _resolve(
        attributes={"document_type": "bordereau", "region": "eu"},
        attribute_mappings=[BORDEREAU, other],
    )
    assert a.rejected and a.conflict and a.profile is None
    same = {**other, "configProfile": "bordereaux"}
    b = _resolve(
        attributes={"document_type": "bordereau", "region": "eu"},
        attribute_mappings=[BORDEREAU, same],
    )
    assert b.profile == "bordereaux" and not b.rejected


def test_a_mapping_to_a_missing_profile_refuses_the_document():
    a = _resolve(
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
        profile_exists=lambda p: False,
    )
    assert a.rejected and a.unresolvable


def test_internal_producers_are_exempt_from_attribute_mappings_too():
    a = _resolve(
        submission_source="pii-anonymizer",
        metadata_profile="companion",
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
    )
    assert a.profile == "companion"


def test_a_scoped_caller_cannot_reach_an_out_of_scope_profile_through_an_attribute():
    a = _resolve(
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
        allowed_profiles=["acme-*"],
    )
    assert a.scope_denied and a.profile is None
    # Even where a prefix mapping wins, the claim would still be stamped and could
    # apply on a fail-open ingest, so it is checked too.
    b = _resolve(
        "acme/x.pdf",
        mappings=[{"prefix": "acme/", "configProfile": "acme-docs"}],
        attributes={"document_type": "bordereau"},
        attribute_mappings=[BORDEREAU],
        allowed_profiles=["acme-*"],
    )
    assert b.scope_denied
    ok = _resolve(
        attributes={"document_type": "bordereau"},
        attribute_mappings=[{**BORDEREAU, "configProfile": "acme-b"}],
        allowed_profiles=["acme-*"],
    )
    assert ok.profile == "acme-b" and not ok.scope_denied


# --- the store ------------------------------------------------------------------


@pytest.fixture
def table():
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="cfg",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )


def test_the_store_round_trips_typed_values_with_history(table):
    store = AttributeMappingStore(table)
    store.put("tier", 1, "gold", actor="admin@example.com")
    store.put("tier", "1", "silver", actor="admin@example.com")
    assert {(m["attributeValue"], m["configProfile"]) for m in store.list()} == {
        (1, "gold"),
        ("1", "silver"),
    }
    store.put("tier", 1, "platinum", actor="admin@example.com")
    assert store.get("tier", 1)["configProfile"] == "platinum"
    assert store.delete("tier", "1") is True and store.delete("tier", "1") is False
    history = store.history(limit=10)["entries"]
    assert [e["action"] for e in history] == ["delete", "update", "create", "create"]
    # Its own item and log: the prefix mappings are untouched.
    assert PrefixMappingStore(table).list() == []
    assert PrefixMappingStore(table).history()["entries"] == []


def test_the_store_refuses_what_could_never_match(table):
    store = AttributeMappingStore(table)
    for key, value in (("Bad Key", "x"), ("k", {"a": 1}), ("k", "x" * 600)):
        assert mapping_rejection_reason(key, value)
        with pytest.raises(ValueError):
            store.put(key, value, "p")
    with pytest.raises(ValueError):
        store.put("k", "x", "")


def test_neither_key_is_read_as_a_configuration_profile():
    from idp_common.config.attribute_mappings import (
        ATTRIBUTE_MAP_HISTORY_HEAD,
        ATTRIBUTE_MAP_INDEX_KEY,
    )

    for key in (ATTRIBUTE_MAP_INDEX_KEY, ATTRIBUTE_MAP_HISTORY_HEAD):
        assert not key.startswith("Config#")


def test_a_stored_entry_carrying_a_revision_loads_and_cannot_pin_it(table):
    """Attribute mappings follow the published revision and never pin one. An entry
    written with a ``configRevision`` (no API ever set one, but the field used to be
    stored) still loads, and the revision neither appears nor reaches routing, where
    it would pin a revision retention does not know a mapping depends on."""
    from idp_common.config.attribute_mappings import ATTRIBUTE_MAP_INDEX_KEY

    store = AttributeMappingStore(table)
    store.put("document_type", "bordereau", "bordereaux", actor="admin@example.com")
    item = table.get_item(Key={"Configuration": ATTRIBUTE_MAP_INDEX_KEY})["Item"]
    item["Mappings"][0]["configRevision"] = 3
    table.put_item(Item=item)

    (entry,) = store.list()
    assert "configRevision" not in entry
    assert entry["configProfile"] == "bordereaux"

    a = _resolve(
        attributes={"document_type": "bordereau"},
        attribute_mappings=store.list(),
        published_revision=lambda _p: 9,
    )
    assert (a.profile, a.source) == ("bordereaux", SOURCE_ATTRIBUTE_MAPPING)
    # Passed through unpinned, as for upload metadata naming only a profile.
    assert a.revision is None


def test_matches_on_one_profile_are_not_split_by_a_stale_revision():
    """Two matches naming the same profile agree, whatever revision a stored entry
    once carried, so the document is not refused as a conflict."""
    a = _resolve(
        attributes={"document_type": "bordereau", "region": "eu"},
        attribute_mappings=[
            {**BORDEREAU, "configRevision": 3},
            {
                "attributeKey": "region",
                "attributeValue": "eu",
                "configProfile": "bordereaux",
            },
        ],
    )
    assert not a.rejected
    assert a.profile == "bordereaux"
