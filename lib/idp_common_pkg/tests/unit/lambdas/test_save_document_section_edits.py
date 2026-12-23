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
