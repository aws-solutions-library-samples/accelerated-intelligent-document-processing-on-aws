# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A failed shard attempt's model usage reaches the section's metering (#2544).

A shard attempt that fails after the model answered some of its calls carries that
usage on the exception (``utils.attach_failure_metering``, #1923). On the Step
Functions route nothing read it: the shard's iteration failed, the retry that
completed the shard reported only its own calls, and the spend of every failed
attempt was on no document. ``extract_one_shard`` now records it in a per-shard
ledger beside the shard's result, and the attempt that completes the shard adds it
to the metering it persists, which is what the merge sums.

Strands-free: the shard runner is injected, as in ``test_runtime.py``.
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

import botocore.exceptions
import pytest
from pydantic import BaseModel

from idp_common.config.models import IDPConfig
from idp_common.extraction.runtime import (
    InProcessRuntime,
    NoopShardPersistence,
    S3ShardPersistence,
    extract_one_shard,
    failed_attempts_key,
    merge_shard_dicts,
    shard_result_key,
    shard_results_prefix,
)
from idp_common.utils.metering import attach_failure_metering

pytestmark = pytest.mark.unit

_KEY = "Extraction/bedrock/us.amazon.nova-2-lite-v1:0"


class _Model(BaseModel):
    account: str | None = None


class _S3:
    """get_object/put_object with S3's own miss: a ClientError coded NoSuchKey."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], bytes] = {}

    def put_object(self, Bucket, Key, Body, ContentType=None):  # noqa: N803
        self.store[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):  # noqa: N803
        if (Bucket, Key) not in self.store:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject"
            )
        return {"Body": io.BytesIO(self.store[(Bucket, Key)])}


def _usage(n: int) -> dict[str, Any]:
    return {_KEY: {"inputTokens": 1000 * n, "outputTokens": 10 * n}}


class _Attempts:
    """A shard runner whose attempts fail with usage until the last one succeeds."""

    def __init__(self, failures: list[dict[str, Any] | None], success: dict):
        self.failures = list(failures)
        self.success = success
        self.calls = 0

    async def __call__(self, **_kwargs: Any):
        self.calls += 1
        if self.failures:
            spent = self.failures.pop(0)
            error = RuntimeError("attempt failed")
            if spent is not None:
                attach_failure_metering(error, spent)
            raise error
        return _Model(account="A"), {"metering": dict(self.success)}


def _run(persistence, runner, **kwargs):
    return asyncio.run(
        extract_one_shard(
            shard_index=0,
            total_shards=2,
            payload={"content": [], "page_start": 0, "page_end": 2, "total_pages": 4},
            model_id="us.amazon.nova-2-lite-v1:0",
            data_format=_Model,
            config=IDPConfig(),
            section_id="sec",
            persistence=persistence,
            shard_runner=runner,
            **kwargs,
        )
    )


def _attempt_until_done(persistence, runner):
    while True:
        try:
            return _run(persistence, runner)
        except RuntimeError:
            continue


def test_failed_attempts_are_added_to_the_completing_attempt():
    s3 = _S3()
    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=s3)
    runner = _Attempts([_usage(1), _usage(2)], success=_usage(4))

    _fields, response = _attempt_until_done(persistence, runner)

    assert runner.calls == 3
    assert response["metering"] == _usage(7)
    # What the merge reads is the persisted record, so it is what must hold the sum.
    persisted = persistence.load("sec", 0, 2)
    assert persisted is not None and persisted["metering"] == _usage(7)
    _merged, merged_metering, _conflicts = merge_shard_dicts([persisted], _Model)
    # The merge also records the shard trace (#2801); the token usage is the rest.
    assert merged_metering.pop("_shard_process_trace")["num_shards"] == 1
    assert merged_metering == _usage(7)


def test_a_failure_with_no_usage_records_nothing():
    s3 = _S3()
    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=s3)
    runner = _Attempts([None], success=_usage(1))
    _fields, response = _attempt_until_done(persistence, runner)
    assert response["metering"] == _usage(1)
    assert ("bucket", failed_attempts_key("arn:exec", "sec", 0, 2)) not in s3.store


def test_a_skipped_shard_does_not_add_the_ledger_again():
    """Folded once, by the attempt that ran the agent; a later hit reuses it."""
    s3 = _S3()
    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=s3)
    _attempt_until_done(persistence, _Attempts([_usage(1)], success=_usage(4)))

    second = _Attempts([], success=_usage(100))
    _fields, response = _run(persistence, second)
    assert second.calls == 0
    assert response["metering"] == _usage(5)


def test_an_assessment_resume_does_not_add_the_ledger_again():
    """B5: extraction persisted with assessment pending, then assessment re-runs."""
    s3 = _S3()
    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=s3)

    class _Killed(BaseException):
        """Stands in for the Lambda being stopped: not caught as an Exception."""

    async def dies_in_assessment(**_kwargs):
        raise _Killed

    with pytest.raises(_Killed):
        _attempt_and_assess(
            persistence, _Attempts([_usage(1)], _usage(4)), dies_in_assessment
        )
    pending = persistence.load("sec", 0, 2)
    assert pending is not None and pending["assessment_pending"] is True
    assert pending["metering"] == _usage(5)

    async def assess(**_kwargs):
        return {"assessment": {"account": {"confidence": 0.9}}, "metering": {}}

    resumed = _Attempts([], success=_usage(100))
    _fields, response = _run(persistence, resumed, assess_runner=assess)
    assert resumed.calls == 0
    assert response["metering"] == _usage(5)


def _attempt_and_assess(persistence, runner, assess_runner):
    while True:
        try:
            return _run(persistence, runner, assess_runner=assess_runner)
        except RuntimeError:
            continue


def test_the_ledger_is_under_the_cleanup_prefix_and_is_not_a_shard_result():
    key = failed_attempts_key("arn:exec", "sec", 0, 2)
    assert key.startswith(shard_results_prefix("arn:exec", "sec"))
    assert key != shard_result_key("arn:exec", "sec", 0, 2)


def test_noop_persistence_records_nothing_and_still_raises():
    runner = _Attempts([_usage(1)], success=_usage(4))
    with pytest.raises(RuntimeError):
        _run(NoopShardPersistence(), runner)
    _fields, response = _run(NoopShardPersistence(), runner)
    assert response["metering"] == _usage(4)


def test_a_ledger_write_failure_does_not_mask_the_shard_error():
    class _Broken(_S3):
        def put_object(self, **_kwargs):
            raise RuntimeError("s3 down")

    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=_Broken())
    with pytest.raises(RuntimeError, match="attempt failed"):
        _run(persistence, _Attempts([_usage(1)], success=_usage(4)))


def test_an_unreadable_ledger_is_not_overwritten():
    """Only NoSuchKey means "no ledger"; any other read failure must not clobber it."""

    class _Throttled(_S3):
        throttle = False

        def get_object(self, Bucket, Key):  # noqa: N803
            if self.throttle:
                raise botocore.exceptions.ClientError(
                    {"Error": {"Code": "SlowDown", "Message": "slow"}}, "GetObject"
                )
            return super().get_object(Bucket=Bucket, Key=Key)

    s3 = _Throttled()
    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=s3)
    persistence.record_failed_attempt("sec", 0, 2, _usage(1))
    persistence.record_failed_attempt("sec", 0, 2, _usage(2))
    s3.throttle = True
    persistence.record_failed_attempt("sec", 0, 2, _usage(4))
    s3.throttle = False
    spent = [a["metering"] for a in persistence.load_failed_attempts("sec", 0, 2)]
    assert spent == [_usage(1), _usage(2)]


def test_in_process_shards_beside_a_failed_one_record_their_own_usage():
    """A plain gather let asyncio.run cancel the running siblings, which recorded
    nothing; with one deadline shared, a stop reaches all of them together."""
    import asyncio as _asyncio

    s3 = _S3()
    persistence = S3ShardPersistence("bucket", "arn:exec", s3_client=s3)

    from idp_common.extraction.agent_deadline import AgentDeadlineExceeded

    async def runner(*, payload, **_kwargs):
        delay = 0.01 if payload["page_start"] == 0 else 0.2
        await _asyncio.sleep(delay)
        error = AgentDeadlineExceeded(f"shard {payload['page_start']} failed")
        attach_failure_metering(error, _usage(payload["page_start"] + 1))
        raise error

    payloads = [
        {"content": [], "page_start": 0, "page_end": 2, "total_pages": 4},
        {"content": [], "page_start": 2, "page_end": 4, "total_pages": 4},
    ]
    with pytest.raises(AgentDeadlineExceeded, match="shard 0 failed"):
        _asyncio.run(
            InProcessRuntime(max_parallelism=2).run(
                shard_payloads=payloads,
                model_id="us.amazon.nova-2-lite-v1:0",
                data_format=_Model,
                config=IDPConfig(),
                section_id="sec",
                persistence=persistence,
                shard_runner=runner,
            )
        )
    assert [a["metering"] for a in persistence.load_failed_attempts("sec", 0, 2)] == [
        _usage(1)
    ]
    assert [a["metering"] for a in persistence.load_failed_attempts("sec", 2, 4)] == [
        _usage(3)
    ]


def _two_shard_run(runner, persistence=None):
    import asyncio as _asyncio

    payloads = [
        {"content": [], "page_start": 0, "page_end": 2, "total_pages": 4},
        {"content": [], "page_start": 2, "page_end": 4, "total_pages": 4},
    ]
    return _asyncio.run(
        InProcessRuntime(max_parallelism=2).run(
            shard_payloads=payloads,
            model_id="us.amazon.nova-2-lite-v1:0",
            data_format=_Model,
            config=IDPConfig(),
            section_id="sec",
            persistence=persistence,
            shard_runner=runner,
        )
    )


def _content_filtered() -> botocore.exceptions.ClientError:
    return botocore.exceptions.ClientError(
        {
            "Error": {
                "Code": "ValidationException",
                "Message": "Input blocked by the content filter.",
            }
        },
        "ConverseStream",
    )


def test_a_failure_a_retry_cannot_fix_cancels_the_siblings_and_is_raised():
    """It decides how the section is classified, and nothing should spend after it."""
    import asyncio as _asyncio

    from idp_common.extraction.agent_deadline import AgentDeadlineExceeded

    sibling_calls = []

    async def runner(*, payload, **_kwargs):
        if payload["page_start"] == 2:
            await _asyncio.sleep(0.01)
            raise _content_filtered()
        for call in range(40):
            sibling_calls.append(call)
            await _asyncio.sleep(0.02)
        raise AgentDeadlineExceeded("stopped")

    with pytest.raises(botocore.exceptions.ClientError):
        _two_shard_run(runner)
    assert len(sibling_calls) < 5


def test_the_first_transient_failure_is_raised_after_the_siblings_finish():
    import asyncio as _asyncio

    finished = []

    async def runner(*, payload, **_kwargs):
        if payload["page_start"] == 0:
            await _asyncio.sleep(0.01)
            raise ConnectionResetError("connection reset by peer")
        await _asyncio.sleep(0.1)
        finished.append(payload["page_start"])
        return _Model(account="B"), {"metering": {}}

    with pytest.raises(ConnectionResetError):
        _two_shard_run(runner)
    assert finished == [2]
