# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The scheduled integration run's Slack post carries only what a reader acts on.

``integration_tests``' after_script used to post the first 2000 characters of
``deployment_summary.txt``: every passing row of the consolidated table, the
run label a second time and the model's whole narrative, cut wherever the
limit fell. ``slack_compact`` reduces the same file to the failed rows with
their reason, the root cause, one count of the rest, the teardown and the
evidence address. What is pinned here:

- a pass lists no row, only the count and the teardown;
- a failure lists each failed or warned row, the one-line root cause and the
  evidence address, and the passes still only as a count;
- the teardown is always said, including a retained or unreached one, and the
  manual-destroy and kept-stack notes survive;
- a weekly driver's free-text summary keeps its findings and leftovers, counts
  its passed phases and drops its URLs;
- the after_script itself posts the compact body, names the stack and the
  duration on the status line, leaves the body for nightly_notification, and
  still posts when the module cannot be imported.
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


def test_a_pass_lists_no_row_only_the_count_and_the_teardown(cbd):
    compact = slack_compact.compact_summary(nightly_summary(cbd, failed=False))
    passed = len(cbd.ALL_TEST_STEPS) - 1 + 4 + len(cbd.STARTUP_SWEEPS) + 1
    assert compact.lines == [
        f"✅ {passed} passed · ⏭️ 1 skipped",
        "🧹 Teardown verified: nothing left behind",
    ]
    assert compact.stack == STACK


def test_a_failure_leads_with_the_row_its_cause_and_the_evidence(cbd):
    compact = slack_compact.compact_summary(nightly_summary(cbd, failed=True))
    lines = compact.lines
    assert lines[0] == (
        "❌ Step 11: test-compare — Timeout waiting for test run run-1 after 300s"
    )
    assert lines[1] == "Cause: Step 11 test-compare timed out after 300s"
    assert re.fullmatch(r"✅ \d+ passed · ⏭️ 1 skipped · ❌ 1 failed", lines[2])
    assert lines[3] == "🧹 Teardown verified: nothing left behind"
    assert lines[4] == f"📦 Evidence: {EVIDENCE}"
    assert len(lines) == 5, "nothing else: no passing row, no fix bullets"
    assert "Fix Guidance" not in compact.text and "✓" not in compact.text


def test_a_failed_probe_and_a_warned_sweep_are_each_one_line(cbd):
    sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    warned = next(s for s in cbd.STARTUP_SWEEPS if not s.fails_run)
    sweeps[warned.func] = ["could not list blueprints: AccessDenied"]
    probes = [
        {"probe": "zapdast", "success": True},
        {"probe": "waf", "success": False, "error": "WAF did not block the probe"},
    ]
    text = nightly_summary(cbd, failed=False, probes=probes, sweeps=sweeps)
    lines = slack_compact.compact_summary(text).lines
    assert f"⚠️ {warned.label} — could not list blueprints: AccessDenied" in lines
    assert "❌ waf — WAF did not block the probe" in lines


@pytest.mark.parametrize(
    ("teardown", "said"),
    [
        (
            {"findings": ["idp-ci-0101-iam still standing"]},
            "❌ Teardown: idp-ci-0101-iam still standing",
        ),
        ({"retained": True}, "⏭️ Teardown: Retained for inspection"),
    ],
    ids=["finding", "retained"],
)
def test_the_teardown_is_always_said(cbd, teardown, said):
    lines = slack_compact.compact_summary(
        nightly_summary(cbd, failed=False, teardown=teardown)
    ).lines
    assert any(line.startswith(said) for line in lines), lines


def test_an_unreached_teardown_asks_for_a_leftover_check(cbd):
    primary = {"stack_name": STACK, "success": False, "error": "deploy failed"}
    table = cbd.build_consolidated_summary(STACK, primary, [], True, {})
    lines = slack_compact.compact_summary(table).lines
    assert "⚪ Teardown: Not reached; check for leftovers" in lines
    assert "❌ Deployment/health check — deploy failed" in lines
    assert not any("None run" in line for line in lines), (
        "no probes on a nightly is normal, not a problem to list"
    )


def test_manual_destroy_and_kept_stack_notes_survive(cbd):
    text = nightly_summary(cbd, failed=False).replace(
        PASS_NARRATIVE,
        "⚠️ TERRAFORM DEPLOYMENTS NEEDING A MANUAL DESTROY\n"
        + "\n".join(f"• idp-tf-{n}: destroy failed" for n in range(5))
        + "\n\n"
        + PASS_NARRATIVE,
    )
    lines = slack_compact.compact_summary(text).lines
    at = lines.index("⚠️ TERRAFORM DEPLOYMENTS NEEDING A MANUAL DESTROY")
    assert lines[at + 1 : at + 5] == [
        "• idp-tf-0: destroy failed",
        "• idp-tf-1: destroy failed",
        "• idp-tf-2: destroy failed",
        "• +2 more",
    ]


def test_the_run_label_and_the_interim_marker_are_not_repeated(cbd):
    text = (
        "⏳ INTERIM SUMMARY (primary suite done; deployment-variant probes may "
        "still be running — final summary overwrites this)\n\n"
        "🌍 WEEKLY REGION RUN · eu-central-1 — the primary suite ran in "
        "eu-central-1. This is not the nightly result.\n\n"
        + nightly_summary(cbd, failed=False)
    )
    compact = slack_compact.compact_summary(text)
    assert compact.lines[0] == (
        "⏳ Interim: deployment-variant probes may still be running"
    )
    assert "WEEKLY REGION RUN" not in compact.text


def test_the_failure_agent_report_gives_its_first_sentence_and_kind(cbd):
    report = (
        "ROOT CAUSE\n  Step 11 timed out because Step 7 held the test set. The "
        "budget predates the parallel suite.\n\nEVIDENCE\n  • log 03:12:01\n\n"
        "PRODUCT REGRESSION OR CI/HARNESS ISSUE\n  CI/harness: a stale timeout\n\n"
        "RECOMMENDED FIX\n  • raise it\n\nCONFIDENCE\n  high"
    )
    text = nightly_summary(cbd, failed=True).replace(FAILED_NARRATIVE, report)
    lines = slack_compact.compact_summary(text).lines
    assert "Cause: Step 11 timed out because Step 7 held the test set." in lines
    assert "Kind: CI/harness: a stale timeout" in lines
    assert not any("raise it" in line for line in lines)


def test_a_probe_failure_cause_names_its_probe(cbd):
    probe = (
        "--- Deployment-variant probe: waf (Step 4b) ---\n🚀 DEPLOYMENT RESULT\n\n"
        "📋 Status: idp-ci-0101-waf FAILED - WebACL association was refused\n"
    )
    text = nightly_summary(cbd, failed=True) + "\n\n" + probe
    lines = slack_compact.compact_summary(text).lines
    assert "Cause (waf): WebACL association was refused" in lines


def test_a_weekly_driver_summary_keeps_findings_and_leftovers(cbd):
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
                    {"phase": f"phase-{n}", "status": "passed", "seconds": 60}
                    for n in range(6)
                ]
                + [
                    {
                        "phase": "verify-documents",
                        "status": "failed",
                        "seconds": 30,
                        "detail": "2 of 5 missing",
                    }
                ],
            }
        )
    )
    compact = slack_compact.compact_summary(text)
    assert compact.stack == "idp-mig-new"
    text = compact.text
    assert "- 2 documents were lost in the migration" in text
    assert "Leftovers after teardown (standing or unlistable): 1" in text
    assert "❌ verify-documents - 2 of 5 missing (failed)" in text
    assert "✅ 6 phases passed" in text
    assert "s3://" not in text and "MIGRATION RUN" not in text


def test_many_failed_rows_never_push_out_the_cause_teardown_or_evidence(cbd):
    """A deadline overrun fails every in-flight step at once, each with a long
    reason; that is the night the teardown and the evidence matter most."""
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
        "teardown": {"findings": ["idp-ci-0101-iam still standing"]},
    }
    sweeps = {sweep.func: [] for sweep in cbd.STARTUP_SWEEPS}
    table = cbd.build_consolidated_summary(STACK, primary, [], True, sweeps)
    body = slack_compact.compact_summary(
        f"{table}\n\n{FAILED_NARRATIVE}\n\n📦 Evidence bundle: {EVIDENCE}"
    ).text
    lines = body.splitlines()
    assert len(body) <= slack_compact.MAX_CHARS
    assert lines[0].startswith("❌ Step 0: step 0")
    assert any(
        re.fullmatch(r"… and \d+ more in the full summary \(job artifacts\)", x)
        for x in lines
    )
    assert "Cause: Step 11 test-compare timed out after 300s" in lines
    assert "❌ Teardown: idp-ci-0101-iam still standing" in lines
    assert lines[-1] == f"📦 Evidence: {EVIDENCE}"


def test_a_long_foot_is_shortened_but_keeps_the_teardown_and_evidence(cbd):
    """Many teardown findings, many kept stacks and many failed rows at once."""
    rows = {
        f"Step {n}: step {n}": {"status": "failed", "error": "x" * 150}
        for n in range(10)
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
        f"• idp-old-{n}-iam: main stack DELETE_FAILED, destroy by hand " + "z" * 80
        for n in range(5)
    )
    body = slack_compact.compact_summary(
        f"{table}\n\n{kept}\n\n{FAILED_NARRATIVE}\n\n📦 Evidence bundle: {EVIDENCE}"
    ).text
    lines = body.splitlines()
    assert len(body) <= slack_compact.MAX_CHARS
    assert len(lines) <= slack_compact.MAX_LINES + 1
    assert any(line.startswith("❌ Teardown: policy idp-ci-0101-0") for line in lines)
    assert any(line.startswith("Cause: Step 11") for line in lines)
    assert lines[-1] == f"📦 Evidence: {EVIDENCE}"


def test_a_ux_review_stack_row_says_it_is_advisory_and_is_not_counted(cbd):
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
    compact = slack_compact.compact_summary(table)
    ux = [line for line in compact.lines if "UX review stack" in line]
    assert len(ux) == 1 and "(advisory)" in ux[0], compact.lines
    passed = 1 + len(cbd.STARTUP_SWEEPS) + 1
    assert compact.tally == f"✅ {passed} passed"


def test_a_summary_rebuilt_from_the_log_does_not_lead_with_its_marker(cbd):
    assert slack_compact.LOG_MARKER == cbd.DEPLOYMENT_SUMMARY_LOG_MARKER
    body = slack_compact.compact_summary(
        f"{cbd.DEPLOYMENT_SUMMARY_LOG_MARKER}\n{FAILED_NARRATIVE}"
    ).text
    assert cbd.DEPLOYMENT_SUMMARY_LOG_MARKER not in body
    assert body.splitlines()[0] == "Cause: Step 11 test-compare timed out after 300s"


def test_the_body_is_bounded_and_says_what_it_left_out():
    text = "\n".join(f"line {n} " + "x" * 100 for n in range(40))
    body = slack_compact.compact_summary(text).text
    assert len(body) <= slack_compact.MAX_CHARS
    assert len(body.splitlines()) <= slack_compact.MAX_LINES + 1
    assert body.splitlines()[-1].startswith("… ")
    assert body.splitlines()[-1].endswith("more in the full summary (job artifacts)")


@pytest.mark.parametrize(
    ("started", "said"),
    [
        ("2026-12-26T01:00:00Z", "1h 52m"),
        ("2026-12-26T02:38:30Z", "14m"),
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


def test_the_post_sends_the_compact_body_with_a_one_line_header(cbd, tmp_path):
    payload, left = _post(tmp_path, nightly_summary(cbd, failed=True))
    assert set(payload) == {"status", "commit", "job_url", "summary"}
    assert re.fullmatch(
        rf"☁️ NIGHTLY CLOUDFORMATION RUN · ❌ FAILED · {STACK} · \d+h \d\dm",
        payload["status"],
    ), payload["status"]
    assert payload["summary"].startswith("❌ Step 11: test-compare")
    assert payload["summary"].endswith(
        "Triage: bisect the merges since the last green run."
    )
    assert "\n\n" not in payload["summary"], "no blank-line padding"
    assert "CONSOLIDATED TEST SUMMARY" not in payload["summary"]
    assert left.strip() == payload["summary"], (
        "nightly_notification re-sends this file when the post fails"
    )


def test_a_handoff_note_leads_the_body(cbd, tmp_path):
    payload, _ = _post(
        tmp_path, nightly_summary(cbd, failed=False), status="success", handoff=True
    )
    assert "UNVERIFIED" in payload["status"]
    assert payload["summary"].startswith("handed off\n"), "the marker's own words lead"


def test_the_post_still_goes_out_when_the_module_cannot_be_imported(cbd, tmp_path):
    summary = nightly_summary(cbd, failed=True)
    payload, _ = _post(tmp_path, summary, module=False)
    assert payload["status"] == "☁️ NIGHTLY CLOUDFORMATION RUN · ❌ FAILED"
    assert payload["summary"].startswith(summary[:1500])


def test_a_summary_with_nothing_to_compact_is_posted_as_it_is(cbd, tmp_path):
    # When the S3 summary cannot be fetched, the after_script rebuilds
    # deployment_summary.txt from the job log, starting at the Bedrock marker.
    # The consolidated table is printed before that marker, so a passing run's
    # rebuilt file is the narrative alone, from which the compactor keeps
    # nothing. A summary did exist, so the post must not say none was produced.
    rebuilt = f"{cbd.DEPLOYMENT_SUMMARY_LOG_MARKER}\n{PASS_NARRATIVE}"
    assert slack_compact.compact_summary(rebuilt).text == ""
    payload, left = _post(tmp_path, rebuilt, status="success")
    assert "no deployment summary was produced" not in payload["summary"]
    assert payload["summary"] == rebuilt.strip()[:1500]
    assert left.strip() == payload["summary"]


def test_an_empty_summary_says_none_was_produced(tmp_path):
    payload, _ = _post(tmp_path, "", status="success")
    assert payload["summary"] == (
        "(no deployment summary was produced — see the job log)"
    )


def _govcloud(tmp_path, statuses, *, teardown_result=True):
    """Run govcloud_notification's script; return the payload it posted."""
    import http.server
    import threading

    config = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text("utf-8"))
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
    subprocess.run(
        [sys.executable, "-S", str(script)], cwd=tmp_path, env=env, capture_output=True
    )
    thread.join(10)
    server.server_close()
    (payload,) = posted
    return payload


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
    assert skipped["summary"] == "❌ teardown skipped."


def test_the_compact_body_is_an_artifact_for_the_fallback():
    config = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text("utf-8"))
    assert "slack_summary.txt" in config["integration_tests"]["artifacts"]["paths"]
    assert (
        'pathlib.Path("slack_summary.txt")'
        in config["nightly_notification"]["script"][0]
    )
