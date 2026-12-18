# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The test-set copier's pattern mode, driven through its real handler on moto.

"From files in S3" over the Input bucket adds a matching document that has no
ground truth in the evaluation baseline bucket as **unlabeled** — its input is
copied, no ``baseline/`` folder is written — which is how the by-key "From
processed documents" path, zip upload and folder discovery already represent one.
Before, the pattern path dropped such documents, and a create whose every match
was unlabeled ended as a FAILED set the user could not reuse.

The engine here is moto (S3 and DynamoDB), so these assertions are about which
objects the copier writes and which status it records, not about S3 semantics.
"""

import importlib.util
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

INPUT = "input-bucket"
BASELINE = "baseline-bucket"
TEST_SET = "test-set-bucket"
TRACKING = "tracking"


def _copier_path():
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "src" / "lambda" / "test_set_file_copier" / "index.py"
        if candidate.is_file():
            return candidate
    raise RuntimeError("Could not locate src/lambda/test_set_file_copier")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("TEST_SET_BUCKET", TEST_SET)
    monkeypatch.setenv("INPUT_BUCKET", INPUT)
    monkeypatch.setenv("BASELINE_BUCKET", BASELINE)
    monkeypatch.setenv("TRACKING_TABLE", TRACKING)
    monkeypatch.delenv("HITL_TABLE_NAME", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        for bucket in (INPUT, BASELINE, TEST_SET):
            s3.create_bucket(Bucket=bucket)
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName=TRACKING,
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
        # find_matching_files caches a module-level client; one made outside this
        # mock would talk to real S3.
        import idp_common.s3 as idp_s3

        monkeypatch.setattr(idp_s3, "_s3_client", None)
        spec = importlib.util.spec_from_file_location(
            "test_set_file_copier_pattern_index", _copier_path()
        )
        assert spec is not None and spec.loader is not None
        copier = importlib.util.module_from_spec(spec)
        sys.modules["test_set_file_copier_pattern_index"] = copier
        spec.loader.exec_module(copier)
        yield copier, s3


def _put_input(s3, key):
    s3.put_object(Bucket=INPUT, Key=key, Body=b"%PDF")


def _put_baseline(s3, key):
    s3.put_object(
        Bucket=BASELINE, Key=f"{key}/sections/1/result.json", Body=b'{"x": 1}'
    )


def _run(copier, *, set_id="my-set", mode="create", bucket="input", **extra):
    body = {
        "testSetId": set_id,
        "bucketType": bucket,
        "trackingTable": TRACKING,
        "mode": mode,
        **extra,
    }
    copier.handler({"Records": [{"body": json.dumps(body)}]}, None)
    return (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(TRACKING)
        .get_item(Key={"PK": f"testset#{set_id}", "SK": "metadata"})["Item"]
    )


def _keys(s3, prefix):
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=TEST_SET, Prefix=prefix)
    return sorted(o["Key"][len(prefix) :] for p in pages for o in p.get("Contents", []))


@pytest.mark.unit
class TestInputBucketPattern:
    def test_labeled_matches_are_copied_with_their_baselines(self, env):
        copier, s3 = env
        _put_input(s3, "a.pdf")
        _put_baseline(s3, "a.pdf")

        row = _run(copier, filePattern="*.pdf")

        assert row["status"] == "COMPLETED"
        assert row["fileCount"] == 1
        assert _keys(s3, "my-set/") == [
            "baseline/a.pdf/sections/1/result.json",
            "input/a.pdf",
        ]

    def test_a_create_whose_every_match_is_unlabeled_succeeds(self, env):
        copier, s3 = env
        _put_input(s3, "a.pdf")
        _put_input(s3, "docs/b.pdf")

        row = _run(copier, filePattern="**/*.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert "error" not in row
        assert row["fileCount"] == 2
        assert _keys(s3, "my-set/") == ["input/a.pdf", "input/docs/b.pdf"]

    def test_a_mixed_create_adds_the_unlabeled_ones_without_baselines(self, env):
        copier, s3 = env
        for key in ("labeled.pdf", "fresh.pdf"):
            _put_input(s3, key)
        _put_baseline(s3, "labeled.pdf")

        row = _run(copier, filePattern="*.pdf")

        assert row["status"] == "COMPLETED"
        assert row["fileCount"] == 2
        assert _keys(s3, "my-set/") == [
            "baseline/labeled.pdf/sections/1/result.json",
            "input/fresh.pdf",
            "input/labeled.pdf",
        ]

    def test_a_mixed_append_adds_unlabeled_documents_to_a_labeled_set(self, env):
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="my-set/input/old.pdf", Body=b"%PDF")
        s3.put_object(
            Bucket=TEST_SET,
            Key="my-set/baseline/old.pdf/sections/1/result.json",
            Body=b"{}",
        )
        for key in ("labeled.pdf", "fresh.pdf"):
            _put_input(s3, key)
        _put_baseline(s3, "labeled.pdf")

        row = _run(copier, mode="append", filePattern="*.pdf")

        assert row["status"] == "COMPLETED"
        assert row["fileCount"] == 3
        assert _keys(s3, "my-set/") == [
            "baseline/labeled.pdf/sections/1/result.json",
            "baseline/old.pdf/sections/1/result.json",
            "input/fresh.pdf",
            "input/labeled.pdf",
            "input/old.pdf",
        ]

    def test_a_failed_baseline_check_fails_the_job_instead_of_adding_unlabeled(
        self, env
    ):
        """An unreadable baseline bucket must not be read as "no ground truth":
        that would add every labeled document without its labels."""
        copier, s3 = env
        _put_input(s3, "a.pdf")
        _put_baseline(s3, "a.pdf")
        s3.delete_object(Bucket=BASELINE, Key="a.pdf/sections/1/result.json")
        s3.delete_bucket(Bucket=BASELINE)

        row = _run(copier, filePattern="*.pdf")

        assert row["status"] == "FAILED"
        assert _keys(s3, "my-set/") == []

    def test_an_aws_failure_is_recorded_as_a_request_id(self, env):
        """The set's record is read back by the UI. An S3 error's text names the
        bucket and the role, so the record holds a generic message and the id the
        detail is logged under, while a refusal like "No files found" is kept."""
        copier, s3 = env
        _put_input(s3, "a.pdf")
        s3.delete_bucket(Bucket=BASELINE)

        row = _run(copier, filePattern="*.pdf")

        assert row["status"] == "FAILED"
        assert row["error"].startswith("An unexpected server error occurred.")
        assert BASELINE not in row["error"]
        assert "NoSuchBucket" not in row["error"]

    def test_a_reapplied_pattern_leaves_existing_unlabeled_members_alone(self, env):
        """The append dialog pre-fills the set's own pattern, so it matches the
        set's unlabeled members again. Labels drafted or reviewed in the set were
        made against their current input, which must not be replaced."""
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="my-set/input/x.pdf", Body=b"OLD")
        s3.put_object(
            Bucket=TEST_SET,
            Key="my-set/baseline/x.pdf/sections/1/result.json",
            Body=b"REVIEWED",
        )
        s3.put_object(Bucket=INPUT, Key="x.pdf", Body=b"NEW")
        _put_input(s3, "fresh.pdf")

        row = _run(copier, mode="append", filePattern="*.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert row["fileCount"] == 2
        body = s3.get_object(Bucket=TEST_SET, Key="my-set/input/x.pdf")["Body"]
        assert body.read() == b"OLD"
        assert _keys(s3, "my-set/") == [
            "baseline/x.pdf/sections/1/result.json",
            "input/fresh.pdf",
            "input/x.pdf",
        ]

    def test_no_match_still_fails_with_a_reason(self, env):
        copier, s3 = env
        _put_input(s3, "a.txt")

        row = _run(copier, filePattern="*.pdf")

        assert row["status"] == "FAILED"
        assert "No files found matching pattern" in row["error"]

    def test_a_failed_copy_recounts_the_set_instead_of_keeping_the_asserted_count(
        self, env
    ):
        """A new set carries the count its creator supplied until the copy recounts
        it; a copy that fails must recount too, or the number stays for good."""
        copier, s3 = env
        boto3.resource("dynamodb", region_name="us-east-1").Table(TRACKING).put_item(
            Item={"PK": "testset#my-set", "SK": "metadata", "fileCount": 20000}
        )
        _put_input(s3, "a.txt")

        row = _run(copier, filePattern="*.pdf")

        assert row["status"] == "FAILED"
        assert row["fileCount"] == 0

    def test_a_failed_append_keeps_the_sets_real_count(self, env):
        copier, s3 = env
        boto3.resource("dynamodb", region_name="us-east-1").Table(TRACKING).put_item(
            Item={"PK": "testset#my-set", "SK": "metadata", "fileCount": 7}
        )
        s3.put_object(Bucket=TEST_SET, Key="my-set/input/kept.pdf", Body=b"%PDF")

        row = _run(copier, mode="append", filePattern="*.nomatch")

        assert row["status"] == "FAILED"
        assert row["fileCount"] == 1

    def test_unlabeled_documents_land_exactly_as_the_by_key_path_lands_them(self, env):
        """The downstream readers (label-state probe, document summaries, test
        runs) only see the S3 layout, so matching the by-key path's layout is what
        makes them treat these documents the same way."""
        copier, s3 = env
        for key in ("labeled.pdf", "fresh.pdf"):
            _put_input(s3, key)
        _put_baseline(s3, "labeled.pdf")

        _run(copier, set_id="by-pattern", filePattern="*.pdf")
        _run(
            copier,
            set_id="by-key",
            objectKeys=["labeled.pdf", "fresh.pdf"],
        )

        assert _keys(s3, "by-pattern/") == _keys(s3, "by-key/")
        assert "input/fresh.pdf" in _keys(s3, "by-pattern/")

        from idp_common.review_queues.testset_summaries import summarize_test_set

        docs = {
            d["objectKey"]: d for d in summarize_test_set(s3, TEST_SET, "by-pattern")
        }
        assert set(docs) == {"labeled.pdf", "fresh.pdf"}
        assert docs["fresh.pdf"]["sections"] == []
        assert docs["labeled.pdf"]["sections"] != []


def _put_member(s3, set_id, name, baseline=b"REVIEWED"):
    s3.put_object(Bucket=TEST_SET, Key=f"{set_id}/input/{name}", Body=b"OLD")
    s3.put_object(
        Bucket=TEST_SET,
        Key=f"{set_id}/baseline/{name}/sections/1/result.json",
        Body=baseline,
    )


def _body(s3, key):
    return s3.get_object(Bucket=TEST_SET, Key=key)["Body"].read()


@pytest.mark.unit
class TestPatternNeverOverwritesAMember:
    """A pattern add skips every document already in the set, as the by-key add
    does: the set's copy of a member may carry labels reviewed there, and a copy
    from the evaluation baseline bucket would replace them with no record."""

    def test_a_labeled_members_reviewed_baseline_is_kept(self, env, caplog):
        copier, s3 = env
        _put_member(s3, "my-set", "x.pdf")
        s3.put_object(Bucket=INPUT, Key="x.pdf", Body=b"NEW")
        s3.put_object(
            Bucket=BASELINE, Key="x.pdf/sections/1/result.json", Body=b"BUCKET"
        )
        s3.put_object(
            Bucket=BASELINE, Key="x.pdf/sections/2/result.json", Body=b"BUCKET"
        )
        _put_input(s3, "fresh.pdf")
        _put_baseline(s3, "fresh.pdf")

        with caplog.at_level("INFO"):
            row = _run(copier, mode="append", filePattern="*.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert row["fileCount"] == 2
        assert _body(s3, "my-set/baseline/x.pdf/sections/1/result.json") == (
            b"REVIEWED"
        )
        assert _body(s3, "my-set/input/x.pdf") == b"OLD"
        assert _keys(s3, "my-set/") == [
            "baseline/fresh.pdf/sections/1/result.json",
            "baseline/x.pdf/sections/1/result.json",
            "input/fresh.pdf",
            "input/x.pdf",
        ]
        assert "my-set: Added 1 files (1 already in the set)" in caplog.text

    def test_an_append_matching_only_members_completes_and_copies_nothing(self, env):
        copier, s3 = env
        _put_member(s3, "my-set", "x.pdf")
        s3.put_object(Bucket=INPUT, Key="x.pdf", Body=b"NEW")
        _put_baseline(s3, "x.pdf")

        row = _run(copier, mode="append", filePattern="*.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert row["fileCount"] == 1
        assert _body(s3, "my-set/baseline/x.pdf/sections/1/result.json") == (
            b"REVIEWED"
        )
        assert _body(s3, "my-set/input/x.pdf") == b"OLD"

    def test_a_member_in_a_subfolder_is_matched_by_its_full_key(self, env):
        copier, s3 = env
        _put_member(s3, "my-set", "docs/x.pdf")
        s3.put_object(Bucket=INPUT, Key="docs/x.pdf", Body=b"NEW")
        _put_baseline(s3, "docs/x.pdf")
        # Same file name, other folder: a different document, so it is added.
        s3.put_object(Bucket=INPUT, Key="x.pdf", Body=b"NEW")
        _put_baseline(s3, "x.pdf")

        row = _run(copier, mode="append", filePattern="**/*.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert row["fileCount"] == 2
        assert _body(s3, "my-set/input/docs/x.pdf") == b"OLD"
        assert _body(s3, "my-set/input/x.pdf") == b"NEW"

    def test_a_member_unlabeled_in_the_set_keeps_its_input_when_the_bucket_has_a_baseline(
        self, env
    ):
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="my-set/input/x.pdf", Body=b"OLD")
        s3.put_object(Bucket=INPUT, Key="x.pdf", Body=b"NEW")
        _put_baseline(s3, "x.pdf")

        row = _run(copier, mode="append", filePattern="*.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert _keys(s3, "my-set/") == ["input/x.pdf"]
        assert _body(s3, "my-set/input/x.pdf") == b"OLD"

    def test_an_input_key_shaped_like_a_set_path_is_its_own_document(self, env):
        """From the Input bucket a key lands under its full name; only Test Set
        bucket keys drop their ``<set>/input/`` prefix."""
        copier, s3 = env
        _put_member(s3, "my-set", "y.pdf")
        s3.put_object(Bucket=INPUT, Key="other/input/y.pdf", Body=b"NEW")

        row = _run(copier, mode="append", filePattern="other/**")

        assert row["status"] == "COMPLETED", row.get("error")
        assert _body(s3, "my-set/input/other/input/y.pdf") == b"NEW"
        assert _body(s3, "my-set/input/y.pdf") == b"OLD"

    def test_members_beyond_the_first_listing_page_are_kept(self, env):
        copier, s3 = env
        for i in range(1001):
            s3.put_object(
                Bucket=TEST_SET, Key=f"my-set/input/m{i:04d}.pdf", Body=b"OLD"
            )
        s3.put_object(Bucket=INPUT, Key="m1000.pdf", Body=b"NEW")

        row = _run(copier, mode="append", filePattern="m1000.pdf")

        assert row["status"] == "COMPLETED", row.get("error")
        assert _body(s3, "my-set/input/m1000.pdf") == b"OLD"

    def test_a_test_set_bucket_append_keeps_the_members_baseline(self, env):
        copier, s3 = env
        _put_member(s3, "dest", "a.pdf")
        _put_member(s3, "src", "a.pdf", baseline=b"SOURCE")
        _put_member(s3, "src", "b.pdf", baseline=b"SOURCE")

        row = _run(
            copier,
            set_id="dest",
            mode="append",
            bucket="testset",
            filePattern="src/input/*",
        )

        assert row["status"] == "COMPLETED", row.get("error")
        assert row["fileCount"] == 2
        assert _body(s3, "dest/baseline/a.pdf/sections/1/result.json") == (b"REVIEWED")
        assert _body(s3, "dest/baseline/b.pdf/sections/1/result.json") == b"SOURCE"


@pytest.mark.unit
class TestInputBucketPatternLeavesOutArchives:
    """A pattern searches the whole Input bucket. A ``.zip`` copied into a set's
    ``input/`` folder starts the test-set zip extractor, which fails the set, so
    archives are left out; every other object is still copied."""

    def test_a_zip_among_the_matches_is_left_out(self, env, caplog):
        copier, s3 = env
        _put_input(s3, "a.pdf")
        s3.put_object(Bucket=INPUT, Key="batch.zip", Body=b"PK")
        s3.put_object(Bucket=INPUT, Key="old/BATCH.ZIP", Body=b"PK")

        with caplog.at_level("INFO"):
            row = _run(copier, mode="append", filePattern="**")

        assert row["status"] == "COMPLETED", row.get("error")
        assert row["fileCount"] == 1
        assert _keys(s3, "my-set/") == ["input/a.pdf"]
        assert "Added 1 files (1 unlabeled, 2 .zip archives left out)" in caplog.text

    def test_documents_the_upload_dialog_does_not_offer_are_still_copied(self, env):
        """The pipeline processes ``.webp``, ``.gif`` and ``.bmp`` (and files sent
        by the CLI or straight to S3), so a labeled one must not be dropped."""
        copier, s3 = env
        for key in ("photo.webp", "scan.gif", "zip-notes.txt", "a.zip/page.bmp"):
            _put_input(s3, key)
        _put_baseline(s3, "photo.webp")

        row = _run(copier, filePattern="**")

        assert row["status"] == "COMPLETED", row.get("error")
        assert _keys(s3, "my-set/") == [
            "baseline/photo.webp/sections/1/result.json",
            "input/a.zip/page.bmp",
            "input/photo.webp",
            "input/scan.gif",
            "input/zip-notes.txt",
        ]

    def test_matching_only_archives_fails_with_a_reason(self, env):
        copier, s3 = env
        s3.put_object(Bucket=INPUT, Key="batch.zip", Body=b"PK")

        row = _run(copier, filePattern="*")

        assert row["status"] == "FAILED"
        assert "No documents found matching pattern" in row["error"]
        assert ".zip archives" in row["error"]
        assert _keys(s3, "my-set/") == []

    def test_the_suffix_is_the_zip_extractors_notification_filter(self, env):
        """Held equal to the S3 notification that starts the extractor rather than
        written out twice."""
        import re

        copier, _s3 = env
        # The notification is written by TestSetBucketNotificationFunction, whose
        # handler is src/lambda/test_set_bucket_notification/index.py.
        handler = next(
            parent / "src" / "lambda" / "test_set_bucket_notification" / "index.py"
            for parent in Path(__file__).resolve().parents
            if (parent / "src" / "lambda" / "test_set_zip_extractor").is_dir()
        ).read_text()
        start = handler.index('"Id": "TestSetZipExtractor"')
        block = handler[start : handler.index("]", handler.index("FilterRules", start))]
        suffixes = re.findall(r'"Name":\s*"suffix",\s*"Value":\s*"([^"]+)"', block)
        assert suffixes, "the extractor's suffix filter was not found"
        assert suffixes == [copier.ZIP_EXTRACTOR_SUFFIX]


@pytest.mark.unit
def test_pattern_result_wording():
    import importlib.util as iu

    spec = iu.spec_from_file_location("copier_wording", _copier_path())
    assert spec is not None and spec.loader is not None
    mod = iu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._pattern_result("create", 3, 0, 0) is None
    assert mod._pattern_result("append", 3, 0, 0) == "Added 3 files"
    assert (
        mod._pattern_result("create", 3, 1, 0) == "Created with 3 files (1 unlabeled)"
    )
    assert (
        mod._pattern_result("append", 1, 1, 2)
        == "Added 1 files (1 unlabeled, 2 already in the set)"
    )
    assert (
        mod._pattern_result("create", 1, 0, 0, 3)
        == "Created with 1 files (3 .zip archives left out)"
    )


@pytest.mark.unit
class TestTestSetBucketPatternStaysStrict:
    def test_a_missing_baseline_in_the_test_set_bucket_still_fails(self, env):
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="src/input/a.pdf", Body=b"%PDF")

        row = _run(copier, set_id="copy", bucket="testset", filePattern="src/input/*")

        assert row["status"] == "FAILED"
        assert "Missing baseline folders" in row["error"]
        assert _keys(s3, "copy/") == []

    def test_a_labeled_test_set_bucket_copy_brings_its_baselines(self, env):
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="src/input/a.pdf", Body=b"%PDF")
        s3.put_object(
            Bucket=TEST_SET, Key="src/baseline/a.pdf/sections/1/result.json", Body=b"{}"
        )

        row = _run(copier, set_id="copy", bucket="testset", filePattern="src/input/*")

        assert row["status"] == "COMPLETED", row.get("error")
        assert _keys(s3, "copy/") == [
            "baseline/a.pdf/sections/1/result.json",
            "input/a.pdf",
        ]

    def test_one_missing_baseline_fails_a_mixed_test_set_bucket_copy(self, env):
        copier, s3 = env
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket=TEST_SET, Key=f"src/input/{name}", Body=b"%PDF")
        s3.put_object(
            Bucket=TEST_SET, Key="src/baseline/a.pdf/sections/1/result.json", Body=b"{}"
        )

        row = _run(copier, set_id="copy", bucket="testset", filePattern="src/input/*")

        assert row["status"] == "FAILED"
        assert "src/input/b.pdf" in row["error"]
        assert _keys(s3, "copy/") == []


@pytest.mark.unit
class TestTestSetBucketPatternLeavesOutArchives:
    """The Test Set bucket is the bucket the extractor's notification is on, so a
    ``.zip`` a pattern copies from it into ``<id>/input/`` is read as an upload to
    ``<id>``. A set folder can hold one: a refused upload leaves its archive at
    ``<id>/<name>.zip``, and an archive inside an uploaded zip's ``input/`` is
    written out as ``<id>/input/<name>.zip``."""

    def test_archives_in_a_set_folder_are_left_out_of_a_copy(self, env, caplog):
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="src/input/a.pdf", Body=b"%PDF")
        s3.put_object(
            Bucket=TEST_SET, Key="src/baseline/a.pdf/sections/1/result.json", Body=b"{}"
        )
        # Labeled, so the strict baseline check alone would let it through.
        s3.put_object(Bucket=TEST_SET, Key="src/input/inner.ZIP", Body=b"PK")
        s3.put_object(
            Bucket=TEST_SET,
            Key="src/baseline/inner.ZIP/sections/1/result.json",
            Body=b"{}",
        )

        with caplog.at_level("INFO"):
            row = _run(
                copier, set_id="copy", bucket="testset", filePattern="src/input/*"
            )

        assert row["status"] == "COMPLETED", row.get("error")
        assert _keys(s3, "copy/") == [
            "baseline/a.pdf/sections/1/result.json",
            "input/a.pdf",
        ]
        assert "1 .zip archives left out" in caplog.text

    def test_a_copy_matching_only_archives_fails_with_a_reason(self, env):
        """A refused upload's archive, which has no baseline: the copy fails saying
        what matched, not as a missing baseline for a file that is not a document."""
        copier, s3 = env
        s3.put_object(Bucket=TEST_SET, Key="src/src.zip", Body=b"PK")

        row = _run(copier, set_id="copy", bucket="testset", filePattern="src/*")

        assert row["status"] == "FAILED"
        assert ".zip archives" in row["error"]
        assert _keys(s3, "copy/") == []

    def test_the_extractor_notification_is_on_the_test_set_bucket(self):
        """The premise of the two tests above, read from the template: the
        notification the suffix filter belongs to is installed on TestSetBucket."""
        template = next(
            parent / "template.yaml"
            for parent in Path(__file__).resolve().parents
            if (parent / "src" / "lambda" / "test_set_zip_extractor").is_dir()
        ).read_text()
        start = template.index("  TestSetBucketNotificationConfigurationG2:")
        block = template[start : template.index("\n\n", start)]
        assert "BucketName: !Ref TestSetBucket" in block
        assert "FunctionArn: !GetAtt TestSetZipExtractorFunction.Arn" in block
