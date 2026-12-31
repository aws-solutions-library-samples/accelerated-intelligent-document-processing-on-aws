# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The reporting writer retries a throttled S3 call, within bounds, and reports
what it could not save.

Under load S3 answers ``SlowDown`` (503) while it scales a prefix. botocore's
three attempts gave up within about three seconds, the writer's exception reached
the Lambda's catch-all, and the document's metering and section rows were lost
with no metric. These tests pin the three halves of the fix: a throttle that
clears is ridden out, the retries are bounded per call, per writer and by the
invocation's deadline, and a write that still fails comes back as a data set not
saved rather than as an exception.
"""

import io
import os
import time
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common import lambda_deadline
from idp_common.models import Document, Section
from idp_common.reporting import s3_retry
from idp_common.reporting.s3_retry import ReportingS3Retry
from idp_common.reporting.save_reporting_data import SaveReportingData

MODULE = "idp_common.reporting.save_reporting_data"
BUCKET = "reporting-bucket"


def _slow_down(operation="PutObject"):
    return ClientError(
        {
            "Error": {
                "Code": "SlowDown",
                "Message": "Please reduce your request rate.",
            },
            "ResponseMetadata": {"HTTPStatusCode": 503},
        },
        operation,
    )


class _Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


def _retry(sleeps, **kwargs):
    # Jitter at its maximum, so the bounds are tested at their worst case.
    return ReportingS3Retry(sleep=sleeps, jitter=lambda low, high: high, **kwargs)


def _short_retry(sleeps, **kwargs):
    # Short waits, so the attempt limit rather than the wait budget ends a ladder.
    return ReportingS3Retry(sleep=sleeps, jitter=lambda low, high: high / 100, **kwargs)


@pytest.fixture(autouse=True)
def _no_deadline():
    with lambda_deadline.lambda_deadline_scope():
        lambda_deadline.set_lambda_deadline_epoch(None)
        yield


@pytest.mark.unit
class TestLadder:
    def test_a_throttle_that_clears_is_ridden_out(self):
        sleeps = _Sleeps()
        operation = MagicMock(side_effect=[_slow_down(), _slow_down(), "stored"])
        assert _retry(sleeps).call("put", operation, Key="k") == "stored"
        assert operation.call_count == 3
        assert sleeps.calls == [0.5, 1.0]

    @pytest.mark.parametrize(
        "code,status",
        [
            ("SlowDown", 503),
            ("503", 503),
            ("500", 500),
            ("InternalError", 500),
            ("RequestTimeout", 400),
            ("ServiceUnavailable", 503),
        ],
    )
    def test_each_transient_answer_is_retried(self, code, status):
        error = ClientError(
            {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
            "PutObject",
        )
        operation = MagicMock(side_effect=[error, "stored"])
        assert _retry(_Sleeps()).call("put", operation) == "stored"
        assert operation.call_count == 2

    @pytest.mark.parametrize(
        "code", ["404", "NoSuchKey", "403", "AccessDenied", "PreconditionFailed"]
    )
    def test_a_definite_answer_is_not_retried(self, code):
        sleeps = _Sleeps()
        error = ClientError({"Error": {"Code": code}}, "HeadObject")
        operation = MagicMock(side_effect=error)
        with pytest.raises(ClientError):
            _retry(sleeps).call("head", operation)
        assert operation.call_count == 1
        assert sleeps.calls == []

    def test_a_throttle_that_persists_ends_after_the_last_attempt(self, caplog):
        sleeps = _Sleeps()
        operation = MagicMock(side_effect=_slow_down())
        with pytest.raises(ClientError), caplog.at_level("ERROR"):
            _short_retry(sleeps).call("PutObject s3://b/k", operation)
        assert operation.call_count == s3_retry.MAX_ATTEMPTS
        assert len(sleeps.calls) == s3_retry.MAX_ATTEMPTS - 1
        assert max(sleeps.calls) <= s3_retry.MAX_DELAY_SECONDS
        assert any(
            r.levelname == "ERROR"
            and "PutObject s3://b/k failed after" in r.getMessage()
            for r in caplog.records
        )

    def test_the_wait_allowance_can_end_a_call_before_its_last_attempt(self):
        sleeps = _Sleeps()
        operation = MagicMock(side_effect=_slow_down())
        with pytest.raises(ClientError):
            _retry(sleeps).call("put", operation)
        # 0.5 + 1 + 2 + 4 at the jitter's maximum, then the 0.5 s left of 8 s.
        assert sleeps.calls == [0.5, 1.0, 2.0, 4.0, 0.5]
        assert sum(sleeps.calls) == pytest.approx(s3_retry.MAX_TOTAL_DELAY_SECONDS)
        assert operation.call_count == 6

    def test_no_retry_ends_after_the_window_the_tracker_waits_for(self):
        # Each attempt takes 2 s on the injected clock and the waits are short,
        # so only the retry window can stop the ladder.
        now = {"t": 0.0}

        def clock():
            return now["t"]

        def operation():
            now["t"] += 2.0
            raise _slow_down()

        def sleep(seconds):
            now["t"] += seconds

        retry = ReportingS3Retry(
            sleep=sleep, jitter=lambda low, high: high / 100, clock=clock
        )
        with pytest.raises(ClientError):
            retry.call("put", operation)
        assert now["t"] <= s3_retry.MAX_RETRY_WINDOW_SECONDS
        assert now["t"] < s3_retry.MAX_ATTEMPTS * 2.0
        # A second call by the same writer is past the window: one attempt.
        calls = []

        def second():
            calls.append(1)
            now["t"] += 2.0
            raise _slow_down()

        with pytest.raises(ClientError):
            retry.call("put", second)
        assert len(calls) == 1

    def test_the_total_backoff_of_one_writer_is_bounded(self):
        sleeps = _Sleeps()
        retry = _retry(sleeps)
        calls = 0
        for _ in range(20):
            operation = MagicMock(side_effect=_slow_down())
            with pytest.raises(ClientError):
                retry.call("put", operation)
            calls += operation.call_count
        assert sum(sleeps.calls) <= s3_retry.MAX_TOTAL_DELAY_SECONDS + 1e-9
        assert retry.total_slept == pytest.approx(sum(sleeps.calls))
        # Once the allowance is spent a throttle is raised on its first attempt.
        operation = MagicMock(side_effect=_slow_down())
        with pytest.raises(ClientError):
            retry.call("put", operation)
        assert operation.call_count == 1

    def test_no_sleep_outlasts_the_invocation(self):
        sleeps = _Sleeps()
        lambda_deadline.set_lambda_deadline_epoch(
            time.time() + lambda_deadline.DEADLINE_RESERVE_SECONDS + 2.0
        )
        operation = MagicMock(side_effect=[_slow_down()] * 5 + ["stored"])
        assert _retry(sleeps).call("put", operation) == "stored"
        assert sleeps.calls and max(sleeps.calls) <= 2.0 + 1e-6

    def test_an_attempt_the_invocation_cannot_hold_is_not_begun(self):
        # Each attempt costs 10 s on the injected clock; 5 s are left.
        ticks = iter(range(0, 1000, 10))
        lambda_deadline.set_lambda_deadline_epoch(time.time() + 5.0)
        sleeps = _Sleeps()
        operation = MagicMock(side_effect=_slow_down())
        retry = _retry(sleeps, clock=lambda: float(next(ticks)))
        with pytest.raises(ClientError):
            retry.call("put", operation)
        assert operation.call_count == 1
        assert sleeps.calls == []


@pytest.fixture
def aws():
    with patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
            "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto placeholder
            "AWS_DEFAULT_REGION": "us-east-1",
        },
    ):
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=BUCKET)
            yield s3


def _saver(s3, sleeps):
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket=BUCKET)
    saver.s3_client = s3
    saver._s3_retry = _retry(sleeps)
    return saver


def _document(document_id="acme/W2.pdf"):
    doc = Document(id=document_id, input_key=document_id)
    doc.initial_event_time = "2026-12-01T10:00:00Z"
    doc.metering = {"OCR/textract/analyze_document": {"pages": 1}}
    doc.workflow_execution_arn = "arn:aws:states:us-east-1:1:execution:sm:run-1"
    doc.sections = [
        Section(
            section_id="1",
            classification="W2",
            page_ids=["1"],
            extraction_result_uri=f"s3://out/{document_id}/sections/1/result.json",
        )
    ]
    return doc


def _keys(s3, prefix):
    listed = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", [])
    return sorted(o["Key"] for o in listed)


def _throttled_puts(s3, failures):
    """``put_object`` answering SlowDown ``failures`` times, then really writing."""
    real = s3.put_object
    state = {"left": failures}

    def put_object(**kwargs):
        if state["left"] > 0:
            state["left"] -= 1
            raise _slow_down()
        return real(**kwargs)

    return put_object


@pytest.mark.unit
class TestWriter:
    def test_metering_throttled_twice_is_saved(self, aws):
        s3 = aws
        sleeps = _Sleeps()
        saver = _saver(s3, sleeps)
        with (
            patch.object(s3, "put_object", side_effect=_throttled_puts(s3, 2)),
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document(), ["metering"])
        assert [r["statusCode"] for r in results] == [200]
        (key,) = _keys(s3, "metering/")
        body = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
        assert pq.read_table(io.BytesIO(body)).num_rows == 1
        assert len(sleeps.calls) == 2

    def test_a_first_write_makes_one_conditional_put_and_no_head(self, aws):
        # A document key with no "/" and an execution name with no "_" have no
        # earlier name to look for; other names are also checked under the name
        # an earlier release gave them, so a reprocessed document is not counted
        # twice.
        s3 = aws
        saver = _saver(s3, _Sleeps())
        with (
            patch.object(s3, "put_object", wraps=s3.put_object) as put,
            patch.object(s3, "head_object", wraps=s3.head_object) as head,
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document("W2.pdf"), ["metering"])
        assert [r["statusCode"] for r in results] == [200]
        assert [c.kwargs.get("IfNoneMatch") for c in put.call_args_list] == ["*"]
        head.assert_not_called()

    def test_a_second_write_of_the_same_document_replaces_its_own_object(self, aws):
        s3 = aws
        saver = _saver(s3, _Sleeps())
        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save(_document(), ["metering"])
            results = saver.save(_document(), ["metering"])
        assert [r["statusCode"] for r in results] == [200]
        assert len(_keys(s3, "metering/")) == 1

    def test_a_persistent_throttle_is_a_data_set_not_saved(self, aws):
        s3 = aws
        sleeps = _Sleeps()
        saver = _saver(s3, sleeps)
        saver._s3_retry = _short_retry(sleeps)
        reached = []
        with (
            patch.object(s3, "put_object", side_effect=_slow_down()),
            patch.object(
                saver,
                "save_document_sections",
                side_effect=lambda d: reached.append(d) or {"statusCode": 200},
            ),
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document(), ["metering", "sections"])
        assert [(r["data_type"], r["statusCode"]) for r in results] == [
            ("metering", 500),
            ("sections", 200),
        ]
        assert "SlowDown" in results[0]["body"]
        # The data set after the failed one was still written.
        assert reached
        assert _keys(s3, "metering/") == []
        assert len(sleeps.calls) == s3_retry.MAX_ATTEMPTS - 1

    def test_metering_is_written_first_whatever_order_is_asked_for(self, aws):
        # The retry window is shared by the invocation and measured from the
        # writer's creation, so the first data set gets all of it. Metering decides
        # whether the workflow tracker writes the run's usage marker, so it goes
        # first, ahead of data sets whose writers read from S3 before writing.
        saver = _saver(aws, _Sleeps())
        order = []

        def writer(data_type):
            def write(*args, **kwargs):
                order.append(data_type)
                return {"statusCode": 200}

            return write

        requested = [
            "evaluation_results",
            "sections",
            "rule_validation_results",
            "document_reviews",
            "metering",
        ]
        with (
            patch.object(saver, "save_evaluation_results", writer(requested[0])),
            patch.object(saver, "save_document_sections", writer(requested[1])),
            patch.object(saver, "save_rule_validation_results", writer(requested[2])),
            patch.object(saver, "save_document_reviews", writer(requested[3])),
            patch.object(saver, "save_metering_data", writer(requested[4])),
        ):
            results = saver.save(_document(), requested, review=object())
        assert order[0] == "metering"
        assert sorted(order) == sorted(requested)
        assert [r["data_type"] for r in results] == order

    def test_the_reporting_client_states_its_retry_mode(self):
        with patch("boto3.client", return_value=MagicMock()) as client:
            SaveReportingData(reporting_bucket=BUCKET)
        config = client.call_args_list[0].kwargs["config"]
        assert config.retries == {"mode": "standard", "total_max_attempts": 1}

    def test_the_reporting_client_bounds_one_attempt(self):
        # botocore's default read timeout is 60 s. The last retry begins at most
        # MAX_RETRY_WINDOW_SECONDS after the writer's creation, so one attempt
        # that makes no progress must give up within the rest of the tracker's
        # longest wait (15 s).
        with patch("boto3.client", return_value=MagicMock()) as client:
            SaveReportingData(reporting_bucket=BUCKET)
        config = client.call_args_list[0].kwargs["config"]
        assert config.connect_timeout == 2
        assert config.read_timeout == 3
        assert (
            s3_retry.MAX_RETRY_WINDOW_SECONDS
            + config.connect_timeout
            + config.read_timeout
            <= 15
        )

    def test_an_endpoint_without_conditional_writes_still_takes_the_write(self, aws):
        s3 = aws
        saver = _saver(s3, _Sleeps())
        real = s3.put_object
        not_implemented = ClientError(
            {
                "Error": {"Code": "NotImplemented"},
                "ResponseMetadata": {"HTTPStatusCode": 501},
            },
            "PutObject",
        )

        def put_object(**kwargs):
            if "IfNoneMatch" in kwargs:
                raise not_implemented
            return real(**kwargs)

        with (
            patch.object(s3, "put_object", side_effect=put_object),
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document("W2.pdf"), ["metering"])
        assert [r["statusCode"] for r in results] == [200]
        assert len(_keys(s3, "metering/")) == 1

    def test_a_throttled_removal_of_the_earlier_object_is_retried(self, aws):
        # A document key with "/" has an earlier name; the object there holding
        # this document's rows is removed after the write, and a throttle on that
        # removal must not leave the document counted twice.
        s3 = aws
        sleeps = _Sleeps()
        saver = _saver(s3, sleeps)
        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save(_document(), ["metering"])
        (key,) = _keys(s3, "metering/")
        prefix, name = key.rsplit("/", 1)
        legacy = f"{prefix}/acme_W2.pdf_exec_run-1_results.parquet"
        assert legacy != key, name
        s3.copy_object(
            Bucket=BUCKET, Key=legacy, CopySource={"Bucket": BUCKET, "Key": key}
        )
        s3.delete_object(Bucket=BUCKET, Key=key)

        real = s3.delete_objects
        state = {"left": 2}

        def delete_objects(**kwargs):
            if state["left"] > 0:
                state["left"] -= 1
                raise _slow_down("DeleteObjects")
            return real(**kwargs)

        with (
            patch.object(s3, "delete_objects", side_effect=delete_objects),
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document(), ["metering"])
        assert [r["statusCode"] for r in results] == [200]
        assert _keys(s3, "metering/") == [key]
        assert len(sleeps.calls) == 2


def _with_earlier_object(s3, saver):
    """Leave this document's metering object under its earlier name only."""
    with patch(f"{MODULE}.emit_document_cost_metrics"):
        saver.save(_document(), ["metering"])
    (key,) = _keys(s3, "metering/")
    prefix = key.rsplit("/", 1)[0]
    legacy = f"{prefix}/acme_W2.pdf_exec_run-1_results.parquet"
    assert legacy != key
    s3.copy_object(Bucket=BUCKET, Key=legacy, CopySource={"Bucket": BUCKET, "Key": key})
    s3.delete_object(Bucket=BUCKET, Key=key)
    return key, legacy


def _per_key_refusals(s3, code, failures):
    """``delete_objects`` answering 200 with a per-key ``code`` ``failures`` times."""
    real = s3.delete_objects
    calls = {"n": 0}

    def delete_objects(**kwargs):
        calls["n"] += 1
        if calls["n"] <= failures:
            return {
                "Errors": [
                    {"Key": o["Key"], "Code": code, "Message": "refused"}
                    for o in kwargs["Delete"]["Objects"]
                ]
            }
        return real(**kwargs)

    return delete_objects, calls


@pytest.mark.unit
class TestEarlierObjectRemoval:
    def test_a_per_key_throttle_on_the_removal_is_retried(self, aws):
        # S3 refuses one key of a DeleteObjects inside a 200 answer, so no
        # ClientError carries the SlowDown; the ladder must still see it.
        s3 = aws
        sleeps = _Sleeps()
        saver = _saver(s3, sleeps)
        key, _legacy = _with_earlier_object(s3, saver)
        delete_objects, calls = _per_key_refusals(s3, "SlowDown", 2)
        with (
            patch.object(s3, "delete_objects", side_effect=delete_objects),
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document(), ["metering"])
        assert [r["statusCode"] for r in results] == [200]
        assert "earlierObjectsLeft" not in results[0]
        assert _keys(s3, "metering/") == [key]
        assert calls["n"] == 3
        assert len(sleeps.calls) == 2

    def test_a_per_key_refusal_is_not_retried_and_is_reported(self, aws, caplog):
        s3 = aws
        sleeps = _Sleeps()
        saver = _saver(s3, sleeps)
        key, legacy = _with_earlier_object(s3, saver)
        delete_objects, calls = _per_key_refusals(s3, "AccessDenied", 99)
        with (
            patch.object(s3, "delete_objects", side_effect=delete_objects),
            patch(f"{MODULE}.emit_document_cost_metrics"),
            caplog.at_level("ERROR"),
        ):
            results = saver.save(_document(), ["metering"])
        assert calls["n"] == 1
        assert sleeps.calls == []
        # Saved under the new name, with the earlier object named as left.
        assert [(r["data_type"], r["statusCode"]) for r in results] == [
            ("metering", 200)
        ]
        assert results[0]["earlierObjectsLeft"] == [legacy]
        assert sorted(_keys(s3, "metering/")) == sorted([key, legacy])
        assert any(
            r.levelname == "ERROR" and legacy in r.getMessage() for r in caplog.records
        )

    def test_the_report_names_only_the_data_set_that_left_one(self, aws):
        s3 = aws
        saver = _saver(s3, _Sleeps())
        _with_earlier_object(s3, saver)
        delete_objects, _calls = _per_key_refusals(s3, "AccessDenied", 99)
        with (
            patch.object(s3, "delete_objects", side_effect=delete_objects),
            patch.object(
                saver, "save_document_sections", return_value={"statusCode": 200}
            ),
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            results = saver.save(_document(), ["metering", "sections"])
        assert [("earlierObjectsLeft" in r) for r in results] == [True, False]


def _error(code, status, operation):
    return ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


def _on_key(real, key, behaviour):
    """``real`` for every key but ``key``, which gets ``behaviour``."""

    def call(**kwargs):
        if kwargs.get("Key") == key:
            return behaviour(**kwargs)
        return real(**kwargs)

    return call


@pytest.mark.unit
class TestEarlierObjectOwnerUnknown:
    """An earlier object whose owner cannot be checked is left and reported."""

    def _save(self, s3, saver, head=None, get=None):
        with ExitStack() as stack:
            stack.enter_context(patch(f"{MODULE}.emit_document_cost_metrics"))
            if head is not None:
                stack.enter_context(patch.object(s3, "head_object", side_effect=head))
            if get is not None:
                stack.enter_context(patch.object(s3, "get_object", side_effect=get))
            return saver.save(_document(), ["metering"])

    def test_an_earlier_object_whose_check_fails_is_reported(self, aws, caplog):
        s3 = aws
        saver = _saver(s3, _Sleeps())
        key, legacy = _with_earlier_object(s3, saver)

        def refuse(**kwargs):
            raise _error("InvalidRequest", 400, "HeadObject")

        with caplog.at_level("ERROR"):
            results = self._save(
                s3, saver, head=_on_key(s3.head_object, legacy, refuse)
            )
        assert [r["statusCode"] for r in results] == [200]
        assert results[0]["earlierObjectsLeft"] == [legacy]
        assert sorted(_keys(s3, "metering/")) == sorted([key, legacy])
        assert any(
            r.levelname == "ERROR"
            and legacy in r.getMessage()
            and "may count it twice" in r.getMessage()
            for r in caplog.records
        )

    def test_an_unreadable_earlier_object_is_reported(self, aws, caplog):
        s3 = aws
        saver = _saver(s3, _Sleeps())
        key, legacy = _with_earlier_object(s3, saver)

        def no_owner(**kwargs):
            return {"Metadata": {}}

        def unreadable(**kwargs):
            raise _error("AccessDenied", 403, "GetObject")

        with caplog.at_level("ERROR"):
            results = self._save(
                s3,
                saver,
                head=_on_key(s3.head_object, legacy, no_owner),
                get=_on_key(s3.get_object, legacy, unreadable),
            )
        assert [r["statusCode"] for r in results] == [200]
        assert results[0]["earlierObjectsLeft"] == [legacy]
        assert sorted(_keys(s3, "metering/")) == sorted([key, legacy])
        assert any(
            r.levelname == "ERROR" and "may count it twice" in r.getMessage()
            for r in caplog.records
        )

    def test_a_forbidden_check_of_the_earlier_name_is_not_reported(self, aws):
        # 403 is how S3 answers for a missing object when the caller may not
        # list the bucket, so on such a bucket it means no earlier object; were
        # it reported, every write with an earlier name would be counted.
        s3 = aws
        saver = _saver(s3, _Sleeps())
        legacy = "metering/no-such-earlier-object.parquet"

        def forbidden(**kwargs):
            raise _error("403", 403, "HeadObject")

        with patch.object(
            s3, "head_object", side_effect=_on_key(s3.head_object, legacy, forbidden)
        ):
            written = saver._save_records_as_parquet(
                [{"document_id": "acme/W2.pdf"}],
                "metering/current.parquet",
                pa.schema([("document_id", pa.string())]),
                document_id="acme/W2.pdf",
                legacy_key=legacy,
            )
        assert written is True
        assert saver._earlier_objects_left == []
