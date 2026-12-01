# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A document's deletes and copies reach its own outputs and nothing beneath it.

Documents can be stored at keys that nest: ``batch/a`` and ``batch/a/b.pdf`` are
both valid uploads, and the outputs of the second sit under ``batch/a/`` in the
output bucket, which is also the first one's output prefix. Every operation that
acts on "everything under ``<key>/``" must therefore skip what belongs to a document
stored beneath the key. These tests drive each such operation against moto buckets
holding exactly that layout, plus a byte-prefix sibling (``batch/a.bak``), and
assert which objects survive.
"""

import json

import boto3
import pytest
from moto import mock_aws

from idp_common.delete_documents import delete_single_document
from idp_common.document_versions import (
    delete_current_output_objects,
    delete_run_artifacts,
    is_own_output,
    list_current_output_versions,
    nested_document_keys,
)

REGION = "us-east-1"
INPUT = "in-bucket"
OUTPUT = "out-bucket"

PARENT = "batch/a"
NESTED = "batch/a/b.pdf"
DEEP_NESTED = "batch/a/sub/c.pdf"

PARENT_OUTPUTS = [
    f"{PARENT}/pages/1/result.json",
    f"{PARENT}/sections/1/result.json",
    f"{PARENT}/summary/fulltext.txt",
]
OTHER_OUTPUTS = [
    f"{NESTED}/pages/1/result.json",
    f"{NESTED}/runs/r0/manifest.json",
    f"{DEEP_NESTED}/sections/1/result.json",
    "batch/a.bak/pages/1/result.json",
]


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        for bucket in (INPUT, OUTPUT):
            client.create_bucket(Bucket=bucket)
            client.put_bucket_versioning(
                Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
            )
        for key in (PARENT, NESTED, DEEP_NESTED, "batch/a.bak"):
            client.put_object(Bucket=INPUT, Key=key, Body=b"doc")
        # A folder placeholder is not a document.
        client.put_object(Bucket=INPUT, Key="batch/a/empty/", Body=b"")
        for key in PARENT_OUTPUTS + OTHER_OUTPUTS:
            client.put_object(Bucket=OUTPUT, Key=key, Body=b"{}")
        yield client


def _current_keys(client, bucket):
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket)
    return {obj["Key"] for page in pages for obj in page.get("Contents", [])}


def _all_versions(client, bucket):
    pages = client.get_paginator("list_object_versions").paginate(Bucket=bucket)
    return {
        (v["Key"], v["VersionId"]) for page in pages for v in page.get("Versions", [])
    }


@pytest.mark.unit
class TestIsOwnOutput:
    nested = frozenset({NESTED, DEEP_NESTED})

    @pytest.mark.parametrize("key", PARENT_OUTPUTS + [PARENT])
    def test_own_outputs(self, key):
        assert is_own_output(key, PARENT, self.nested)

    @pytest.mark.parametrize("key", OTHER_OUTPUTS + [NESTED, "batch/ab"])
    def test_other_documents_outputs(self, key):
        assert not is_own_output(key, PARENT, self.nested)

    def test_intermediate_directory_is_not_a_document(self):
        # ``batch/a/sub`` holds a document but is not one, so its other contents
        # stay the parent's.
        assert is_own_output(f"{PARENT}/sub/notes.json", PARENT, self.nested)


@pytest.mark.unit
def test_nested_document_keys_lists_documents_not_folders(s3):
    assert nested_document_keys(s3, INPUT, PARENT) == {NESTED, DEEP_NESTED}


@pytest.mark.unit
def test_reprocess_purge_keeps_nested_documents_outputs(s3):
    deleted = delete_current_output_objects(s3, OUTPUT, PARENT, input_bucket=INPUT)

    assert deleted == len(PARENT_OUTPUTS)
    assert _current_keys(s3, OUTPUT) == set(OTHER_OUTPUTS)


@pytest.mark.unit
def test_reprocess_service_passes_the_input_bucket(s3):
    from idp_common.run_plan.reprocess import ReprocessService

    service = ReprocessService.__new__(ReprocessService)
    service._s3 = s3
    service._output_bucket = OUTPUT
    service._input_bucket = INPUT
    service._emit = lambda *a, **k: None

    service._delete_output_data(PARENT)

    assert _current_keys(s3, OUTPUT) == set(OTHER_OUTPUTS)


@pytest.mark.unit
def test_document_delete_keeps_nested_documents_outputs(s3):
    table = _FakeTrackingTable()
    result = delete_single_document(
        object_key=PARENT,
        tracking_table=table,
        s3_client=s3,
        input_bucket=INPUT,
        output_bucket=OUTPUT,
    )

    assert result["deleted"]["output_files"] == len(PARENT_OUTPUTS), result
    assert _current_keys(s3, OUTPUT) == set(OTHER_OUTPUTS)
    # The nested documents' uploads are untouched too.
    assert {NESTED, DEEP_NESTED} <= _current_keys(s3, INPUT)


@pytest.mark.unit
def test_document_delete_purges_nothing_when_nested_documents_cannot_be_listed(s3):
    real_paginator = s3.get_paginator

    def paginator(name):
        if name == "list_objects_v2":
            raise RuntimeError("listing refused")
        return real_paginator(name)

    s3.get_paginator = paginator
    try:
        result = delete_single_document(
            object_key=PARENT,
            tracking_table=_FakeTrackingTable(),
            s3_client=s3,
            input_bucket=INPUT,
            output_bucket=OUTPUT,
        )
    finally:
        s3.get_paginator = real_paginator

    assert result["success"] is False
    assert result["deleted"]["output_files"] == 0
    assert _current_keys(s3, OUTPUT) == set(PARENT_OUTPUTS + OTHER_OUTPUTS)
    # Nothing else went either, so the delete can be retried as it stands.
    assert PARENT in _current_keys(s3, INPUT)
    assert result["deleted"]["document_record"] is False
    assert result["deleted"]["list_entries"] is False


@pytest.mark.unit
def test_snapshot_listing_pins_only_own_outputs(s3):
    listed = list_current_output_versions(s3, OUTPUT, PARENT, input_bucket=INPUT)
    assert {f["key"] for f in listed} == set(PARENT_OUTPUTS)


@pytest.mark.unit
def test_version_delete_skips_other_documents_versions(s3):
    # A manifest written before snapshots excluded nested documents pins their
    # versions too, and one naming a key outside the document entirely.
    versions = _all_versions(s3, OUTPUT)
    files = [{"key": k, "version_id": v} for k, v in sorted(versions)]
    s3.put_object(
        Bucket=OUTPUT,
        Key=f"{PARENT}/runs/r1/manifest.json",
        Body=json.dumps({"files": files}).encode(),
    )

    deleted = delete_run_artifacts(s3, OUTPUT, PARENT, "r1", input_bucket=INPUT)

    assert deleted == len(PARENT_OUTPUTS)
    remaining = {k for k, _ in _all_versions(s3, OUTPUT)}
    assert remaining == set(OTHER_OUTPUTS)


@pytest.mark.unit
def test_version_delete_never_reaches_outside_the_document(s3):
    versions = _all_versions(s3, OUTPUT)
    outside = sorted((k, v) for k, v in versions if not k.startswith(f"{PARENT}/"))
    assert outside, "the fixture must hold objects outside the document"
    s3.put_object(
        Bucket=OUTPUT,
        Key=f"{PARENT}/runs/r2/manifest.json",
        Body=json.dumps(
            {"files": [{"key": k, "version_id": v} for k, v in outside]}
        ).encode(),
    )

    # No input bucket: nested documents cannot be found, but the document's own
    # prefix still bounds the delete.
    assert delete_run_artifacts(s3, OUTPUT, PARENT, "r2") == 0
    assert {k for k, _ in outside} <= {k for k, _ in _all_versions(s3, OUTPUT)}


class _FakeTrackingTable:
    """Just enough of a tracking table for ``delete_single_document``."""

    def get_item(self, **kwargs):
        return {}

    def query(self, **kwargs):
        return {"Items": []}

    def delete_item(self, **kwargs):
        return {}
