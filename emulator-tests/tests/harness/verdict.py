# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Writes what a run found as JSON, so that a failure can be read without a rerun.

A failed test's entry names each workflow state that failed, with its input, and each
function that raised, with its traceback and the end of its log.
"""

from __future__ import annotations

import json
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from . import catalogue
from .emulator import EMULATOR_VERSION
from .scenario import Deployment, Scenario
from .templates import WORK
from .worker import Call

PATH = WORK / "verdict.json"
#: How much of an event or a state's input an entry quotes.
QUOTED = 4000
LOG_LINES = 40


def _quoted(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value)
    return text if len(text) <= QUOTED else f"{text[:QUOTED]}… ({len(text)} characters)"


def failed_states(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each failure in a workflow's history, with the state it happened in."""
    events = {event["id"]: event for event in history}
    failures = []
    for event in history:
        details = next(
            (
                body
                for name, body in event.items()
                if name.endswith(("FailedEventDetails", "TimedOutEventDetails"))
            ),
            None,
        )
        if details is None or event["type"].startswith("Execution"):
            continue
        entered: dict[str, Any] | None = event
        while entered and "stateEnteredEventDetails" not in entered:
            entered = events.get(entered.get("previousEventId", 0))
        state = entered["stateEnteredEventDetails"] if entered else {}
        left = next(
            (
                later["stateExitedEventDetails"]
                for later in history
                if later["id"] > event["id"]
                and later.get("stateExitedEventDetails", {}).get("name")
                == state.get("name")
            ),
            {},
        )
        failures.append(
            {
                "state": state.get("name"),
                "input": _quoted(state.get("input", "")),
                "output": _quoted(left["output"]) if "output" in left else None,
                "error": details.get("error"),
                "cause": _quoted(details.get("cause", "")),
            }
        )
    return failures


def _workflows(scenario: Scenario) -> list[dict[str, Any]]:
    states = scenario.deployment.client("stepfunctions")
    found = []
    for execution in scenario.executions():
        pages = states.get_paginator("get_execution_history").paginate(
            executionArn=execution
        )
        history = [event for page in pages for event in page["events"]]
        found.append(
            {
                "execution": execution,
                "status": states.describe_execution(executionArn=execution)["status"],
                "states": [
                    event["stateEnteredEventDetails"]["name"]
                    for event in history
                    if "stateEnteredEventDetails" in event
                ],
                "failures": failed_states(history),
            }
        )
    return found


def _function(call: Call) -> dict[str, Any]:
    log = call.log.read_text().splitlines() if call.log and call.log.is_file() else []
    return {
        "function": call.function,
        "event": _quoted(call.event),
        "error": call.error,
        "traceback": call.traceback,
        "log": log[-LOG_LINES:],
    }


class Verdict:
    """The pytest plugin that collects the entries and writes the file."""

    def __init__(self, path: Path = PATH) -> None:
        self._path = path
        self._began = time.monotonic()
        #: By test, because a test can fail and then fail again as it is taken down.
        self._entries: dict[str, dict[str, Any]] = {}
        self._deployment: Deployment | None = None
        self._calls_before = 0

    def pytest_sessionstart(self) -> None:
        self._path.unlink(missing_ok=True)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item) -> None:
        self._deployment = getattr(item, "funcargs", {}).get("deployment")
        if self._deployment:
            self._calls_before = len(self._deployment.worker.calls)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item) -> Generator:
        report = (yield).get_result()
        # A test that passed has something to say once; a setup or teardown only when
        # it did not pass.
        if report.when != "call" and report.passed:
            return
        entry: dict[str, Any] = {
            "theme": item.path.parent.name,
            "scenario": catalogue.name(item.path),
            "test": item.name,
            "result": {"skipped": "not run"}.get(report.outcome, report.outcome),
            "seconds": round(report.duration, 1),
        }
        if report.skipped:
            entry["reason"] = report.longrepr[2].removeprefix("Skipped: ")
        if report.failed:
            entry["phase"] = report.when
            entry["error"] = report.longreprtext
            entry |= self._evidence(item)
        before = self._entries.get(item.nodeid, {})
        if before.get("result") == "failed":
            before["error"] += f"\n{entry['error']}"
        else:
            self._entries[item.nodeid] = entry

    def _evidence(self, item: pytest.Item) -> dict[str, Any]:
        scenario = getattr(item, "funcargs", {}).get("scenario")
        evidence: dict[str, Any] = {}
        if self._deployment:
            calls = self._deployment.worker.calls[self._calls_before :]
            evidence["functions"] = [_function(call) for call in calls if call.error]
        if scenario:
            try:
                evidence["workflows"] = _workflows(scenario)
            except Exception as error:  # noqa: BLE001 - the test's own failure matters more
                evidence["workflows"] = f"could not be read: {error}"
        return evidence

    def pytest_sessionfinish(self) -> None:
        if not self._entries:
            return
        results = {entry["result"] for entry in self._entries.values()}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(
                {
                    "result": "failed" if "failed" in results else "passed",
                    "emulator": EMULATOR_VERSION,
                    "seconds": round(time.monotonic() - self._began, 1),
                    "tests": list(self._entries.values()),
                    "substitutions": (
                        self._deployment.substitutions if self._deployment else []
                    ),
                },
                indent=2,
            )
        )

    def pytest_terminal_summary(self, terminalreporter: Any) -> None:
        for entry in self._entries.values():
            if entry["result"] == "not run":
                terminalreporter.write_line(
                    f"NOT RUN {entry['theme']}/{entry['scenario']}: {entry['reason']}"
                )
        if self._entries:
            terminalreporter.write_line(f"Verdict: {self._path}")
