# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Finding and deleting the reporting objects of given documents."""

from __future__ import annotations

import datetime
import io

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from idp_common.reporting import document_objects as d
from idp_common.reporting.object_names import (
    encode_name_component,
    legacy_document_name,
)

pytestmark = pytest.mark.unit

BUCKET = "reporting"
RUN = "lending-20261224-120000"
# A second run whose id starts with the first one's, and a folder with the same
# characters after a separator: neither may be touched when RUN is cleaned.
LONGER_RUN = f"{RUN}-20261224-120001"
RUN_DOCS = [f"{RUN}/inbox/a.pdf", f"{RUN}/b.pdf"]
OTHER_DOCS = [f"{LONGER_RUN}/inbox/a.pdf", f"{RUN}x/b.pdf", "inbox/a.pdf"]


def _parquet(document_ids):
    table = pa.table(
        {"document_id": list(document_ids), "value": [1] * len(document_ids)}
    )
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    return buffer.getvalue()


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def _put(s3, key, document_ids, *, owner=None):
    kwargs = {"Metadata": {d.OWNER_METADATA_KEY: owner}} if owner else {}
    s3.put_object(Bucket=BUCKET, Key=key, Body=_parquet(document_ids), **kwargs)


def _current_keys(document_id, day="2026-12-24"):
    name = encode_name_component(document_id)
    return [
        f"evaluation_metrics/document_metrics/date={day}/{name}_20261224_results.parquet",
        f"document_sections/invoice/date={day}/{name}_section_1.parquet",
        f"metering/date={day}/hour=13/{name}_exec_x_results.parquet",
        f"document_reviews/date={day}/{name}.parquet",
    ]


def _legacy_key(document_id, day="2026-12-24"):
    return (
        f"evaluation_metrics/section_metrics/date={day}/"
        f"{legacy_document_name(document_id)}_20261224_results.parquet"
    )


def _all_keys(s3):
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
        keys += [item["Key"] for item in page.get("Contents") or []]
    return set(keys)


def test_a_runs_objects_are_deleted_and_no_one_elses(s3):
    # A document whose encoded name extends a deleted one's: matching by name
    # prefix would take it.
    extended = f"{RUN_DOCS[0]}.v2"
    for document_id in RUN_DOCS + OTHER_DOCS + [extended]:
        for key in _current_keys(document_id):
            _put(s3, key, [document_id])
    s3.put_object(Bucket=BUCKET, Key="athena-results/q.csv", Body=b"x")
    before = _all_keys(s3)

    result = d.delete_document_objects(s3, BUCKET, RUN_DOCS)

    expected = {key for doc in RUN_DOCS for key in _current_keys(doc)}
    assert set(result.deleted) == expected
    assert _all_keys(s3) == before - expected
    assert result.unverified == []


def test_a_legacy_name_is_deleted_only_once_its_rows_are_confirmed(s3):
    mine = _legacy_key(RUN_DOCS[0])
    _put(s3, mine, [RUN_DOCS[0]])
    # The same earlier name held by another document's rows: `a/b_c` and `a_b/c`
    # share it.
    impostor_id = RUN_DOCS[0].replace("/", "_", 1)
    shared = _legacy_key(RUN_DOCS[0], day="2026-12-25")
    _put(s3, shared, [impostor_id])

    result = d.delete_document_objects(s3, BUCKET, RUN_DOCS)

    assert result.deleted == [mine]
    assert shared in _all_keys(s3)


def test_an_unreadable_legacy_object_is_left_and_reported(s3):
    key = _legacy_key(RUN_DOCS[1])
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"not parquet")

    result = d.delete_document_objects(s3, BUCKET, RUN_DOCS)

    assert result.deleted == []
    assert result.unverified == [key]
    assert key in _all_keys(s3)


def test_owner_metadata_decides_without_reading_the_rows(s3):
    key = _legacy_key(RUN_DOCS[1])
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=b"not parquet",
        Metadata={d.OWNER_METADATA_KEY: d._digest(RUN_DOCS[1])},
    )
    assert d.delete_document_objects(s3, BUCKET, RUN_DOCS).deleted == [key]


def test_the_date_window_bounds_what_is_listed(s3):
    inside = _current_keys(RUN_DOCS[0], day="2026-12-24")
    outside = _current_keys(RUN_DOCS[0], day="2026-11-01")
    for key in inside + outside:
        _put(s3, key, [RUN_DOCS[0]])

    result = d.delete_document_objects(
        s3,
        BUCKET,
        RUN_DOCS,
        since=datetime.date(2026, 12, 23),
        until=datetime.date(2026, 12, 25),
    )

    assert set(result.deleted) == set(inside)
    assert set(outside) <= _all_keys(s3)


def test_dry_run_deletes_nothing(s3):
    for key in _current_keys(RUN_DOCS[0]):
        _put(s3, key, [RUN_DOCS[0]])
    before = _all_keys(s3)
    result = d.delete_document_objects(s3, BUCKET, RUN_DOCS, dry_run=True)
    assert len(result.deleted) == len(_current_keys(RUN_DOCS[0]))
    assert _all_keys(s3) == before


@pytest.mark.parametrize(
    "value", ["inbox/a.pdf", f"{RUN}/inbox/a b.pdf", ".hidden/x", "é/ü.pdf", "a~b"]
)
def test_decoding_reverses_the_writers_encoding(value):
    assert d.decode_name_component(encode_name_component(value)) == value


def test_a_digest_name_does_not_decode():
    long_id = "é" * 400
    encoded = encode_name_component(long_id)
    assert encoded.startswith("~h")
    assert d.decode_name_component(encoded) is None


def test_the_sweep_deletes_only_objects_of_runs_that_are_gone(s3):
    live_run = "w2-20261224-130000"
    live_doc = f"{live_run}/a.pdf"
    for document_id in RUN_DOCS + OTHER_DOCS + [live_doc]:
        for key in _current_keys(document_id):
            _put(s3, key, [document_id])
    gone_legacy = _legacy_key(RUN_DOCS[0])
    _put(s3, gone_legacy, [RUN_DOCS[0]])
    live_legacy = _legacy_key(live_doc)
    _put(s3, live_legacy, [live_doc])
    long_id = f"{RUN}/" + "é" * 400
    digest_key = (
        f"document_reviews/date=2026-12-24/{encode_name_component(long_id)}.parquet"
    )
    _put(s3, digest_key, [long_id])

    existing = {live_run}
    result = d.delete_deleted_runs_objects(
        s3, BUCKET, lambda run_id: run_id in existing, dry_run=False
    )

    # Every document under a run-shaped folder with no run record goes: RUN's and
    # LONGER_RUN's. `<RUN>x` does not have the run-id shape, so it is a customer
    # folder and stays, with the live run and the top-level upload.
    expected = {
        key
        for document_id in RUN_DOCS + [OTHER_DOCS[0]]
        for key in _current_keys(document_id)
    } | {gone_legacy, digest_key}
    assert set(result.deleted) == expected
    remaining = _all_keys(s3)
    assert set(_current_keys(live_doc)) <= remaining
    assert live_legacy in remaining
    assert set(_current_keys("inbox/a.pdf")) <= remaining
    assert set(_current_keys(f"{RUN}x/b.pdf")) <= remaining


def test_the_sweep_defaults_to_a_dry_run(s3):
    for key in _current_keys(RUN_DOCS[0]):
        _put(s3, key, [RUN_DOCS[0]])
    before = _all_keys(s3)
    result = d.delete_deleted_runs_objects(s3, BUCKET, lambda run_id: False)
    assert result.deleted and _all_keys(s3) == before


def test_query_scope_uses_the_same_run_id_pattern():
    from idp_common.agents.analytics import query_scope

    assert query_scope.TEST_RUN_ID_FOLDER_PATTERN == d.TEST_RUN_ID_FOLDER_PATTERN


def test_without_pyarrow_older_names_are_left_and_the_reason_reported(s3, monkeypatch):
    key = _legacy_key(RUN_DOCS[0])
    _put(s3, key, [RUN_DOCS[0]])
    current = _current_keys(RUN_DOCS[1])[0]
    # The owner metadata the writer stamps decides without reading the rows.
    _put(s3, current, [RUN_DOCS[1]], owner=d._digest(RUN_DOCS[1]))
    monkeypatch.setattr(d, "parquet_reader_available", lambda: False)
    monkeypatch.setattr(d, "stored_document_ids", lambda *a: None)

    result = d.delete_document_objects(s3, BUCKET, RUN_DOCS)
    assert result.deleted == [current]
    assert result.unverified == [key]
    assert result.reader_missing is True

    sweep = d.delete_deleted_runs_objects(s3, BUCKET, lambda run_id: False)
    assert sweep.unverified == [key]
    assert sweep.to_dict()["readerMissing"] is True


def test_an_earlier_name_sharing_a_current_names_first_part_is_not_taken(s3):
    """`inbox_invoice.pdf_...` is `inbox/invoice.pdf`'s earlier name, and its first
    part is the current name of a document called `inbox`."""
    theirs = "evaluation_metrics/document_metrics/date=2026-12-24/inbox_invoice.pdf_x_results.parquet"
    _put(s3, theirs, ["inbox/invoice.pdf"])
    mine = "evaluation_metrics/document_metrics/date=2026-12-24/inbox_y_results.parquet"
    _put(s3, mine, ["inbox"], owner=d._digest("inbox"))

    result = d.delete_document_objects(s3, BUCKET, ["inbox"])

    assert result.deleted == [mine]
    assert theirs in _all_keys(s3)


def test_the_sweep_lists_the_runs_it_treats_as_deleted(s3):
    for document_id in RUN_DOCS + ["inbox/a.pdf"]:
        _put(s3, _current_keys(document_id)[0], [document_id])
    result = d.delete_deleted_runs_objects(s3, BUCKET, lambda run_id: False)
    assert result.runs == [RUN]
    assert result.to_dict()["runs"] == [RUN]


def test_the_sweep_confirms_a_current_name_before_choosing_it(s3):
    key = _current_keys(RUN_DOCS[0])[0]
    # Named for RUN's document, but holding another document's rows.
    _put(s3, key, ["somewhere/else.pdf"])
    result = d.delete_deleted_runs_objects(s3, BUCKET, lambda run_id: False)
    assert key not in result.deleted
