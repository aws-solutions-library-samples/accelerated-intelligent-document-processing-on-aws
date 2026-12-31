# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp_common.stack_traces`` keeps every failure's error type and message and
removes the frames of every traceback shape the processing functions leave."""

import json

import pytest

from idp_common.stack_traces import (
    FRAMES_WITHHELD,
    lambda_error_summary,
    may_see_stack_traces,
    withhold_stack_traces,
)

pytestmark = pytest.mark.unit

PY_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "/var/task/index.py", line 42, in handler\n'
    "    result = process(event)\n"
    "             ^^^^^^^^^^^^^^\n"
    '  File "/opt/python/idp_common/x.py", line 7, in process\n'
    '    raise ValueError("bad page")\n'
    "ValueError: bad page"
)
NODE_TRACE = (
    "TypeError: bad page\n"
    "    at handler (/var/task/index.js:10:5)\n"
    "    at process (node:internal/process:3:1)"
)
LAMBDA_PAYLOAD = {
    "errorMessage": "bad page",
    "errorType": "ValueError",
    "requestId": "r-1",
    "stackTrace": ['  File "/var/task/index.py", line 42, in handler\n    x()\n'],
}


def _assert_no_frames(text: str) -> None:
    assert "/var/task" not in text
    assert "/opt/python" not in text
    assert "line 42" not in text
    assert "stackTrace" not in text


def test_python_frames_in_text_are_removed_and_the_error_kept():
    out = withhold_stack_traces("[ERROR] ValueError: bad page\n" + PY_TRACE)
    _assert_no_frames(out)
    assert out.count(FRAMES_WITHHELD) == 1
    assert "Traceback (most recent call last):" in out
    assert out.endswith("ValueError: bad page")


def test_python_frames_in_a_json_log_line_are_removed_and_it_stays_json():
    line = json.dumps({"level": "ERROR", "message": "failed", "exception": PY_TRACE})
    out = withhold_stack_traces(line)
    _assert_no_frames(out)
    parsed = json.loads(out)
    assert parsed["message"] == "failed"
    assert parsed["exception"].endswith("ValueError: bad page")


@pytest.mark.parametrize(
    "exception",
    [
        'boom\n  File "/var/task/index.py", line 42, in handler',
        'boom\n  File "/var/task/index.py", line 42, in handler\n    x = f("a")',
        "boom\n    at handler (/var/task/index.js:10:5)",
    ],
)
def test_a_frame_that_ends_a_json_string_leaves_the_members_after_it(exception):
    line = json.dumps({"exception": exception, "requestId": "abc"})
    out = withhold_stack_traces(line)
    assert "/var/task" not in out
    parsed = json.loads(out)
    assert parsed["requestId"] == "abc"
    assert parsed["exception"].startswith("boom")


def test_a_frame_in_plain_text_loses_its_whole_source_line():
    out = withhold_stack_traces(PY_TRACE)
    assert 'bad page")' not in out and "process(event)" not in out


def test_node_frames_are_removed():
    out = withhold_stack_traces(NODE_TRACE)
    assert "/var/task" not in out and "node:internal" not in out
    assert out.startswith("TypeError: bad page")


def test_a_lambda_error_payload_and_a_cause_built_from_one_lose_the_trace():
    out = withhold_stack_traces(
        {"payload": LAMBDA_PAYLOAD, "cause": json.dumps(LAMBDA_PAYLOAD)}
    )
    _assert_no_frames(json.dumps(out))
    assert out["payload"]["errorMessage"] == "bad page"
    assert json.loads(out["cause"])["errorType"] == "ValueError"


def test_a_truncated_lambda_payload_keeps_the_message_before_the_trace():
    out = withhold_stack_traces(json.dumps(LAMBDA_PAYLOAD)[:120])
    _assert_no_frames(out)
    assert "bad page" in out and "ValueError" in out


@pytest.mark.parametrize(
    "text",
    [
        # Cut inside the path, after the path, and inside `, line <n>`.
        PY_TRACE[: PY_TRACE.index("/opt/python/") + 16] + "... [truncated]",
        PY_TRACE[: PY_TRACE.index("x.py") + 6] + "... [truncated]",
        PY_TRACE[: PY_TRACE.index("x.py") + 9],
        # The same frame cut inside a JSON log line.
        json.dumps({"exception": PY_TRACE})[
            : json.dumps({"exception": PY_TRACE}).index("/opt/python/") + 16
        ]
        + "... [truncated]",
        # A Node.js frame cut inside its path.
        NODE_TRACE[: NODE_TRACE.index("/var/task") + 6] + "... [truncated]",
        # Nothing before the cut frame.
        '  File "/opt/python/idp_common/x... [truncated]',
    ],
    ids=["in-path", "after-path", "in-line", "json", "node", "alone"],
)
def test_a_frame_cut_short_at_the_end_loses_its_path(text):
    out = withhold_stack_traces(text)
    assert "/var/task" not in out and "/opt/python" not in out
    assert FRAMES_WITHHELD in out
    assert out.endswith("[truncated]") == text.endswith("[truncated]")


def test_a_frame_shaped_line_inside_json_does_not_take_the_members_after_it():
    """Inside a one-line JSON document a frame ends at an escaped line break or the
    string's closing quote, never at the end of the whole text."""
    cause = (
        "java.lang.IllegalStateException: boom\n"
        "    at com.example.Handler.handle(Handler.java:42)\n"
        "    at java.base/java.lang.Thread.run(Thread.java:840)"
    )
    text = json.dumps({"Error": "States.TaskFailed", "Cause": cause, "Status": "X"})
    out = json.loads(withhold_stack_traces(text))
    assert out["Status"] == "X" and out["Error"] == "States.TaskFailed"


@pytest.mark.parametrize(
    "text",
    [
        'Could not read File "a.pdf" from the input bucket',
        'File "/tmp/input.pdf" is not a valid PDF',
        'Upload rejected\nFile "a.pdf" could not be parsed',
        json.dumps({"error": 'File "a.pdf" could not be parsed'}),
    ],
    ids=["mid-line", "line-initial", "last-line", "json"],
)
def test_a_line_that_merely_mentions_a_file_is_kept(text):
    assert withhold_stack_traces(text) == text


def test_an_xray_exception_loses_its_stack():
    exc = {
        "id": "e1",
        "message": "bad page",
        "type": "ValueError",
        "stack": [{"path": "/var/task/index.py", "line": 42, "label": "handler"}],
    }
    out = withhold_stack_traces([exc])
    assert out == [{"id": "e1", "message": "bad page", "type": "ValueError"}]


@pytest.mark.parametrize(
    "exc",
    [
        {"id": "e1", "type": "NullPointerException"},
        {"id": "e1"},
    ],
)
def test_an_xray_exception_without_a_message_loses_its_stack(exc):
    frames = [{"path": "/var/task/index.py", "line": 42, "label": "handler"}]
    assert withhold_stack_traces([{**exc, "stack": frames}]) == [exc]


def test_values_without_a_trace_are_unchanged():
    value = {"a": 1, "b": [None, 2.5, "plain error"], "c": ("x",), "stack": [1]}
    assert withhold_stack_traces(value) == value


@pytest.mark.parametrize(
    "groups,shown",
    [(["Admin"], True), (["Author", "Admin"], True), (["Author"], False), ([], False)],
)
def test_only_an_admin_sees_stack_traces(groups, shown):
    assert may_see_stack_traces(groups) is shown


JAVA_PAYLOAD = json.dumps(
    {
        "errorMessage": "model has no decision named Route",
        "errorType": "java.lang.IllegalArgumentException",
        "stackTrace": ["org.example.Handler.handleRequest(Handler.java:88)"],
    }
)


@pytest.mark.parametrize("payload", [JAVA_PAYLOAD, JAVA_PAYLOAD.encode()])
def test_a_lambda_error_payload_is_summarised_to_its_type_and_message(payload):
    assert lambda_error_summary(payload) == (
        "java.lang.IllegalArgumentException: model has no decision named Route"
    )


def test_a_payload_with_only_a_message_keeps_the_message():
    payload = json.dumps({"errorMessage": "boom", "stackTrace": ["a.py:1"]})
    assert lambda_error_summary(payload) == "boom"


def test_a_payload_that_is_not_an_error_payload_has_its_trace_withheld():
    summary = lambda_error_summary(PY_TRACE)
    assert "/var/task/index.py" not in summary
    assert summary.endswith("ValueError: bad page")


def test_a_payload_with_an_empty_type_and_message_keeps_its_other_detail():
    payload = json.dumps(
        {"errorType": "", "errorMessage": " ", "requestId": "r-1", "stackTrace": ["a"]}
    )
    summary = lambda_error_summary(payload)
    assert "r-1" in summary
    assert '"a"' not in summary
