# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The compact Slack body for a scheduled integration run.

``integration_tests``' after_script posts the run's result to a Slack Workflow
Builder webhook whose ``summary`` variable used to be the first 2000 characters
of ``deployment_summary.txt``: the consolidated table with every passing row, the
run label a second time, the model's whole narrative and its fix bullets. A
reader had to scroll past thirty green rows to find the one red one, and the cut
fell wherever 2000 characters happened to end.

:func:`compact_summary` reads that same file and keeps only what someone needs in
order to act:

* each failed or warned row, one line with its short reason;
* the passes and skips as one count;
* the teardown, always, because it says whether anything was left behind, with
  any manual-destroy or kept-stack notes;
* the one-line root cause the analysis gives, and the evidence bundle's address.

Everything else stays in the full summary, which the job keeps as an artifact,
the build uploads to S3 and the failure email carries.

The file has two shapes. A nightly, a probe run or a region run writes the
consolidated table (``build_consolidated_summary`` in codebuild_deployment.py),
which is read row by row. A weekly Terraform or CloudFormation run, a refused
run or a run whose summary could not be fetched writes free text, which is
reduced line by line: phase rows that passed are counted, URLs are dropped and
the rest is kept within :data:`MAX_LINES` and :data:`MAX_CHARS`.

:func:`header_suffix` adds the stack and the job's duration to the status line.

Standard library only: the after_script imports this module from the checkout,
and the post falls back to the raw summary if the import fails.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

#: Longest line kept. A row's reason can be a raw SDK exception string.
MAX_LINE = 160
#: Most lines in a body; the rest is counted and left to the artifacts.
MAX_LINES = 14
#: Most characters in a body. A Workflow Builder Text variable takes far more,
#: but a post is meant to be read in the channel, not scrolled.
MAX_CHARS = 1500
#: Most root-cause lines quoted: the primary suite's and up to two probes'.
MAX_CAUSES = 3
#: Most bullets kept under a manual-destroy or kept-stack note.
MAX_NOTE_BULLETS = 3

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
_STACK_IN_TABLE = re.compile(r"\(shared stack (\S+?)\)")
#: A free-text summary's stack, most specific first: a migration names the old
#: deployment before the new one, and the new one is what the run deployed.
_STACKS_IN_TEXT = tuple(
    re.compile(rf"\b{word}\s+([A-Za-z][\w-]{{2,}})\b(?:,| in )")
    for word in ("new deployment", "deployment", "stack")
)
_PHASE = re.compile(r"^\s*([a-z][a-z-]*)\s+(?:[\d.]+ min|-)\s+(\S.*)$")
_PHASE_PASS = frozenset({"passed", "ok", "done", "success", "succeeded", "completed"})
_PHASE_UNRUN = frozenset({"skipped", "not-run"})
_URLISH = re.compile(r"^\s*(?:\w*(?:url|Url|URL)\s*:|module\s+s3://)")
_RUN_HEADER = re.compile(r"^[A-Z][\w -]* test: [A-Z_]+$")
_PROBE_HEADING = re.compile(r"^--- Deployment-variant probe: (.+?) \(Step 4b\) ---$")
_CAUSE = re.compile(
    r"^📋[^:]*:\s*(.*?)\bFAILED\b\s*(?:\(Terraform\)\s*)?[-—:]*\s*(.*)$"
)
_EVIDENCE = re.compile(r"^📦 Evidence bundle:\s*(\S+)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`\"(])")
_SECTION = re.compile(r"^(🧹|📦|🧪|🔬|🌙)\s*(.*)$")


@dataclass
class Compact:
    """A compact body, in parts, and the stack the header names."""

    problems: list[str] = field(default_factory=list)
    causes: list[str] = field(default_factory=list)
    tally: str = ""
    teardown: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    stack: str = ""
    interim: bool = False

    @property
    def lines(self) -> list[str]:
        """Failures and their cause first, then the counts, then what was left."""
        head = (
            ["⏳ Interim: deployment-variant probes may still be running"]
            if self.interim
            else []
        )
        tally = [self.tally] if self.tally else []
        return [
            *head,
            *self.problems,
            *self.causes,
            *tally,
            *self.teardown,
            *self.notes,
            *self.evidence,
        ]

    @property
    def text(self) -> str:
        """The body within the bounds, the problem list giving way first.

        The problem rows are cut to "… and N more" before anything after them is
        touched, because on a night with many failed rows the cause, the count,
        the teardown and the evidence are what a reader needs most. If even that
        is too long, the foot is shortened from its least needed part: the notes,
        then all but the first few teardown findings, causes and evidence lines.
        Each kept line is at most MAX_LINE characters, so the last step always fits.
        """
        head = self.lines[: 1 if self.interim else 0]
        tally = [self.tally] if self.tally else []
        groups = [self.causes, tally, self.teardown, self.notes, self.evidence]
        shortened = [
            groups,
            [self.causes, tally, self.teardown, _capped(self.notes, 2), self.evidence],
            [
                _capped(self.causes, 1),
                tally,
                _capped(self.teardown, 1),
                [],
                _capped(self.evidence, 1),
            ],
        ]
        for foot in ([line for group in g for line in group] for g in shortened):
            for shown in range(len(self.problems), -1, -1):
                hidden = len(self.problems) - shown
                more = [f"… and {hidden} more in the full summary (job artifacts)"]
                lines = [
                    *head,
                    *self.problems[:shown],
                    *(more if hidden else []),
                    *foot,
                ]
                if _fits(lines):
                    return "\n".join(lines)
        return "\n".join(lines)  # pragma: no cover - bounded by MAX_LINE above


def _capped(lines: list[str], keep: int) -> list[str]:
    """The first ``keep`` lines, and a count of the rest."""
    if len(lines) <= keep:
        return lines
    return [*lines[:keep], f"• +{len(lines) - keep} more in the full summary"]


def _fits(lines: list[str]) -> bool:
    return len(lines) <= MAX_LINES + 1 and len("\n".join(lines)) <= MAX_CHARS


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
    """A run label paragraph: the status line already names the run."""
    return "This is not the" in " ".join(para) or "this is not the" in " ".join(para)


def _first_sentence(text: str) -> str:
    return _SENTENCE_END.split(" ".join(text.split()), maxsplit=1)[0]


def _causes(paras: list[list[str]]) -> tuple[list[str], list[str]]:
    """(root-cause lines, evidence lines) from the analysis paragraphs."""
    causes: list[str] = []
    evidence: list[str] = []
    probe = ""
    for para in paras:
        for index, line in enumerate(para):
            text = line.strip()
            heading = _PROBE_HEADING.match(text)
            if heading:
                probe = heading.group(1)
                continue
            match = _CAUSE.match(text)
            if match:
                # "📋 Status: <stack> FAILED - <cause>": the stack is in the header
                # already, so the cause is what follows FAILED, when there is any.
                stack, after = match.groups()
                what = (after or stack).strip(" -—")
                causes.append(f"Cause{f' ({probe})' if probe else ''}: {what}")
                continue
            if text == "ROOT CAUSE" and index + 1 < len(para):
                body = " ".join(x.strip() for x in para[index + 1 :])
                causes.append(
                    f"Cause{f' ({probe})' if probe else ''}: " + _first_sentence(body)
                )
                break
            if text == "PRODUCT REGRESSION OR CI/HARNESS ISSUE" and index + 1 < len(
                para
            ):
                causes.append("Kind: " + para[index + 1].strip())
                break
            ev = _EVIDENCE.match(text)
            if ev:
                evidence.append(shorten(f"📦 Evidence: {ev.group(1)}"))
                continue
            if text.startswith("⚠️ Failed to generate"):
                causes.append(text)
    # The first few: the primary suite's and the first probes'. One more than
    # MAX_CAUSES, because the failure agent gives two lines for one cause (its
    # first sentence and its regression-or-harness line). The rest is in the full
    # summary.
    return [shorten(c) for c in causes[: MAX_CAUSES + 1]], evidence


def _table(paras: list[list[str]], start: int) -> tuple[Compact, int]:
    """Read the consolidated table; return the body so far and the index after it."""
    out = Compact()
    counts = {"passed": 0, "skipped": 0, "failed": 0}
    problems: list[str] = []
    teardown: list[str] = []
    section = ""
    index = start
    for index in range(start, len(paras)):
        for line in paras[index]:
            text = line.strip()
            if text in (TABLE_TITLE,):
                continue
            heading = _SECTION.match(text)
            if heading and not line.startswith(" "):
                section = heading.group(2)
                stack = _STACK_IN_TABLE.search(section)
                if stack:
                    out.stack = stack.group(1)
                continue
            if text.startswith(("🎉 OVERALL", "💥 OVERALL")):
                return _finish(out, counts, problems, teardown), index + 1
            row = _ROW.match(line)
            if not row:
                continue
            status = _ICONS[row.group(1)]
            label = row.group(2)
            if section.startswith("UX review stack"):
                # A shared fixture, reported but never part of the verdict.
                if status != "passed":
                    problems.append(
                        shorten(f"{row.group(1)} UX review stack (advisory): {label}")
                    )
                continue
            if section.startswith("Teardown"):
                # A teardown row may carry its own "Teardown — " lead.
                label = re.sub(r"^Teardown\s*[—-]\s*", "", label)
                if status == "failed":
                    counts["failed"] += 1
                    teardown.append(shorten(f"❌ Teardown: {label}"))
                elif status == "passed":
                    teardown.append("🧹 Teardown verified: nothing left behind")
                elif status == "skipped":
                    teardown.append(shorten(f"⏭️ Teardown: {label}"))
                else:
                    teardown.append(
                        shorten(f"⚪ Teardown: {label}; check for leftovers")
                    )
                continue
            if status == "passed":
                counts["passed"] += 1
            elif status == "skipped":
                counts["skipped"] += 1
            elif status == "failed":
                counts["failed"] += 1
                problems.append(shorten(f"❌ {label}"))
            elif status == "cancelled" and label == "None run":
                continue
            else:
                icon = row.group(1)
                problems.append(shorten(f"{icon} {label}"))
    return _finish(out, counts, problems, teardown), len(paras)


def _finish(
    out: Compact, counts: dict[str, int], problems: list[str], teardown: list[str]
) -> Compact:
    tally = [f"✅ {counts['passed']} passed"]
    if counts["skipped"]:
        tally.append(f"⏭️ {counts['skipped']} skipped")
    if counts["failed"]:
        tally.append(f"❌ {counts['failed']} failed")
    out.problems, out.tally, out.teardown = problems, " · ".join(tally), teardown
    return out


def _notes(paras: list[list[str]]) -> list[str]:
    """Manual-destroy and kept-stack notes: things left behind."""
    lines: list[str] = []
    for para in paras:
        head = para[0].strip()
        if "MANUAL DESTROY" in head or "STACKS KEPT" in head:
            bullets = [shorten(x.strip()) for x in para[1:]]
            lines.append(shorten(head))
            lines += bullets[:MAX_NOTE_BULLETS]
            if len(bullets) > MAX_NOTE_BULLETS:
                lines.append(f"• +{len(bullets) - MAX_NOTE_BULLETS} more")
    return lines


def _free_text(paras: list[list[str]]) -> Compact:
    """Reduce a summary that is not the consolidated table."""
    out = Compact()
    passed = skipped = 0
    for para in paras:
        if para[0].lstrip().startswith(("🚀", "🔍", "💡", "✅ What passed")):
            continue
        if para[0].strip() in (
            "ROOT CAUSE",
            "EVIDENCE",
            "RECOMMENDED FIX",
            "CONFIDENCE",
            "PRODUCT REGRESSION OR CI/HARNESS ISSUE",
        ):
            continue
        for line in para:
            text = line.strip()
            if text in ("✅ PASSED", "❌ FAILED", "Phases:", "Findings:", "Notes:"):
                continue
            if text == LOG_MARKER or text.startswith(
                ("📋", "📦 Evidence bundle", "⚠️ Failed to generate")
            ):
                continue
            if _RUN_HEADER.match(text) or _URLISH.match(text):
                continue
            if not out.stack:
                found = (pattern.search(text) for pattern in _STACKS_IN_TEXT)
                out.stack = next((m.group(1) for m in found if m), "")
            phase = _PHASE.match(line)
            if phase and phase.group(1) in _PHASE_PASS:
                passed += 1
                continue
            if phase and phase.group(1) in _PHASE_UNRUN:
                skipped += 1
                continue
            if phase:
                out.problems.append(shorten(f"❌ {phase.group(2)} ({phase.group(1)})"))
                continue
            if text.startswith(("✓", "✅")):
                passed += 1
                continue
            out.problems.append(shorten(text))
    if passed or skipped:
        out.tally = f"✅ {passed} phases passed"
        if skipped:
            out.tally += f" · ⏭️ {skipped} skipped"
    return out


def compact_summary(text: str) -> Compact:
    """The compact body for ``deployment_summary.txt``; see the module docstring."""
    # A summary rebuilt from the build log starts at the marker; it says nothing.
    kept = [x for x in (text or "").splitlines() if x.strip() != LOG_MARKER]
    paras = [p for p in _paragraphs("\n".join(kept)) if not _is_label(p)]
    interim = any(p[0].startswith("⏳ INTERIM") for p in paras)
    paras = [p for p in paras if not p[0].startswith("⏳ INTERIM")]
    start = next(
        (i for i, p in enumerate(paras) if any(x.strip() == TABLE_TITLE for x in p)),
        None,
    )
    if start is None:
        out = _free_text(paras)
        rest = paras
    else:
        out, after = _table(paras, start)
        rest = paras[after:]
        out.notes = _notes(rest)
    out.causes, out.evidence = _causes(rest)
    out.interim = interim
    return out


def duration(started_at: str, now: datetime | None = None) -> str:
    """``1h 52m`` or ``14m`` since ``started_at`` (ISO 8601), or "" if unreadable."""
    try:
        start = datetime.fromisoformat(started_at.strip().replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return ""
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    seconds = ((now or datetime.now(timezone.utc)) - start).total_seconds()
    if seconds < 0:
        return ""
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h {minutes % 60:02d}m"


def header_suffix(stack: str, took: str) -> str:
    """`` · <stack> · <duration>`` for the status line, leaving out what is unknown."""
    return "".join(f" · {part}" for part in (stack, took) if part)
