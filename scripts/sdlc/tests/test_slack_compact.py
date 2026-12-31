# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The scheduled integration run's Slack post: pass or fail, why, and what ran.

``integration_tests``' after_script used to post the first 2000 characters of
``deployment_summary.txt``: every passing row of the consolidated table, the
run label a second time and the model's whole narrative, cut wherever the
limit fell. ``slack_compact`` reduces the same file to at most four lines. What
is pinned here:

- a clean pass is one ``Ran`` line of counts, naming only what was skipped;
- a failure says ``Failed: <step> — <cause>``, the cause being the failure
  agent's first sentence when there is one and the row's own error otherwise,
  then the counts and the teardown;
- a teardown that is not clean is said even on a pass, with the manual-destroy
  and kept-stack notes counted on the same line;
- a weekly driver's summary gives its failed phase, findings and leftovers;
- every body fits by construction, including real failing runs' summaries;
- the after_script itself posts the body under a one-line status (label,
  verdict, branch and commit, duration), leaves it for nightly_notification,
  and still posts when the module cannot be imported;
- the GovCloud notification, at the end, is one line.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest
import slack_compact
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
STACK = "idp-ci-0101"
EVIDENCE = "s3://example-sdlc-bucket/deploy/diagnostics/idp-ci-0101/"
FAILED_NARRATIVE = """\
🚀 DEPLOYMENT RESULTS

📋 Test Status: FAILED - Step 11 test-compare timed out after 300s

🔍 Root Cause Analysis:
• "IDPProcessingError: Timeout waiting for test run after 300s"
• Step 7's run on the same test set was also unfinished at ~305s
• Step 11 validates the test-studio compare flow end to end

💡 Fix Guidance:
• Raise the Step 11 budget, or wait for Step 7's run to finish first
• Re-run with IDP_FAILURE_AGENT=1 to follow the Lambda logs
"""
PASS_NARRATIVE = """\
🚀 DEPLOYMENT RESULTS — ✅ PASS

📋 Status: idp-ci-0101 deployed; 20 passed, 1 skipped

✅ What passed:
• Pipeline and Blueprint inference, evaluation, agents, UI and auth checks
• Step 18 Textract Insights skipped: no endpoint in this Region
• These are deploy + smoke checks, not full functional coverage
"""


def nightly_summary(cbd, *, failed: bool, teardown=None, probes=None, sweeps=None):
    """A consolidated summary as main() writes it, from the real renderer."""
    rows = {}
    for _, step, name, _ in cbd.ALL_TEST_STEPS:
        rows[f"{step}: {name}"] = {"status": "passed", "error": ""}
    label = next(iter(rows))
    rows[label] = {
        "status": "skipped",
        "error": "",
        "skip_reason": "no Amazon Textract Insights endpoint here",
    }
    if failed:
        rows["Step 11: test-compare"] = {
            "status": "failed",
            "error": "Timeout waiting for test run run-1 after 300s",
        }
    primary = {
        "stack_name": STACK,
        "success": not failed,
        "step_results": rows,
        "teardown": teardown if teardown is not None else {"findings": []},
    }
    if probes is None:
        probes = [
            {"probe": name, "success": True}
            for name in ("zapdast", "jobsapi", "waf", "hosting-private")
        ]
    if sweeps is None:
        sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    table = cbd.build_consolidated_summary(STACK, primary, probes, True, sweeps)
    narrative = FAILED_NARRATIVE if failed else PASS_NARRATIVE
    text = f"{table}\n\n{narrative}"
    if failed:
        text += f"\n\n📦 Evidence bundle: {EVIDENCE}"
    return text


def _ran(
    cbd, *, failed=0, probes="4 probes (4 passed)", skipped="Step 3 Default config"
):
    run = len(cbd.ALL_TEST_STEPS) - 1
    parts = [f"{run} steps ({run - failed} passed)", probes]
    parts.append(f"{len(cbd.STARTUP_SWEEPS)} sweeps")
    return "Ran " + " · ".join(p for p in parts if p) + f" · skipped: {skipped}"


def _bounded(lines):
    assert len(lines) <= slack_compact.MAX_BODY_LINES, lines
    assert all(len(line) <= slack_compact.MAX_LINE for line in lines), lines
    assert not any("truncated" in line for line in lines), lines


def test_a_pass_is_only_the_ran_line(cbd):
    """A clean pass: the status line says it passed, this says what ran."""
    compact = slack_compact.compact_summary(nightly_summary(cbd, failed=False))
    assert compact.lines == [_ran(cbd)]
    assert compact.stack == STACK


def test_a_failure_says_what_failed_why_what_ran_and_the_teardown(cbd):
    compact = slack_compact.compact_summary(nightly_summary(cbd, failed=True))
    assert compact.lines == [
        "Failed: Step 11 test-compare — Timeout waiting for test run run-1 after 300s",
        _ran(cbd, failed=1),
        "Teardown: clean",
    ]
    text = compact.text
    assert "Fix Guidance" not in text and "Evidence" not in text
    assert "Step 4" not in text, "a passing step is never named"
    assert "sweep (" not in text, "a passing sweep is never named"


def test_a_failed_probe_is_named_and_a_warned_sweep_only_counted(cbd):
    sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    warned = next(s for s in cbd.STARTUP_SWEEPS if not s.fails_run)
    sweeps[warned.func] = ["could not list blueprints: AccessDenied"]
    probes = [
        {"probe": "zapdast", "success": True},
        {"probe": "waf", "success": False, "error": "WAF did not block the probe"},
    ]
    text = nightly_summary(cbd, failed=False, probes=probes, sweeps=sweeps)
    lines = slack_compact.compact_summary(text).lines
    assert lines[0] == "Failed: waf — WAF did not block the probe"
    assert "2 probes (1 passed)" in lines[1]
    assert f"{len(cbd.STARTUP_SWEEPS)} sweeps (1 warned)" in lines[1]
    assert warned.label not in "\n".join(lines)


@pytest.mark.parametrize(
    ("teardown", "said"),
    [
        (
            {"findings": ["idp-ci-0101-iam still standing"]},
            "Teardown: 1 left: idp-ci-0101-iam still standing",
        ),
        ({"retained": True}, f"Teardown: retained for inspection ({STACK})"),
    ],
    ids=["finding", "retained"],
)
def test_a_teardown_that_is_not_clean_is_said_even_on_a_pass(cbd, teardown, said):
    lines = slack_compact.compact_summary(
        nightly_summary(cbd, failed=False, teardown=teardown)
    ).lines
    assert lines[-1] == said, lines


def test_an_unreached_teardown_asks_for_a_leftover_check(cbd):
    primary = {"stack_name": STACK, "success": False, "error": "deploy failed"}
    table = cbd.build_consolidated_summary(STACK, primary, [], True, {})
    lines = slack_compact.compact_summary(table).lines
    assert lines[0] == "Failed: Deployment/health check — deploy failed"
    assert lines[1].startswith("Ran no steps · ")
    assert lines[1].endswith(" · skipped: variant probes")
    assert lines[-1] == "Teardown: not reached; check for leftovers"
    assert not any("None run" in line for line in lines)


def test_manual_destroy_and_kept_stack_notes_are_counted_on_the_teardown_line(cbd):
    text = nightly_summary(cbd, failed=False).replace(
        PASS_NARRATIVE,
        "⚠️ TERRAFORM DEPLOYMENTS NEEDING A MANUAL DESTROY\n"
        + "\n".join(f"• idp-tf-{n}: destroy failed" for n in range(5))
        + "\n\n⚠️ IDP -IAM STACKS KEPT — MAIN STACK NOT GONE\n• idp-old-iam: wedged"
        + "\n\n"
        + PASS_NARRATIVE,
    )
    lines = slack_compact.compact_summary(text).lines
    assert lines[-1] == (
        "Teardown: clean · 5 Terraform deployment(s) need a manual destroy"
        " · 1 -iam stack(s) kept, main stack not gone"
    )


def test_the_run_label_is_dropped_and_the_interim_marker_reported(cbd):
    text = (
        "⏳ INTERIM SUMMARY (primary suite done; deployment-variant probes may "
        "still be running — final summary overwrites this)\n\n"
        "🌍 WEEKLY REGION RUN · eu-central-1 — the primary suite ran in "
        "eu-central-1. This is not the nightly result.\n\n"
        + nightly_summary(cbd, failed=False)
    )
    compact = slack_compact.compact_summary(text)
    assert compact.interim
    assert compact.lines == [_ran(cbd)]


def test_the_failure_agent_gives_the_cause_in_its_first_sentence(cbd):
    report = (
        "ROOT CAUSE\n  Step 11 timed out because Step 7 held the test set. The "
        "budget predates the parallel suite.\n\nEVIDENCE\n  • log 03:12:01\n\n"
        "PRODUCT REGRESSION OR CI/HARNESS ISSUE\n  CI/harness: a stale timeout\n\n"
        "RECOMMENDED FIX\n  • raise it\n\nCONFIDENCE\n  high"
    )
    text = nightly_summary(cbd, failed=True).replace(FAILED_NARRATIVE, report)
    lines = slack_compact.compact_summary(text).lines
    assert lines[0] == (
        "Failed: Step 11 test-compare — Step 11 timed out because Step 7 held the "
        "test set."
    )
    assert not any("raise it" in line or "budget" in line for line in lines)


def test_a_probe_s_own_analysis_explains_that_probe(cbd):
    probes = [{"probe": "waf", "success": False, "error": "probe failed"}]
    analysis = (
        "--- Deployment-variant probe: waf (Step 4b) ---\n\n"
        "ROOT CAUSE\n  The WebACL association was refused. Details follow."
    )
    text = nightly_summary(cbd, failed=True, probes=probes) + "\n\n" + analysis
    lines = slack_compact.compact_summary(text).lines
    assert lines[0].startswith("Failed: Step 11 test-compare — Timeout")
    assert lines[1] == "Failed: waf — The WebACL association was refused."


def test_a_cause_with_no_failed_row_is_still_said(cbd):
    analysis = (
        "--- Deployment-variant probe: waf (Step 4b) ---\n🚀 DEPLOYMENT RESULT\n\n"
        "📋 Status: idp-ci-0101-waf FAILED - WebACL association was refused\n"
    )
    text = nightly_summary(cbd, failed=True) + "\n\n" + analysis
    lines = slack_compact.compact_summary(text).lines
    assert "Cause: WebACL association was refused" in lines


def _run_phase_statuses():
    """The statuses the weekly drivers' Run.run_phase records, from its source,
    so these tests cannot drift from what the drivers write."""
    import inspect

    import terraform_migration_test as tmt

    return re.findall(r'status="([A-Z]+)"', inspect.getsource(tmt.Run.run_phase))


PASSED, FAILED, ERRORED = _run_phase_statuses()


def test_every_status_a_weekly_driver_writes_is_read():
    """PASS counts as passed; FAIL and ERROR are failed phases."""
    import terraform_migration_test as tmt

    assert (PASSED, FAILED, ERRORED) == ("PASS", "FAIL", "ERROR")
    text = tmt.summarise(
        {
            "status": "FAILED",
            "leftovers": [],
            "phases": [
                {"phase": "deploy-old", "status": PASSED, "seconds": 60},
                {"phase": "apply-new", "status": FAILED, "seconds": 60, "detail": "x"},
                {"phase": "teardown", "status": ERRORED, "seconds": 6, "detail": "y"},
            ],
        }
    )
    assert slack_compact.compact_summary(text).lines == [
        "Failed: apply-new — x",
        "Failed: teardown — y",
        "Ran 3 phases (1 passed)",
        "Teardown: clean",
    ]


def test_a_weekly_driver_summary_gives_its_failed_phase_findings_and_leftovers(cbd):
    import terraform_migration_test as tmt

    text = (
        "🔀 WEEKLY TERRAFORM MIGRATION RUN — a genai-idp-terraform deployment "
        "was migrated in place onto this build's Terraform module. This is not "
        "the nightly result.\n\n❌ FAILED\n\n"
        + tmt.summarise(
            {
                "status": "FAILED",
                "upstreamTag": "v0.4.2",
                "upstreamCommit": "0123456789abcdef",
                "oldName": "idp-mig-old",
                "newName": "idp-mig-new",
                "region": "us-east-1",
                "moduleUrl": "s3://example-bucket/terraform/module.zip",
                "findings": ["2 documents were lost in the migration"],
                "leftovers": ["aws_s3_bucket.input"],
                "phases": [
                    {"phase": f"phase-{n}", "status": PASSED, "seconds": 60}
                    for n in range(6)
                ]
                + [
                    {
                        "phase": "verify-documents",
                        "status": FAILED,
                        "seconds": 30,
                        "detail": "2 of 5 missing",
                    }
                ],
            }
        )
    )
    assert slack_compact.compact_summary(text).lines == [
        "Failed: verify-documents — 2 of 5 missing",
        "Findings: 2 documents were lost in the migration",
        "Ran 7 phases (6 passed)",
        "Teardown: 1 left: aws_s3_bucket.input",
    ]


def test_a_weekly_upgrade_with_no_leftovers_says_the_teardown_was_clean():
    import cfn_upgrade_test as cut

    text = cut.summarise(
        {
            "status": "FAILED",
            "stackName": "idp-upg",
            "region": "us-east-1",
            "findings": ["the extension stack did not update"],
            "leftovers": [],
            "phases": [{"phase": "deploy-from", "status": PASSED, "seconds": 60}],
        }
    )
    assert slack_compact.compact_summary(text).lines == [
        "Findings: the extension stack did not update",
        "Ran 1 phase (1 passed)",
        "Teardown: clean",
    ]


def test_many_failed_rows_are_named_on_one_line_and_never_push_out_the_rest(cbd):
    """A deadline overrun fails every in-flight step at once, each with a long
    reason; that is the night the teardown matters most."""
    rows = {
        f"Step {n}: step {n}": {
            "status": "failed",
            "error": f"Command timed out after 900s: exit code -9 {'x' * 120}",
        }
        for n in range(20)
    }
    primary = {
        "stack_name": STACK,
        "success": False,
        "step_results": rows,
        "teardown": {
            "findings": [f"policy idp-ci-0101-{n} " + "y" * 120 for n in range(6)]
        },
    }
    sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    table = cbd.build_consolidated_summary(STACK, primary, [], True, sweeps)
    kept = "⚠️ IDP -IAM STACKS KEPT — MAIN STACK NOT GONE\n" + "\n".join(
        f"• idp-old-{n}-iam: main stack DELETE_FAILED" for n in range(5)
    )
    lines = slack_compact.compact_summary(
        f"{table}\n\n{kept}\n\n{FAILED_NARRATIVE}\n\n📦 Evidence bundle: {EVIDENCE}"
    ).lines
    _bounded(lines)
    assert lines[0].startswith("Failed: Step 0 step 0 — Command timed out after 900s")
    assert (
        lines[1] == "Also failed: Step 1 step 1, Step 2 step 2, Step 3 step 3 +16 more"
    )
    assert (
        lines[2]
        == f"Ran 20 steps (0 passed) · {len(cbd.STARTUP_SWEEPS)} sweeps · skipped: variant probes"
    )
    assert lines[3].startswith("Teardown: 6 left: policy idp-ci-0101-0 ")
    assert lines[3].endswith("…")


def test_a_ux_review_stack_row_is_never_in_the_post(cbd):
    primary = {
        "stack_name": STACK,
        "success": True,
        "step_results": {"Step 3: Default config": {"status": "passed", "error": ""}},
        "teardown": {"findings": []},
    }
    sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    table = cbd.build_consolidated_summary(
        STACK, primary, [], True, sweeps, ux_nightly_update={"state": "failed"}
    )
    assert slack_compact.compact_summary(table).lines == [
        f"Ran 1 step (1 passed) · {len(cbd.STARTUP_SWEEPS)} sweeps · skipped: variant probes"
    ]


def test_a_failed_summary_rebuilt_from_the_log_gives_its_cause(cbd):
    assert slack_compact.LOG_MARKER == cbd.DEPLOYMENT_SUMMARY_LOG_MARKER
    body = slack_compact.compact_summary(
        f"{cbd.DEPLOYMENT_SUMMARY_LOG_MARKER}\n{FAILED_NARRATIVE}"
    ).text
    assert body == "Cause: Step 11 test-compare timed out after 300s"


def test_a_passing_summary_rebuilt_from_the_log_gives_its_status(cbd):
    """The S3 copy could not be fetched, so the job rebuilt the file from the log,
    which starts after the table: only the narrative is there. A summary exists,
    so the post must say what it says rather than that none was produced."""
    rebuilt = f"{cbd.DEPLOYMENT_SUMMARY_LOG_MARKER}\n{PASS_NARRATIVE}"
    assert slack_compact.compact_summary(rebuilt).lines == [
        "Status: idp-ci-0101 deployed; 20 passed, 1 skipped"
    ]


def test_unknown_text_gives_its_first_lines_each_cut_at_a_word():
    text = "\n".join(f"line {n} " + "word " * 60 for n in range(40))
    lines = slack_compact.compact_summary(text).lines
    _bounded(lines)
    assert len(lines) == slack_compact.MAX_BODY_LINES
    assert lines[0].startswith("line 0 word") and lines[0].endswith("word…")


FIXTURES = REPO_ROOT / "scripts" / "sdlc" / "tests" / "fixtures" / "slack_compact"


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        (
            "terraform-nightly-step12-agent.txt",
            [
                "Failed: Step 12 API RBAC — The 11 hard failures in Step 12's dynamic "
                "RBAC matrix are not a product defect — they are a harness gating "
                "defect.",
                "Ran 18 steps (17 passed) · 12 sweeps · skipped: variant probes",
                "Teardown: clean",
            ],
        ),
        (
            "variant-probes-step12-agent.txt",
            [
                "Failed: Step 12 API RBAC — Step 12's dynamic API-RBAC matrix produced "
                '11 hard FAILs, all of a single kind: an "allowed" role was refused '
                "by the resolver on an object the stack has no…",
                "Ran 17 steps (16 passed) · 9 probes (9 passed) · 12 sweeps",
                "Teardown: retained for inspection (idp-1226-052825)",
            ],
        ),
    ],
)
def test_real_failing_runs(fixture, expected):
    """Summaries from real scheduled runs (account ids and bucket names removed)."""
    lines = slack_compact.compact_summary((FIXTURES / fixture).read_text("utf-8")).lines
    _bounded(lines)
    assert lines == expected


def test_a_real_run_without_the_agent_gives_the_step_s_own_error(cbd):
    """No failure agent: the cause is the row's error, which Step 12 now writes
    from the matrix's failing cells (rbac_failure_detail)."""
    text = (FIXTURES / "cloudformation-nightly-step12-single-shot.txt").read_text(
        "utf-8"
    )
    generic = (
        "API RBAC test failed (static scan or dynamic authorization matrix) — see "
        "/tmp/api-test-results output in build log"
    )
    assert generic in text
    detail = cbd.rbac_failure_detail(
        "=== RESULT ===\n"
        + "".join(f"  ✗ op{n}[Viewer]: DENIED but allowed\n" for n in range(11))
        + "".join(f"  🛑 op{n}[Author]: could not run\n" for n in range(6))
        + "1597 checks: 1516 passed, 11 failed, 6 could not be run, 64 skipped, "
        "0 known-gap warn (17 hard fail)\n"
    )
    lines = slack_compact.compact_summary(text.replace(generic, detail)).lines
    assert lines[0] == (
        "Failed: Step 12 API RBAC — API RBAC matrix: op0[Viewer], op1[Viewer] "
        "+15 more (17 hard fail of 1597 checks)"
    )
    assert lines[2] == "Teardown: retained for inspection (idp-1226-010718)"


@pytest.mark.parametrize(
    ("started", "said"),
    [
        ("2026-12-26T01:00:00Z", "112 min"),
        ("2026-12-26T02:38:30Z", "14 min"),
        ("not a time", ""),
        ("", ""),
        ("2026-12-26T03:00:00Z", ""),
    ],
)
def test_duration(started, said):
    now = datetime(2026, 12, 26, 2, 52, 40, tzinfo=timezone.utc)
    assert slack_compact.duration(started, now) == said


# ---------------------------------------------------------------------------
# The after_script that posts it.
# ---------------------------------------------------------------------------


def _post_script() -> str:
    config = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text("utf-8"))
    step = next(
        s for s in config["integration_tests"]["after_script"] if "slack-payload" in s
    )
    body = re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", step, re.S | re.M).group(1)
    return textwrap.dedent(body)


def _post(tmp_path, summary, *, status="failed", module=True, handoff=False):
    work = tmp_path / "job"
    work.mkdir()
    if module:
        (work / "scripts").mkdir()
        (work / "scripts" / "sdlc").symlink_to(REPO_ROOT / "scripts" / "sdlc")
    (work / "deployment_summary.txt").write_text(summary)
    if handoff:
        (work / "monitor_handoff.txt").write_text("handed off\n")
    script = tmp_path / "post.py"
    script.write_text(_post_script())
    env = {
        "PATH": "/usr/bin:/bin",
        "CI_PIPELINE_SOURCE": "schedule",
        "CI_JOB_STARTED_AT": "2000-01-01T00:00:00Z",
        "CI_COMMIT_REF_NAME": "develop",
    }
    out = subprocess.run(
        [sys.executable, "-S", str(script), status, "https://job/1", "abcdef123456"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout), (work / "slack_summary.txt").read_text()


def test_the_post_is_a_header_line_and_a_short_body(cbd, tmp_path):
    payload, left = _post(tmp_path, nightly_summary(cbd, failed=True))
    assert set(payload) == {"status", "commit", "job_url", "summary"}
    assert re.fullmatch(
        r"☁️ NIGHTLY CLOUDFORMATION RUN · ❌ FAILED · develop abcdef12 · \d+ min",
        payload["status"],
    ), payload["status"]
    lines = payload["summary"].splitlines()
    assert lines[0].startswith("Failed: Step 11 test-compare — ")
    assert lines[-1] == "Teardown: clean"
    assert len(lines) <= slack_compact.MAX_BODY_LINES
    assert "CONSOLIDATED TEST SUMMARY" not in payload["summary"]
    assert "====" not in payload["summary"] and "truncated" not in payload["summary"]
    assert left.strip() == payload["summary"], (
        "nightly_notification re-sends this file when the post fails"
    )


def test_a_pass_posts_the_status_line_and_the_ran_line(cbd, tmp_path):
    payload, _ = _post(tmp_path, nightly_summary(cbd, failed=False), status="success")
    assert payload["status"].startswith("☁️ NIGHTLY CLOUDFORMATION RUN · ✅ PASSED · ")
    assert payload["summary"].startswith("Ran ") and "\n" not in payload["summary"]


def test_an_interim_summary_says_so_on_the_status_line(cbd, tmp_path):
    text = "⏳ INTERIM SUMMARY (probes may still be running)\n\n" + nightly_summary(
        cbd, failed=False
    )
    payload, _ = _post(tmp_path, text, status="success")
    assert " · ⏳ interim, probes may still be running · develop " in payload["status"]


def test_a_handoff_note_leads_the_body(cbd, tmp_path):
    payload, _ = _post(
        tmp_path, nightly_summary(cbd, failed=False), status="success", handoff=True
    )
    assert "UNVERIFIED" in payload["status"]
    assert payload["summary"].startswith("handed off\n"), "the marker's own words lead"


def test_the_post_still_goes_out_when_the_module_cannot_be_imported(cbd, tmp_path):
    summary = nightly_summary(cbd, failed=True)
    payload, _ = _post(tmp_path, summary, module=False)
    assert (
        payload["status"]
        == "☁️ NIGHTLY CLOUDFORMATION RUN · ❌ FAILED · develop abcdef12"
    )
    lines = payload["summary"].splitlines()
    assert lines[0] == "🧹 Startup sweeps (resources leaked by PRIOR runs)"
    assert len(lines) == 3
    assert "====" not in payload["summary"]


def test_a_summary_rebuilt_from_the_log_is_posted_not_called_missing(cbd, tmp_path):
    # When the S3 summary cannot be fetched, the after_script rebuilds
    # deployment_summary.txt from the job log, starting at the Bedrock marker.
    # The consolidated table is printed before that marker, so a passing run's
    # rebuilt file is the narrative alone. A summary did exist, so the post must
    # not say none was produced.
    rebuilt = f"{cbd.DEPLOYMENT_SUMMARY_LOG_MARKER}\n{PASS_NARRATIVE}"
    payload, left = _post(tmp_path, rebuilt, status="success")
    assert payload["summary"] == "Status: idp-ci-0101 deployed; 20 passed, 1 skipped"
    assert left.strip() == payload["summary"]


def test_an_empty_summary_says_none_was_produced(tmp_path):
    payload, _ = _post(tmp_path, "", status="success")
    assert payload["summary"] == "No deployment summary was produced; see the job log."


def test_a_fatal_sweep_with_many_findings_is_one_failure_and_never_hides_a_step(cbd):
    """A sweep renders one row per finding; four leaked stacks are one failure,
    and the failed step after them is still named."""
    sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    fatal = next(s for s in cbd.STARTUP_SWEEPS if s.fails_run)
    sweeps[fatal.func] = [f"idp-old-{n} still standing" for n in range(4)]
    text = nightly_summary(cbd, failed=True, sweeps=sweeps)
    lines = slack_compact.compact_summary(text).lines
    assert lines[0] == f"Failed: {fatal.label} — idp-old-0 still standing (+3 more)"
    assert lines[1].startswith("Failed: Step 11 test-compare — Timeout")


def test_also_failed_names_each_failure_once():
    compact = slack_compact.Compact(
        failures=[slack_compact.Failure(n) for n in ("a", "b", "b", "c", "b")]
    )
    assert compact.lines == ["Failed: a", "Also failed: b, c"]


def test_a_cause_saying_this_is_not_the_is_kept(cbd):
    report = (
        "ROOT CAUSE\n  This is not the product's fault: Step 7 held the test "
        "set. More follows."
    )
    text = nightly_summary(cbd, failed=True).replace(FAILED_NARRATIVE, report)
    lines = slack_compact.compact_summary(text).lines
    assert lines[0] == (
        "Failed: Step 11 test-compare — This is not the product's fault: Step 7 "
        "held the test set."
    )


def test_a_handoff_keeps_the_teardown_line(cbd, tmp_path):
    """The note takes a failure line's room, never the counts or the teardown."""
    probes = [{"probe": "waf", "success": False, "error": "no block"}]
    summary = nightly_summary(
        cbd,
        failed=True,
        probes=probes,
        teardown={"findings": ["idp-ci-0101-iam still standing"]},
    )
    payload, _ = _post(tmp_path, summary, status="success", handoff=True)
    lines = payload["summary"].splitlines()
    assert lines[0] == "handed off"
    assert lines[1].startswith("Failed: Step 11 test-compare")
    assert lines[2].startswith("Ran ")
    assert lines[3] == "Teardown: 1 left: idp-ci-0101-iam still standing"


def test_a_handoff_on_a_failing_run_keeps_the_body_at_four_lines(cbd, tmp_path):
    probes = [{"probe": "waf", "success": False, "error": "no block"}]
    payload, _ = _post(
        tmp_path,
        nightly_summary(cbd, failed=True, probes=probes),
        status="success",
        handoff=True,
    )
    lines = payload["summary"].splitlines()
    assert lines[0] == "handed off"
    assert len(lines) == slack_compact.MAX_BODY_LINES, lines


def test_a_table_cut_short_still_says_what_ran_and_what_was_left(cbd):
    """A killed job can leave a summary with no OVERALL row."""
    table = nightly_summary(
        cbd, failed=True, teardown={"findings": ["idp-ci-0101-iam still standing"]}
    )
    cut = table[: table.index("💥 OVERALL")]
    lines = slack_compact.compact_summary(cut).lines
    assert lines[-1] == "Teardown: 1 left: idp-ci-0101-iam still standing"
    assert lines[-2].startswith("Ran ")


def test_a_sweep_keeps_its_worst_row():
    table = (
        "CONSOLIDATED TEST SUMMARY\n\n🧹 Startup sweeps (resources leaked by PRIOR runs)\n"
        "  ⚠️ Stale idp- bucket sweep — could not list one bucket\n"
        "  ✅ Stale idp- bucket sweep (enumerated, swept)\n\n🎉 OVERALL: PASS\n"
    )
    assert slack_compact.compact_summary(table).lines == ["Ran 1 sweep (1 warned)"]


def test_a_cause_ending_like_a_run_label_is_still_read(cbd):
    report = (
        "ROOT CAUSE\n  Step 7 held the test set, so Step 11 timed out. This is "
        "not the first night with this result."
    )
    text = nightly_summary(cbd, failed=True).replace(FAILED_NARRATIVE, report)
    lines = slack_compact.compact_summary(text).lines
    assert lines[0] == (
        "Failed: Step 11 test-compare — Step 7 held the test set, so Step 11 timed out."
    )


def _govcloud(tmp_path, statuses, *, teardown_result=True, exit_codes=None):
    """Run govcloud_notification's script; return the payload it posted.

    The job is in the GovCloud pipeline that the manual govcloud_validation
    starts, .gitlab/govcloud-deploy.yml.
    The script's exit code is appended to ``exit_codes`` when one is given.
    """
    import http.server
    import threading

    config = yaml.safe_load(
        (REPO_ROOT / ".gitlab/govcloud-deploy.yml").read_text("utf-8")
    )
    (step,) = config["govcloud_notification"]["script"]
    body = re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", step, re.S | re.M).group(1)
    script = tmp_path / "govcloud.py"
    script.write_text(textwrap.dedent(body))
    for phase, status in statuses.items():
        (tmp_path / f"govcloud_{phase}.status").write_text(status)
    if teardown_result:
        (tmp_path / "govcloud-teardown-result.json").write_text("{}")
    posted = []

    class Hook(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - the stdlib's handler name
            posted.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Hook)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    env = {
        "PATH": "/usr/bin:/bin",
        "CI_COMMIT_SHA": "abcdef123456",
        "CI_PIPELINE_URL": "https://pipeline/1",
        "SLACK_WEBHOOK_URL": f"http://127.0.0.1:{server.server_port}/hook",
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    result = subprocess.run(
        [sys.executable, "-S", str(script)], cwd=tmp_path, env=env, capture_output=True
    )
    thread.join(10)
    server.server_close()
    if exit_codes is not None:
        exit_codes.append(result.returncode)
    (payload,) = posted
    return payload


@pytest.mark.parametrize(
    ("statuses", "teardown_result", "fails"),
    [
        ({"deploy": "success", "test": "success", "teardown": "success"}, True, False),
        # A failed test with a clean teardown: the GovCloud jobs allow failure, so
        # only this job can turn the child pipeline red.
        ({"deploy": "success", "test": "failed", "teardown": "success"}, True, True),
        ({"deploy": "failed", "test": "failed", "teardown": "success"}, True, True),
        ({"deploy": "success", "test": "success", "teardown": "failed"}, True, True),
        # A teardown with no result file deleted nothing.
        ({"deploy": "failed", "test": "failed", "teardown": "success"}, False, True),
    ],
)
def test_any_govcloud_fail_turns_the_child_pipeline_red(
    tmp_path, statuses, teardown_result, fails
):
    codes = []
    payload = _govcloud(
        tmp_path, statuses, teardown_result=teardown_result, exit_codes=codes
    )
    assert payload["status"].endswith("(FAIL)" if fails else "(PASS)")
    assert (codes[0] != 0) is fails, (statuses, codes)


def test_govcloud_jobs_that_never_ran_are_reported_as_a_fail(tmp_path):
    """A job the GovCloud runner refuses before it starts writes no status file.

    That happens when the person who pressed govcloud_validation is not on the
    runner's access list. The notification must say so and fail, not stay quiet.
    """
    codes = []
    payload = _govcloud(tmp_path, {}, teardown_result=False, exit_codes=codes)
    assert payload["status"] == "GovCloud integration tests (FAIL)"
    assert "did not run" in payload["summary"]
    assert "Nothing was deployed" in payload["summary"]
    assert "\n" not in payload["summary"]
    assert codes[0] != 0


def test_the_govcloud_post_is_one_line(tmp_path):
    for name in ("pass", "fail"):
        (tmp_path / name).mkdir()
    passed = _govcloud(
        tmp_path / "pass",
        {"deploy": "success", "test": "success", "teardown": "success"},
    )
    assert passed["status"] == "GovCloud integration tests (PASS)"
    assert passed["summary"] == "Deploy, test and teardown passed."
    failed = _govcloud(
        tmp_path / "fail",
        {"deploy": "success", "test": "failed", "teardown": "failed"},
    )
    assert failed["summary"] == (
        "❌ test failed, teardown failed. ⚠️ Teardown failed: a stack may be left "
        "standing."
    )
    # A teardown with no result is not a pass, and the body says which phase it was.
    (tmp_path / "skipped").mkdir()
    skipped = _govcloud(
        tmp_path / "skipped",
        {"deploy": "success", "test": "success", "teardown": "success"},
        teardown_result=False,
    )
    assert skipped["status"] == "GovCloud integration tests (FAIL)"
    assert skipped["summary"] == (
        "❌ teardown skipped. ⚠️ Teardown deleted nothing (no state file), so an "
        "idp-*-govcloud stack and its IAM pre-stack may be left: check "
        "CloudFormation in us-gov-west-1."
    )
    assert "\n" not in skipped["summary"]


def test_the_compact_body_is_an_artifact_for_the_fallback():
    config = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text("utf-8"))
    paths = config["integration_tests"]["artifacts"]["paths"]
    assert "slack_summary.txt" in paths
    # nightly_notification has no checkout, so the module that builds the body
    # reaches it only as an artifact, at the path it imports it from.
    assert config["nightly_notification"]["variables"]["GIT_STRATEGY"] == "none"
    assert "scripts/sdlc/slack_compact.py" in paths
    assert (
        'sys.path.insert(0, "scripts/sdlc")'
        in config["nightly_notification"]["script"][0]
    )
    assert (
        'pathlib.Path("slack_summary.txt")'
        in config["nightly_notification"]["script"][0]
    )
