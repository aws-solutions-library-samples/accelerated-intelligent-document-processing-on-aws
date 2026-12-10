# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The evaluation handler's Bedrock retry ladders stop inside its invocation.

The evaluation Lambda reaches Bedrock through two clients: the LLM judge
(``compare_llm``) calls the shared default client, whose ladder retries a throttle
seven times with sleeps doubling from 2 s to 128 s, and SEMANTIC comparisons call a
dedicated embedding client with a two-retry ladder. Both ladders shorten their sleeps
and refuse an attempt that cannot finish, but only against a deadline some handler
has published. The evaluation handler published none, so a judge call that began
late in the invocation under sustained throttling slept its whole ladder and ran past
the function's timeout. Lambda then kills the function, Step Functions reports
``Sandbox.Timedout``, and the document is recorded as an evaluation that timed out,
where a ``TransientError`` raised in time is retried by EvaluationStep.

Each test drives the deployed ``handler`` with a context reporting the 900 s the
function is configured with, an evaluation service stubbed to spend part of that on
earlier work and then make one real comparator call, and a Bedrock transport that
throttles every request. The clock is a fake one patched into the handler, the client
and ``lambda_deadline`` together, so the sleeps are recorded rather than slept and all
three agree about what time it is.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from idp_common import lambda_deadline
from idp_common.bedrock import client as client_mod
from idp_common.bedrock.client import DEFAULT_MAX_RETRIES, default_client
from idp_common.config.models import IDPConfig
from idp_common.evaluation.stickler_backend import comparators
from idp_common.lambda_deadline import (
    DEADLINE_RESERVE_SECONDS,
    get_lambda_deadline_epoch,
    set_lambda_deadline_epoch,
)
from idp_common.models import Document, Section, Status
from idp_common.utils.transient_errors import TransientError
from tests.unit._handler_loading import load_with_xray_stubbed

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[5]
evaluation_index: ModuleType = load_with_xray_stubbed(
    "deadline_ladder_evaluation_index",
    REPO_ROOT / "patterns" / "unified" / "src" / "evaluation_function" / "index.py",
)

#: The evaluation function's configured timeout, which the context reports.
INVOCATION_SECONDS = 900.0
#: Seconds of the invocation already spent comparing other fields when the
#: throttling starts. The judge's unbounded ladder sleeps 2+4+...+128 = 254 s,
#: so it overruns from any start later than 900 - 254 = 646 s.
EARLIER_WORK_SECONDS = 700.0
#: What one throttled request occupies of the clock.
THROTTLE_SECONDS = 0.05


class FakeClock:
    """A clock the test drives, standing in for the ``time`` module."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Generator[FakeClock]:
    fake = FakeClock()
    for module in (client_mod, lambda_deadline, evaluation_index):
        monkeypatch.setattr(module, "time", fake)
    # Jitter would make the recorded sleeps approximate.
    monkeypatch.setattr(client_mod.random, "random", lambda: 0.0)
    assert client_mod.time is fake and lambda_deadline.time is fake
    assert evaluation_index.time is fake
    # A stub left on the class by another module's teardown would make every
    # sleep zero, and the bounded ladder below would pass without being bounded.
    backoff = vars(client_mod.BedrockClient)["_backoff_within_invocation"]
    assert backoff.__qualname__ == "BedrockClient._backoff_within_invocation", (
        f"the backoff is patched before this test starts: {backoff!r}"
    )
    yield fake


@pytest.fixture(autouse=True)
def _no_deadline_in_force():
    set_lambda_deadline_epoch(None)
    yield
    set_lambda_deadline_epoch(None)


@pytest.fixture(autouse=True)
def _no_metrics():
    with patch("idp_common.metrics.put_metric"):
        yield


class _Context:
    function_name = "evaluation-deadline"
    memory_limit_in_mb = 1024
    aws_request_id = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        return int(INVOCATION_SECONDS * 1000)


def _document() -> Document:
    return Document(
        id="doc.pdf",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.EXTRACTING,
        num_pages=1,
        pages={},
        sections=[Section(section_id="1", classification="w2", page_ids=["1"])],
    )


def _throttle(operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, operation
    )


def _throttling(clock: FakeClock, operation: str, calls: list[float]):
    """A transport call that takes ``THROTTLE_SECONDS`` and is always throttled."""

    def _call(**_kwargs: Any) -> Any:
        calls.append(clock.now)
        clock.advance(THROTTLE_SECONDS)
        raise _throttle(operation)

    return _call


def _run_handler(
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    earlier_work: float,
    comparison: Callable[[], Any],
) -> tuple[float, BaseException]:
    """Invoke ``handler`` with one comparator call after ``earlier_work`` seconds.

    Returns the deadline the invocation started with and the error it raised.
    """
    monkeypatch.setenv("WORKING_BUCKET", "")
    monkeypatch.setattr(evaluation_index, "get_config", lambda **kw: IDPConfig())
    monkeypatch.setattr(evaluation_index, "_get_document_service", MagicMock)
    monkeypatch.setattr(
        evaluation_index, "load_baseline_document", lambda key: _document()
    )
    monkeypatch.setattr(evaluation_index, "boto3", MagicMock())

    def _evaluate_document(**_kwargs: Any) -> Any:
        clock.advance(earlier_work)
        return comparison()

    service = MagicMock()
    service.evaluate_document.side_effect = _evaluate_document
    monkeypatch.setattr(
        evaluation_index,
        "evaluation",
        SimpleNamespace(EvaluationService=lambda **kw: service),
    )

    deadline = clock.now + INVOCATION_SECONDS
    with pytest.raises(TransientError) as raised:
        evaluation_index.handler({"document": _document().to_dict()}, _Context())
    assert get_lambda_deadline_epoch() is None, "the deadline outlived the handler"
    return deadline, raised.value


def _caused_by_throttle(error: BaseException) -> bool:
    seen: BaseException | None = error
    while seen is not None:
        if (
            isinstance(seen, ClientError)
            and seen.response["Error"]["Code"] == "ThrottlingException"
        ):
            return True
        seen = seen.__cause__
    return False


def test_a_throttled_judge_call_stops_before_the_invocation_ends(
    monkeypatch: pytest.MonkeyPatch, clock: FakeClock
):
    """The judge's ladder ends inside the 900 s, raising the throttle as transient.

    Started 700 s in, the unbounded ladder sleeps 254 s and ends 54 s past the wall.
    Bounded, every sleep fits inside the invocation less the reserve, and the ladder
    makes all of its attempts — a throttle is cheap, so none of them is refused — and
    then raises with time still left for the handler to report the failure.
    """
    calls: list[float] = []
    transport = MagicMock()
    transport.converse.side_effect = _throttling(clock, "Converse", calls)
    monkeypatch.setattr(default_client, "_client", transport)

    deadline, error = _run_handler(
        monkeypatch,
        clock,
        EARLIER_WORK_SECONDS,
        lambda: comparators.compare_llm(
            "Acme Corp", "ACME Corporation", "w2", "employer_name", "", {}
        ),
    )

    assert len(calls) == DEFAULT_MAX_RETRIES + 1, "the judge call was not retried"
    assert clock.sleeps, "the ladder did not back off at all"
    assert clock.now < deadline, (
        f"the judge's retry ladder ran {clock.now - deadline:.0f}s past the end of "
        "the invocation; the function would be killed instead of raising"
    )
    assert all(start < deadline for start in calls)
    assert sum(clock.sleeps) <= (
        INVOCATION_SECONDS - EARLIER_WORK_SECONDS - DEADLINE_RESERVE_SECONDS
    )
    # Bounded by shortening, not by a stubbed backoff: the sleeps that fit are the
    # ladder's own, and only the one that would cross the wall is cut.
    nominal = [default_client._calculate_backoff(n) for n in range(DEFAULT_MAX_RETRIES)]
    assert clock.sleeps[:-1] == nominal[:-1]
    assert 0.0 < clock.sleeps[-1] < nominal[-1]
    assert _caused_by_throttle(error), f"not the throttle that ended it: {error!r}"


def test_the_judge_ladder_is_unchanged_with_time_to_spare(
    monkeypatch: pytest.MonkeyPatch, clock: FakeClock
):
    """Published early in the invocation, the deadline changes no sleep at all.

    The other half of the bound: the deadline only shortens a sleep that would run
    past the wall, so a judge call with the whole invocation ahead of it backs off
    exactly as it always has.
    """
    calls: list[float] = []
    transport = MagicMock()
    transport.converse.side_effect = _throttling(clock, "Converse", calls)
    monkeypatch.setattr(default_client, "_client", transport)

    _run_handler(
        monkeypatch,
        clock,
        0.0,
        lambda: comparators.compare_llm(
            "Acme Corp", "ACME Corporation", "w2", "employer_name", "", {}
        ),
    )

    assert clock.sleeps == [
        default_client._calculate_backoff(n) for n in range(DEFAULT_MAX_RETRIES)
    ]
    assert max(clock.sleeps) == 128.0


def test_the_semantic_embedding_client_honours_the_same_deadline(
    monkeypatch: pytest.MonkeyPatch, clock: FakeClock
):
    """The dedicated embedding client reads the deadline the handler published.

    Its own ladder is short (two retries, backoff capped at 4 s), so it cannot
    overrun alone; what is asserted is that the deadline reaches it. With less than
    the reserve left, every sleep is shortened to nothing, where an unpublished
    deadline leaves the ladder's 1 s and 2 s sleeps in place.
    """
    monkeypatch.setattr(comparators, "_embedding_client", None)
    embedding_client = comparators._get_embedding_client()
    calls: list[float] = []
    transport = MagicMock()
    transport.invoke_model.side_effect = _throttling(clock, "InvokeModel", calls)
    monkeypatch.setattr(embedding_client, "_client", transport)

    earlier_work = INVOCATION_SECONDS - DEADLINE_RESERVE_SECONDS + 1.0
    deadline, error = _run_handler(
        monkeypatch,
        clock,
        earlier_work,
        lambda: comparators.embed_for_evaluation(
            "Acme Corp", "amazon.titan-embed-text-v2:0"
        ),
    )

    assert len(calls) == comparators.EMBEDDING_MAX_RETRIES + 1
    assert clock.sleeps == [0.0] * comparators.EMBEDDING_MAX_RETRIES
    assert clock.now < deadline
    assert _caused_by_throttle(error), f"not the throttle that ended it: {error!r}"
