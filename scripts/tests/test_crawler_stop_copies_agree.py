# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The two copies of the crawler stop keep the same bounds and tolerated answers.

``idp_sdk/_core/glue_crawlers.py`` (``idp-cli delete``, #2774) and
``scripts/sdlc/teardown_sweeps.py`` (the integration harness, #2742) each stop a
stack's running Glue crawlers before its delete, and the harness does not import
the SDK, so the logic is copied. Each says to fix both together; this holds
their bounds, their tolerated StopCrawler answers and their reading of a
crawler reported with no state equal.
"""

from __future__ import annotations

import importlib.util
import sys

import gate_premises
import pytest

pytestmark = pytest.mark.unit

REPO = gate_premises.REPO_ROOT


def _load(relative: str, name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_two_crawler_stops_agree():
    sdk = _load("lib/idp_sdk/idp_sdk/_core/glue_crawlers.py", "_sdk_glue_crawlers")
    harness = _load("scripts/sdlc/teardown_sweeps.py", "_harness_teardown_sweeps")
    assert sdk.DEFAULT_WAIT_SECONDS == harness.DEFAULT_CRAWLER_WAIT_SECONDS
    assert sdk.POLL_SECONDS == harness.CRAWLER_POLL_SECONDS
    assert set(sdk._NOTHING_TO_STOP) == set(harness.CRAWLER_NOTHING_TO_STOP_CODES)

    class NoState:
        def get_crawler(self, Name):  # noqa: N803 - boto3 shape
            return {"Crawler": {"Name": Name}}

    assert sdk._state(NoState(), "c") == harness._crawler_state(NoState(), "c")


class _FirstReadFails:
    """A crawler whose first GetCrawler is throttled and which is then RUNNING
    until it is stopped, after which it reads READY."""

    def __init__(self):
        self.calls = []
        self.state = "RUNNING"

    def get_crawler(self, Name):  # noqa: N803 - boto3 shape
        self.calls.append("get")
        if self.calls.count("get") == 1:
            err = Exception("ThrottlingException")
            err.response = {"Error": {"Code": "ThrottlingException"}}  # type: ignore[attr-defined]
            raise err
        state = self.state
        if state == "STOPPING":
            self.state = "READY"
        return {"Crawler": {"Name": Name, "State": state}}

    def stop_crawler(self, Name):  # noqa: N803 - boto3 shape
        self.calls.append("stop")
        self.state = "STOPPING"


def test_both_copies_retry_a_crawler_whose_first_read_fails():
    """A failed first state read is read again within the wait, the crawler is
    stopped once it reads RUNNING, and the wait ends READY with no finding, in
    both copies and with the same calls (#2981)."""
    sdk = _load("lib/idp_sdk/idp_sdk/_core/glue_crawlers.py", "_sdk_glue_crawlers")
    harness = _load("scripts/sdlc/teardown_sweeps.py", "_harness_teardown_sweeps")
    sdk_glue, harness_glue = _FirstReadFails(), _FirstReadFails()
    assert sdk.stop_crawlers(sdk_glue, ["c"], sleep=lambda _s: None) == []
    assert (
        harness.stop_crawlers(
            harness_glue, ["c"], "S", log=lambda _m: None, sleep=lambda _s: None
        )
        == []
    )
    assert "stop" in sdk_glue.calls
    assert sdk_glue.calls == harness_glue.calls


class _FirstReadDenied:
    """Every GetCrawler is refused for lack of permission."""

    def __init__(self):
        self.calls = []

    def get_crawler(self, Name):  # noqa: N803 - boto3 shape
        self.calls.append("get")
        err = Exception("AccessDeniedException")
        err.response = {"Error": {"Code": "AccessDeniedException"}}  # type: ignore[attr-defined]
        raise err

    def stop_crawler(self, Name):  # noqa: N803 - boto3 shape
        self.calls.append("stop")


def test_both_copies_report_a_permanent_first_read_failure_at_once():
    """Only a throttle or service fault is worth waiting on; a permission
    refusal is reported at once, with no wait, in both copies (#2981)."""
    sdk = _load("lib/idp_sdk/idp_sdk/_core/glue_crawlers.py", "_sdk_glue_crawlers")
    harness = _load("scripts/sdlc/teardown_sweeps.py", "_harness_teardown_sweeps")
    assert set(sdk._TRANSIENT_READ_CODES) == set(harness._TRANSIENT_READ_CODES)
    assert set(sdk._PERMANENT_READ_HINTS) == set(harness._PERMANENT_READ_HINTS)
    slept = []
    sdk_glue, harness_glue = _FirstReadDenied(), _FirstReadDenied()
    sdk_findings = sdk.stop_crawlers(sdk_glue, ["c"], sleep=slept.append)
    harness_findings = harness.stop_crawlers(
        harness_glue, ["c"], "S", log=lambda _m: None, sleep=slept.append
    )
    assert len(sdk_findings) == len(harness_findings) == 1
    assert "AccessDeniedException" in sdk_findings[0]
    assert sdk_glue.calls == harness_glue.calls == ["get"]
    assert slept == []
    # An error carrying its code only in its message reads the same way.
    assert not sdk._read_is_transient(Exception("AccessDeniedException: no"))
    assert sdk._read_is_transient(Exception("Read timeout on endpoint URL"))
    assert harness._read_is_transient(Exception("ThrottlingException: slow down"))
