# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``document_history.reader`` and ``document_history.legacy``: the history read."""

import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.document_history import (
    DocumentHistoryEntry,
    DocumentHistoryStore,
    HistoryKind,
    decode_unsealed_token,
    encode_unsealed_token,
    list_history,
    list_history_page,
)
from idp_common.dynamodb.client import DynamoDBClient

from ._table import REGION, TRACKING_TABLE, create_tracking_table

HITL_TABLE = "hitl-test"
BUCKET = "out-bucket"
KEY = "inv.pdf"


@pytest.fixture()
def env():
    with mock_aws():
        tracking = create_tracking_table()
        hitl = create_tracking_table(HITL_TABLE)
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        tracking.put_item(
            Item={"PK": f"doc#{KEY}", "SK": "none", "ObjectKey": KEY, "Sections": []}
        )
        yield {
            "tracking": tracking,
            "hitl": hitl,
            "s3": s3,
            "tc": DynamoDBClient(table_name=TRACKING_TABLE, region=REGION),
            "hc": DynamoDBClient(table_name=HITL_TABLE, region=REGION),
        }


def _record(env, event, ms, source_id=None, **kw):
    entry = DocumentHistoryEntry.new(
        KEY,
        event,
        source="doc",
        source_id=source_id or f"s{ms}",
        now_ms=ms,
        **kw,
    )
    store = DocumentHistoryStore(TRACKING_TABLE, client=env["tc"])
    assert store.record(entry, expires_after=None)
    return entry


def _read(env, kind=HistoryKind.ALL, limit=50, position=None, **kw):
    return list_history(
        env["tc"], KEY, kind, limit, position, hitl=env["hc"], s3=env["s3"], **kw
    )


def _all(env, kind=HistoryKind.ALL, limit=50):
    entries, position, pages = [], None, 0
    while True:
        read = _read(env, kind, limit, position)
        entries += read.entries
        pages += 1
        position = read.next_position
        if position is None or pages > 50:
            return entries, pages


def _section(env, section_id, history):
    key = f"{KEY}/sections/{section_id}/result.json"
    env["s3"].put_object(
        Bucket=BUCKET,
        Key=key,
        Body=json.dumps({"inference_result": {}, "_editHistory": history}),
    )
    return {"Id": section_id, "OutputJSONUri": f"s3://{BUCKET}/{key}"}


def _seed_legacy(env, *, mark=False):
    """One record in each legacy source; ``mark`` marks each as mirrored."""
    marker = {"historyId": "h1"} if mark else {}
    sections = [
        _section(
            env,
            "1",
            [
                {
                    "timestamp": "2026-01-01T10:00:00Z",
                    "editedBy": "ann",
                    "predictionEdits": {
                        "changedFields": ["Total"],
                        "changeCount": 1,
                        "diffs": {"Total": {"originalValue": "1", "newValue": "2"}},
                    },
                    "baselineEdits": {
                        "changedFields": [],
                        "changeCount": 0,
                        "diffs": {},
                    },
                    **marker,
                }
            ],
        )
    ]
    env["tracking"].put_item(
        Item={
            "PK": f"doc#{KEY}",
            "SK": "none",
            "ObjectKey": KEY,
            "Sections": sections,
            "HITLReviewHistory": [
                {
                    "sectionId": "2",
                    "reviewedBy": "rev",
                    "reviewedByEmail": "rev@example.com",
                    "reviewedAt": "2026-01-02T10:00:00+00:00",
                    **marker,
                },
                {
                    "action": "skip_all",
                    "sectionId": "ALL_SKIPPED",
                    "reviewedBy": "adm",
                    "reviewedAt": "2026-01-03T10:00:00+00:00",
                    "reason": "duplicate",
                    "resubmitted": False,
                    "jobId": "job-1",
                    **marker,
                },
            ],
        }
    )
    cycle = "0" * 21
    env["hitl"].put_item(
        Item={
            "PK": f"DOC#{KEY}",
            "SK": f"H#{cycle}#{1767434400000:013d}#ab12",
            "At": "2026-01-03T10:00:00.000Z",
            "Event": "claimed",
            "Actor": "rev@example.com",
            "Details": {"queue": "q1"},
            **({"Mirrored": True} if mark else {}),
        }
    )
    env["hitl"].put_item(
        Item={
            "PK": f"DOC#{KEY}",
            "SK": "ITEM",
            "CycleId": cycle,
            "RecordedResults": [
                {
                    "ReviewResult": "accepted",
                    "ReviewedBy": "rev@example.com",
                    "ReviewedAt": "2026-01-04T10:00:00Z",
                    "ReviewNote": "looks right",
                    "ReviewQueue": "q1",
                }
            ],
        }
    )


@pytest.mark.unit
class TestHistoryPhase:
    def test_newest_first_one_query(self, env):
        for ms in (1_000, 3_000, 2_000):
            _record(env, "uploaded", ms)
        spy = MagicMock(wraps=env["tc"])
        read = list_history(spy, KEY, HistoryKind.ALL, 2, hitl=None, s3=env["s3"])
        assert [e.at_ms for e in read.entries] == [3_000, 2_000]
        assert spy.query.call_count == 1
        assert spy.query.call_args.kwargs["scan_index_forward"] is False
        spy.scan.assert_not_called()
        spy.scan_all.assert_not_called()
        assert read.next_position["p"] == "h"
        rest = list_history(
            spy, KEY, HistoryKind.ALL, 2, read.next_position, s3=env["s3"]
        )
        assert [e.at_ms for e in rest.entries] == [1_000]
        assert rest.next_position is None
        spy.scan.assert_not_called()

    def test_kind_filters_server_side(self, env):
        _record(env, "uploaded", 1_000)
        _record(env, "field_edited", 2_000, details={"section_id": "1"})
        _record(env, "completed", 3_000)
        spy = MagicMock(wraps=env["tc"])
        read = list_history(spy, KEY, HistoryKind.FIELD_EDITS, 50, s3=env["s3"])
        assert [e.event for e in read.entries] == ["field_edited"]
        first = spy.query.call_args_list[0]
        assert first.kwargs["filter_expression"].startswith("#e IN (")
        assert ":e0" in first.args[2] and first.args[1] == {"#e": "Event"}
        review = _read(env, HistoryKind.REVIEW_RESULTS)
        assert [e.event for e in review.entries] == ["completed"]

    def test_a_filtered_page_may_be_empty_with_a_next_position(self, env):
        for ms in range(1_000, 6_000, 1_000):
            _record(env, "uploaded", ms)
        _record(env, "field_edited", 500)
        read = _read(env, HistoryKind.FIELD_EDITS, limit=2)
        assert read.entries == [] and read.next_position["p"] == "h"
        entries, _ = _all(env, HistoryKind.FIELD_EDITS, limit=2)
        assert [e.at_ms for e in entries] == [500]

    def test_entries_round_trip_to_the_api_shape(self, env):
        entry = _record(env, "completed", 1_000, actor="a@example.com", cycle_id="c")
        api = _read(env).entries[0].to_api()
        assert api["id"] == entry.id and api["actor"] == "a@example.com"
        assert api["legacy"] is False and api["cycleId"] == "c"

    def test_an_unknown_stored_event_is_skipped(self, env):
        _record(env, "uploaded", 1_000)
        env["tracking"].put_item(
            Item={"PK": f"doc#{KEY}", "SK": "hist#0000000002000#doc#x", "Event": "zap"}
        )
        assert [e.event for e in _read(env).entries] == ["uploaded"]

    @pytest.mark.parametrize(
        "position",
        [
            {"p": "h", "k": {"PK": "doc#other.pdf", "SK": "hist#1"}},
            {"p": "h", "k": {"PK": f"doc#{KEY}", "SK": "run#1"}},
            {"p": "h", "k": "x"},
            {"p": "l", "o": -1},
            {"p": "l", "o": True},
            {"p": "z"},
        ],
    )
    def test_a_position_for_another_listing_is_refused(self, env, position):
        with pytest.raises(ValueError, match="^BAD_CURSOR"):
            _read(env, position=position)

    def test_limit_is_bounded(self, env):
        for ms in range(1, 205):
            _record(env, "uploaded", ms)
        assert len(_read(env, limit=500).entries) == 200
        assert len(_read(env, limit=0).entries) == 1
        with pytest.raises(ValueError, match="^BAD_ARGUMENT"):
            _read(env, limit="many")


@pytest.mark.unit
class TestLegacyPhase:
    def test_legacy_phase_after_history_exhausted(self, env):
        _seed_legacy(env)
        _record(env, "uploaded", 9_999_999_999_999)
        read = _read(env, limit=1)
        assert [e.event for e in read.entries] == ["uploaded"]
        # A full page ends the history phase without reading the legacy sources.
        assert read.next_position == {"p": "l", "o": 0}
        entries, _ = _all(env, limit=1)
        assert entries[0].legacy is False
        assert all(e.legacy for e in entries[1:]) and len(entries) == 6

    def test_legacy_fills_the_rest_of_the_last_history_page(self, env):
        _seed_legacy(env)
        _record(env, "uploaded", 9_999_999_999_999)
        read = _read(env, limit=50)
        assert len(read.entries) == 6 and read.next_position is None

    def test_each_legacy_source_mapped(self, env):
        _seed_legacy(env)
        by_event = {e.event: e for e in _read(env).entries}
        assert set(by_event) == {
            "field_edited",
            "section_reviewed",
            "skip_all",
            "claimed",
            "completed",
        }
        assert all(e.legacy and e.source == "legacy" for e in by_event.values())
        edit = by_event["field_edited"]
        assert edit.actor == "ann"
        assert edit.details["section_id"] == "1"
        assert edit.details["changes"] == [{"field": "Total", "from": "1", "to": "2"}]
        assert edit.details["change_count"] == 1
        assert edit.details["baseline"] is False
        assert edit.details["history_id"] == edit.source_id
        section = by_event["section_reviewed"]
        assert section.actor == "rev@example.com"
        assert section.details == {"section_id": "2"}
        skip = by_event["skip_all"]
        assert skip.details == {
            "reason": "duplicate",
            "job_id": "job-1",
            "resubmitted": False,
        }
        claimed = by_event["claimed"]
        assert claimed.details == {"queue": "q1"} and claimed.cycle_id == "0" * 21
        assert claimed.at_ms == 1767434400000
        completed = by_event["completed"]
        assert completed.details["review"]["review_result"] == "accepted"
        assert completed.details["review"]["review_note"] == "looks right"
        assert completed.actor == "rev@example.com"
        # Newest first across the sources.
        assert [e.at_ms for e in _read(env).entries] == sorted(
            (e.at_ms for e in by_event.values()), reverse=True
        )

    def test_legacy_marked_entries_skipped(self, env):
        _seed_legacy(env, mark=True)
        events = [e.event for e in _read(env).entries]
        # Only the queue item's results remain: they have no marker of their own and
        # the document has no native result entry.
        assert events == ["completed"]

    def test_recorded_results_only_without_native_results(self, env):
        _seed_legacy(env)
        assert "completed" in [e.event for e in _read(env).entries if e.legacy]
        _record(env, "completed", 1_000, details={"review": {"review_result": "x"}})
        legacy_events = [e.event for e in _read(env).entries if e.legacy]
        assert "completed" not in legacy_events
        assert "claimed" in legacy_events

    def test_legacy_kind_filter(self, env):
        _seed_legacy(env)
        assert [e.event for e in _read(env, HistoryKind.FIELD_EDITS).entries] == [
            "field_edited"
        ]
        assert [e.event for e in _read(env, HistoryKind.REVIEW_RESULTS).entries] == [
            "completed"
        ]

    def test_legacy_offset_paging(self, env):
        _seed_legacy(env)
        whole = [e.id for e in _read(env).entries]
        read = _read(env, limit=2)
        assert read.next_position == {"p": "l", "o": 2}
        paged, pages = [e.id for e in read.entries], 1
        position = read.next_position
        while position:
            read = _read(env, limit=2, position=position)
            paged += [e.id for e in read.entries]
            position = read.next_position
            pages += 1
        assert paged == whole and pages == 3

    def test_no_hitl_table_reads_only_the_row_and_s3(self, env):
        _seed_legacy(env)
        read = list_history(env["tc"], KEY, s3=env["s3"])
        assert {e.event for e in read.entries} == {
            "field_edited",
            "section_reviewed",
            "skip_all",
        }

    def test_an_unknown_legacy_event_is_skipped(self, env):
        env["tracking"].put_item(
            Item={
                "PK": f"doc#{KEY}",
                "SK": "none",
                "HITLReviewHistory": [
                    {"action": "teleported", "reviewedAt": "2026-01-01T00:00:00Z"}
                ],
            }
        )
        env["hitl"].put_item(
            Item={
                "PK": f"DOC#{KEY}",
                "SK": f"H#{'0' * 21}#{1:013d}#ab12",
                "At": "x",
                "Event": "assigned",
            }
        )
        assert _read(env).entries == []

    def test_an_unreadable_section_is_skipped(self, env):
        env["tracking"].put_item(
            Item={
                "PK": f"doc#{KEY}",
                "SK": "none",
                "Sections": [{"Id": "1", "OutputJSONUri": f"s3://{BUCKET}/missing"}],
            }
        )
        assert _read(env, HistoryKind.FIELD_EDITS).entries == []


@pytest.mark.unit
class TestUnsealedTokens:
    def test_round_trip(self, env):
        for ms in (1_000, 2_000, 3_000):
            _record(env, "uploaded", ms)
        page = list_history_page(env["tc"], KEY, limit=2, s3=env["s3"])
        assert len(page.entries) == 2 and page.next_token
        assert decode_unsealed_token(page.next_token)["p"] == "h"
        rest = list_history_page(
            env["tc"], KEY, limit=2, next_token=page.next_token, s3=env["s3"]
        )
        assert [e.at_ms for e in rest.entries] == [1_000] and rest.next_token is None

    def test_encode_none(self):
        assert encode_unsealed_token(None) is None
        assert decode_unsealed_token(None) is None

    @pytest.mark.parametrize("token", ["%%%", "bm90IGpzb24=", "WzFd", "x" * 5000])
    def test_a_bad_token_is_refused(self, token):
        with pytest.raises(ValueError, match="^BAD_CURSOR"):
            decode_unsealed_token(token)
