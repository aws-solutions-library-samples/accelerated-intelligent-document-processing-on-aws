# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""scripts/sdlc/rerun_registry_limited_jobs.py reruns only a run ECR Public refused.

The rerunner holds a write token in a workflow that fork pull requests can
trigger, so what it must never do matters as much as what it does: rerun a run
with a real failure, rerun without bound, or send the token to the log storage
host. A stand-in transport plays the GitHub API.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "sdlc" / "rerun_registry_limited_jobs.py"
WORKFLOW = ROOT / ".github" / "workflows" / "rerun-registry-limited-jobs.yml"
DEVELOPER_TESTS = ROOT / ".github" / "workflows" / "developer-tests.yml"

spec = importlib.util.spec_from_file_location("rerun_registry_limited_jobs", SCRIPT)
assert spec and spec.loader
rerun = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = rerun
spec.loader.exec_module(rerun)

API = "https://api.example.test"
REPO = "owner/name"
REFUSAL = (
    b"#5 ERROR: failed to copy: httpReadSeeker: failed open: unexpected status\n"
    b"toomanyrequests: Data limit exceeded\n"
)


class FakeApi:
    """The jobs listing, the job logs and the rerun endpoint of one run attempt."""

    def __init__(self, jobs, logs, rerun_status=201, page_size=100):
        self.jobs = jobs
        self.logs = logs
        self.rerun_status = rerun_status
        self.page_size = page_size
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method, url):
        self.calls.append((method, url))
        if method == "POST" and url.endswith("/rerun-failed-jobs"):
            return self.rerun_status, b""
        if "/attempts/" in url:
            page = int(url.rsplit("page=", 1)[1])
            start = (page - 1) * self.page_size
            batch = self.jobs[start : start + self.page_size]
            body = {"total_count": len(self.jobs), "jobs": batch}
            return 200, json.dumps(body).encode()
        if url.endswith("/logs"):
            job_id = int(url.rsplit("/", 2)[1])
            if job_id not in self.logs:
                return 410, b"gone"
            return 200, self.logs[job_id]
        raise AssertionError(f"unexpected call {method} {url}")

    @property
    def reran(self):
        return any(method == "POST" for method, _ in self.calls)


def job(job_id, name, conclusion):
    return {"id": job_id, "name": name, "conclusion": conclusion}


def run(api, attempt=1):
    env = {"GITHUB_REPOSITORY": REPO, "RUN_ID": "42", "RUN_ATTEMPT": str(attempt)}
    env["GITHUB_API_URL"] = API
    return rerun.main(env, transport=api)


def test_reruns_when_every_failed_job_was_refused_by_the_data_limit():
    api = FakeApi(
        [
            job(1, "Image Build Smoke", "failure"),
            job(2, "Static Checks", "success"),
        ],
        {1: b"log...\n" + REFUSAL},
    )
    assert run(api) == 0
    assert (
        "POST",
        f"{API}/repos/{REPO}/actions/runs/42/rerun-failed-jobs",
    ) in api.calls


def test_a_job_that_does_not_pull_from_ecr_public_is_not_rerun_on_the_marker():
    # A log can echo the marker without a pull: a failing test printing its
    # fixture, a job that prints the CHANGELOG. Only the job that pulls counts.
    api = FakeApi(
        [job(1, "Image Build Smoke", "failure"), job(3, "Unit Tests", "failure")],
        {1: REFUSAL, 3: b"AssertionError: " + REFUSAL},
    )
    assert run(api) == 0
    assert not api.reran


def test_the_jobs_that_pull_are_jobs_developer_tests_runs():
    jobs = yaml.safe_load(DEVELOPER_TESTS.read_text())["jobs"]
    names = {spec.get("name", job_id) for job_id, spec in jobs.items()}
    assert rerun.JOBS_THAT_PULL_FROM_ECR_PUBLIC <= names


def test_a_run_with_any_other_failure_is_not_rerun():
    api = FakeApi(
        [job(1, "Image Build Smoke", "failure"), job(2, "Unit Tests", "failure")],
        {1: REFUSAL, 2: b"FAILED tests/test_x.py::test_y - AssertionError\n"},
    )
    assert run(api) == 0
    assert not api.reran


# Abridged from a real Image Build Smoke log refused this way (#3039).
RATE_REFUSAL = (
    b"#6 ERROR: failed to copy: httpReadSeeker: failed open: unexpected status "
    b"from GET request to https://public.ecr.aws/v2/awsguru/aws-lambda-adapter/"
    b"manifests/sha256:cd0a: 429 Too Many Requests\n"
    b"toomanyrequests: Rate exceeded\n"
)
FINAL_PULL_ERROR = (
    b"2026-12-24T16:39:06.2870181Z ERROR: failed to build: failed to solve: "
    b"public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1@sha256:46d6: failed to "
    b"resolve source metadata for public.ecr.aws/awsguru/aws-lambda-adapter\n"
    b"2026-12-24T16:39:06.2872323Z toomanyrequests: Rate exceeded\n"
)
BUILD_ERROR = (
    b"Traceback (most recent call last):\n"
    b"idp_image_build.tools.BuildError: building image chat-stream (docker buildx "
    b"build) failed (exit 1): ..\n"
)
RATE_REFUSAL_THAT_ENDED_THE_JOB = (
    BUILD_ERROR
    + RATE_REFUSAL
    + FINAL_PULL_ERROR
    + b"make: *** [images-smoke] Error 1\n"
)


def test_reruns_when_ecr_public_refused_the_pull_on_its_rate_limit():
    api = FakeApi(
        [job(1, "Image Build Smoke", "failure")],
        {1: RATE_REFUSAL_THAT_ENDED_THE_JOB},
    )
    assert run(api) == 0
    assert api.reran


@pytest.mark.parametrize(
    "log",
    [
        # A retried 429 the build survived, then the smoke job's own failure: an
        # intermittent real failure such as differing digests must stay red.
        RATE_REFUSAL + b"FAILED: images.json differs between the two builds\n",
        # A retried 429, then a build that failed for another reason.
        RATE_REFUSAL
        + b"idp_image_build.tools.BuildError: building image x (uv) failed (exit 1)"
        b": no matching distribution\n",
        # A rate refusal with no build failure after it.
        RATE_REFUSAL,
        # A 429 survived inside the build that then failed at a later step: the
        # refusal is inside the BuildError's output tail, but the final error
        # names the step, not the pull.
        BUILD_ERROR
        + RATE_REFUSAL
        + b'ERROR: failed to build: failed to solve: process "/bin/sh -c uv pip '
        b'install" did not complete successfully: exit code: 1\n',
        # Docker Hub's pull limit, which the mirror variables address instead.
        b"toomanyrequests: You have reached your unauthenticated pull rate limit\n",
        # An AWS API throttle, which is not a registry refusal of the runner.
        b"botocore.exceptions.ClientError: (ThrottlingException) Rate exceeded\n",
        b"Data limit exceeded in the test fixture\n",
    ],
)
def test_a_similar_but_different_refusal_is_not_rerun(log):
    api = FakeApi([job(1, "Image Build Smoke", "failure")], {1: log})
    assert run(api) == 0
    assert not api.reran


def test_an_unreadable_log_is_not_rerun():
    api = FakeApi([job(1, "Image Build Smoke", "failure")], {})
    assert run(api) == 0
    assert not api.reran


@pytest.mark.parametrize("conclusion", ["success", "cancelled", "skipped", None])
def test_nothing_is_rerun_without_a_failed_job(conclusion):
    api = FakeApi([job(1, "Image Build Smoke", conclusion)], {1: REFUSAL})
    assert run(api) == 0
    assert not api.reran


def test_the_last_attempt_is_not_rerun():
    api = FakeApi([job(1, "Image Build Smoke", "failure")], {1: REFUSAL})
    assert run(api, attempt=rerun.MAX_ATTEMPT) == 0
    assert not api.reran
    assert not api.calls  # it does not even read the jobs
    assert run(api, attempt=rerun.MAX_ATTEMPT - 1) == 0
    assert api.reran


def test_jobs_beyond_the_first_page_are_read():
    jobs = [job(i, f"job {i}", "success") for i in range(1, 6)]
    jobs.append(job(6, "Unit Tests", "failure"))
    jobs.append(job(7, "Image Build Smoke", "failure"))
    api = FakeApi(jobs, {6: b"AssertionError\n", 7: REFUSAL}, page_size=3)
    assert run(api) == 0
    assert not api.reran  # job 6, on page 2, is a real failure
    assert any("page=3" in url for _, url in api.calls)


def test_a_refused_rerun_request_fails_the_job():
    api = FakeApi([job(1, "Image Build Smoke", "failure")], {1: REFUSAL}, 403)
    assert run(api) == 1


def test_a_listing_error_fails_the_job():
    def broken(method, url):
        return 500, b"oops"

    assert run(broken) == 1


def test_the_token_is_not_forwarded_on_the_log_redirect(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["headers"] = dict(request.headers)
        seen["unredirected"] = dict(request.unredirected_hdrs)
        raise rerun.urllib.error.HTTPError(request.full_url, 404, "", {}, None)

    monkeypatch.setattr(rerun.urllib.request, "urlopen", fake_urlopen)
    transport = rerun.http_transport("secret-token")
    assert transport("GET", f"{API}/repos/{REPO}/actions/jobs/1/logs")[0] == 404
    # urllib copies `headers` onto a redirected request and drops
    # `unredirected_hdrs`, so the token must be in the second only.
    assert seen["unredirected"] == {"Authorization": "Bearer secret-token"}
    assert "Authorization" not in seen["headers"]


def test_the_workflow_runs_trusted_code_with_only_the_rerun_permission():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    triggers = workflow[True] if True in workflow else workflow["on"]
    assert set(triggers) == {"workflow_run"}
    developer_tests = yaml.safe_load(DEVELOPER_TESTS.read_text())["name"]
    assert triggers["workflow_run"]["workflows"] == [developer_tests]
    assert workflow["permissions"] == {}
    (only,) = workflow["jobs"].values()
    assert only["permissions"] == {"actions": "write", "contents": "read"}
    checkout = only["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    # No `ref:`: under workflow_run that checks out the default branch, never the
    # pull request's head.
    assert "ref" not in checkout["with"]
    assert checkout["with"]["persist-credentials"] is False


def test_the_dmn_job_pulls_no_container_image():
    jobs = yaml.safe_load(DEVELOPER_TESTS.read_text())["jobs"]
    dmn = jobs["dmn_engine_checks"]
    assert "container" not in dmn
    assert "services" not in dmn
    uses = [step.get("uses", "") for step in dmn["steps"]]
    assert any(u.startswith("actions/setup-java@") for u in uses)


PAYLOADS = Path(__file__).parent / "fixtures" / "workflow_run_payloads.json"


def evaluate_job_condition(condition: str, workflow_run: dict) -> bool:
    """Evaluate the job's ``if:`` against a ``workflow_run`` object.

    Only the one form the workflow uses is understood, a conjunction of
    ``github.event.workflow_run.<field> == '<value>'`` terms, so a change to the
    expression fails here until this evaluator is taught the new form, rather than
    being evaluated wrongly.
    """
    assert "||" not in condition and "!" not in condition, condition
    terms = [term.strip() for term in condition.split("&&")]
    prefix = "github.event.workflow_run."
    result = True
    for term in terms:
        left, sep, right = term.partition("==")
        left, right = left.strip(), right.strip()
        assert sep and left.startswith(prefix), f"unsupported if: term {term!r}"
        assert right.startswith("'") and right.endswith("'"), term
        field = left[len(prefix) :]
        assert field in workflow_run, f"workflow_run has no field {field!r}"
        result = result and workflow_run[field] == right[1:-1]
    return result


def test_the_job_condition_admits_exactly_the_failed_runs_of_real_payloads():
    # Captured from real "Developer Tests" runs: a failure, a success and a
    # cancellation. The run object of the REST API is the object the
    # workflow_run event carries as `workflow_run`.
    payloads = json.loads(PAYLOADS.read_text())
    assert {p["conclusion"] for p in payloads} == {"failure", "success", "cancelled"}
    developer_tests = yaml.safe_load(DEVELOPER_TESTS.read_text())["name"]
    (only,) = yaml.safe_load(WORKFLOW.read_text())["jobs"].values()
    for payload in payloads:
        assert payload["name"] == developer_tests
        assert payload["status"] == "completed"
        admitted = evaluate_job_condition(only["if"], payload)
        assert admitted is (payload["conclusion"] == "failure"), payload["id"]


def test_the_step_reads_fields_a_real_payload_carries():
    # A misspelt field renders as an empty string, which the script refuses, so
    # every run would fail with nothing rerun.
    payload = json.loads(PAYLOADS.read_text())[0]
    (only,) = yaml.safe_load(WORKFLOW.read_text())["jobs"].values()
    env = only["steps"][-1]["env"]
    prefix = "${{ github.event.workflow_run."
    for name in ("RUN_ID", "RUN_ATTEMPT"):
        value = env[name]
        assert value.startswith(prefix) and value.endswith(" }}"), value
        field = value[len(prefix) : -len(" }}")]
        assert isinstance(payload[field], int), (name, field)
