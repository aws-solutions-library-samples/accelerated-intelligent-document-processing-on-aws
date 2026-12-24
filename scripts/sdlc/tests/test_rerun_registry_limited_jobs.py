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


def test_a_similar_but_different_refusal_is_not_rerun():
    # ECR Public's per-second rate refusal, or Docker Hub's pull limit, is not the
    # monthly data limit this rerunner exists for.
    api = FakeApi(
        [job(1, "Image Build Smoke", "failure")],
        {1: b"toomanyrequests: Rate exceeded\n"},
    )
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
