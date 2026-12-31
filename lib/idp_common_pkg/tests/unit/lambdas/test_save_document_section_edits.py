# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``saveDocumentSectionEdits``: the server-side field-edit save (IDP-0015).

The real resolver ``handler`` against moto (the Process Changes environment),
with an evaluation baseline bucket. Every refusal asserts the section result is
unchanged and nothing was recorded.
"""

import hashlib
import json

import boto3
import pytest
from boto3.dynamodb.conditions import Key

from .test_process_changes_caller_checks import (
    OBJECT_KEY,
    OUTPUT_BUCKET,
    RESULT_KEY,
    _seed,
    process_changes_env,
)

BASELINE_BUCKET = "pc-baseline-bucket"
STORED = json.dumps({"inference_result": {"Total": "10"}}, indent=2).encode()


@pytest.fixture
def env():
    with process_changes_env() as built:
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BASELINE_BUCKET)
        s3.put_object(Bucket=OUTPUT_BUCKET, Key=RESULT_KEY, Body=STORED)
        built.mod.EVALUATION_BASELINE_BUCKET = BASELINE_BUCKET
        built.s3 = s3
        yield built


def _call(env, groups=("Author",), *, base=STORED, edited=None, **more):
    claims = {
        "cognito:username": "author",
        "email": "author@example.com",
        "cognito:groups": list(groups),
    }
    return env.mod.handler(
        {
            "info": {"fieldName": "saveDocumentSectionEdits"},
            "identity": {"username": "author", "claims": claims},
            "arguments": {
                "objectKey": OBJECT_KEY,
                "sectionId": "1",
                "editedData": json.dumps(
                    edited or {"inference_result": {"Total": "12"}}
                ),
                "baseHash": hashlib.sha256(base).hexdigest(),
                **more,
            },
        },
        None,
    )


def _stored(env, bucket=OUTPUT_BUCKET):
    return env.s3.get_object(Bucket=bucket, Key=RESULT_KEY)["Body"].read()


def _history(env):
    return env.tracking.query(
        KeyConditionExpression=Key("PK").eq(f"doc#{OBJECT_KEY}")
        & Key("SK").begins_with("hist#")
    )["Items"]


def _assert_untouched(env):
    assert _stored(env) == STORED
    assert _history(env) == []


@pytest.mark.unit
class TestSaveDocumentSectionEdits:
    @pytest.mark.parametrize("groups", [("Reviewer",), ("Viewer",), ("Annotator",)])
    def test_admin_and_author_only(self, env, groups):
        _seed(env)
        with pytest.raises(PermissionError, match="saveDocumentSectionEdits"):
            _call(env, groups)
        _assert_untouched(env)
        for allowed in (("Author",), ("Admin",)):
            saved = _call(
                env,
                allowed,
                base=_stored(env),
                edited={"inference_result": {"Total": allowed[0]}},
            )
            assert (
                json.loads(saved["savedData"])["inference_result"]["Total"]
                == allowed[0]
            )

    def test_out_of_scope_refused(self, env):
        _seed(env)
        env.scope("author@example.com", ["tenant-b"])
        with pytest.raises(
            PermissionError, match="not permitted to act on that document"
        ) as raised:
            _call(env)
        assert type(raised.value).__name__ == "ResourceAccessDenied"
        _assert_untouched(env)

    def test_queue_managed_refused(self, env):
        _seed(env, HITLStatus="in_review", ObjectStatus="HITL_IN_PROGRESS")
        with pytest.raises(ValueError, match="^QUEUE_MANAGED") as raised:
            _call(env, ("Admin",))
        # A plain ValueError: the dispatcher maps it to 400 by its class name.
        assert type(raised.value) is ValueError
        _assert_untouched(env)

    def test_in_flight_refused(self, env):
        _seed(env, ObjectStatus="EXTRACTING")
        with pytest.raises(ValueError, match="currently extracting"):
            _call(env, ("Admin",))
        _assert_untouched(env)

    def test_stale_refused(self, env):
        _seed(env)
        with pytest.raises(ValueError, match="^STALE_EDIT") as raised:
            _call(env, base=b"what the editor loaded earlier")
        assert type(raised.value) is ValueError
        _assert_untouched(env)

    def test_records_field_edited(self, env):
        _seed(env, ExpiresAfter=1_900_000_000)
        saved = _call(env)
        stored = _stored(env)
        assert saved["savedData"] == stored.decode()
        assert saved["baseHash"] == hashlib.sha256(stored).hexdigest()
        assert saved["sectionId"] == "1" and saved["historyRecorded"] is True
        (entry,) = json.loads(stored)["_editHistory"]
        (item,) = _history(env)
        assert item["Event"] == "field_edited" and item["Source"] == "edit"
        assert item["Actor"] == "author@example.com"
        assert item["SourceId"] == entry["historyId"]
        assert item["Details"]["changes"] == [
            {"field": "Total", "from": "10", "to": "12"}
        ]
        assert int(item["ExpiresAfter"]) == 1_900_000_000

    def test_baseline_saved(self, env):
        _seed(env)
        saved = _call(
            env,
            baselineData=json.dumps({"inference_result": {"Total": "13"}}),
        )
        baseline = _stored(env, BASELINE_BUCKET)
        assert saved["baselineData"] == baseline.decode()
        assert saved["baselineBaseHash"] == hashlib.sha256(baseline).hexdigest()
        assert (
            json.loads(baseline)["_editHistory"]
            == json.loads(_stored(env))["_editHistory"]
        )
        (item,) = _history(env)
        assert item["Details"]["baseline"] is True

    def test_existing_baseline_saved_with_null_hash(self, env):
        # The editor sends no baseline hash on its first save, even when the
        # baseline exists; the server writes over the object it read.
        _seed(env)
        env.s3.put_object(
            Bucket=BASELINE_BUCKET,
            Key=RESULT_KEY,
            Body=json.dumps({"inference_result": {"Total": "9"}}).encode(),
        )
        saved = _call(
            env,
            baselineData=json.dumps({"inference_result": {"Total": "13"}}),
            baselineBaseHash=None,
        )
        baseline = json.loads(_stored(env, BASELINE_BUCKET))
        assert baseline["inference_result"]["Total"] == "13"
        assert (
            saved["baselineBaseHash"]
            == hashlib.sha256(_stored(env, BASELINE_BUCKET)).hexdigest()
        )

    @pytest.mark.parametrize(
        "marker", [{"TestSetId": "ts-1"}, {"SubmissionSource": "test-studio"}]
    )
    @pytest.mark.parametrize("groups", [("Admin",), ("Author",)])
    def test_test_run_baseline_refused_as_copy_to_baseline_refuses_it(
        self, env, marker, groups
    ):
        # A Test Studio run's baseline is its test set's ground truth. The save
        # refuses it with copyToBaseline's own text, for every role, and writes
        # neither the baseline nor the section result.
        from idp_common.document_scope import TEST_RUN_BASELINE_REFUSAL

        _seed(env, **marker)
        with pytest.raises(ValueError) as raised:
            _call(
                env,
                groups,
                baselineData=json.dumps({"inference_result": {"Total": "13"}}),
            )
        assert str(raised.value) == TEST_RUN_BASELINE_REFUSAL
        assert type(raised.value) is ValueError
        _assert_untouched(env)
        with pytest.raises(env.s3.exceptions.NoSuchKey):
            _stored(env, BASELINE_BUCKET)

    def test_test_run_baseline_refused_under_a_run_folder(self, env):
        # The key rule: a document under a folder with a testrun# record.
        run_key = "run-1/packet.pdf"
        _seed(env)
        item = env.tracking.get_item(Key={"PK": f"doc#{OBJECT_KEY}", "SK": "none"})[
            "Item"
        ]
        env.tracking.put_item(
            Item={**item, "PK": f"doc#{run_key}", "ObjectKey": run_key}
        )
        env.tracking.put_item(Item={"PK": "testrun#run-1", "SK": "metadata"})
        claims = {"email": "author@example.com", "cognito:groups": ["Author"]}
        with pytest.raises(ValueError, match="cannot be used as an evaluation"):
            env.mod.handler(
                {
                    "info": {"fieldName": "saveDocumentSectionEdits"},
                    "identity": {"username": "author", "claims": claims},
                    "arguments": {
                        "objectKey": run_key,
                        "sectionId": "1",
                        "editedData": json.dumps({"inference_result": {}}),
                        "baseHash": hashlib.sha256(STORED).hexdigest(),
                        "baselineData": json.dumps({"inference_result": {}}),
                    },
                },
                None,
            )
        assert _stored(env) == STORED

    @pytest.mark.parametrize(
        "marker", [{"TestSetId": "ts-1"}, {"SubmissionSource": "test-studio"}]
    )
    @pytest.mark.parametrize("groups", [("Author",), ("Author", "Reviewer")])
    def test_test_run_prediction_edit_refused_to_a_caller_who_is_not_an_admin(
        self, env, marker, groups
    ):
        # Completing the section review of a Test Studio run's document writes the
        # edited section into the test set's ground truth, and an Author never
        # completes that review, so an Author does not set its values here either.
        from idp_common.api_adapter import ResourceAccessDenied

        _seed(env, **marker)
        with pytest.raises(ResourceAccessDenied, match="reviewed in Test Studio"):
            _call(env, groups)
        _assert_untouched(env)

    def test_test_run_prediction_edit_refused_when_the_lookup_fails(
        self, env, monkeypatch
    ):
        from idp_common import document_scope
        from idp_common.api_adapter import ResourceAccessDenied

        _seed(env)

        def unanswerable(*_args, **_kwargs):
            raise RuntimeError("tracking table unavailable")

        monkeypatch.setattr(document_scope, "is_test_run_document_key", unanswerable)
        with pytest.raises(ResourceAccessDenied, match="reviewed in Test Studio"):
            _call(env, ("Author",))
        _assert_untouched(env)

    def test_test_run_prediction_edit_without_a_baseline_is_saved_by_an_admin(
        self, env
    ):
        # Only the baseline is the test set's for every role: an Admin, who may
        # complete the run's review, still edits the run's own result.
        _seed(env, TestSetId="ts-1")
        saved = _call(env, ("Admin",))
        assert json.loads(saved["savedData"])["inference_result"]["Total"] == "12"
