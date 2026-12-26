# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Slack body for a scheduled integration run.

``integration_tests``' after_script posts the run's result to a Slack Workflow
Builder webhook. The post answers three questions and nothing else: did the run
pass, if not why, and briefly what ran. Its status line (built in the
after_script) names the run, the result, the branch and commit and how long the
job took; :func:`compact_summary` writes the body below it from
``deployment_summary.txt``:

* ``Failed: <step> — <cause>``, for at most two failures, the rest named on the
  second line. The cause is the failure agent's ROOT CAUSE, its first sentence,
  when there is one; otherwise the failing row's own error;
* ``Ran 17 steps (16 passed) · 9 probes (9 passed) · 12 sweeps · skipped: ...``,
  counts only, naming nothing that passed;
* ``Teardown: clean``, ``retained for inspection`` or what was left behind. A
  passing run with a clean teardown leaves this line out, so its post is the
  status line and the ``Ran`` line.

The body is at most :data:`MAX_BODY_LINES` lines of at most :data:`MAX_LINE`
characters, each cut at a word, so it fits by construction and is never cut
again downstream. Everything else stays in the full summary, which the job keeps
as an artifact, the build uploads to S3 and the failure email carries.

The file has two shapes. A nightly, a probe run or a region run writes the
consolidated table (``build_consolidated_summary`` in codebuild_deployment.py),
read row by row. A weekly Terraform or CloudFormation driver writes free text
with ``Phases:``, ``Findings:`` and ``Leftovers after teardown`` sections, read
the same way. A summary that is neither (a refused run, or a passing run's
summary rebuilt from the job log, which holds the narrative without the table)
gives its status line, or failing that its first lines.

Standard library only: the after_script imports this module from the checkout,
and posts the first lines of the raw summary if the import fails.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

#: Longest body line.
MAX_LINE = 200
#: Longest cause quoted inside a ``Failed:`` line.
MAX_CAUSE = 160
#: Most body lines; with the status line a post is at most five.
MAX_BODY_LINES = 4
#: Most names in a "skipped:" or "also failed:" list before "+N more".
MAX_NAMED = 3

TABLE_TITLE = "CONSOLIDATED TEST SUMMARY"
#: codebuild_deployment.DEPLOYMENT_SUMMARY_LOG_MARKER, where a summary rebuilt from
#: the build log starts when the S3 copy could not be fetched.
LOG_MARKER = "🤖 Generating deployment summary with Bedrock..."

_ICONS = {
    "✅": "passed",
    "❌": "failed",
    "⚠️": "warning",
    "⚠": "warning",
    "⏭️": "skipped",
    "⏭": "skipped",
    "⚪": "cancelled",
    "❓": "unknown",
}
_ROW = re.compile(r"^\s+(✅|❌|⚠️|⚠|⏭️|⏭|⚪|❓)\s+(.*)$")
_SECTION = re.compile(r"^(🧹|📦|🧪|🔬|🌙)\s*(.*)$")
_STACK_IN_TABLE = re.compile(r"\(shared stack (\S+?)\)")
_STEP = re.compile(r"^(Step \d+[a-z]?):\s*")
#: A weekly driver's phase row, as its summarise() writes it:
#: "  PASS       2.0 min  deploy-old  - detail". The drivers' Run.run_phase
#: records PASS, FAIL or ERROR; the words are compared lowercased.
_PHASE = re.compile(
    r"^\s*([A-Za-z][A-Za-z-]*)\s+(?:[\d.]+ min|-)\s+(\S+)(?:\s+-\s+(.*))?$"
)
_PHASE_PASS = frozenset(
    {"pass", "passed", "ok", "done", "success", "succeeded", "completed"}
)
_PHASE_UNRUN = frozenset({"skip", "skipped", "not-run", "stopped"})
_PROBE_HEADING = re.compile(r"^--- Deployment-variant probe: (.+?) \(Step 4b\) ---$")
_STATUS = re.compile(r"^📋[^:]*:\s*(.*)$")
_FAILED_STATUS = re.compile(r"^(.*?)\bFAILED\b\s*(?:\(Terraform\)\s*)?[-—:]*\s*(.*)$")
_LEFTOVERS = re.compile(r"^Leftovers after teardown[^:]*:\s*(.*)$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"(])")
#: A parenthetical citing a file or log line: noise in a one-line cause.
_CITATION = re.compile(r"\s*\([^()]*(?:build\.log|\.py|\.ya?ml|\.json|\.md)[^()]*\)")
_LABEL = re.compile(r"\bThis is not the [\w -]*\bresult\.$", re.IGNORECASE)
#: Which of a sweep's rows decides how it is counted: the worst one.
_SWEEP_SEVERITY = {
    "passed": 0,
    "skipped": 0,
    "cancelled": 1,
    "unknown": 1,
    "warning": 2,
    "failed": 3,
}
_DROPPED_HEADINGS = (
    "EVIDENCE",
    "RECOMMENDED FIX",
    "CONFIDENCE",
    "PRODUCT REGRESSION OR CI/HARNESS ISSUE",
)


def shorten(text: str, limit: int = MAX_LINE) -> str:
    """``text`` on one line within ``limit`` characters, cut at a word with "…"."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-–—") + "…"


def _named(names: list[str]) -> str:
    """``a, b, c +2 more``, each name once."""
    names = list(dict.fromkeys(names))
    shown = ", ".join(names[:MAX_NAMED])
    return shown + (
        f" +{len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else ""
    )


def _count(n: int, noun: str) -> str:
    """``1 step``, ``2 steps``."""
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _cause(text: str) -> str:
    """The first sentence of a cause, without file citations or code quotes.

    A failure agent's text is redacted before it reaches the summary this reads
    (failure_agent.redact_report, declared in scripts/tests/agent_capabilities.yaml),
    so this only shortens it.
    """
    flat = _CITATION.sub("", " ".join(text.split())).replace("`", "")
    return shorten(_SENTENCE_END.split(flat, maxsplit=1)[0], MAX_CAUSE)


@dataclass
class Failure:
    name: str
    detail: str = ""
    probe: bool = False
    #: Further rows of the same failure: a sweep reports one row per finding.
    more: int = 0

    @property
    def line(self) -> str:
        detail = self.detail + (f" (+{self.more} more)" if self.more else "")
        return f"Failed: {self.name}" + (f" — {detail}" if detail else "")


@dataclass
class Compact:
    """A body, in parts, and the facts the status line needs."""

    failures: list[Failure] = field(default_factory=list)
    #: Lines for what is neither a failure row nor a count: findings, a cause
    #: with no row to attach to, a status line, or the start of unknown text.
    notes: list[str] = field(default_factory=list)
    ran: str = ""
    teardown: str = ""
    stack: str = ""
    interim: bool = False

    @property
    def lines(self) -> list[str]:
        return self.lines_for(MAX_BODY_LINES)

    def lines_for(self, limit: int) -> list[str]:
        """The body in at most ``limit`` lines (three at least): the first
        failure, the counts and the teardown always; the second failure line and
        the notes as room allows."""
        first: list[str] = []
        more: list[str] = []
        for index, failure in enumerate(self.failures[:2]):
            line = failure.line
            if index == 1 and len(self.failures) > 2:
                line = "Also failed: " + _named([f.name for f in self.failures[1:]])
            (first if index == 0 else more).append(shorten(line))
        tail = [x for x in (self.ran, self.teardown) if x]
        room = max(limit - len(first) - len(tail), 0)
        middle = [*more, *(shorten(x) for x in self.notes)][:room]
        return [*first, *middle, *tail]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _paragraphs(text: str) -> list[list[str]]:
    paras: list[list[str]] = []
    current: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip() or set(line.strip()) <= set("=─-━"):
            if current:
                paras.append(current)
                current = []
            continue
        current.append(line)
    if current:
        paras.append(current)
    return paras


def _is_label(para: list[str]) -> bool:
    """A run label paragraph: the status line already names the run.

    A label is one sentence ending "This is not the <kind> result.", so only a
    paragraph of that shape is dropped; a cause that says "this is not the
    product's fault" is kept.
    """
    if para[0].strip() in ("ROOT CAUSE", *_DROPPED_HEADINGS):
        return False
    return bool(_LABEL.search(" ".join(para)))


def _analysis(paras: list[list[str]]) -> tuple[dict[str, str], dict[str, str], str]:
    """(agent causes, single-shot causes, single-shot status of a pass).

    Causes are keyed by the probe whose analysis they come from, "" for the
    primary suite's.
    """
    agent: dict[str, str] = {}
    single: dict[str, str] = {}
    passed = ""
    probe = ""
    for para in paras:
        for index, line in enumerate(para):
            text = line.strip()
            heading = _PROBE_HEADING.match(text)
            if heading:
                probe = heading.group(1)
                continue
            if text == "ROOT CAUSE" and index + 1 < len(para):
                body = " ".join(x.strip() for x in para[index + 1 :])
                agent.setdefault(probe, _cause(body))
                break
            status = _STATUS.match(text)
            if status:
                failed = _FAILED_STATUS.match(status.group(1))
                if failed:
                    what = (failed.group(2) or failed.group(1)).strip(" -—")
                    single.setdefault(probe, _cause(what))
                elif not probe:
                    passed = passed or status.group(1)
    return agent, single, passed


def _attach(failures: list[Failure], agent: dict[str, str], single: dict[str, str]):
    """Put each cause on the failure it explains; return the causes left over."""
    left = []
    for key, causes in (("agent", agent), ("single", single)):
        for probe, cause in causes.items():
            if probe:
                target = next(
                    (f for f in failures if f.probe and f.name.startswith(probe)), None
                )
            else:
                target = next((f for f in failures if not f.probe), None) or next(
                    iter(failures), None
                )
            if target is None:
                left.append(cause)
            elif key == "agent" or not target.detail:
                # The agent read the evidence; the row only says what was asserted.
                target.detail = cause
    return list(dict.fromkeys(left))


def _split(label: str) -> tuple[str, str]:
    name, _, detail = label.partition(" — ")
    return _STEP.sub(r"\1 ", name.strip()), detail.strip()


def _table(paras: list[list[str]], start: int) -> tuple[Compact, int, bool]:
    """Read the consolidated table: (body so far, index after it, overall ok)."""
    out = Compact()
    steps = {"run": 0, "passed": 0}
    probes = {"run": 0, "passed": 0}
    sweeps: dict[str, str] = {}
    not_run: list[str] = []
    no_steps = False
    teardown = ""
    teardown_left: list[str] = []
    section = ""

    def finish() -> None:
        out.ran = _ran(steps, probes, sweeps, not_run, no_steps)
        said = teardown
        if teardown_left:
            said = f"Teardown: {len(teardown_left)} left: " + "; ".join(teardown_left)
        out.teardown = shorten(said) if said else ""

    for index in range(start, len(paras)):
        for line in paras[index]:
            text = line.strip()
            if text == TABLE_TITLE:
                continue
            heading = _SECTION.match(text)
            if heading and not line.startswith(" "):
                section = heading.group(2)
                stack = _STACK_IN_TABLE.search(section)
                if stack:
                    out.stack = stack.group(1)
                continue
            if text.startswith(("🎉 OVERALL", "💥 OVERALL")):
                finish()
                return out, index + 1, text.startswith("🎉")
            row = _ROW.match(line)
            if not row:
                continue
            status = _ICONS[row.group(1)]
            name, detail = _split(row.group(2))
            if section.startswith("UX review stack"):
                continue  # a shared fixture, never part of the verdict
            if section.startswith("Startup sweeps"):
                sweep = name.removesuffix(" (enumerated, swept)")
                if status == "failed":
                    seen = next((f for f in out.failures if f.name == sweep), None)
                    if seen:
                        seen.more += 1
                    else:
                        out.failures.append(Failure(sweep, detail))
                worst = max(
                    (sweeps.get(sweep, "passed"), status),
                    key=lambda s: _SWEEP_SEVERITY.get(s, 1),
                )
                sweeps[sweep] = worst
                continue
            if section.startswith("Teardown"):
                if status == "failed":
                    teardown_left.append(detail or name)
                elif status == "passed":
                    teardown = "Teardown: clean"
                elif name.startswith("Retained for inspection"):
                    teardown = "Teardown: retained for inspection" + (
                        f" ({out.stack})" if out.stack else ""
                    )
                elif status == "cancelled":
                    teardown = "Teardown: not reached; check for leftovers"
                else:
                    teardown = f"Teardown: {name}"
                continue
            if section.startswith("Deployment-variant probes"):
                if status == "cancelled":
                    not_run.append("variant probes")
                elif status == "skipped":
                    not_run.append(name)
                else:
                    probes["run"] += 1
                    probes["passed"] += status in ("passed", "warning")
                    if status == "failed":
                        out.failures.append(Failure(name, detail, probe=True))
                continue
            if section.startswith("Primary suite"):
                if name in ("Deployment/health check",) or status == "cancelled":
                    no_steps = True
                    if status == "failed":
                        out.failures.append(Failure(name, detail))
                    continue
                if name == "All steps passed":
                    no_steps = False
                    steps["run"] = -1
                    continue
                if status == "skipped":
                    not_run.append(name)
                    continue
                steps["run"] += 1
                steps["passed"] += status in ("passed", "warning")
                if status == "failed":
                    out.failures.append(Failure(name, detail))
                continue
            if status == "failed":
                out.failures.append(Failure(name, detail))
    # No OVERALL row: a summary cut short, as a killed job leaves it. Still
    # say what ran and what was left behind.
    finish()
    return out, len(paras), not out.failures and not teardown_left


def _ran(steps, probes, sweeps, not_run, no_steps) -> str:
    parts = []
    if steps["run"] == -1:
        parts.append("all steps (passed)")
    elif steps["run"]:
        parts.append(f"{_count(steps['run'], 'step')} ({steps['passed']} passed)")
    elif no_steps:
        parts.append("no steps")
    if probes["run"]:
        parts.append(f"{_count(probes['run'], 'probe')} ({probes['passed']} passed)")
    if sweeps:
        odd = [
            f"{sum(1 for s in sweeps.values() if s == kind)} {said}"
            for kind, said in (("warning", "warned"), ("cancelled", "not reported"))
            if kind in sweeps.values()
        ]
        parts.append(
            _count(len(sweeps), "sweep") + (f" ({', '.join(odd)})" if odd else "")
        )
    if not parts:
        return ""
    line = "Ran " + " · ".join(parts)
    if not_run:
        line += " · skipped: " + _named(not_run)
    return shorten(line)


def _notes_left(paras: list[list[str]]) -> str:
    """Manual-destroy and kept-stack notes, as counts for the teardown line."""
    said = []
    for para in paras:
        head = para[0].strip()
        if "MANUAL DESTROY" in head:
            said.append(
                f"{len(para) - 1} Terraform deployment(s) need a manual destroy"
            )
        elif "STACKS KEPT" in head:
            said.append(f"{len(para) - 1} -iam stack(s) kept, main stack not gone")
    return " · ".join(said)


def _free_text(paras: list[list[str]]) -> tuple[Compact, list[str]]:
    """Read a summary that is not the table: (body so far, its first lines)."""
    out = Compact()
    run = passed = unrun = 0
    findings: list[str] = []
    left: list[str] | None = None
    first: list[str] = []
    for para in paras:
        lead = para[0].strip()
        if lead.startswith(("🚀", "🔍", "💡", "✅ What passed")):
            continue
        if lead in ("ROOT CAUSE", *_DROPPED_HEADINGS) or lead.startswith("📋"):
            continue
        if lead == "Notes:" or lead.startswith("(an earlier attempt"):
            continue
        in_findings = lead == "Findings:"
        in_left = False
        for line in para:
            text = line.strip()
            if text in ("✅ PASSED", "❌ FAILED", "Phases:", "Findings:", LOG_MARKER):
                continue
            if text.startswith(("📦 Evidence bundle", "⚠️ Failed to generate")):
                continue
            leftovers = _LEFTOVERS.match(text)
            if leftovers:
                value = leftovers.group(1).strip()
                left = (
                    [] if value in ("", "0") or value.isdigit() else value.split(", ")
                )
                in_left = True
                continue
            if in_left and text.startswith("- "):
                left.append(text[2:])
                continue
            if in_findings:
                findings.append(text.lstrip("-✗ ").strip())
                continue
            if text.startswith("Premature main-stack update:"):
                findings.append(text)
                continue
            phase = _PHASE.match(line)
            if phase:
                state, name, detail = phase.groups()
                state = state.lower()
                if state in _PHASE_UNRUN:
                    unrun += 1
                    continue
                run += 1
                if state in _PHASE_PASS:
                    passed += 1
                else:
                    out.failures.append(Failure(name, detail or state))
                continue
            first.append(text)
    if run or unrun:
        out.ran = f"Ran {_count(run, 'phase')} ({passed} passed)" + (
            f" · {unrun} not run" if unrun else ""
        )
    if findings:
        out.notes.append("Findings: " + "; ".join(findings))
    if left is not None:
        out.teardown = shorten(
            f"Teardown: {len(left)} left: " + "; ".join(left)
            if left
            else "Teardown: clean"
        )
    return out, first


def compact_summary(text: str) -> Compact:
    """The body for ``deployment_summary.txt``; see the module docstring."""
    kept = [x for x in (text or "").splitlines() if x.strip() != LOG_MARKER]
    paras = [p for p in _paragraphs("\n".join(kept)) if not _is_label(p)]
    interim = any(p[0].startswith("⏳ INTERIM") for p in paras)
    paras = [p for p in paras if not p[0].startswith("⏳ INTERIM")]
    start = next(
        (i for i, p in enumerate(paras) if any(x.strip() == TABLE_TITLE for x in p)),
        None,
    )
    agent, single, passed = _analysis(paras)
    if start is None:
        out, first = _free_text(paras)
        ok = not out.failures and not out.notes
    else:
        out, after, ok = _table(paras, start)
        first = []
        notes = _notes_left(paras[after:])
        if notes:
            out.teardown = shorten(f"{out.teardown or 'Teardown'} · {notes}")
    leftover = _attach(out.failures, agent, single)
    out.notes += [f"Cause: {c}" for c in leftover]
    if ok and not out.failures and out.teardown == "Teardown: clean":
        out.teardown = ""  # a clean pass is the status line and the Ran line
    if not (out.failures or out.notes or out.ran or out.teardown):
        # Neither shape: the analysis's own status line, else the first lines.
        out.notes = [f"Status: {passed}"] if passed else first[:MAX_BODY_LINES]
    out.interim = interim
    return out


def duration(started_at: str, now: datetime | None = None) -> str:
    """``61 min`` since ``started_at`` (ISO 8601), or "" if unreadable."""
    try:
        start = datetime.fromisoformat(started_at.strip().replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return ""
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    seconds = ((now or datetime.now(timezone.utc)) - start).total_seconds()
    if seconds < 0:
        return ""
    return f"{int(seconds // 60)} min"
