# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The nightly edge sweep's Slack post: the night's high findings, counted rest.

``edge_sweep.main`` calls :func:`post_summary` once, after it writes the report, and
this module decides whether anything is posted. It posts only from the scheduled
pipeline for ``develop``, only through :data:`WEBHOOK_ENV`, and never changes the
sweep's outcome: every failure is one line in the job log.

What is posted
--------------
A Slack Workflow Builder webhook takes four Text variables, and the workflow's own
message lays them out, so the post is plain text with no markup:

* ``status``: ``⚠️ 4 high findings``, ``✅ no high findings``, or, when the run
  stopped before it reviewed every edge it planned, ``⚠️ stopped after 5 of 8:``
  and the reason, ahead of the high count;
* ``commit``: develop's head, eight characters;
* ``job_url``: the job's own ``CI_JOB_URL``, the only link in the post;
* ``summary``: the range, one sentence on what a review checks, each high finding
  as its connection and the first sentence of the finding, whether it was found
  tonight or is still open from an earlier night, the medium and low findings
  counted, what the night covered and how long it took, and its spend.

A finding is read from its tag line, ``**<kind> · <severity>**``, which
``.claude/skills/edge-sweep/SKILL.md`` tells each review to write. A connection is
named by its edge's ``between`` participants: the map's ``name`` for a host feature,
an extension's ``displayName`` from its ``feature.yaml`` or the marketplace catalog,
and the id when neither names it.

The review texts come from ``edge_sweep``'s outcomes, which have already passed
``edge_sweep.kept_text``: a review holding a credential shape, an internal hostname
or image markup is the withheld notice, which carries no finding. Everything a
review or the map wrote is then reduced by :func:`plain` to letters, digits and
plain punctuation, so nothing in the post can mention a person or a channel, format
text or carry a link. The summary stays within :data:`SUMMARY_CHARS`, and lists at
most :data:`HIGH_LISTED` high findings, the rest as "+N more".

The webhook
-----------
:data:`WEBHOOK_ENV` is a bearer credential, set at the ``edge-sweep`` environment
scope, which only the ``edge_sweep`` job declares. That job also runs the model, so
:func:`take_webhook` removes the variable from the process environment before any
review starts, and no ``claude`` session inherits it. Nothing printed quotes it.
The post follows the first-time-user stories' own (``ai_ux_test_stories.post_slack``):
an https URL with a host and no user, password or fragment, no redirect followed,
a 30 second timeout and at most 4 KiB of the answer read.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import yaml

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
for _entry in (str(_SCRIPTS_DIR), str(_SCRIPTS_DIR / "tests")):
    if _entry not in sys.path:
        sys.path.append(_entry)

import test_feature_edges as edge_gate  # noqa: E402
from ux_runner import section  # noqa: E402

WEBHOOK_ENV = "EDGE_SWEEP_SLACK_WEBHOOK_URL"
POSTING_BRANCH = "develop"
SLACK_SECONDS = 30.0
SUMMARY_CHARS = 2000
HIGH_LISTED = 10
HEADLINE_CHARS = 140
LABEL_CHARS = 80
REASON_CHARS = 160
URL_CHARS = 500

NO_HEADLINE = "a finding with no one-line statement, see the report"

EXPLAINER = (
    "Each review checks one place where one feature integrates with, overlaps or "
    "reuses another: does the other side still match, is anything stale, do the "
    "screens agree."
)

#: ``edge_sweep``'s outcome vocabulary, which this module reads but does not
#: import, because ``edge_sweep`` imports this module.
REVIEWED_STATES = frozenset({"reviewed", "withheld"})
FINDING_VERDICTS = frozenset({"drift found", "could not tell"})
SEVERITIES = ("high", "medium", "low")

_ANSWER_BYTES = 4096
_WEBHOOK_CHARS = 2048
_KEPT = frozenset(" '’,;:()?-–—\"“”$%+=")
_FINDING = re.compile(
    r"^\s*(?:\d+[.)]\s*)?(?:\*\*)?\s*(?:\d+[.)]\s*)?"
    r"(breakage|staleness|ux[- ]drift)\s*[·•|/]\s*(high|medium|low)\b"
    r"[\s*]*(?:[—–:-]+[\s*]*)?(.*)$",
    re.IGNORECASE,
)
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*?)\s*$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*\"“(])")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class _Plan(Protocol):
    @property
    def scope(self) -> str: ...

    @property
    def order(self) -> tuple[str, ...]: ...

    @property
    def over_cap(self) -> tuple[str, ...]: ...

    @property
    def touches(self) -> Mapping[str, Any]: ...

    @property
    def carried(self) -> tuple[str, ...]: ...


class _Outcome(Protocol):
    @property
    def edge(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def detail(self) -> str: ...

    @property
    def cost_usd(self) -> float | None: ...

    @property
    def text(self) -> str: ...

    @property
    def verdict(self) -> str | None: ...


class _Memory(Protocol):
    @property
    def at(self) -> str: ...

    @property
    def verdict(self) -> str | None: ...


@dataclass(frozen=True)
class Finding:
    """One finding's tag and the first sentence of what it says."""

    edge: str
    kind: str
    severity: str
    headline: str


@dataclass(frozen=True)
class Night:
    """What one run of the sweep did, as ``edge_sweep.main`` knows it at the end."""

    base: str
    head: str
    plan: _Plan
    outcomes: Sequence[_Outcome]
    memory: Mapping[str, _Memory]
    edge_map: Mapping[str, Any]
    max_usd: float
    minutes: float
    covered: bool
    gap: str | None = None
    memory_note: str | None = None


def plain(text: object, limit: int) -> str:
    """``text`` on one line as letters, digits and plain punctuation, at most
    ``limit`` characters, cut at a word with an ellipsis.

    Every other character is a space, so ``@``, ``<``, ``>``, ``&``, ``!``, ``*``,
    ``_``, ``~``, ``#``, backticks and slashes are gone. A full stop is kept only where it cannot join a
    domain name: at the end of a word, or between two digits.
    """
    if not isinstance(text, str):
        return ""
    flat = section.flatten(text)
    kept: list[str] = []
    for index, char in enumerate(flat):
        before = flat[index - 1] if index else ""
        after = flat[index + 1] if index + 1 < len(flat) else ""
        if char.isalnum() or char in _KEPT:
            kept.append(char)
        elif char == "." and (
            not after or after.isspace() or (before.isdigit() and after.isdigit())
        ):
            kept.append(char)
        else:
            kept.append(" ")
    return shorten(" ".join("".join(kept).split()), limit)


def shorten(text: str, limit: int) -> str:
    """``text`` within ``limit`` characters, cut at the last whole word with "…"."""
    if len(text) <= limit:
        return text
    if limit < 2:
        return text[:limit]
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-–—") + "…"


def _findings_section(text: str) -> list[str]:
    """The lines under a ``Findings`` heading, or every line when there is none."""
    lines = text.splitlines()
    starts = [
        index
        for index, line in enumerate(lines)
        if (heading := _HEADING.match(line)) and heading.group(1).lower() == "findings"
    ]
    if not starts:
        return lines
    body: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if _HEADING.match(line):
            break
        body.append(line)
    return body


def first_sentence(text: str) -> str:
    """The text up to its first sentence break, without trailing bold markers."""
    text = text.strip().rstrip("*").strip()
    return _SENTENCE_END.split(text, maxsplit=1)[0].strip()


def findings_in(edge: str, text: str) -> list[Finding]:
    """Each tagged finding in a review's text, in the order the review gives them."""
    found: list[Finding] = []
    for line in _findings_section(text):
        match = _FINDING.match(line)
        if match is None:
            continue
        kind, severity, rest = match.groups()
        found.append(
            Finding(
                edge,
                kind.lower().replace(" ", "-"),
                severity.lower(),
                first_sentence(rest),
            )
        )
    return found


def participant_names(
    edge_map: Mapping[str, Any], read: Callable[[str], str | None]
) -> dict[str, str]:
    """``{participant: name}`` from the map, each ``feature.yaml`` and the catalog.

    ``read`` returns a tracked file's text at the head, or None.
    """
    names: dict[str, str] = {}
    participants = edge_map.get("participants")
    for key, entry in (
        participants if isinstance(participants, Mapping) else {}
    ).items():
        if isinstance(entry, Mapping) and isinstance(entry.get("name"), str):
            names[str(key)] = entry["name"]
    for feature_id, directory in edge_gate.feature_dirs().items():
        manifest = _yaml_mapping(read(f"{directory}/feature.yaml"))
        if isinstance(manifest.get("displayName"), str):
            names.setdefault(feature_id, manifest["displayName"])
    catalog = _yaml_mapping(read(edge_gate.MARKETPLACE_CATALOG))
    entries = catalog.get("features")
    for entry in entries if isinstance(entries, list) else []:
        if (
            isinstance(entry, Mapping)
            and isinstance(entry.get("featureId"), str)
            and isinstance(entry.get("displayName"), str)
        ):
            names.setdefault(entry["featureId"], entry["displayName"])
    return names


def _yaml_mapping(text: str | None) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def edge_label(edge: str, edge_map: Mapping[str, Any], names: Mapping[str, str]) -> str:
    """The connection an edge names, as its participants joined by ``↔``."""
    edges = edge_map.get("edges")
    entry = edges.get(edge) if isinstance(edges, Mapping) else None
    between = entry.get("between") if isinstance(entry, Mapping) else None
    if not isinstance(between, list) or not between:
        return plain(edge, LABEL_CHARS) or "an edge"
    each = max(LABEL_CHARS // len(between), 12)
    parts = [
        plain(names.get(str(p), str(p)), each) or plain(str(p), each) for p in between
    ]
    return shorten(" ↔ ".join(part for part in parts if part), LABEL_CHARS)


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _stopped(night: Night) -> str | None:
    """Why the run reviewed fewer edges than it planned, or None."""
    planned = set(night.plan.order)
    mine = [o for o in night.outcomes if o.edge in planned]
    for outcome in mine:
        if outcome.status == "not run":
            return outcome.detail or "a bound stopped the run"
    if mine and all(o.status == "failed" for o in mine):
        return mine[0].detail or "every review failed"
    return None


def _status(night: Night, highs: int) -> str:
    count = _plural(highs, "high finding") if highs else "no high findings"
    reason = _stopped(night)
    if reason is not None:
        reviewed = sum(1 for o in night.outcomes if o.status in REVIEWED_STATES)
        lead = (
            f"⚠️ stopped after {reviewed} of {len(night.plan.order)}: "
            f"{plain(reason, REASON_CHARS)}"
        )
        return f"{lead}; {count}"
    return f"⚠️ {count}" if highs else f"✅ {count}"


def _when(night: Night, outcome: _Outcome) -> str:
    """Whether the finding is tonight's, and what the edge's earlier review found.

    ``night.memory`` holds each edge's review from before tonight, so a reviewed
    edge with a finding there was found drifting before, and a carried one is
    still open from that review.
    """
    earlier = night.memory.get(outcome.edge)
    date = _DATE.match(earlier.at) if earlier is not None else None
    if outcome.status in REVIEWED_STATES:
        if earlier is None or earlier.verdict not in FINDING_VERDICTS:
            return "New tonight."
        if date:
            return f"Reviewed again tonight; drift also found {date.group(0)}."
        return "Reviewed again tonight."
    return f"Still open from {date.group(0)}." if date else "Still open."


def _high_line(
    night: Night, outcome: _Outcome, finding: Finding, names: Mapping[str, str]
) -> str:
    headline = plain(finding.headline, HEADLINE_CHARS) or NO_HEADLINE
    if headline[-1].isalnum() or headline[-1] in ")\"”'’":
        headline += "."
    return (
        f"• {edge_label(outcome.edge, night.edge_map, names)}: {headline} "
        f"{_when(night, outcome)}"
    )


def _rest_line(counts: Mapping[str, int], tonight: int, highs: int) -> str:
    medium, low = counts.get("medium", 0), counts.get("low", 0)
    if not medium and not low:
        return "No medium or low findings."
    lead = "Also found" if highs else "Found"
    share = (
        "all of them from tonight's reviews"
        if tonight == medium + low
        else f"{tonight} of them from tonight's reviews"
    )
    return f"{lead}: {medium} medium and {low} low, {share}."


def _duration(minutes: float) -> str:
    return "in under a minute" if minutes < 1 else f"in {round(minutes)} min"


def _coverage_line(night: Night, untagged: int) -> str:
    plan, outcomes = night.plan, night.outcomes
    by_status: dict[str, int] = {}
    for outcome in outcomes:
        by_status[outcome.status] = by_status.get(outcome.status, 0) + 1
    reviewed = by_status.get("reviewed", 0) + by_status.get("withheld", 0)
    still_open = sum(
        1 for o in outcomes if o.status == "carried" and o.verdict in FINDING_VERDICTS
    )
    if plan.scope == "all":
        reach = f"full sweep of {_plural(len(plan.order) + len(plan.over_cap), 'connection')}"
    elif plan.touches:
        reach = f"{_plural(len(plan.touches), 'connection')} touched"
    else:
        reach = "no connection touched"
    done = [f"{reviewed} reviewed tonight"]
    if by_status.get("withheld"):
        done.append(f"{by_status['withheld']} of them withheld from the report")
    if still_open:
        done.append(f"{still_open} still open from earlier nights")
    missed = [
        (count, what)
        for count, what in (
            (len(plan.over_cap), "over the cap"),
            (by_status.get("not run", 0), "not reached"),
            (by_status.get("failed", 0), "failed"),
        )
        if count
    ]
    if missed:
        listed = ", ".join(f"{count} {what}" for count, what in missed)
        done.append(f"{sum(count for count, _ in missed)} missed ({listed})")
    else:
        done.append("none missed")
    if untagged:
        done.append(
            f"{_plural(untagged, 'connection')} with drift but no tagged finding"
        )
    lines = [f"Coverage: {reach}; {', '.join(done)}."]
    verdict = "Complete" if night.covered and not night.gap else "Incomplete"
    lines[0] += f" {verdict}, {_duration(night.minutes)}."
    if night.gap:
        lines.append(f"Not swept: {plain(night.gap, REASON_CHARS)}")
    if night.memory_note:
        lines.append(f"Note: {plain(night.memory_note, REASON_CHARS)}")
    return "\n".join(lines)


def _fit(head: Sequence[str], highs: Sequence[str], foot: Sequence[str]) -> str:
    """The summary within :data:`SUMMARY_CHARS`; the high list gives way first."""
    shown = min(len(highs), HIGH_LISTED)
    while True:
        listed = list(highs[:shown])
        if len(highs) > shown:
            listed.append(f"+{len(highs) - shown} more in the report.")
        block = ["", "🔴 High", *listed] if highs else []
        text = "\n".join([*head, *block, "", *foot])
        if len(text) <= SUMMARY_CHARS or shown == 0:
            return text if len(text) <= SUMMARY_CHARS else _cut(text)
        shown -= 1


def _cut(text: str) -> str:
    kept: list[str] = []
    for line in text.splitlines():
        if len("\n".join([*kept, line, "…"])) > SUMMARY_CHARS:
            break
        kept.append(line)
    return "\n".join([*kept, "…"])[:SUMMARY_CHARS]


def payload(night: Night, *, job_url: str, names: Mapping[str, str]) -> dict[str, str]:
    """The workflow's four variables for ``night``; see the module docstring."""
    highs: list[str] = []
    later: list[str] = []
    counts: dict[str, int] = {}
    tonight = 0
    untagged = 0
    shown = [o for o in night.outcomes if o.status in REVIEWED_STATES]
    shown += [
        o
        for o in night.outcomes
        if o.status == "carried" and o.verdict in FINDING_VERDICTS
    ]
    for outcome in shown:
        found = findings_in(outcome.edge, outcome.text)
        if not found and outcome.verdict == "drift found":
            untagged += 1
        for finding in found:
            counts[finding.severity] = counts.get(finding.severity, 0) + 1
            if finding.severity == "high":
                line = _high_line(night, outcome, finding, names)
                (highs if outcome.status in REVIEWED_STATES else later).append(line)
            elif outcome.status in REVIEWED_STATES:
                tonight += 1
    high_lines = highs + later
    head = night.head[:8] if re.fullmatch(r"[0-9a-f]{8,64}", night.head) else ""
    base = night.base[:8] if re.fullmatch(r"[0-9a-f]{8,64}", night.base) else ""
    total = sum(o.cost_usd or 0.0 for o in night.outcomes)
    url = section.flatten(job_url) if isinstance(job_url, str) else ""
    summary = _fit(
        [
            f"{POSTING_BRANCH} {head or 'unknown'} · range {base or 'unknown'}..{head or 'unknown'}",
            EXPLAINER,
        ],
        high_lines,
        [
            _rest_line(counts, tonight, len(high_lines)),
            _coverage_line(night, untagged),
            f"Spend: ${total:.2f} of ${night.max_usd:.2f}",
        ],
    )
    return {
        "status": _status(night, len(high_lines)),
        "commit": head,
        "job_url": url[:URL_CHARS] if url.startswith("https://") else "",
        "summary": summary,
    }


def take_webhook(environ: Mapping[str, str]) -> str:
    """The webhook, removed from this process's environment so no child inherits it."""
    value = environ.get(WEBHOOK_ENV, "")
    os.environ.pop(WEBHOOK_ENV, None)
    return value.strip()


def scheduled_develop(environ: Mapping[str, str]) -> bool:
    """Whether this is the scheduled pipeline for ``develop``."""
    return (
        environ.get("CI_PIPELINE_SOURCE", "").strip() == "schedule"
        and environ.get("CI_COMMIT_BRANCH", "").strip() == POSTING_BRANCH
    )


class _RedirectRefused(urllib.request.HTTPRedirectHandler):
    """A redirect answers a post as the error it is, and is never followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_RedirectRefused)


def usable_webhook(url: str) -> bool:
    """Whether ``url`` is an https URL with a host and no user, password or fragment."""
    if (
        not url
        or len(url) > _WEBHOOK_CHARS
        or not url.isascii()
        or not url.isprintable()
        or " " in url
    ):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and not parts.fragment
        and port != 0
    )


def post_slack(
    webhook: str,
    body: Mapping[str, str],
    *,
    timeout: float = SLACK_SECONDS,
    opener: urllib.request.OpenerDirector | None = None,
) -> str:
    """POST ``body`` to a Slack workflow webhook, and say what happened.

    Never raises, and no outcome quotes the webhook or anything an error says
    about it.
    """
    if not usable_webhook(webhook):
        return "not posted, because the webhook is not an https URL"
    data = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
    try:
        request = urllib.request.Request(
            webhook,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with (opener or _OPENER).open(request, timeout=timeout) as response:
            response.read(_ANSWER_BYTES)
            status = response.status
    except urllib.error.HTTPError as error:
        with contextlib.suppress(Exception):
            error.close()
        return f"not posted: Slack answered {error.code}"
    except Exception as error:
        return f"not posted ({type(error).__name__})"
    if 200 <= status < 300:
        return f"posted ({status})"
    return f"not posted: Slack answered {status}"


def post_summary(
    webhook: str,
    environ: Mapping[str, str],
    night: Night,
    *,
    read: Callable[[str], str | None] = lambda _path: None,
    poster: Callable[[str, Mapping[str, str]], str] | None = None,
) -> str:
    """Post the night when this is the scheduled ``develop`` pipeline and the
    webhook is usable; print and return one line saying what happened.

    Never raises, so the sweep's exit code is the sweep's alone.
    """
    if not scheduled_develop(environ):
        outcome = "not posted, because this is not the scheduled develop pipeline"
    elif not webhook:
        outcome = f"not posted, because {WEBHOOK_ENV} is not set"
    elif not usable_webhook(webhook):
        outcome = f"not posted, because {WEBHOOK_ENV} is not an https URL"
    else:
        try:
            body = payload(
                night,
                job_url=environ.get("CI_JOB_URL", "").strip(),
                names=participant_names(night.edge_map, read),
            )
            outcome = (poster or post_slack)(webhook, body)
        except Exception as error:
            outcome = f"not posted ({type(error).__name__})"
    print(f"slack: {outcome}")
    return outcome
