# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A scheduled nightly must reach Slack even when the deploy stage never runs.

The Slack post lives in `integration_tests`' `after_script`, so it can only
describe outcomes it is positioned to see. On 2026-10-14 the 20:03 scheduled run
failed in `package_tests` — Claude Sonnet 4 reached the end-of-life date AWS
published for it, so the LEGACY expiry alarm in
`scripts/tests/test_model_surface_consistency.py` fired with **no code change at
all**. GitLab skipped `deployment_validation` and `integration_tests`, the
`after_script` never ran, and the channel got nothing.

A silent nightly is indistinguishable from a nightly nobody scheduled, which is
the worst available shape for a notification whose entire purpose is that
somebody has to watch the run. It is also the same defect class as the
`✅ PASSED`-on-handoff bug: a notifier reporting the status of the thing it
happens to be attached to rather than the status of the run.

`nightly_notification` closes it, and these tests pin the four properties that
make it work. Each one, if broken, restores the silence rather than failing
loudly — which is why they are asserted here instead of being left to review.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
CI_CONFIG = REPO_ROOT / ".gitlab-ci.yml"
JOB = "nightly_notification"
POSTED_MARKER = "slack_posted.txt"


@pytest.fixture(scope="module")
def config():
    return yaml.safe_load(CI_CONFIG.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def job(config):
    assert JOB in config, (
        f"{JOB} is gone from .gitlab-ci.yml, so a nightly that fails before the "
        "deploy stage is silent again."
    )
    return config[JOB]


@pytest.fixture(scope="module")
def script(job):
    assert len(job["script"]) == 1
    return job["script"][0]


def test_the_notify_stage_runs_after_the_deploy_stage(config, job):
    stages = config["stages"]
    assert job["stage"] in stages
    assert stages.index(job["stage"]) > stages.index("integration_tests"), (
        "the notify stage must come AFTER integration_tests, or it cannot know "
        "whether that job posted."
    )


def test_it_runs_even_when_an_earlier_stage_failed(job):
    """`when: always` is the whole mechanism — without it this job is skipped too."""
    # The rules that ADMIT a scheduled pipeline; a `when: never` rule that rules
    # one schedule out (the load probe's) is not one of them.
    scheduled = [
        rule
        for rule in job["rules"]
        if "schedule" in str(rule.get("if", "")) and rule.get("when") != "never"
    ]
    assert scheduled, f"{JOB} no longer has a scheduled-pipeline rule"
    assert all(rule.get("when") == "always" for rule in scheduled), (
        "the scheduled rule must be `when: always`. On any other value GitLab "
        "skips this job when an upstream stage fails, which is precisely the "
        "case it exists to report."
    )


def test_it_is_confined_to_the_scheduled_run(job):
    assert job["rules"][-1] == {"when": "never"}, (
        "without a terminal `when: never` this would post on merge-request and "
        "push pipelines too."
    )


def test_it_cannot_redden_a_nightly(job):
    scheduled = [
        r
        for r in job["rules"]
        if "schedule" in str(r.get("if", "")) and r.get("when") != "never"
    ]
    assert scheduled and all(r.get("allow_failure") is True for r in scheduled), (
        "a notification problem must not be the thing that fails a nightly."
    )


def test_it_declares_no_needs(job):
    """`needs` on a skipped job skips the dependent job, restoring the silence."""
    assert "needs" not in job, (
        f"{JOB} must NOT declare `needs`. GitLab skips a job whose needed job was "
        "skipped, so a `needs: [integration_tests]` here would reproduce the exact "
        "defect this job removes. It relies on default artifact download from "
        "earlier stages instead, and keys on the artifacts being absent."
    )


def test_integration_tests_writes_the_marker_only_on_a_successful_post(config):
    after = "\n".join(config["integration_tests"]["after_script"])
    assert POSTED_MARKER in after, (
        "integration_tests no longer records that it posted, so the fallback "
        "cannot tell and will double-post every successful nightly."
    )
    # The marker must be written in the success branch of the curl, not
    # unconditionally: a failed post leaves the channel empty, and that is a
    # case the fallback should still cover.
    success_branch = after[after.index('"💬 Nightly result posted to Slack"') :]
    failure_branch = success_branch[success_branch.index("else") :]
    assert POSTED_MARKER in success_branch[: success_branch.index("else")], (
        f"{POSTED_MARKER} must be written where the post SUCCEEDED."
    )
    assert POSTED_MARKER not in failure_branch, (
        f"{POSTED_MARKER} is written even when the Slack post failed, so the "
        "fallback stays quiet and nothing reaches the channel."
    )


def test_the_marker_is_published_as_an_artifact(config):
    artifacts = config["integration_tests"]["artifacts"]
    assert POSTED_MARKER in artifacts["paths"], (
        f"{POSTED_MARKER} is not an artifact, so the notify job in a later stage "
        "cannot see it and will double-post."
    )
    assert artifacts.get("when") == "always", (
        "artifacts must upload on failure too, or the marker and the deployment "
        "summary are both unavailable to the fallback on the runs that matter."
    )


def test_the_fallback_stays_quiet_when_the_post_already_happened(script):
    assert f'pathlib.Path("{POSTED_MARKER}").is_file()' in script, (
        "the fallback does not check the marker, so every successful nightly gets "
        "two Slack messages."
    )


@pytest.mark.parametrize("deploy_job", ["deployment_validation", "integration_tests"])
def test_the_deploy_does_not_wait_for_the_fast_checks(config, deploy_job):
    """A red fast_checks job used to skip the deploy, so the run said nothing.

    On 2026-12-01 a CRITICAL advisory published that day failed dep_audit on the
    nightly Terraform run, and GitLab's stage ordering skipped the deploy: a
    night of integration coverage lost to a check independent of it.
    """
    assert config[deploy_job].get("needs") == [], (
        f"{deploy_job} must declare `needs: []`. Without it GitLab runs it only "
        "after every fast_checks job succeeds, so any red check skips the deploy."
    )


def test_it_posts_without_curl(script):
    """curl is absent from the job's image; integration_tests apt-installs it."""
    assert "urllib" in script
    assert not re.search(r"\bcurl\b", script), (
        "curl is NOT in python:3.13-bookworm and this job has no before_script to "
        "install it. A `curl: command not found` here restores the silence."
    )


def test_it_distinguishes_a_skipped_deploy_from_an_undelivered_result(script):
    """Two situations reach this job and they are not the same message."""
    assert "deployment_summary.txt" in script
    assert "NO DEPLOY RESULT" in script
    assert "RESULT NOT DELIVERED" in script
    assert "OTHER CHECKS FAILED" in script


def test_the_skipped_deploy_message_does_not_claim_a_test_result(script):
    assert "there is NO " in script and "integration test result" in script, (
        "the message for a pipeline that never deployed must say so explicitly — "
        "the failure mode being fixed is a reader assuming silence means fine."
    )


def test_the_payload_keys_match_the_slack_workflow_contract(script):
    """A Workflow Builder trigger takes a flat object with exactly these keys."""
    body = textwrap.dedent(
        re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", script, re.S).group(1)
    )
    for key in ("status", "commit", "job_url", "summary"):
        assert f'"{key}"' in body, (
            f"the Slack Workflow Builder trigger declares {key!r}; renaming it "
            "posts a blank variable rather than failing."
        )


def test_the_embedded_python_compiles(script):
    """A syntax error here is only discovered by a failing nightly."""
    body = textwrap.dedent(
        re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", script, re.S).group(1)
    )
    compile(body, "nightly_notification", "exec")


def test_the_heredoc_terminator_is_unindented(script):
    """`<<'PY'` (unlike `<<-`) needs the terminator at column 0 to terminate."""
    lines = script.split("\n")
    assert "PY" in lines, (
        "the heredoc terminator is indented after YAML's block-scalar dedent, so "
        "the shell never closes it and the job fails to parse at runtime."
    )


# ---------------------------------------------------------------------------
# The cause in the post. "Open the pipeline to see which job failed" made every
# reader leave Slack to learn something the job could have said: on 2026-10-28
# the scheduled run was red because a HIGH advisory had been published that day
# against the UI's GraphQL tooling, and the post named neither the job nor the
# advisory. These run the embedded functions against the log shapes those jobs
# actually emit.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def notifier(script):
    body = textwrap.dedent(
        re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", script, re.S).group(1)
    )
    namespace = {"__name__": "nightly_notification"}
    exec(compile(body, "nightly_notification", "exec"), namespace)  # noqa: S102  # nosec B102 - executes this repo's own shipped CI script under test
    return namespace


def _trace(*lines):
    """A GitLab job trace: timestamp prefixes, ANSI colour, runner sections."""
    stamped = [
        f"2026-10-29T00:10:0{i % 10}.000000Z 01O {line}" for i, line in enumerate(lines)
    ]
    return "\n".join(
        stamped
        + [
            # GitLab's real marker shape: the erase sequence after a \r.
            "2026-10-29T00:11:00.000000Z 00O section_end:1793244593:step_script\r\x1b[0K",
            "2026-10-29T00:11:00.000000Z 00O+\x1b[0K\x1b[36;1mUploading artifacts for failed job\x1b[0;m",
            "2026-10-29T00:11:01.000000Z 01O lines after the script must not be quoted",
            "2026-10-29T00:11:02.000000Z 00O \x1b[31;1mERROR: Job failed: exit code 1\x1b[0;m",
        ]
    )


def test_section_markers_survive_the_carriage_return(notifier):
    lines = notifier["clean_trace"](
        "2026-10-29T00:11:00.000000Z 00O section_start:1:step_script\r\x1b[0K\n"
        "2026-10-29T00:11:00.000000Z 01O real output\n"
        "2026-10-29T00:11:00.000000Z 00O section_end:2:step_script\r\x1b[0K"
    )
    assert lines == ["real output", "section_end:2:step_script"]


def test_main_runs_when_the_script_is_executed(script):
    """The functions are exec'd under another name here, so main() never runs.

    Without the guard and its call the job would exit 0 having posted nothing.
    """
    assert re.search(r'^\s*if __name__ == "__main__":\n\s+main\(\)\s*$', script, re.M)


def test_a_dep_audit_failure_quotes_the_gating_advisory_only(notifier):
    trace = _trace(
        "Fetching severity for 22 advisories...",
        "",
        "GATING — at or above HIGH (1)",
        "-" * 100,
        "  HIGH           npm:@graphql-tools/executor-legacy-ws@1.1.35",
        "    GHSA-434m-5hcj-pxf3  fixed in: 1.1.36",
        "",
        "ALLOWLISTED (triaged, not gating) (6)",
        "  HIGH           PyPI:strands-agents@1.14.0",
    )
    cause = notifier["failure_cause"](trace)
    assert "  HIGH           npm:@graphql-tools/executor-legacy-ws@1.1.35" in cause
    assert "    GHSA-434m-5hcj-pxf3  fixed in: 1.1.36" in cause
    assert not any("strands-agents" in line for line in cause), (
        "an allowlisted advisory is not why the job failed"
    )
    assert not any(set(line.strip()) <= {"-"} for line in cause)


def test_a_pytest_failure_quotes_the_failed_test_and_the_tally(notifier):
    trace = _trace(
        "\x1b[32mtests/unit/ocr/test_x.py ....\x1b[0m",
        "FAILED tests/unit/ocr/test_x.py::TestA::test_b - AssertionError: boom",
        "==== 1 failed, 16657 passed, 17 skipped in 196.70s (0:03:16) =====",
        "make: *** [Makefile:81: test-unit-cicd] Error 1",
    )
    cause = notifier["failure_cause"](trace)
    assert cause == [
        "FAILED tests/unit/ocr/test_x.py::TestA::test_b - AssertionError: boom",
        "==== 1 failed, 16657 passed, 17 skipped in 196.70s (0:03:16) =====",
        "make: *** [Makefile:81: test-unit-cicd] Error 1",
    ]


def test_an_unrecognised_failure_falls_back_to_the_script_tail(notifier):
    trace = _trace(*[f"step {n}" for n in range(30)], "something broke")
    cause = notifier["failure_cause"](trace)
    assert cause[-1] == "something broke"
    assert len(cause) == notifier["MAX_CAUSE_LINES"]
    assert not any("must not be quoted" in line for line in cause), (
        "the runner's after-script bookkeeping is not the job's failure"
    )


def test_allowed_failures_are_not_reported_as_the_cause(notifier):
    jobs = [
        {"name": "ai_mr_review", "status": "failed", "allow_failure": True},
        {"name": "dep_audit", "status": "failed", "allow_failure": False},
        {"name": "unit_tests", "status": "success", "allow_failure": False},
    ]
    assert [j["name"] for j in notifier["blocking_failures"](jobs)] == ["dep_audit"]
    # With only allowed failures there is no cause to name; the link is posted.
    assert notifier["blocking_failures"](jobs[:1]) == []


def test_many_failed_tests_do_not_push_out_the_tally(notifier):
    trace = _trace(
        *[f"FAILED tests/test_x.py::test_{n} - boom" for n in range(40)],
        "==== 40 failed, 10 passed in 3.00s =====",
        "make: *** [Makefile:81: test-unit-cicd] Error 1",
    )
    cause = notifier["failure_cause"](trace)
    assert len(cause) == notifier["MAX_CAUSE_LINES"]
    assert cause[-2:] == [
        "==== 40 failed, 10 passed in 3.00s =====",
        "make: *** [Makefile:81: test-unit-cicd] Error 1",
    ]
    assert cause[-3].startswith("… and ")


def test_describe_names_the_job_and_only_an_unusual_failure_reason(notifier):
    job = {"name": "unit_tests", "stage": "fast_checks", "web_url": "https://j/1"}
    plain = notifier["describe"]({**job, "failure_reason": "script_failure"}, ["x"])
    assert plain == "• unit_tests (fast_checks) failed: https://j/1\n  x"
    timed_out = notifier["describe"](
        {**job, "failure_reason": "job_execution_timeout"}, []
    )
    assert "job execution timeout" in timed_out


def test_a_failed_deploy_job_is_not_described_as_never_deploying(notifier):
    """integration_tests can die before writing deployment_summary.txt."""
    status, body = notifier["no_summary_message"](["integration_tests"], "cause")
    assert "BEFORE THE DEPLOY" not in status
    assert "NOTHING was" not in body
    assert "stack may have been" in body
    status, body = notifier["no_summary_message"](["dep_audit"], "cause")
    assert status == "❌ NO DEPLOY RESULT (dep_audit)"
    assert "NO integration test result" in body and body.endswith("cause")


def test_the_status_stays_short_when_a_whole_stage_is_red(notifier):
    names = [f"job_{n}" for n in range(7)]
    status, _ = notifier["no_summary_message"](names, "cause")
    assert status == "❌ NO DEPLOY RESULT (job_0, job_1, job_2 +4)"


@pytest.mark.parametrize("payload", ['{"message": "403 Forbidden"}', "42", "[1, 2]"])
def test_an_unexpected_api_answer_degrades_to_the_link(notifier, monkeypatch, payload):
    """Any error reading the cause must still leave a post to send."""
    monkeypatch.setenv("GITLAB_REVIEW_TOKEN", "t")
    monkeypatch.setenv("CI_PROJECT_ID", "1")
    monkeypatch.setenv("CI_PIPELINE_ID", "2")
    monkeypatch.setitem(notifier, "api_get", lambda path, token: payload)
    names, why = notifier["read_causes"]()
    assert names is None
    assert why


def test_the_cause_falls_back_to_the_link_without_a_token(notifier, monkeypatch):
    monkeypatch.delenv("GITLAB_REVIEW_TOKEN", raising=False)
    names, why = notifier["read_causes"]()
    assert names is None
    assert "GITLAB_REVIEW_TOKEN" in why


def test_a_failure_reason_never_carries_the_token(notifier, monkeypatch):
    """The reason reaches Slack, where GitLab's variable masking does not apply."""
    token = "glpat-secretvalue\n"
    monkeypatch.setenv("GITLAB_REVIEW_TOKEN", token)
    monkeypatch.setenv("CI_PROJECT_ID", "1")
    monkeypatch.setenv("CI_PIPELINE_ID", "2")
    monkeypatch.setenv("CI_API_V4_URL", "https://gitlab.invalid/api/v4")

    def refuse(request, timeout):
        # What http.client raises for a header value holding a newline.
        raise ValueError(f"Invalid header value {token!r}")

    monkeypatch.setattr(notifier["urllib"].request, "urlopen", refuse)
    names, why = notifier["read_causes"]()
    assert names is None
    assert "secretvalue" not in why
    assert "[token]" in why


def test_every_described_job_keeps_its_header_and_totals(notifier, monkeypatch):
    """Four verbose red jobs must each survive the body cap, not just the first."""
    monkeypatch.setenv("GITLAB_REVIEW_TOKEN", "t")
    monkeypatch.setenv("CI_PROJECT_ID", "1")
    monkeypatch.setenv("CI_PIPELINE_ID", "2")
    jobs = [
        {
            "id": n,
            "name": f"job_{n}",
            "stage": "fast_checks",
            "status": "failed",
            "allow_failure": False,
            "web_url": f"https://j/{n}",
        }
        for n in range(4)
    ]
    long = "x" * 190
    trace = _trace(
        *[f"FAILED tests/test_{n}.py::t - {long}" for n in range(30)],
        "==== 30 failed in 1.00s =====",
        "make: *** [Makefile:1: t] Error 1",
    )

    def fake_get(path, token):
        if path.endswith("/trace"):
            if "/jobs/2/" in path:
                raise OSError("gone")
            return trace
        return __import__("json").dumps(jobs)

    monkeypatch.setitem(notifier, "api_get", fake_get)
    names, causes = notifier["read_causes"]()
    assert names == ["job_0", "job_1", "job_2", "job_3"]
    _, body = notifier["no_summary_message"](names, causes)
    assert len(body) <= notifier["MAX_BODY"]
    for n in (0, 1, 3):
        assert f"• job_{n} (fast_checks) failed" in body
    assert body.count("make: *** [Makefile:1: t] Error 1") == 3
    assert "(log not readable: OSError)" in body, "one bad log must not cost the rest"


def test_a_lint_failure_quotes_why_not_only_which_target(notifier):
    """Every gate runs through make, so make's line alone names no cause."""
    trace = _trace(
        "All checks passed!",
        "Would reformat: scripts/sdlc/tests/test_x.py",
        "1 file would be reformatted, 1686 files already formatted",
        "make: *** [Makefile:209: lint-cicd] Error 1",
    )
    cause = notifier["failure_cause"](trace)
    assert "Would reformat: scripts/sdlc/tests/test_x.py" in cause
    assert cause[-1] == "make: *** [Makefile:209: lint-cicd] Error 1"


# ---------------------------------------------------------------------------
# main(): which of the three situations it is, read from the artifacts, and
# that a failure beside a reported deploy still reaches the channel.
# ---------------------------------------------------------------------------


def _run_main(notifier, monkeypatch, tmp_path, *, posted, summary, failed):
    """Run main() in tmp_path; return the decoded Slack payload, or None."""
    monkeypatch.chdir(tmp_path)
    if posted:
        (tmp_path / POSTED_MARKER).write_text("")
    if summary is not None:
        (tmp_path / "deployment_summary.txt").write_text(summary)
    calls = []

    def fake_read_causes(exclude=()):
        calls.append(exclude)
        names = [n for n in failed if n not in exclude] if failed is not None else None
        if names is None:
            return None, "GITLAB_REVIEW_TOKEN is not set"
        return names, "\n".join(f"• {n} failed: cause of {n}" for n in names)

    posts = []

    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(request, timeout):
        posts.append(__import__("json").loads(request.data))
        return _Response()

    monkeypatch.setitem(notifier, "read_causes", fake_read_causes)
    monkeypatch.setattr(notifier["urllib"].request, "urlopen", fake_urlopen)
    monkeypatch.setattr(
        notifier["sys"], "argv", ["x", "https://p", "abcdef123456", "https://hook"]
    )
    monkeypatch.setenv("CI_PIPELINE_SOURCE", "schedule")
    for var in (
        "IDP_RUN_PROBES",
        "IDP_TEST_REGION",
        "IDP_IAC",
        "IDP_RUN_TERRAFORM_MIGRATION",
        "IDP_RUN_TERRAFORM_UPGRADE",
        "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION",
        "IDP_RUN_CFN_UPGRADE",
    ):
        monkeypatch.delenv(var, raising=False)
    notifier["main"]()
    return posts[0] if posts else None, calls


def test_a_failure_beside_a_posted_deploy_is_still_posted(
    notifier, monkeypatch, tmp_path
):
    payload, calls = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=True,
        summary="all passed",
        failed=["dep_audit", "integration_tests"],
    )
    assert calls == [("integration_tests",)]
    assert payload["status"].endswith("❌ OTHER CHECKS FAILED (dep_audit)")
    assert "cause of dep_audit" in payload["summary"]
    assert "integration_tests" not in payload["summary"]


def test_a_posted_deploy_with_nothing_else_red_stays_quiet(
    notifier, monkeypatch, tmp_path
):
    payload, _ = _run_main(
        notifier, monkeypatch, tmp_path, posted=True, summary="all passed", failed=[]
    )
    assert payload is None


def test_an_unreadable_api_beside_a_posted_deploy_says_so(
    notifier, monkeypatch, tmp_path
):
    """The deploy's post must not stand as the run's verdict unchallenged."""
    payload, _ = _run_main(
        notifier, monkeypatch, tmp_path, posted=True, summary="ok", failed=None
    )
    assert payload["status"].endswith("⚠️ OTHER CHECKS NOT READ")
    assert "GITLAB_REVIEW_TOKEN is not set" in payload["summary"]


def test_no_summary_and_nothing_else_failed_does_not_claim_an_unread_api(notifier):
    status, body = notifier["no_summary_message"](
        [], "the API listed no failed blocking job"
    )
    assert status == "❌ NO DEPLOY RESULT"
    assert "could not be read" not in body
    assert body.endswith("No other job failed.")


def test_read_causes_leaves_out_the_excluded_job(notifier, monkeypatch):
    """The real filter, through the real API reader, not a stand-in."""
    monkeypatch.setenv("GITLAB_REVIEW_TOKEN", "t")
    monkeypatch.setenv("CI_PROJECT_ID", "1")
    monkeypatch.setenv("CI_PIPELINE_ID", "2")
    jobs = [
        {
            "id": 1,
            "name": "integration_tests",
            "stage": "integration_tests",
            "status": "failed",
            "allow_failure": False,
            "web_url": "https://j/1",
        },
        {
            "id": 2,
            "name": "dep_audit",
            "stage": "fast_checks",
            "status": "failed",
            "allow_failure": False,
            "web_url": "https://j/2",
        },
    ]

    def fake_get(path, token):
        if path.endswith("/trace"):
            return _trace("something broke")
        return __import__("json").dumps(jobs)

    monkeypatch.setitem(notifier, "api_get", fake_get)
    names, causes = notifier["read_causes"](exclude=("integration_tests",))
    assert names == ["dep_audit"]
    assert "• dep_audit (fast_checks) failed" in causes
    assert "integration_tests" not in causes
    # Nothing left once the only failure is excluded: read, and empty.
    jobs.pop()
    assert notifier["read_causes"](exclude=("integration_tests",)) == (
        [],
        "the API listed no failed blocking job",
    )


def test_an_undelivered_result_carries_the_other_failures_ahead_of_it(
    notifier, monkeypatch, tmp_path
):
    payload, _ = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary="S" * 5000,
        failed=["unit_tests"],
    )
    assert "RESULT NOT DELIVERED (unit_tests)" in payload["status"]
    # The summary is what the body cap trims, never the other failure.
    assert "cause of unit_tests" in payload["summary"]
    assert payload["summary"].index("cause of unit_tests") < payload["summary"].index(
        "SSS"
    )


def test_no_summary_reports_no_deploy_result(notifier, monkeypatch, tmp_path):
    payload, calls = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary=None,
        failed=["dep_audit"],
    )
    assert calls == [()]
    assert (
        payload["status"]
        == "☁️ NIGHTLY CLOUDFORMATION RUN · ❌ NO DEPLOY RESULT (dep_audit)"
    )
    assert "NO integration test result" in payload["summary"]


def test_an_undelivered_result_says_when_the_other_jobs_were_not_read(
    notifier, monkeypatch, tmp_path
):
    payload, _ = _run_main(
        notifier, monkeypatch, tmp_path, posted=False, summary="all passed", failed=None
    )
    assert "RESULT NOT DELIVERED" in payload["status"]
    assert "Other jobs not read" in payload["summary"]
    assert payload["summary"].endswith("all passed")


def test_an_undelivered_result_resends_the_compact_body_not_the_whole_summary(
    notifier, monkeypatch, tmp_path
):
    """integration_tests leaves the body it tried to post; that is what is re-sent."""
    (tmp_path / "slack_summary.txt").write_text("❌ Step 11: test-compare — boom\n")
    payload, _ = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary="CONSOLIDATED TEST SUMMARY\n" + "  ✅ a passing row\n" * 40,
        failed=[],
    )
    assert "RESULT NOT DELIVERED" in payload["status"]
    assert payload["summary"].endswith("❌ Step 11: test-compare — boom")
    assert "a passing row" not in payload["summary"]


def _without_slack_compact(monkeypatch):
    """Make `import slack_compact` see only what the job's workspace holds.

    conftest.py puts scripts/sdlc on sys.path for the whole session, which would
    let the import succeed where nightly_notification (no checkout) could not.
    """
    import sys

    monkeypatch.setattr(
        sys, "path", [p for p in sys.path if not p.rstrip("/").endswith("scripts/sdlc")]
    )
    # Evicted now, and again afterwards so a copy this test imported from its
    # own tmp_path does not outlive it; and a fresh finder cache, since the
    # relative "scripts/sdlc" entry the job inserts would otherwise reuse a
    # finder another test left behind.
    # (setitem records the original entry, present or not, for the undo.)
    monkeypatch.setitem(sys.modules, "slack_compact", None)
    del sys.modules["slack_compact"]
    monkeypatch.setattr(sys, "path_importer_cache", {})


UNDELIVERED_TABLE = (
    "=" * 72 + "\nCONSOLIDATED TEST SUMMARY\n" + "=" * 72 + "\n\n"
    "🧪 Primary suite (shared stack idp-x)\n"
    + "  ✅ Step 4: Blueprint mode\n"
    * 30
    + "  ❌ Step 12: API RBAC — API RBAC matrix: getDocument[Viewer]\n\n"
    "💥 OVERALL: FAIL\n" + "=" * 72 + "\n"
)


def test_an_undelivered_result_with_no_compact_body_builds_one(
    notifier, monkeypatch, tmp_path
):
    """integration_tests died before writing slack_summary.txt: the same short
    body is built here from the full summary, with the module integration_tests
    left as an artifact, never from the summary's first characters."""
    _without_slack_compact(monkeypatch)
    module = Path(__file__).resolve().parents[1] / "slack_compact.py"
    (tmp_path / "scripts" / "sdlc").mkdir(parents=True)
    (tmp_path / "scripts" / "sdlc" / "slack_compact.py").write_text(module.read_text())
    payload, _ = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary=UNDELIVERED_TABLE,
        failed=[],
    )
    assert payload["summary"].endswith(
        "Failed: Step 12 API RBAC — API RBAC matrix: getDocument[Viewer]\n"
        "Ran 31 steps (30 passed)"
    )
    assert "Blueprint mode" not in payload["summary"]
    assert "truncated" not in payload["summary"]


def test_without_the_module_an_undelivered_result_posts_the_summary(
    notifier, monkeypatch, tmp_path
):
    """No artifact to import: the summary itself goes out, capped, rather than
    nothing."""
    _without_slack_compact(monkeypatch)
    payload, _ = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary=UNDELIVERED_TABLE,
        failed=[],
    )
    assert "CONSOLIDATED TEST SUMMARY" in payload["summary"]
    assert len(payload["summary"]) <= notifier["MAX_BODY"] + 80


LONG_FAILED = (
    "FAILED tests/test_alarm.py::test_expiry - AssertionError: the model "
    + "reached its published end-of-life date with no replacement named " * 4
).rstrip()


def test_a_long_cause_line_is_cut_at_a_word(notifier, monkeypatch, tmp_path):
    """Beside a posted deploy, slack_compact.py is in the workspace as an artifact,
    and each cause line is cut with its shorten(), never mid-word."""
    _without_slack_compact(monkeypatch)
    module = Path(__file__).resolve().parents[1] / "slack_compact.py"
    (tmp_path / "scripts" / "sdlc").mkdir(parents=True)
    (tmp_path / "scripts" / "sdlc" / "slack_compact.py").write_text(module.read_text())
    monkeypatch.chdir(tmp_path)
    cause = notifier["failure_cause"](
        _trace(LONG_FAILED, "==== 1 failed in 3.00s =====")
    )
    line = cause[0]
    assert len(LONG_FAILED) > notifier["MAX_LINE"] >= len(line)
    assert line.endswith("…")
    kept = line[:-1]
    assert LONG_FAILED.startswith(kept)
    assert LONG_FAILED[len(kept)] == " ", f"cut mid-word: {line!r}"
    # A line that fits is passed through untouched, indentation and all.
    assert notifier["cut_line"]("  GATING  x") == "  GATING  x"


def test_a_job_over_its_share_is_cut_at_a_word(notifier, monkeypatch, tmp_path):
    """describe() fits a job into its share of the body by cutting its first cause
    line at a word, keeping the header and the totals whole."""
    _without_slack_compact(monkeypatch)
    module = Path(__file__).resolve().parents[1] / "slack_compact.py"
    (tmp_path / "scripts" / "sdlc").mkdir(parents=True)
    (tmp_path / "scripts" / "sdlc" / "slack_compact.py").write_text(module.read_text())
    monkeypatch.chdir(tmp_path)
    job = {"name": "unit_tests", "stage": "fast_checks", "web_url": "https://j/1"}
    tally = "==== 1 failed in 3.00s ====="
    cause = notifier["failure_cause"](_trace(LONG_FAILED, tally))
    budget = 200
    text = notifier["describe"](job, cause, budget)
    assert len(text) <= budget
    header, first, last = text.split("\n")
    assert header.startswith("• unit_tests (fast_checks) failed")
    assert last == f"  {tally}"
    assert first.startswith("  FAILED ") and first.endswith("…")
    kept = first[2:-1]
    assert LONG_FAILED.startswith(kept)
    assert LONG_FAILED[len(kept)] == " ", f"cut mid-word: {first!r}"


def test_a_long_tally_beside_a_long_header_stays_listed(
    notifier, monkeypatch, tmp_path
):
    """When the header and the totals alone fill a job's share, every line is cut
    at a word to an equal share rather than the totals being sliced off."""
    _without_slack_compact(monkeypatch)
    module = Path(__file__).resolve().parents[1] / "slack_compact.py"
    (tmp_path / "scripts" / "sdlc").mkdir(parents=True)
    (tmp_path / "scripts" / "sdlc" / "slack_compact.py").write_text(module.read_text())
    monkeypatch.chdir(tmp_path)
    job = {
        "name": "package_tests",
        "stage": "fast_checks",
        "web_url": "https://gitlab.example/group/project/-/jobs/" + "9" * 60,
    }
    tally = "make: *** [Makefile:1234: " + "test-target " * 15 + "] Error 1"
    cause = notifier["failure_cause"](_trace(LONG_FAILED, tally))
    budget = 275
    text = notifier["describe"](job, cause, budget)
    assert len(text) <= budget
    header, first, last = text.split("\n")
    assert header.startswith("• package_tests (fast_checks) failed")
    assert last.startswith("  make: *** [Makefile:1234:")
    for line, whole in ((first, LONG_FAILED), (last, cause[-1])):
        kept = line[2:].removesuffix("…")
        assert whole.startswith(kept)
        assert len(kept) == len(whole) or whole[len(kept)] == " ", line


def test_without_the_module_a_long_cause_line_still_fits(
    notifier, monkeypatch, tmp_path
):
    _without_slack_compact(monkeypatch)
    monkeypatch.chdir(tmp_path)
    line = notifier["cut_line"](LONG_FAILED)
    assert len(line) == notifier["MAX_LINE"] and line.endswith("…")


def test_long_other_failures_give_way_to_the_compact_body(
    notifier, monkeypatch, tmp_path
):
    """The compact body ends with the teardown and the evidence; those survive."""
    compact = "\n".join(
        [*(f"❌ Step {n}: " + "x" * 100 for n in range(5)), "📦 Evidence: s3://e/x"]
    )
    (tmp_path / "slack_summary.txt").write_text(compact + "\n")
    payload, _ = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary="full summary",
        failed=[f"job_{n}" + "y" * 300 for n in range(4)],
    )
    assert "y" * 300 + " failed: cause" not in payload["summary"], "causes gave way"
    assert payload["summary"].endswith(compact)
    assert "Also failed (" in payload["summary"]


def test_a_compact_body_at_its_own_bound_is_never_cut(notifier, monkeypatch, tmp_path):
    """slack_compact may emit up to its own cap; the fallback must not re-cut it."""
    compact = "\n".join(
        [*(f"❌ Step {n}: " + "x" * 150 for n in range(9)), "📦 Evidence: s3://e/x"]
    )
    assert len(compact) > notifier["MAX_BODY"] - 100
    (tmp_path / "slack_summary.txt").write_text(compact + "\n")
    payload, _ = _run_main(
        notifier,
        monkeypatch,
        tmp_path,
        posted=False,
        summary="full summary",
        failed=["dep_audit", "unit_tests"],
    )
    assert payload["summary"].endswith(compact)
    assert "Also failed (dep_audit, unit_tests); see their logs." in payload["summary"]
    assert "truncated" not in payload["summary"]
