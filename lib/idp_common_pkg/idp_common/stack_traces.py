# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Removing the stack traces of the processing functions from what a non-Admin sees.

A failed processing step leaves its traceback in several places: the error payload a
Lambda function returns (``stackTrace``, or ``trace`` from a Node.js function), the
``Cause`` Step Functions builds from that payload, the ``Stack trace:`` section the
flow viewer renders, an X-Ray exception's ``stack``, and the text of a CloudWatch log
line (Python's ``File "...", line N, in f`` frames, raw or JSON-escaped). A frame
names a source file, a line number and the libraries a function bundles.

Only an Admin is shown them. ``getStepFunctionExecution`` applies
:func:`withhold_stack_traces` to its response for every other caller, and the Error
Analyzer agent applies it to the output of its tools for every other caller
(:func:`idp_common.agents.common.caller_context.withholds_stack_traces`), as do the
fine-tuning job reads for a job's ``errorMessage``. The error type and message of
every failure are kept, so the reader can still see why a document failed. Where a
message is built from another function's error payload and outlives the request,
:func:`lambda_error_summary` keeps only that payload's type and message.

A leaf module: it imports only the standard library.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

#: The groups shown stack traces.
STACK_TRACE_GROUPS = ("Admin",)

#: Where the flow viewer starts the stack trace of a Lambda error payload.
STACK_TRACE_MARKER = "\n\nStack trace:\n"
#: What replaces failure detail that holds a traceback in a shape that cannot be
#: separated from it.
WITHHELD = "(further error detail is shown to administrators)"
#: What replaces a run of stack frames inside text.
FRAMES_WITHHELD = "(stack frames are shown to administrators)"
#: The member of a Lambda error payload (and of a Step Functions ``Cause`` built from
#: one) that holds its traceback.
STACK_TRACE_KEY = "stackTrace"

# A line break, raw or JSON-escaped (a log line that is itself JSON).
_NL = r"(?:\n|\\n)"


def _python_frame(nl: str, quote: str, path: str, rest: str) -> str:
    """One Python frame: ``File "<path>", line <n>, in <name>``, the source line after
    it and Python 3.11's caret line. ``nl`` is a line break, ``quote`` a quote,
    ``path`` a quoted path's characters and ``rest`` the rest of a line, each in the
    form the text spells them."""
    return (
        rf"(?P<nl>{nl}|^)[ \t]*File {quote}{path}{quote}, line \d+(?:, in {rest})?"
        rf"(?:{nl}[ \t]{{2,}}(?![ \t]*File {quote}){rest})?"
        rf"(?:{nl}[ \t]+[~^][~^ ]*(?={nl}|$|\"))?"
    )


#: A frame in plain text: a line ends at a line break.
_RAW_PYTHON_FRAME = re.compile(_python_frame(r"\n", '"', r"[^\n\"]*", r"[^\n]*"))
#: A frame inside a JSON string (a JSON log line): a line ends at an escaped line
#: break, and the string, so the frame too, ends at the first quote that is not
#: escaped. Any other escape is part of the line.
_ESCAPED_PYTHON_FRAME = re.compile(
    _python_frame(r"\\n", r"\\\"", r"(?:[^\"\\]|\\[^n\"])*", r"(?:[^\"\\]|\\[^n])*")
)
#: One Node.js frame: ``at <name> (<path>:<line>:<col>)``, in either form.
_NODE_FRAME = re.compile(
    rf"(?P<nl>{_NL}|^)[ \t]+at [^\n\\\"]*?:\d+:\d+\)?(?={_NL}|$|\")"
)
#: What a reader appends to text it cut short (the CloudWatch logs service's
#: ``... [truncated]``), kept after a frame withheld at the end of the text.
_TRUNCATION_TAIL = r"(?P<tail>\.\.\. ?\[truncated\])?"
#: A frame cut short at the end of the text, which the patterns above, needing a
#: closing quote and ``, line <n>`` (or ``:<line>:<col>``), do not match: a log line
#: truncated inside a frame. Its path is withheld like a whole frame's. A Node.js frame
#: is taken to be one once it has reached its path, an opening parenthesis or a slash.
#: What may follow a cut frame's path: nothing (the quote never closed), or its
#: closing quote and a prefix of ``, line <n>``. A line that only begins with
#: ``File "`` and goes on to say something else is not a frame.
_CUT_AFTER_PATH = r"(?:,(?: (?:l(?:i(?:n(?:e(?: \d*)?)?)?)?)?)?)?"
_CUT_FRAMES = (
    re.compile(
        rf"(?P<nl>\\n|^)[ \t]*File \\\"(?:[^\"\\]|\\[^n\"])*?"
        rf"(?:\\\"{_CUT_AFTER_PATH})?\\?{_TRUNCATION_TAIL}\Z"
    ),
    re.compile(
        rf"(?P<nl>\n|^)[ \t]*File \"[^\n\"]*?(?:\"{_CUT_AFTER_PATH})?"
        rf"{_TRUNCATION_TAIL}\Z"
    ),
    re.compile(
        rf"(?P<nl>{_NL}|^)[ \t]+at [^\n\\\"]*?[(/][^\n\\\"]*?{_TRUNCATION_TAIL}\Z"
    ),
)
_SENTINEL = "\x00"
_SENTINEL_RUN = re.compile(rf"(?P<nl>{_NL}|^){_SENTINEL}(?:{_NL}?{_SENTINEL})*")


def may_see_stack_traces(groups: Iterable[str]) -> bool:
    """Whether a caller in ``groups`` is shown stack traces."""
    return any(group in STACK_TRACE_GROUPS for group in groups)


def _without_frames(text: str) -> str:
    """``text`` with every run of Python or Node.js stack frames replaced by one
    :data:`FRAMES_WITHHELD`. The ``Traceback`` header and the final
    ``<Type>: <message>`` line are kept."""
    if "File " not in text and " at " not in text:
        return text
    marked = text
    for frame in (_ESCAPED_PYTHON_FRAME, _RAW_PYTHON_FRAME, _NODE_FRAME):
        marked = frame.sub(lambda m: m.group("nl") + _SENTINEL, marked)
    for cut in _CUT_FRAMES:
        marked = cut.sub(
            lambda m: (
                m.group("nl")
                + _SENTINEL
                + (" " + m.group("tail") if m.group("tail") else "")
            ),
            marked,
            count=1,
        )
    if _SENTINEL not in marked:
        return text
    return _SENTINEL_RUN.sub(
        lambda m: m.group("nl") + ("  " if m.group("nl") else "") + FRAMES_WITHHELD,
        marked,
    )


def _is_xray_stack(stack: Any, owner: dict) -> bool:
    """Whether ``stack``, a member of ``owner``, is an X-Ray exception's frames.

    Recognised by its own shape, a list of frames carrying a ``path``, ``line`` or
    ``label``, or by its owner having an exception's ``message`` or ``type``. Neither
    alone is required: X-Ray leaves out a ``message`` the exception had none for.
    """
    if not isinstance(stack, list):
        return False
    if "message" in owner or "type" in owner:
        return True
    return any(
        isinstance(frame, dict) and bool({"path", "line", "label"} & frame.keys())
        for frame in stack
    )


def _without_stack_trace_members(value: Any) -> Any:
    """``value`` with every traceback removed, at any depth, including inside a string
    member that is itself JSON (a ``Cause`` is one)."""
    if isinstance(value, dict):
        # A Node.js error payload names its traceback `trace`; an X-Ray exception
        # names it `stack`.
        error_payload = "errorMessage" in value
        exception = _is_xray_stack(value.get("stack"), value)
        return {
            key: _without_stack_trace_members(member)
            for key, member in value.items()
            if key != STACK_TRACE_KEY
            and not (error_payload and key == "trace")
            and not (exception and key == "stack")
        }
    if isinstance(value, list):
        return [_without_stack_trace_members(member) for member in value]
    if isinstance(value, tuple):
        return tuple(_without_stack_trace_members(member) for member in value)
    if isinstance(value, str):
        return _text_without_stack_traces(value)
    return value


def _text_without_stack_traces(text: str) -> str:
    """``text`` with any stack trace removed.

    The shapes that carry one: the rendered ``Stack trace:`` section of a step error,
    a JSON document (an execution's or a step's input or output, which holds a caught
    error's ``Cause``), a step error ending in a JSON cause (``<error>: {...}`` or
    ``Task timed out: <error> - {...}``), and stack frames in plain or JSON-escaped
    text (a log line). Anything else is returned unchanged.
    """
    head, marker, _trace = text.partition(STACK_TRACE_MARKER)
    if marker:
        text = head
    text = _without_frames(text)
    if STACK_TRACE_KEY not in text:
        return text
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            parsed = json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            return json.dumps(_without_stack_trace_members(parsed))
    start = text.find("{")
    if start > 0:
        try:
            parsed = json.loads(text[start:])
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            return text[:start] + json.dumps(
                _without_stack_trace_members(parsed), indent=2
            )
    # A traceback in a shape none of the above parses (a truncated log line, say):
    # keep what comes before the traceback member, which in a Lambda error payload
    # is the error message and type, and withhold the rest rather than return it.
    prefix = text[: text.find(STACK_TRACE_KEY)].rstrip(' \t{[,:-"\\')
    return f"{prefix}: {WITHHELD}" if prefix else WITHHELD


def lambda_error_summary(payload: str | bytes) -> str:
    """The error type and message of the error payload a failed Lambda invocation
    returns (``FunctionError``), without its stack trace.

    For a message that names another function's failure and is read beyond its logs:
    stored on a record, returned by an API, or raised into a step error. A payload
    that is not a Lambda error payload is returned with any stack trace withheld.
    """
    text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        parsed = None
    if isinstance(parsed, dict) and ("errorMessage" in parsed or "errorType" in parsed):
        error_type = str(parsed.get("errorType") or "").strip()
        message = str(parsed.get("errorMessage") or "").strip()
        summary = (
            f"{error_type}: {message}"
            if error_type and message
            else error_type or message
        )
        if summary:
            return _text_without_stack_traces(summary)
    # Not a Lambda error payload, or one whose type and message are both empty:
    # whatever detail it has, less any stack trace.
    return _text_without_stack_traces(text)


def withhold_stack_traces(value: Any) -> Any:
    """``value`` as a caller who is not an Admin is shown it.

    The error type and message of every failure are kept; the stack traces of the
    processing functions are removed from every string, and every traceback member
    from every mapping, at any depth. Values of other types are returned unchanged.
    """
    return _without_stack_trace_members(value)
