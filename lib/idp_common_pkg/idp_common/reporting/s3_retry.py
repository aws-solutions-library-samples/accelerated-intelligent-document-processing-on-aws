# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Bounded retries for the reporting writer's S3 calls.

S3 answers ``SlowDown`` (HTTP 503) while it scales a busy prefix, and the
reporting bucket's ``metering/`` and ``document_sections/`` prefixes take a write
for every document. botocore's standard mode makes three attempts and sleeps at
most about three seconds between them, which a burst at benchmark load outlasts:
the write then failed and the document's rows were never stored. S3's guidance for
``SlowDown`` is to retry with backoff, so the writer retries a transient failure
here. Its S3 client makes one attempt per call, so this is the only ladder, and
the client's connect and read timeouts (``save_reporting_data._S3_CLIENT_CONFIG``)
bound one attempt that makes no progress.

The ladder is bounded four ways, because an unbounded ladder in a Lambda is a
known way to lose a whole invocation:

* at most :data:`MAX_ATTEMPTS` attempts per call;
* each sleep is drawn with full jitter from ``0`` to
  ``min(MAX_DELAY_SECONDS, BASE_DELAY_SECONDS * 2 ** retry)``, and the sleeps of
  one :class:`ReportingS3Retry` (one invocation's writer) add up to at most
  :data:`MAX_TOTAL_DELAY_SECONDS`; once that is spent, a transient failure is
  raised at once;
* no retry is begun that could not end within :data:`MAX_RETRY_WINDOW_SECONDS` of
  the writer's creation, counting the worst attempt measured. With the client's
  timeouts (2 s to connect, 3 s to read) the last retry gives up by about 15 s if
  S3 stops answering, the workflow tracker's longest wait. The window bounds when a
  retry begins, not when the step answers: every call still makes its first
  attempt;
* with the invocation's deadline published (``idp_common.lambda_deadline``), a
  sleep is shortened to end before it, and an attempt as expensive as the worst
  one measured is not begun when the invocation cannot hold it.

Only failures :func:`idp_common.utils.transient_errors.is_transient_error` calls
transient are retried (throttling such as ``SlowDown``, HTTP 500/502/503/504,
``RequestTimeout``, ``InternalError``, dropped connections, timeouts). A 404, 403,
409, 412 or 501 is raised on the first attempt. Every call retried here is idempotent: a PUT to the
same key with the same body, a HEAD, a GET, or the deletion of an object under the
name an earlier release gave it.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Callable, Optional

from idp_common.lambda_deadline import attempt_cannot_finish, clamp_sleep_to_budgets
from idp_common.utils.transient_errors import is_transient_error

logger = logging.getLogger(__name__)

#: Attempts per S3 call made through :meth:`ReportingS3Retry.call`.
MAX_ATTEMPTS = 8
#: The cap of the first sleep, doubled for each later one.
BASE_DELAY_SECONDS = 0.5
#: The cap of any one sleep.
MAX_DELAY_SECONDS = 8.0
#: The most one writer sleeps in total across all its calls.
MAX_TOTAL_DELAY_SECONDS = 8.0
#: The time, from the writer's creation, within which every retry must be able to
#: end. The workflow tracker waits for the step's answer for 2 to 15 s
#: (``REPORTING_MIN_READ_SECONDS`` to ``REPORTING_MAX_READ_SECONDS``, less when its
#: own invocation is short of time)
#: and makes one attempt, and it records a run's usage as reported only from that
#: answer, so the writer stops retrying in time to give it. The configuration read
#: before the writer is created and a cold start are outside this window; a step
#: that still answers late is handled as any answer the tracker stops waiting for
#: (a warning, the usage saved, the marker not written).
MAX_RETRY_WINDOW_SECONDS = 10.0


class ReportingS3Retry:
    """One writer's retry state: the time it has slept and its worst attempt."""

    def __init__(
        self,
        *,
        sleep: Optional[Callable[[float], None]] = None,
        jitter: Optional[Callable[[float, float], float]] = None,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.sleep = sleep if sleep is not None else time.sleep
        self._jitter = jitter if jitter is not None else random.uniform
        self._clock = clock if clock is not None else time.monotonic
        self.total_slept = 0.0
        self.worst_attempt_seconds = 0.0
        self._created = self._clock()

    def call(self, what: str, operation: Callable[..., Any], **kwargs: Any) -> Any:
        """``operation(**kwargs)``, retried while it fails transiently.

        ``what`` names the call in the log. The last failure is raised unchanged
        when the attempts, the total sleep allowance or the invocation run out.
        """
        attempt = 1
        while True:
            attempt_start_time = self._clock()
            try:
                return operation(**kwargs)
            except Exception as error:
                self.worst_attempt_seconds = max(
                    self.worst_attempt_seconds, self._clock() - attempt_start_time
                )
                if not is_transient_error(error):
                    raise
                backoff = self._backoff_within_budgets(
                    attempt, self.worst_attempt_seconds
                )
                if backoff is None:
                    logger.error(
                        f"{what} failed after {attempt} attempt(s) and "
                        f"{self.total_slept:.1f} s of backoff in this invocation: "
                        f"{error}"
                    )
                    raise
                logger.warning(
                    f"{what} failed transiently on attempt {attempt} of "
                    f"{MAX_ATTEMPTS} ({error}); retrying in {backoff:.2f} s"
                )
                self.sleep(backoff)
                self.total_slept += backoff
                attempt += 1

    def _backoff_within_budgets(
        self, attempt: int, worst_attempt_seconds: float
    ) -> Optional[float]:
        """The sleep before attempt ``attempt + 1``, or None to stop retrying.

        None after the last attempt, once this writer's total sleep allowance is
        spent, when the costliest attempt measured plus the sleep cannot finish
        in what is left of the invocation, and when they could not end within
        ``MAX_RETRY_WINDOW_SECONDS`` of the writer's creation. A sleep is shortened, never lengthened,
        to fit the allowance and the deadline (less
        ``lambda_deadline.DEADLINE_RESERVE_SECONDS``).
        """
        if attempt >= MAX_ATTEMPTS:
            return None
        if self.total_slept >= MAX_TOTAL_DELAY_SECONDS:
            return None
        cap = min(MAX_DELAY_SECONDS, BASE_DELAY_SECONDS * (2 ** (attempt - 1)))
        backoff = clamp_sleep_to_budgets(
            self._jitter(0.0, cap),
            total_slept=self.total_slept,
            max_total_delay=MAX_TOTAL_DELAY_SECONDS,
        )
        if attempt_cannot_finish(worst_attempt_seconds + backoff, "reporting S3 call"):
            return None
        elapsed = self._clock() - self._created
        if elapsed + backoff + worst_attempt_seconds > MAX_RETRY_WINDOW_SECONDS:
            return None
        return backoff


__all__ = [
    "BASE_DELAY_SECONDS",
    "MAX_ATTEMPTS",
    "MAX_DELAY_SECONDS",
    "MAX_RETRY_WINDOW_SECONDS",
    "MAX_TOTAL_DELAY_SECONDS",
    "ReportingS3Retry",
]
