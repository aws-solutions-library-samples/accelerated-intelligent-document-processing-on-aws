#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Rerun a GitHub Actions run whose jobs failed only on an ECR Public pull limit.

Amazon ECR Public lets an unauthenticated client transfer 500 GB a month to the
internet, counted per address. GitHub-hosted runners share addresses with every
other GitHub customer, so some of them have used it up, and a pull from one of
them is refused with ``toomanyrequests: Data limit exceeded`` (#2939). ECR Public
also refuses anonymous pulls from a busy shared address with ``toomanyrequests:
Rate exceeded`` (#3039). Either refusal belongs to the runner's address, not to the
change under test, so retrying on the same runner does not help (the runner's own
three pull attempts all fail), while a rerun, which gets a new runner and usually a
new address, passes.

``.github/workflows/rerun-registry-limited-jobs.yml`` runs this when a
"Developer Tests" run fails. It reads the logs of the attempt's failed jobs and
asks GitHub to rerun the failed jobs only when **every** failed job is one that
pulls from ECR Public (``JOBS_THAT_PULL_FROM_ECR_PUBLIC``) and its log carries
one of those messages (``REGISTRY_LIMIT_MARKERS``) as the refusal that ended it. A
run with any other failure is left alone, so a real failure is never rerun until it
happens to pass. The data-limit refusal is terminal, so it counts wherever the log
carries it. A rate refusal can be survived, because BuildKit retries a 429, so it
counts only as the error that ended the build (``FINAL_BUILD_ERROR``).
Runs already on their ``MAX_ATTEMPT``-th attempt are left alone too, which bounds
the reruns of a run that keeps landing on exhausted addresses.

It never executes code from the pull request: the workflow checks out the default
branch, and the job logs, which a pull request can write into, are only searched
for fixed strings.

Environment: ``GITHUB_TOKEN`` (``actions: write``), ``GITHUB_REPOSITORY``,
``RUN_ID`` and ``RUN_ATTEMPT``; ``GITHUB_API_URL`` defaults to
``https://api.github.com``. Exit status is 0 whether or not it reruns; it is
non-zero only when the API cannot be read or the rerun request is refused.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

#: The messages ECR Public returns when it refuses an anonymous pull from the
#: runner's address: the monthly data allowance used up, and the request rate
#: exceeded. Docker and BuildKit print them verbatim in the job log. Docker Hub's
#: pull limit ("You have reached your unauthenticated pull rate limit") is not one
#: of them. The smoke job's one Docker Hub pull is the BuildKit image, which the
#: BUILDKIT_IMAGE and IDP_REGISTRY_MIRRORS repository variables can move to a
#: mirror, so a refusal there is left for a person to fix in that configuration.
DATA_LIMIT_MARKER = "toomanyrequests: Data limit exceeded"
RATE_LIMIT_MARKER = "toomanyrequests: Rate exceeded"
REGISTRY_LIMIT_MARKERS = (DATA_LIMIT_MARKER, RATE_LIMIT_MARKER)

#: How BuildKit reports the error that ended a build, on one line, with a
#: registry's message on the next. The data-limit refusal is terminal, so it counts
#: wherever it appears. A rate refusal can be survived (BuildKit retries a 429),
#: even earlier in the same build, so it counts only when the last of these lines
#: names an ECR Public image and the refusal is the very next line: then the pull
#: is what ended the build, not a later step.
FINAL_BUILD_ERROR = "ERROR: failed to build: failed to solve: public.ecr.aws/"

#: The jobs that pull from ECR Public. A failed job outside this set is a real
#: failure whatever its log says, so a log that merely echoes the marker (a test
#: fixture, a CHANGELOG line) cannot get a run rerun.
JOBS_THAT_PULL_FROM_ECR_PUBLIC = frozenset({"Image Build Smoke"})

#: A run is rerun only from attempts before this one, so at most
#: ``MAX_ATTEMPT - 1`` reruns follow one push.
MAX_ATTEMPT = 3

#: The largest job log read, in bytes. A log is read whole up to this size;
#: Actions logs of this workflow's jobs are well under it.
MAX_LOG_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Job:
    id: int
    name: str
    conclusion: str | None


class ApiError(RuntimeError):
    """The GitHub API could not be read or refused a request."""


#: ``(method, url) -> (status, body)``. Injected by the tests.
Transport = Callable[[str, str], tuple[int, bytes]]


def http_transport(token: str) -> Transport:
    """A transport that authenticates to the API and follows redirects without it.

    A job's log is served as a redirect to a storage URL that is signed already, so
    the token goes in an unredirected header and is not sent to that host.
    """

    def call(method: str, url: str) -> tuple[int, bytes]:
        request = urllib.request.Request(url, method=method)
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310 - fixed https API URL
                return response.status, response.read(MAX_LOG_BYTES)
        except urllib.error.HTTPError as error:
            return error.code, error.read(4096)

    return call


def failed_jobs(
    transport: Transport, api: str, repo: str, run_id: int, attempt: int
) -> list[Job]:
    """Every job of the attempt that concluded ``failure``."""
    jobs: list[Job] = []
    page = 1
    while True:
        url = (
            f"{api}/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
            f"?per_page=100&page={page}"
        )
        status, body = transport("GET", url)
        if status != 200:
            raise ApiError(f"listing the jobs answered HTTP {status}: {body[:300]!r}")
        document = json.loads(body)
        batch = document.get("jobs") or []
        jobs += [
            Job(int(job["id"]), str(job.get("name", "")), job.get("conclusion"))
            for job in batch
        ]
        if len(jobs) >= int(document.get("total_count", 0)) or not batch:
            break
        page += 1
    return [job for job in jobs if job.conclusion == "failure"]


def log_shows_registry_limit(
    transport: Transport, api: str, repo: str, job: Job
) -> bool:
    """Whether the job's log carries one of ECR Public's address-limit refusals.

    A log that cannot be read counts as not showing it, so the run is not rerun.
    """
    status, body = transport("GET", f"{api}/repos/{repo}/actions/jobs/{job.id}/logs")
    if status != 200:
        print(f"  {job.name}: log not readable (HTTP {status}); not rerunning")
        return False
    if DATA_LIMIT_MARKER.encode() in body:
        return True
    final_error = body.rfind(b"ERROR: failed to build: ")
    if final_error < 0:
        return False
    lines = body[final_error:].split(b"\n", 2)
    return (
        lines[0].startswith(FINAL_BUILD_ERROR.encode())
        and len(lines) > 1
        and lines[1].rstrip().endswith(RATE_LIMIT_MARKER.encode())
    )


def decide(
    transport: Transport, api: str, repo: str, run_id: int, attempt: int
) -> tuple[bool, str]:
    """``(rerun?, why)`` for the attempt."""
    if attempt >= MAX_ATTEMPT:
        return False, f"attempt {attempt} is the last one this rerunner makes"
    failed = failed_jobs(transport, api, repo, run_id, attempt)
    if not failed:
        return False, "no job concluded as a failure"
    other = [
        job.name
        for job in failed
        if job.name not in JOBS_THAT_PULL_FROM_ECR_PUBLIC
        or not log_shows_registry_limit(transport, api, repo, job)
    ]
    if other:
        return False, (
            "these jobs failed without an ECR Public address limit, so the run is "
            f"left for a person: {', '.join(sorted(other))}"
        )
    names = ", ".join(sorted(job.name for job in failed))
    return True, f"every failed job was refused by an ECR Public address limit: {names}"


def rerun_failed_jobs(transport: Transport, api: str, repo: str, run_id: int) -> None:
    status, body = transport(
        "POST", f"{api}/repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs"
    )
    if status not in (201, 204):
        raise ApiError(f"the rerun request answered HTTP {status}: {body[:300]!r}")


def main(
    environ: dict[str, str] | None = None, transport: Transport | None = None
) -> int:
    env = dict(os.environ if environ is None else environ)
    try:
        repo = env["GITHUB_REPOSITORY"]
        run_id = int(env["RUN_ID"])
        attempt = int(env["RUN_ATTEMPT"])
    except (KeyError, ValueError) as error:
        print(f"GITHUB_REPOSITORY, RUN_ID and RUN_ATTEMPT are required: {error}")
        return 2
    api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if transport is None:
        token = env.get("GITHUB_TOKEN", "")
        if not token:
            print("GITHUB_TOKEN is required")
            return 2
        transport = http_transport(token)
    try:
        rerun, why = decide(transport, api, repo, run_id, attempt)
        print(f"run {run_id} attempt {attempt}: {why}")
        if rerun:
            rerun_failed_jobs(transport, api, repo, run_id)
            print(f"asked GitHub to rerun the failed jobs of run {run_id}")
    except ApiError as error:
        print(f"error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
