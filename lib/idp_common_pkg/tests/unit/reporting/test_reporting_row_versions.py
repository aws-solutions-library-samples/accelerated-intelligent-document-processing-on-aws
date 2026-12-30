# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deleting reporting rows deletes every version of the objects that hold them.

The reporting bucket is versioned. A ``DeleteObjects`` call without a version id
only writes a delete marker, and the rows stay recoverable as a noncurrent
version until the lifecycle rule expires it (``DataRetentionInDays``, a year by
default). These tests run against a versioned moto bucket and read the bucket's
versions back, which is the only place that leftover is visible: a current-object
listing reports the key as gone either way.
"""

from __future__ import annotations

import io
import os
from unittest.mock import MagicMock, patch

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from idp_common.models import Document, Section
from idp_common.reporting import document_objects as d
from idp_common.reporting.object_names import (
    encode_name_component,
    legacy_document_name,
)
from idp_common.reporting.save_reporting_data import SaveReportingData

pytestmark = pytest.mark.unit

BUCKET = "reporting-versions"
MODULE = "idp_common.reporting.save_reporting_data"
RUN = "lending-20261224-120000"
DOC = f"{RUN}/a.pdf"
OTHER = f"{RUN}x/a.pdf"


def _parquet(document_id: str, value: str = "v") -> bytes:
    buffer = io.BytesIO()
    pq.write_table(
        pa.Table.from_pylist([{"document_id": document_id, "value": value}]), buffer
    )
    return buffer.getvalue()


@pytest.fixture
def s3():
    with patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
            "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto placeholder
            "AWS_DEFAULT_REGION": "us-east-1",
        },
    ):
        with mock_aws():
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket=BUCKET)
            client.put_bucket_versioning(
                Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"}
            )
            yield client


def _put(s3, key, document_id, value="v"):
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=_parquet(document_id, value),
        Metadata={d.OWNER_METADATA_KEY: d._digest(document_id)},
    )


def _entries(s3, key):
    """Every version and delete marker of exactly ``key``."""
    found = []
    for page in s3.get_paginator("list_object_versions").paginate(
        Bucket=BUCKET, Prefix=key
    ):
        for entry in (page.get("Versions") or []) + (page.get("DeleteMarkers") or []):
            if entry["Key"] == key:
                found.append(entry["VersionId"])
    return found


def _key(document_id, folder="evaluation_metrics/document_metrics"):
    name = encode_name_component(document_id)
    return f"{folder}/date=2026-12-24/{name}_20261224_results.parquet"


def test_a_deleted_documents_objects_keep_no_version_or_delete_marker(s3):
    key = _key(DOC)
    review = f"document_reviews/date=2026-12-24/{encode_name_component(DOC)}.parquet"
    # Two versions of one key (a reprocessed document, a review rewritten in
    # place) and a delete marker left by an earlier versionless delete.
    _put(s3, key, DOC, "first")
    _put(s3, key, DOC, "second")
    _put(s3, review, DOC)
    s3.delete_object(Bucket=BUCKET, Key=review)
    _put(s3, review, DOC, "again")
    assert len(_entries(s3, key)) == 2
    assert len(_entries(s3, review)) == 3

    result = d.delete_document_objects(s3, BUCKET, [DOC])

    assert sorted(result.deleted) == sorted([key, review])
    assert _entries(s3, key) == []
    assert _entries(s3, review) == []


def test_another_documents_versions_and_a_longer_key_are_kept(s3):
    key = _key(DOC)
    other = _key(OTHER)
    longer = key + ".bak"
    _put(s3, key, DOC)
    _put(s3, other, OTHER, "one")
    _put(s3, other, OTHER, "two")
    s3.put_object(Bucket=BUCKET, Key=longer, Body=b"x")

    d.delete_document_objects(s3, BUCKET, [DOC])

    assert _entries(s3, key) == []
    assert len(_entries(s3, other)) == 2
    assert len(_entries(s3, longer)) == 1


def test_the_sweep_deletes_every_version_too(s3):
    key = _key(DOC, "metering")
    _put(s3, key, DOC, "first")
    _put(s3, key, DOC, "second")

    result = d.delete_deleted_runs_objects(
        s3, BUCKET, run_exists=lambda run_id: False, dry_run=False
    )

    assert result.deleted == [key]
    assert _entries(s3, key) == []


def test_a_dry_run_deletes_no_version(s3):
    key = _key(DOC)
    _put(s3, key, DOC)
    d.delete_document_objects(s3, BUCKET, [DOC], dry_run=True)
    assert len(_entries(s3, key)) == 1


def test_a_key_outside_the_row_folders_is_deleted_without_its_versions(s3, caplog):
    key = f"custom_table/date=2026-12-24/{encode_name_component(DOC)}.parquet"
    _put(s3, key, DOC)

    d.delete_every_version(s3, BUCKET, [key])

    entries = s3.list_object_versions(Bucket=BUCKET, Prefix=key)
    assert len(entries.get("Versions") or []) == 1
    assert len(entries.get("DeleteMarkers") or []) == 1
    assert "outside the folders" in caplog.text


def test_a_refused_version_raises_after_every_other_is_deleted(s3):
    first = _key(DOC)
    second = _key(DOC, "document_sections/w2")
    _put(s3, first, DOC)
    _put(s3, second, DOC)
    refused_version = _entries(s3, first)[0]
    real = s3.delete_objects

    def refuse_one(**kwargs):
        objects = kwargs["Delete"]["Objects"]
        allowed = [o for o in objects if o.get("VersionId") != refused_version]
        response = real(
            **{**kwargs, "Delete": {**kwargs["Delete"], "Objects": allowed}}
        )
        response["Errors"] = [
            {"Key": first, "VersionId": refused_version, "Code": "AccessDenied"}
        ]
        return response

    with patch.object(s3, "delete_objects", side_effect=refuse_one):
        with pytest.raises(RuntimeError, match="could not be deleted"):
            d.delete_every_version(s3, BUCKET, [first, second])

    assert _entries(s3, second) == []
    assert _entries(s3, first) == [refused_version]


def test_more_than_one_batch_of_versions_is_deleted(s3, monkeypatch):
    monkeypatch.setattr(d, "_DELETE_BATCH", 2)
    key = _key(DOC)
    for value in ("a", "b", "c", "d", "e"):
        _put(s3, key, DOC, value)
    calls = []
    real = s3.delete_objects

    def counting(**kwargs):
        calls.append(len(kwargs["Delete"]["Objects"]))
        assert all("VersionId" in o for o in kwargs["Delete"]["Objects"])
        return real(**kwargs)

    with patch.object(s3, "delete_objects", side_effect=counting):
        d.delete_every_version(s3, BUCKET, [key])

    assert calls == [2, 2, 1]
    assert _entries(s3, key) == []


def test_the_writer_removes_every_version_of_an_earlier_name(s3):
    """A document reprocessed after an upgrade moves its rows to the current
    name. The earlier object must go with its versions: a later deletion of the
    document finds only current names, so a version left there stays."""
    document_id = "acme/W2.pdf"
    legacy = (
        f"document_sections/w2/date=2026-12-01/"
        f"{legacy_document_name(document_id)}_section_1.parquet"
    )
    s3.put_object(Bucket=BUCKET, Key=legacy, Body=_parquet(document_id, "old"))
    s3.put_object(Bucket=BUCKET, Key=legacy, Body=_parquet(document_id, "older"))
    assert len(_entries(s3, legacy)) == 2

    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket=BUCKET)
    saver.s3_client = s3
    doc = Document(id=document_id, input_key=document_id)
    doc.initial_event_time = "2026-12-01T10:00:00Z"
    doc.sections = [
        Section(
            section_id="1",
            classification="W2",
            page_ids=["1"],
            extraction_result_uri=f"s3://out/{document_id}/sections/1/result.json",
        )
    ]
    with patch(
        f"{MODULE}.get_json_content",
        return_value={"inference_result": {"name": "new"}},
    ):
        saver.save_document_sections(doc)

    assert _entries(s3, legacy) == []


def test_listing_deleted_keys_requests_no_page_after_it_is_told_to_stop():
    pages = [
        {
            "DeleteMarkers": [{"Key": "metering/a", "IsLatest": True}],
            "IsTruncated": True,
        },
        {"DeleteMarkers": [{"Key": "metering/b", "IsLatest": True}]},
    ]
    pulled = []

    def paginate(**kwargs):
        for page in pages:
            pulled.append(page)
            yield page

    client = MagicMock()
    client.get_paginator.return_value.paginate.side_effect = paginate

    found = d.keys_deleted_with_versions_left(
        client, BUCKET, "metering/", stop=lambda: True
    )

    assert found == ["metering/a"]
    assert len(pulled) == 1
    assert d.keys_deleted_with_versions_left(client, BUCKET, "metering/") == [
        "metering/a",
        "metering/b",
    ]


def test_listing_deleted_keys_does_not_ask_to_stop_after_the_last_page():
    """A stop asked after the last page would report a complete listing as cut."""
    asked = []
    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [
        {"DeleteMarkers": [{"Key": "metering/a", "IsLatest": True}]}
    ]

    found = d.keys_deleted_with_versions_left(
        client, BUCKET, "metering/", stop=lambda: asked.append(1) or True
    )

    assert found == ["metering/a"]
    assert asked == []


def test_a_stopped_deletion_deletes_and_returns_only_the_keys_it_listed(s3):
    keys = [_key(f"{RUN}/{n}.pdf") for n in range(3)]
    for n, key in enumerate(keys):
        _put(s3, key, f"{RUN}/{n}.pdf")
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > 1

    deleted = d.delete_every_version(s3, BUCKET, keys, workers=1, stop=stop)

    assert deleted == keys[:1]
    assert _entries(s3, keys[0]) == []
    assert len(_entries(s3, keys[1])) == 1 and len(_entries(s3, keys[2])) == 1


def test_a_stopped_deletion_with_many_workers_deletes_exactly_what_it_listed(s3):
    import threading

    keys = [_key(f"{RUN}/{n}.pdf") for n in range(8)]
    for n, key in enumerate(keys):
        _put(s3, key, f"{RUN}/{n}.pdf")
    lock = threading.Lock()
    asked = []

    def stop():
        with lock:
            asked.append(1)
            return len(asked) > 3

    deleted = d.delete_every_version(s3, BUCKET, keys, workers=4, stop=stop)

    assert len(deleted) == 3
    assert deleted == [key for key in keys if key in set(deleted)]
    for key in keys:
        assert (_entries(s3, key) == []) == (key in deleted)
