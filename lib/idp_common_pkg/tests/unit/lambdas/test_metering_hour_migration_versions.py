# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The metering hour migration deletes every version of a file it has moved.

The reporting bucket is versioned. The migration copies each old-layout file to
``date=X/hour=HH/`` and then deletes the original; a delete without a version id
only writes a delete marker, so the moved rows would stay recoverable under the
old name until the lifecycle rule expires them, out of reach of a later deletion
of the document's rows, which deletes the new key. These tests run the
migration's per-file step against a versioned moto bucket and read the old key's
versions back, which is the only place that leftover is visible.
"""

from __future__ import annotations

import importlib.util
import os
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

BUCKET = "reporting-versions"
OLD = "metering/date=2026-12-24/0f3c2a.parquet"
NEW = "metering/date=2026-12-24/hour=07/0f3c2a.parquet"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "metering_hour_migration_versions",
        os.path.join(
            os.path.dirname(__file__),
            "../../../../../src/lambda/metering_hour_migration/index.py",
        ),
    )
    assert spec and spec.loader
    with patch("boto3.client"):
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


@pytest.fixture
def mig(s3, monkeypatch):
    module = _load_module()
    monkeypatch.setattr(module, "s3_client", s3)
    # The hour comes from the Parquet's timestamp column through pyarrow's own
    # S3 filesystem, which moto does not serve; the tests are about the delete.
    monkeypatch.setattr(module, "_infer_hour", lambda bucket, key: ("07", True))
    return module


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


def test_a_moved_file_leaves_no_version_or_delete_marker_under_its_old_name(s3, mig):
    # Two versions of the original (a file rewritten in place before the
    # upgrade) and a delete marker between them.
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"first")
    s3.delete_object(Bucket=BUCKET, Key=OLD)
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    assert len(_entries(s3, OLD)) == 3

    assert mig._migrate_one(BUCKET, OLD) == "moved"

    assert _entries(s3, OLD) == []
    assert s3.get_object(Bucket=BUCKET, Key=NEW)["Body"].read() == b"rows"


def test_a_leftover_original_of_an_earlier_partial_run_goes_with_every_version(s3, mig):
    # An earlier run copied the file and did not delete the original.
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.put_object(Bucket=BUCKET, Key=NEW, Body=b"rows")

    assert mig._migrate_one(BUCKET, OLD) == "moved"

    assert _entries(s3, OLD) == []
    assert len(_entries(s3, NEW)) == 1


def test_an_already_migrated_stack_loses_the_versions_an_earlier_run_left(s3, mig):
    """An earlier release deleted the moved original without a version id."""
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.put_object(Bucket=BUCKET, Key=NEW, Body=b"rows")
    s3.delete_object(Bucket=BUCKET, Key=OLD)
    # A live old-layout file, and a deleted hour-partitioned one, stay as they are.
    # The live file was deleted once and written again, so its history holds a
    # delete marker that is not its latest entry.
    live = "metering/date=2026-12-24/1a2b3c.parquet"
    s3.put_object(Bucket=BUCKET, Key=live, Body=b"old")
    s3.delete_object(Bucket=BUCKET, Key=live)
    s3.put_object(Bucket=BUCKET, Key=live, Body=b"live")
    deleted_new = "metering/date=2026-12-24/hour=08/4d5e6f.parquet"
    s3.put_object(Bucket=BUCKET, Key=deleted_new, Body=b"x")
    s3.delete_object(Bucket=BUCKET, Key=deleted_new)
    assert len(_entries(s3, OLD)) == 2

    assert mig._sweep_leftovers(BUCKET, stop_at=None) == (1, "")

    assert _entries(s3, OLD) == []
    assert len(_entries(s3, NEW)) == 1
    assert len(_entries(s3, live)) == 3
    assert len(_entries(s3, deleted_new)) == 2


def test_the_migration_with_nothing_left_to_move_still_sweeps(s3, mig):
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.put_object(Bucket=BUCKET, Key=NEW, Body=b"rows")
    s3.delete_object(Bucket=BUCKET, Key=OLD)

    outcome = mig._migrate({}, None, BUCKET)

    assert outcome["status"] == "SUCCESS"
    assert outcome["data"]["Swept"] == 1
    assert _entries(s3, OLD) == []


def test_a_sweep_that_cannot_delete_reports_it_without_failing(s3, mig, monkeypatch):
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.delete_object(Bucket=BUCKET, Key=OLD)

    def refuse(*args, **kwargs):
        raise RuntimeError("1 reporting objects could not be deleted")

    monkeypatch.setattr(mig, "delete_every_version", refuse)
    outcome = mig._migrate({}, None, BUCKET)

    assert outcome["status"] == "SUCCESS"
    assert "earlier versions of moved files not deleted" in outcome["reason"]
    assert len(_entries(s3, OLD)) == 2


def test_the_sweep_does_not_start_inside_the_time_kept_for_answering(s3, mig):
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.delete_object(Bucket=BUCKET, Key=OLD)

    class Context:
        def get_remaining_time_in_millis(self):
            return (mig.SWEEP_MIN_REMAINING_SEC - 1) * 1000

    outcome = mig._migrate({}, Context(), BUCKET)

    assert outcome["status"] == "SUCCESS"
    assert outcome["data"]["Swept"] == 0
    assert "too little time" in outcome["reason"]
    assert "migrate_metering_hour_partition.py" in outcome["reason"]
    assert len(_entries(s3, OLD)) == 2


def test_the_sweep_stops_between_batches_once_the_answer_reserve_is_reached(
    s3, mig, monkeypatch
):
    """Started with time to spare, the sweep still stops before the reserve."""
    keys = [f"metering/date=2026-12-24/{n}abc.parquet" for n in range(3)]
    for key in keys:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"rows")
        s3.delete_object(Bucket=BUCKET, Key=key)
    clock = {"now": 0.0}
    monkeypatch.setattr(mig, "_clock", lambda: clock["now"])
    monkeypatch.setattr(mig, "SWEEP_BATCH", 1)
    real_delete = mig.delete_every_version

    def slow_delete(*args, **kwargs):
        deleted = real_delete(*args, **kwargs)
        clock["now"] += 1000.0  # one batch takes longer than the time left
        return deleted

    monkeypatch.setattr(mig, "delete_every_version", slow_delete)

    class Context:
        def get_remaining_time_in_millis(self):
            return (mig.SWEEP_MIN_REMAINING_SEC + 60) * 1000

    swept, problem = mig._sweep_if_time(Context(), BUCKET)

    assert swept == 1
    assert "ran out of time" in problem
    assert "migrate_metering_hour_partition.py" in problem
    assert _entries(s3, keys[0]) == []
    assert len(_entries(s3, keys[1])) == 2
    assert len(_entries(s3, keys[2])) == 2


def test_a_sweep_with_time_left_is_not_cut_short(s3, mig, monkeypatch):
    keys = [f"metering/date=2026-12-24/{n}abc.parquet" for n in range(3)]
    for key in keys:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"rows")
        s3.delete_object(Bucket=BUCKET, Key=key)
    monkeypatch.setattr(mig, "_clock", lambda: 0.0)
    monkeypatch.setattr(mig, "SWEEP_BATCH", 1)

    class Context:
        def get_remaining_time_in_millis(self):
            return (mig.SWEEP_MIN_REMAINING_SEC + 60) * 1000

    assert mig._sweep_if_time(Context(), BUCKET) == (3, "")


def test_a_listing_that_runs_long_still_leaves_time_to_delete(s3, mig, monkeypatch):
    """The listing stops halfway, so what it found can still be deleted, and the
    sweep says it did not see everything."""
    keys = [f"metering/date=2026-12-24/{n}abc.parquet" for n in range(2)]
    for key in keys:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"rows")
        s3.delete_object(Bucket=BUCKET, Key=key)
    clock = {"now": 0.0}
    monkeypatch.setattr(mig, "_clock", lambda: clock["now"])
    real_listing = mig.keys_deleted_with_versions_left

    def slow_listing(*args, stop=None, **kwargs):
        found = real_listing(*args, stop=stop, **kwargs)
        # A listing with many pages runs until its stop answers true.
        assert stop is not None
        while not stop():
            clock["now"] += 10.0
        return found

    monkeypatch.setattr(mig, "keys_deleted_with_versions_left", slow_listing)

    class Context:
        def get_remaining_time_in_millis(self):
            return (mig.SWEEP_MIN_REMAINING_SEC + 60) * 1000

    swept, problem = mig._sweep_if_time(Context(), BUCKET)

    assert swept == 2
    assert "ran out of time" in problem
    assert "migrate_metering_hour_partition.py" in problem
    assert all(_entries(s3, key) == [] for key in keys)


def test_a_slow_batch_stops_part_way_rather_than_overrun_the_reserve(
    s3, mig, monkeypatch
):
    """The deadline is checked before each key's versions are listed."""
    keys = [f"metering/date=2026-12-24/{n}abc.parquet" for n in range(4)]
    for key in keys:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"rows")
        s3.delete_object(Bucket=BUCKET, Key=key)
    clock = {"now": 0.0, "listed": 0}
    monkeypatch.setattr(mig, "_clock", lambda: clock["now"])
    from idp_common.reporting import document_objects

    real_versions = document_objects._versions_of

    def slow_versions(*args, **kwargs):
        found = real_versions(*args, **kwargs)
        clock["listed"] += 1
        if clock["listed"] == 2:
            clock["now"] += 1000.0  # the second listing runs past the reserve
        return found

    monkeypatch.setattr(document_objects, "_versions_of", slow_versions)
    monkeypatch.setattr(mig, "COPY_CONCURRENCY", 1)

    class Context:
        def get_remaining_time_in_millis(self):
            return (mig.SWEEP_MIN_REMAINING_SEC + 60) * 1000

    swept, problem = mig._sweep_if_time(Context(), BUCKET)

    assert swept == 2
    assert "ran out of time" in problem
    assert _entries(s3, keys[0]) == [] and _entries(s3, keys[1]) == []
    assert len(_entries(s3, keys[2])) == 2 and len(_entries(s3, keys[3])) == 2


def test_a_sweep_that_reaches_every_key_as_time_runs_out_reports_no_problem(
    s3, mig, monkeypatch
):
    s3.put_object(Bucket=BUCKET, Key=OLD, Body=b"rows")
    s3.delete_object(Bucket=BUCKET, Key=OLD)
    clock = {"now": 0.0}
    monkeypatch.setattr(mig, "_clock", lambda: clock["now"])
    real_delete = mig.delete_every_version

    def last_batch_ends_late(*args, **kwargs):
        deleted = real_delete(*args, **kwargs)
        clock["now"] += 1000.0
        return deleted

    monkeypatch.setattr(mig, "delete_every_version", last_batch_ends_late)

    class Context:
        def get_remaining_time_in_millis(self):
            return (mig.SWEEP_MIN_REMAINING_SEC + 60) * 1000

    assert mig._sweep_if_time(Context(), BUCKET) == (1, "")
    assert _entries(s3, OLD) == []
