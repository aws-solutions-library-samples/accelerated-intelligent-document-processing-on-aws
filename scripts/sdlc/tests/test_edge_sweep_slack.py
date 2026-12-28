# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for the nightly edge sweep's Slack post.

The post is composed from ``edge_sweep``'s own outcome, plan and memory types, so
what is tested is what a run hands over. Posting is tested with the webhook call
stubbed, and through ``edge_sweep.main`` with the ``claude`` process stubbed the
way ``test_edge_sweep.py`` stubs it, so the environment a review session would
inherit is the one a real run builds. The CI job and the coverage doc are read as
the files they are. No request leaves the machine.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import edge_sweep
import edge_sweep_slack as slack
import pytest
import yaml
from test_edge_sweep import (
    REVIEW_TEXT,
    _change_alpha_and_beta,
    _Claude,
    _run,
    repo,  # noqa: F401
)

REPO_ROOT = Path(__file__).resolve().parents[3]
GITLAB_CI = REPO_ROOT / ".gitlab-ci.yml"
COVERAGE_DOC = REPO_ROOT / "scripts/sdlc/docs/CI_TEST_COVERAGE.md"
HEAD = "5dd5d795" + "b" * 32
BASE = "284740ab" + "a" * 32
WEBHOOK = "https://hooks.slack.example/triggers/T000/1234/secret-part"
JOB_URL = "https://ci.example/group/project/-/jobs/27675982"
SCHEDULED = {
    "CI_PIPELINE_SOURCE": "schedule",
    "CI_COMMIT_BRANCH": "develop",
    "CI_JOB_URL": JOB_URL,
}
ENVIRONMENT = {"name": "edge-sweep", "action": "prepare"}

MAP: dict[str, Any] = {
    "participants": {
        "user-management": {"name": "User Management"},
        "review-queues": {"name": "Review queues"},
        "configuration": {"name": "Configuration profiles"},
    },
    "edges": {
        "users-provision-annotators": {"between": ["user-management", "review-queues"]},
        "queues-read-profiles": {"between": ["review-queues", "configuration"]},
        "anonymizer-pairs-profiles": {"between": ["pii-anonymizer", "configuration"]},
        "tour-follows-navigation": {"between": ["user-management", "configuration"]},
    },
}
NAMES = {
    "user-management": "User Management",
    "review-queues": "Review queues",
    "configuration": "Configuration profiles",
    "pii-anonymizer": "PII Anonymization",
}


def _review(*findings: str, verdict: str = "drift found") -> str:
    body = "\n".join(findings) if findings else "None."
    return (
        f"**Verdict:** {verdict}\n\n#### Findings\n\n{body}\n\n"
        "#### Not checked\n\n- the deployed stack\n"
    )


def _finding(number: int, kind: str, severity: str, sentence: str) -> str:
    return (
        f"{number}. **{kind} · {severity}** — {sentence}\n"
        "   - Where: `src/a.py:1` and `src/b.py:2`\n"
        "   - Evidence: each side, quoted\n"
        "   - Follow-up: the smallest change"
    )


def _reviewed(edge: str, text: str, cost: float = 2.5) -> edge_sweep.Outcome:
    return edge_sweep.Outcome(edge, "reviewed", "", cost, text)


def _carried(edge: str, text: str) -> edge_sweep.Outcome:
    return edge_sweep.Outcome(
        edge, "carried", "unchanged", text=text, known_verdict="drift found"
    )


def _memory(at: str, verdict: str = "drift found") -> edge_sweep.Memory:
    return edge_sweep.Memory("c" * 40, at, verdict, "")


def _night(
    outcomes: list[edge_sweep.Outcome],
    *,
    order: tuple[str, ...] | None = None,
    over_cap: tuple[str, ...] = (),
    touched: tuple[str, ...] | None = None,
    memory: dict[str, edge_sweep.Memory] | None = None,
    scope: str = "changed",
    covered: bool = True,
    minutes: float = 62.0,
    gap: str | None = None,
    edge_map: dict[str, Any] | None = None,
) -> slack.Night:
    reviewed = tuple(o.edge for o in outcomes if o.status != "carried")
    carried = tuple(o.edge for o in outcomes if o.status == "carried")
    order = reviewed if order is None else order
    touched = (order + over_cap + carried) if touched is None else touched
    plan = edge_sweep.Plan(
        scope, order, over_cap, {name: None for name in touched}, carried
    )
    return slack.Night(
        base=BASE,
        head=HEAD,
        plan=plan,
        outcomes=tuple(outcomes),
        memory=memory or {},
        edge_map=MAP if edge_map is None else edge_map,
        max_usd=50.0,
        minutes=minutes,
        covered=covered,
        gap=gap,
    )


def _payload(night: slack.Night, names: dict[str, str] | None = None) -> dict:
    return slack.payload(
        night, job_url=JOB_URL, names=NAMES if names is None else names
    )


def _high_lines(summary: str) -> list[str]:
    return [line for line in summary.splitlines() if line.startswith("• ")]


def _header(result: str, took: str = "62 min") -> str:
    """The status line: what ran, the result, how long it took."""
    return f"{slack.STATUS_LABEL} · {result} · {took}"


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_highs_found_tonight_and_still_open_are_listed_by_connection() -> None:
    night = _night(
        [
            _reviewed(
                "users-provision-annotators",
                _review(
                    _finding(1, "breakage", "high", "An Annotator cannot be created."),
                    _finding(2, "staleness", "medium", "A doc is stale."),
                    _finding(3, "ux-drift", "low", "A label differs."),
                ),
            ),
            _reviewed(
                "queues-read-profiles",
                _review(_finding(1, "ux-drift", "high", "The queue hides a profile.")),
            ),
            _carried(
                "anonymizer-pairs-profiles",
                _review(
                    _finding(1, "staleness", "high", "A copy loses its routing."),
                    _finding(2, "breakage", "medium", "A field is dropped."),
                ),
            ),
        ],
        memory={
            "queues-read-profiles": _memory("2026-12-04T01:05+00:00"),
            "anonymizer-pairs-profiles": _memory("2026-12-06T14:39+00:00"),
        },
    )

    body = _payload(night)

    assert set(body) == {"status", "commit", "job_url", "summary"}
    assert body["status"] == _header("⚠️ 3 high findings")
    assert body["commit"] == HEAD[:8]
    assert body["job_url"] == JOB_URL
    lines = body["summary"].splitlines()
    assert lines[0] == f"range {BASE[:8]}..{HEAD[:8]}"
    assert lines[1].startswith("• "), "no explainer and no blank line before the list"
    assert "" not in lines, "no blank-line padding"
    assert "where two features meet" not in body["summary"]
    assert _high_lines(body["summary"]) == [
        "• User Management ↔ Review queues: An Annotator cannot be created. "
        "New tonight.",
        "• Review queues ↔ Configuration profiles: The queue hides a profile. "
        "Reviewed again tonight; drift also found 2026-12-04.",
        "• PII Anonymization ↔ Configuration profiles: A copy loses its routing. "
        "Still open from 2026-12-06.",
    ]
    assert "Also found: 2 medium and 1 low, 2 of them from tonight's reviews." in lines
    assert (
        "Coverage: 3 connections touched; 2 reviewed tonight, 1 still open from "
        "earlier nights, none missed. Complete."
    ) in lines
    assert lines[-1] == "Spend: $5.00 of $50.00"


@pytest.mark.unit
def test_a_night_with_no_high_findings_says_so() -> None:
    night = _night(
        [
            _reviewed(
                "users-provision-annotators",
                _review(_finding(1, "staleness", "medium", "A doc is stale.")),
            ),
            _reviewed("queues-read-profiles", _review(verdict="no drift found")),
        ]
    )

    body = _payload(night)

    assert body["status"] == _header("✅ no high findings")
    assert "🔴 High" not in body["summary"] and not _high_lines(body["summary"])
    assert (
        "Found: 1 medium and 0 low, all of them from tonight's reviews."
        in body["summary"].splitlines()
    )


@pytest.mark.unit
def test_a_quiet_night_has_nothing_to_list() -> None:
    body = _payload(_night([], order=(), touched=()))

    assert body["status"] == _header("✅ no high findings")
    assert "No medium or low findings." in body["summary"]
    assert (
        "Coverage: no connection touched; 0 reviewed tonight, none missed. "
        "Complete." in body["summary"]
    )


@pytest.mark.unit
def test_a_run_that_stopped_early_leads_with_where_and_why() -> None:
    reason = "the run's budget of $50.00 was spent"
    night = _night(
        [
            _reviewed(
                "users-provision-annotators",
                _review(_finding(1, "breakage", "high", "It breaks.")),
            ),
            edge_sweep.Outcome("queues-read-profiles", "not run", reason),
            edge_sweep.Outcome("tour-follows-navigation", "not run", reason),
        ],
        over_cap=("anonymizer-pairs-profiles",),
        covered=False,
        minutes=0.4,
    )

    body = _payload(night)

    assert body["status"] == _header(
        "⚠️ stopped after 1 of 3: the run's budget of $50.00 was spent; 1 high finding",
        "under a minute",
    )
    assert (
        "Coverage: 4 connections touched; 1 reviewed tonight, 3 missed (1 over the "
        "cap, 2 not reached). Incomplete."
    ) in body["summary"].splitlines()


@pytest.mark.unit
def test_a_run_that_never_started_names_its_reason() -> None:
    night = _night(
        [
            edge_sweep.Outcome(name, "not run", "the `claude` CLI is not on PATH")
            for name in ("users-provision-annotators", "queues-read-profiles")
        ]
    )

    assert _payload(night)["status"] == _header(
        "⚠️ stopped after 0 of 2: the claude CLI is not on PATH; no high findings"
    )
    failed = _night(
        [edge_sweep.Outcome("queues-read-profiles", "failed", "no worktree")]
    )
    assert _payload(failed)["status"].startswith(
        f"{slack.STATUS_LABEL} · ⚠️ stopped after 0 of 1: no worktree"
    )


@pytest.mark.unit
def test_one_failed_review_is_missed_but_does_not_stop_the_run() -> None:
    night = _night(
        [
            _reviewed("users-provision-annotators", _review(verdict="no drift found")),
            edge_sweep.Outcome("queues-read-profiles", "failed", "timed out"),
        ],
        covered=False,
    )

    body = _payload(night)

    assert body["status"] == _header("✅ no high findings")
    assert "1 missed (1 failed). Incomplete" in body["summary"]


@pytest.mark.unit
def test_every_finding_shape_a_review_writes_is_read() -> None:
    text = (
        "**Verdict:** drift found\n\n#### Findings\n\n"
        "1. **breakage · high** — The first shape. More detail here.\n"
        "   - Evidence: the other side says **staleness · high** in a quote\n"
        "**2. staleness · medium — The bold whole line.**\n"
        "**ux-drift · low**\n\n- Where: `a:1`\n"
        "3. **UX drift · HIGH** — Spelled with a space and capitals.\n"
        "4. **breakage · urgent** — Not a severity the skill names.\n\n"
        "#### Not checked\n\n1. **breakage · high** — under Not checked\n"
    )

    found = slack.findings_in("e", text)

    assert [(f.kind, f.severity, f.headline) for f in found] == [
        ("breakage", "high", "The first shape."),
        ("staleness", "medium", "The bold whole line."),
        ("ux-drift", "low", ""),
        ("ux-drift", "high", "Spelled with a space and capitals."),
    ]


@pytest.mark.unit
def test_the_skill_s_own_tag_line_is_read_for_every_kind_and_severity() -> None:
    skill = (REPO_ROOT / edge_sweep.SKILL_PATH).read_text(encoding="utf-8")
    template = "1. **<breakage | staleness | ux-drift> · <high | medium | low>** — one sentence"
    assert template in skill
    for kind in ("breakage", "staleness", "ux-drift"):
        for severity in slack.SEVERITIES:
            line = template.replace("<breakage | staleness | ux-drift>", kind).replace(
                "<high | medium | low>", severity
            )
            (found,) = slack.findings_in("e", f"#### Findings\n\n{line}.\n")
            assert (found.kind, found.severity, found.headline) == (
                kind,
                severity,
                "one sentence.",
            )


@pytest.mark.unit
def test_a_high_finding_with_no_sentence_is_still_listed() -> None:
    night = _night(
        [_reviewed("users-provision-annotators", _review("**breakage · high**"))]
    )

    (line,) = _high_lines(_payload(night)["summary"])

    assert f": {slack.NO_HEADLINE}. New tonight." in line


@pytest.mark.unit
def test_a_withheld_review_carries_no_finding_and_is_counted() -> None:
    withheld = edge_sweep.WITHHELD_NOTE.format(kinds="a token shape")
    night = _night(
        [
            edge_sweep.Outcome(
                "users-provision-annotators", "withheld", "", 1.0, withheld
            )
        ]
    )

    body = _payload(night)

    assert body["status"] == _header("✅ no high findings")
    assert "1 reviewed tonight, 1 of them withheld from the report" in body["summary"]
    assert "token" not in body["summary"]


@pytest.mark.unit
def test_drift_with_no_tagged_finding_is_not_lost() -> None:
    text = "**Verdict:** drift found\n\n#### Findings\n\n1. Something is off.\n"
    body = _payload(_night([_reviewed("users-provision-annotators", text)]))

    assert "1 connection with drift but no tagged finding" in body["summary"]


@pytest.mark.unit
def test_the_full_sweep_counts_every_edge_it_planned() -> None:
    night = _night(
        [_reviewed("users-provision-annotators", _review())],
        order=("users-provision-annotators",),
        over_cap=("queues-read-profiles",),
        touched=(),
        scope="all",
        covered=False,
    )

    assert (
        "Coverage: full sweep of 2 connections; 1 reviewed tonight"
        in _payload(night)["summary"]
    )


@pytest.mark.unit
def test_a_gap_and_an_unread_memory_are_reported() -> None:
    night = dataclasses.replace(
        _night([]),
        gap="the last sweep covered through 1234abcd, which this sweep refused",
        memory_note=edge_sweep.MEMORY_UNREAD_NOTE,
    )

    lines = _payload(night)["summary"].splitlines()

    assert any(line.endswith("Incomplete.") for line in lines)
    assert (
        "Not swept: the last sweep covered through 1234abcd, which this sweep refused"
        in lines
    )
    assert f"Note: {edge_sweep.MEMORY_UNREAD_NOTE}" in lines


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_connections_are_named_from_the_map_the_manifests_and_the_catalog() -> None:
    feature_id, directory = next(iter(sorted(slack.edge_gate.feature_dirs().items())))
    files = {
        f"{directory}/feature.yaml": yaml.safe_dump({"displayName": "Extension One"}),
        slack.edge_gate.MARKETPLACE_CATALOG: yaml.safe_dump(
            {"features": [{"featureId": "closed-one", "displayName": "Closed One"}]}
        ),
    }

    names = slack.participant_names(MAP, files.get)

    assert names["user-management"] == "User Management"
    assert names[feature_id] == "Extension One"
    assert names["closed-one"] == "Closed One"
    assert slack.participant_names({}, lambda _path: "{not yaml") == {}
    edge_map = {"edges": {"e": {"between": ["closed-one", "unnamed-one"]}}}
    assert slack.edge_label("e", edge_map, names) == "Closed One ↔ unnamed-one"
    assert slack.edge_label("not-in-map", edge_map, names) == "not-in-map"


@pytest.mark.unit
def test_the_real_maps_participants_all_have_a_label() -> None:
    real = yaml.safe_load((REPO_ROOT / edge_sweep.MAP_PATH).read_text(encoding="utf-8"))

    def read(rel: str) -> str | None:
        path = REPO_ROOT / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None

    names = slack.participant_names(real, read)
    used = {p for edge in real["edges"].values() for p in edge["between"]}
    assert not sorted(used - set(names)), "a participant falls back to its id"


# ---------------------------------------------------------------------------
# Screening
# ---------------------------------------------------------------------------

HOSTILE = (
    "@here <!channel> <@U012AB3CD> <https://evil.example/x|click> *bold* _it_ "
    "`code` &amp; #general evil.example.com/path mail@evil.example "
    "\u202ereversed\u202c zero\u200bwidth ftp://files.example"
)


@pytest.mark.unit
def test_review_text_cannot_mention_link_or_format() -> None:
    night = _night(
        [
            _reviewed(
                "users-provision-annotators",
                _review(_finding(1, "breakage", "high", HOSTILE)),
            )
        ],
        edge_map={
            "edges": {"users-provision-annotators": {"between": ["a", "b"]}},
        },
    )

    body = _payload(night, {"a": "<!here> Alpha", "b": "Beta <@U999>"})

    summary = body["summary"]
    for needle in ("@", "<", ">", "&", "*", "`", "#", "\u202e", "\u200b", "://"):
        assert needle not in summary, needle
    for domain in ("evil.example", "files.example", "example.com"):
        assert domain not in summary, domain
    assert "https://" not in json.dumps(
        {k: v for k, v in body.items() if k != "job_url"}
    )
    (line,) = _high_lines(summary)
    assert line.startswith(
        "• here Alpha ↔ Beta U999: here channel U012AB3CD https: evil example x click"
    )


@pytest.mark.unit
def test_plain_text_keeps_what_reads_well_and_cannot_link() -> None:
    assert slack.plain("Costs $22.96, or 0.9 of it. Fine.", 100) == (
        "Costs $22.96, or 0.9 of it. Fine."
    )
    assert slack.plain("see `docs/rbac.md` and e.g. x.com", 100) == (
        "see docs rbac md and e g. x com"
    )
    assert slack.plain("line one\nline\ttwo", 100) == "line one line two"
    assert slack.plain(None, 10) == ""


@pytest.mark.unit
def test_a_non_https_job_url_is_dropped() -> None:
    body = slack.payload(_night([]), job_url="javascript:alert(1)", names={})
    assert body["job_url"] == ""


# ---------------------------------------------------------------------------
# Length caps
# ---------------------------------------------------------------------------


def _many_highs(count: int, sentence: str) -> slack.Night:
    edges = {
        f"edge-{i:02d}": {"between": ["user-management", "review-queues"]}
        for i in range(count)
    }
    outcomes = [
        _reviewed(name, _review(_finding(1, "breakage", "high", sentence)), cost=0.1)
        for name in edges
    ]
    return _night(outcomes, edge_map={"edges": edges})


@pytest.mark.unit
def test_at_most_ten_highs_are_listed_and_the_rest_are_counted() -> None:
    body = _payload(_many_highs(13, "Short."))

    summary = body["summary"]
    assert len(_high_lines(summary)) == slack.HIGH_LISTED
    assert "+3 more in the report." in summary.splitlines()
    assert body["status"] == _header("⚠️ 13 high findings")


@pytest.mark.unit
def test_the_summary_stays_within_its_cap_and_highs_give_way_first() -> None:
    long = "word " * 200
    body = _payload(_many_highs(30, long))

    summary = body["summary"]
    assert len(summary) <= slack.SUMMARY_CHARS
    listed = _high_lines(summary)
    assert 0 < len(listed) < slack.HIGH_LISTED
    assert f"+{30 - len(listed)} more in the report." in summary.splitlines()
    assert summary.splitlines()[-1].startswith("Spend: ")
    assert any(line.startswith("Coverage: ") for line in summary.splitlines())
    for line in listed:
        headline = line.split(": ", 1)[1].rsplit(" New tonight.", 1)[0]
        assert len(headline) <= slack.HEADLINE_CHARS + 1
        assert headline.endswith("…")


@pytest.mark.unit
def test_shorten_cuts_at_a_word() -> None:
    assert slack.shorten("alpha beta gamma", 100) == "alpha beta gamma"
    assert slack.shorten("alpha beta gamma", 12) == "alpha beta…"
    assert len(slack.shorten("x" * 50, 10)) == 10


# ---------------------------------------------------------------------------
# Posting
# ---------------------------------------------------------------------------


class _Poster:
    def __init__(self, answer: str | BaseException = "posted (200)"):
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.answer = answer

    def __call__(self, webhook: str, body: dict[str, str]) -> str:
        self.calls.append((webhook, dict(body)))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.mark.unit
def test_the_scheduled_develop_pipeline_posts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    poster = _Poster()

    outcome = slack.post_summary(WEBHOOK, SCHEDULED, _night([]), poster=poster)

    assert outcome == "posted (200)"
    ((webhook, body),) = poster.calls
    assert webhook == WEBHOOK and body["job_url"] == JOB_URL
    assert capsys.readouterr().out == "slack: posted (200)\n"


@pytest.mark.unit
def test_without_a_webhook_nothing_is_posted_and_a_note_says_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    poster = _Poster()

    outcome = slack.post_summary("", SCHEDULED, _night([]), poster=poster)

    assert outcome == f"not posted, because {slack.WEBHOOK_ENV} is not set"
    assert not poster.calls
    assert capsys.readouterr().out == f"slack: {outcome}\n"


@pytest.mark.unit
@pytest.mark.parametrize(
    "environ",
    [
        {**SCHEDULED, "CI_PIPELINE_SOURCE": "merge_request_event"},
        {**SCHEDULED, "CI_PIPELINE_SOURCE": "web"},
        {**SCHEDULED, "CI_PIPELINE_SOURCE": "push"},
        {**SCHEDULED, "CI_COMMIT_BRANCH": "feature/x"},
        {"CI_JOB_URL": JOB_URL},
        {},
    ],
    ids=["merge-request", "run-pipeline", "push", "other-branch", "no-source", "local"],
)
def test_only_the_scheduled_develop_pipeline_posts(environ: dict[str, str]) -> None:
    poster = _Poster()

    outcome = slack.post_summary(WEBHOOK, environ, _night([]), poster=poster)

    assert outcome == "not posted, because this is not the scheduled develop pipeline"
    assert not poster.calls


@pytest.mark.unit
@pytest.mark.parametrize(
    "webhook",
    [
        "http://hooks.slack.example/triggers/x",
        "https://user:pw@hooks.slack.example/x",
        "https://user@hooks.slack.example/x",
        "https://:pw@hooks.slack.example/x",
        "https://hooks.slack.example/x#frag",
        "https:///nohost",
        "https://hooks.slack.example/x y",
        "https://hooks.slack.example/" + "x" * 2100,
        "https://hooks.slack.example:0/x",
        "https://hooks.slack.éxample/x",
    ],
)
def test_an_unusable_webhook_is_refused_by_name_and_never_printed(
    webhook: str, capsys: pytest.CaptureFixture[str]
) -> None:
    poster = _Poster()

    outcome = slack.post_summary(webhook, SCHEDULED, _night([]), poster=poster)

    assert outcome == f"not posted, because {slack.WEBHOOK_ENV} is not an https URL"
    assert not poster.calls
    assert webhook not in capsys.readouterr().out
    assert slack.post_slack(webhook, {}) == (
        "not posted, because the webhook is not an https URL"
    )


@pytest.mark.unit
def test_a_post_that_raises_is_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    poster = _Poster(RuntimeError(f"failed talking to {WEBHOOK}"))

    outcome = slack.post_summary(WEBHOOK, SCHEDULED, _night([]), poster=poster)

    assert outcome == "not posted (RuntimeError)"
    assert WEBHOOK not in capsys.readouterr().out


@pytest.mark.unit
def test_a_composition_that_raises_is_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        raise KeyError("x")

    monkeypatch.setattr(slack, "payload", broken)
    poster = _Poster()

    assert slack.post_summary(WEBHOOK, SCHEDULED, _night([]), poster=poster) == (
        "not posted (KeyError)"
    )
    assert not poster.calls


class _Response(io.BytesIO):
    def __init__(self, status: int):
        super().__init__(b"ok" * 10000)
        self.status = status


class _Opener:
    def __init__(self, answer: int | BaseException):
        self.answer = answer
        self.requests: list[tuple[urllib.request.Request, float]] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _Response:
        self.requests.append((request, timeout))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return _Response(self.answer)


@pytest.mark.unit
def test_the_post_is_json_of_the_four_variables() -> None:
    opener = _Opener(200)
    body = {
        "status": "✅ no high findings",
        "commit": "abc",
        "job_url": "",
        "summary": "s",
    }

    outcome = slack.post_slack(WEBHOOK, body, opener=opener)  # type: ignore[arg-type]

    assert outcome == "posted (200)"
    ((request, timeout),) = opener.requests
    assert request.full_url == WEBHOOK and request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    assert json.loads(request.data) == body  # type: ignore[arg-type]
    assert timeout == slack.SLACK_SECONDS


@pytest.mark.unit
@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (302, "not posted: Slack answered 302"),
        (
            urllib.error.HTTPError(WEBHOOK, 500, "boom", None, io.BytesIO(b"x")),  # type: ignore[arg-type]
            "not posted: Slack answered 500",
        ),
        (urllib.error.URLError(f"no route to {WEBHOOK}"), "not posted (URLError)"),
        (TimeoutError("slow"), "not posted (TimeoutError)"),
    ],
)
def test_a_failed_post_says_how_without_quoting_the_webhook(
    answer: int | BaseException, outcome: str
) -> None:
    said = slack.post_slack(WEBHOOK, {}, opener=_Opener(answer))  # type: ignore[arg-type]
    assert said == outcome and WEBHOOK not in said


@pytest.mark.unit
def test_a_redirect_is_never_followed() -> None:
    handler = slack._RedirectRefused()
    request = urllib.request.Request(WEBHOOK, data=b"{}", method="POST")
    assert (
        handler.redirect_request(
            request, None, 302, "Found", {}, "https://elsewhere.example"
        )
        is None
    )


# ---------------------------------------------------------------------------
# Through edge_sweep.main
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_sweep_posts_on_the_schedule_and_no_review_holds_the_webhook(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout: dict[str, Any] = request.getfixturevalue("repo")
    head = _change_alpha_and_beta(checkout)
    monkeypatch.setenv(slack.WEBHOOK_ENV, WEBHOOK)
    claude = _Claude(monkeypatch, {"result": REVIEW_TEXT, "total_cost_usd": 1.25})
    poster = _Poster()
    monkeypatch.setattr(slack, "post_slack", poster)

    code = _run(
        checkout, tmp_path / "out", environ={**SCHEDULED, slack.WEBHOOK_ENV: WEBHOOK}
    )

    assert code == 0
    assert claude.calls and all(slack.WEBHOOK_ENV not in c["env"] for c in claude.calls)
    assert slack.WEBHOOK_ENV not in os.environ
    ((webhook, body),) = poster.calls
    assert webhook == WEBHOOK
    assert body["status"] == _header("⚠️ 2 high findings", "under a minute")
    assert body["commit"] == head[:8]
    assert (
        "• Alpha ↔ Beta: Beta's API no longer serves the route Alpha calls."
        in (body["summary"])
    )
    out = capsys.readouterr().out
    assert "slack: posted (200)" in out and WEBHOOK not in out


@pytest.mark.unit
def test_a_failing_post_leaves_the_sweeps_exit_code(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout: dict[str, Any] = request.getfixturevalue("repo")
    _change_alpha_and_beta(checkout)
    _Claude(monkeypatch, {"result": REVIEW_TEXT, "total_cost_usd": 1.25})
    monkeypatch.setattr(slack, "post_slack", _Poster(OSError("refused")))

    code = _run(
        checkout, tmp_path / "out", environ={**SCHEDULED, slack.WEBHOOK_ENV: WEBHOOK}
    )

    assert code == 0
    assert "slack: not posted (OSError)" in capsys.readouterr().out
    assert (tmp_path / "out" / "report.md").is_file()


@pytest.mark.unit
def test_outside_the_schedule_the_sweep_posts_nothing(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout: dict[str, Any] = request.getfixturevalue("repo")
    _change_alpha_and_beta(checkout)
    _Claude(monkeypatch, {"result": REVIEW_TEXT, "total_cost_usd": 1.25})
    poster = _Poster()
    monkeypatch.setattr(slack, "post_slack", poster)

    code = _run(
        checkout,
        tmp_path / "out",
        environ={**SCHEDULED, "CI_PIPELINE_SOURCE": "web", slack.WEBHOOK_ENV: WEBHOOK},
    )

    assert code == 0 and not poster.calls
    assert (
        "slack: not posted, because this is not the scheduled develop pipeline"
        in capsys.readouterr().out
    )


@pytest.mark.unit
def test_a_plan_only_run_posts_nothing(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout: dict[str, Any] = request.getfixturevalue("repo")
    _change_alpha_and_beta(checkout)
    poster = _Poster()
    monkeypatch.setattr(slack, "post_slack", poster)

    code = _run(
        checkout,
        tmp_path / "out",
        "--plan-only",
        environ={**SCHEDULED, slack.WEBHOOK_ENV: WEBHOOK},
    )

    assert code == 0 and not poster.calls


@pytest.mark.unit
def test_this_modules_vocabulary_is_the_sweeps() -> None:
    assert slack.REVIEWED_STATES == edge_sweep.REVIEWED_STATES
    assert slack.FINDING_VERDICTS == edge_sweep.FINDING_VERDICTS
    assert slack.POSTING_BRANCH == edge_sweep.HISTORY_REF


# ---------------------------------------------------------------------------
# The CI job and the docs
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ci_config() -> dict[str, Any]:
    return yaml.safe_load(GITLAB_CI.read_text(encoding="utf-8"))


@pytest.mark.unit
def test_only_the_sweep_declares_the_environment_its_webhook_is_scoped_to(
    ci_config: dict[str, Any],
) -> None:
    assert ci_config["edge_sweep"]["environment"] == ENVIRONMENT
    declaring = sorted(
        name
        for name, job in ci_config.items()
        if isinstance(job, dict)
        and isinstance(job.get("environment"), dict)
        and job["environment"].get("name") == ENVIRONMENT["name"]
    )
    assert declaring == ["edge_sweep"]
    rows = [
        line
        for line in COVERAGE_DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"| `{slack.WEBHOOK_ENV}` |")
    ]
    assert rows and all(f"`{ENVIRONMENT['name']}`" in row for row in rows), rows


@pytest.mark.unit
def test_the_webhook_is_its_own_and_no_job_sets_it(ci_config: dict[str, Any]) -> None:
    """``SLACK_WEBHOOK_URL`` reaches every job and posts as the integration deploy,
    and the stories' webhook is scoped to the digest; a value in the file would
    reach every job and the model with it."""
    assert slack.WEBHOOK_ENV not in {
        "SLACK_WEBHOOK_URL",
        "UX_TEST_STORIES_SLACK_WEBHOOK_URL",
    }
    setting = sorted(
        name
        for name, job in ci_config.items()
        if isinstance(job, dict) and slack.WEBHOOK_ENV in (job.get("variables") or {})
    )
    assert not setting and slack.WEBHOOK_ENV not in (ci_config.get("variables") or {})


@pytest.mark.unit
def test_the_job_runs_the_script_that_posts(ci_config: dict[str, Any]) -> None:
    """The post rides on the job's one command, and is posted from the schedule."""
    script = " ".join(ci_config["edge_sweep"]["script"])
    assert script.startswith("python3 -I scripts/sdlc/edge_sweep.py")
    assert any(
        'CI_PIPELINE_SOURCE == "schedule"' in rule.get("if", "")
        and rule.get("when") != "never"
        for rule in ci_config["edge_sweep"]["rules"]
    )
