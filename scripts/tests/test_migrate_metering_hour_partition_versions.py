# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The manual metering hour migration deletes every version of a file it moved.

``scripts/migrate_metering_hour_partition.py`` is the operator's route when the
upgrade's custom resource cannot migrate inline. The reporting bucket is
versioned, so deleting the original without a version id would leave the moved
rows recoverable under the old name. This runs the script's per-file step
against a versioned moto bucket and reads the old key's versions back.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

# The script exits at import when pyarrow is missing.
pytest.importorskip("pyarrow")

SCRIPT = Path(__file__).resolve().parents[1] / "migrate_metering_hour_partition.py"
BUCKET = "reporting-versions"
OLD = "metering/date=2026-12-24/0f3c2a.parquet"
NEW = "metering/date=2026-12-24/hour=07/0f3c2a.parquet"


def _load():
    spec = importlib.util.spec_from_file_location("migrate_metering_hour", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def _entries(s3, key):
    found = []
    for page in s3.get_paginator("list_object_versions").paginate(
        Bucket=BUCKET, Prefix=key
    ):
        for entry in (page.get("Versions") or []) + (page.get("DeleteMarkers") or []):
            if entry["Key"] == key:
                found.append(entry["VersionId"])
    return found


def test_a_moved_file_leaves_no_version_or_delete_marker_under_its_old_name(
    s3, monkeypatch
):
    script = _load()
    # The hour is read from the Parquet through a download; the test is about
    # the delete, so the hour is given.
    monkeypatch.setattr(script, "infer_hour_from_parquet", lambda s3, b, k: "07")
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"first")
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    assert len(_entries(s3, OLD)) == 2

    assert script._process_one(s3, BUCKET, OLD, dry_run=False) == "moved"

    assert _entries(s3, OLD) == []
    assert s3.get_object(Bucket=BUCKET, Key=NEW)["Body"].read() == b"rows"


def test_the_versions_an_earlier_run_left_are_deleted_and_a_dry_run_counts_them(s3):
    script = _load()
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.put_object(Bucket=BUCKET, Key=NEW, Body=b"rows")
    s3.delete_object(Bucket=BUCKET, Key=OLD)
    deleted_new = "metering/date=2026-12-24/hour=08/4d5e6f.parquet"
    s3.put_object(Bucket=BUCKET, Key=deleted_new, Body=b"x")
    s3.delete_object(Bucket=BUCKET, Key=deleted_new)

    assert script.sweep_leftovers(s3, BUCKET, dry_run=True) == 1
    assert len(_entries(s3, OLD)) == 2

    assert script.sweep_leftovers(s3, BUCKET, dry_run=False) == 1
    assert _entries(s3, OLD) == []
    assert len(_entries(s3, NEW)) == 1
    assert len(_entries(s3, deleted_new)) == 2


def test_a_sweep_that_cannot_delete_keeps_the_summary_and_exit_code(
    s3, monkeypatch, capsys
):
    script = _load()

    def refuse(*args, **kwargs):
        raise RuntimeError("1 reporting objects could not be deleted")

    monkeypatch.setattr(script, "migrate", lambda **kwargs: (3, 0, 0, 0))
    monkeypatch.setattr(script, "sweep_leftovers", refuse)
    monkeypatch.setattr("sys.argv", ["migrate", "--bucket", BUCKET])

    assert script.main() == 0
    captured = capsys.readouterr()
    assert "Summary: moved=3" in captured.out
    assert "were not deleted" in captured.err


def test_both_phases_share_one_client_sized_for_the_workers(monkeypatch):
    """A default client has standard retries and ten connections for 50 workers."""
    script = _load()
    built = []
    clients = []

    def fake_client(**kwargs):
        built.append(kwargs)
        return object()

    def fake_migrate(**kwargs):
        clients.append(kwargs["s3"])
        return (0, 0, 0, 0)

    def fake_sweep(s3, bucket, dry_run, concurrency):
        clients.append(s3)
        return 0

    monkeypatch.setattr(script, "reporting_s3_client", fake_client)
    monkeypatch.setattr(script, "migrate", fake_migrate)
    monkeypatch.setattr(script, "sweep_leftovers", fake_sweep)
    monkeypatch.setattr(
        "sys.argv", ["migrate", "--bucket", BUCKET, "--concurrency", "40"]
    )

    assert script.main() == 0
    assert built == [{"workers": 40}]
    assert len(clients) == 2 and clients[0] is clients[1]


def test_the_shared_client_retries_adaptively_with_a_connection_per_worker():
    from idp_common.reporting.document_objects import reporting_s3_client

    with patch.dict(os.environ, {"AWS_DEFAULT_REGION": "us-east-1"}):
        client = reporting_s3_client(workers=50)
    config = client.meta.config
    assert config.retries["mode"] == "adaptive"
    assert config.max_pool_connections >= 50
