#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Ask the GovCloud testers, in Slack, to start the GovCloud test on this pipeline.

Why this exists
---------------
``govcloud_validation`` in ``.gitlab-ci.yml`` is a manual job that starts the
GovCloud child pipeline (``.gitlab/govcloud.yml``) as the person who presses it, and
only a person on the GovCloud access list can usefully press it: the GovCloud
runners refuse a project access token or a bot account before the repository is
cloned. So the GovCloud test cannot
be started automatically. What can be automated is telling the right people which
pipeline needs it, with a link to that exact pipeline, which is what this script
does. It runs in the ``govcloud_test_request`` job, on the standard runner, as soon
as the pipeline starts.

When it posts
-------------
* ``REQUEST_GOVCLOUD_TEST`` is ``true`` (an explicit request, for example a variable
  set on "Run pipeline"), or the merge request carries the ``govcloud-test`` label;
* otherwise only when ``./VERSION`` holds a final version (``x.y.z``). On ``develop``
  or a merge request to it that is the **release candidate**, which has to pass in
  GovCloud before it is tagged; on ``main`` (or a ``vX.Y.Z`` tag) it is the
  **release** itself, which ``make release`` has just merged and tagged. A ``.dev1``
  or release-candidate version stays quiet.

The three kinds of request differ in both ``status`` (:data:`STATUS_CANDIDATE`,
:data:`STATUS_RELEASE`, :data:`STATUS_REQUESTED`) and ``reason`` (``release
candidate v1.2.3``, ``release v1.2.3``, ``requested via ...``).

The job's ``rules:`` decide whether the job exists at all (only where
``govcloud_validation`` exists); this decides whether the job posts.

What it posts
-------------
A flat JSON object whose values are all strings, because a Slack Workflow Builder
webhook variable is a string. To ``GOVCLOUD_REQUEST_WEBHOOK_URL`` (the request
workflow) it sends the keys in :data:`REQUEST_KEYS`. When that variable is unset it
falls back to ``SLACK_WEBHOOK_URL``, the workflow ``govcloud_notification`` posts the
GovCloud *result* to, and sends that workflow's own four keys (``status``,
``commit``, ``job_url``, ``summary``) instead, so the existing workflow renders the
request without being edited; its ``status`` says plainly that this is a request and
not a result.

Neither webhook URL is ever printed, and nothing here can fail the pipeline: a
missing or refused webhook is one line in the job log and exit status 0.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

#: A final release version. ``0.7.1`` matches; ``0.7.2.dev1`` and ``0.7.2rc1`` do not.
FINAL_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

#: Any version shape this project writes: final, or with a ``.devN``, ``rcN``,
#: ``-rc.N``, ``aN`` or ``bN`` suffix. Anything else is posted as ``unknown``.
VERSION_SHAPE_RE = re.compile(r"^\d+\.\d+\.\d+(?:\.dev\d+|rc\d+|-rc\.\d+|a\d+|b\d+)?$")

#: The merge request label that asks for a GovCloud test on any version.
REQUEST_LABEL = "govcloud-test"

#: The webhook of the dedicated request workflow, and the result workflow it falls
#: back to. Both are masked CI/CD variables.
REQUEST_WEBHOOK_ENV = "GOVCLOUD_REQUEST_WEBHOOK_URL"
RESULT_WEBHOOK_ENV = "SLACK_WEBHOOK_URL"

#: The payload contract of the request workflow, in order.
REQUEST_KEYS = (
    "status",
    "version",
    "commit",
    "branch",
    "pipeline_url",
    "mr_url",
    "reason",
    "instructions",
)

#: A release tag, as ``make release`` writes it.
RELEASE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")

#: The ``status`` line, one per kind of request, so the channel can tell a release
#: candidate on ``develop`` from the release itself and from an ad hoc request.
STATUS = "GovCloud test needed"
STATUS_CANDIDATE = f"{STATUS}: release candidate"
STATUS_RELEASE = f"{STATUS}: release"
STATUS_REQUESTED = f"{STATUS}: requested"
#: The hand-run route, for when the child pipeline cannot run or complete (for
#: example when the person pressing the button is not on the GovCloud access list).
RUNNER_CAVEAT = (
    "If it cannot run, run make transform-deploy-test-govcloud "
    "REGION=us-gov-west-1 by hand from a host with Docker and GovCloud credentials "
    "instead, and post the result here"
)
INSTRUCTIONS = (
    "Click ▶ on govcloud_validation in this pipeline: it builds the images on a "
    "commercial runner, then deploys, tests and tears down in GovCloud, and the "
    f"result posts here when teardown finishes. {RUNNER_CAVEAT}"
)
TIMEOUT_SECONDS = 15


def read_version(path: Path) -> str:
    """The stripped contents of ``VERSION``, or ``""`` when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def merge_request_labels(env: Mapping[str, str]) -> list[str]:
    """``CI_MERGE_REQUEST_LABELS``, a comma-separated list, as label names."""
    raw = env.get("CI_MERGE_REQUEST_LABELS", "")
    return [label.strip() for label in raw.split(",") if label.strip()]


def is_release_pipeline(env: Mapping[str, str]) -> bool:
    """A pipeline for a released commit: ``main``, or a ``vX.Y.Z`` tag.

    ``make release`` merges ``develop`` into ``main`` and tags the merge, so the
    ``main`` push is the release. GitLab creates no tag pipeline here (no
    ``workflow: rules`` entry admits one), so the tag case is never reached in
    today's pipeline; it is answered the same way so that admitting tag pipelines
    later cannot turn a release into a "release candidate" post.
    """
    if RELEASE_TAG_RE.fullmatch(env.get("CI_COMMIT_TAG", "")):
        return True
    return env.get("CI_COMMIT_BRANCH", "") == "main"


def decide(env: Mapping[str, str], version: str) -> tuple[bool, str, str]:
    """Whether to post, the ``status`` line, and the reason for the post or log."""
    # An explicit request outranks the release/candidate reading on purpose: whoever
    # asked chose this pipeline, and the post says so whatever VERSION holds.
    if env.get("REQUEST_GOVCLOUD_TEST", "") == "true":
        return True, STATUS_REQUESTED, "requested via REQUEST_GOVCLOUD_TEST"
    if REQUEST_LABEL in merge_request_labels(env):
        return True, STATUS_REQUESTED, f"requested via {REQUEST_LABEL} label"
    if FINAL_VERSION_RE.fullmatch(version):
        if is_release_pipeline(env):
            return True, STATUS_RELEASE, f"release v{plain(version)}"
        return (
            True,
            STATUS_CANDIDATE,
            f"release candidate v{plain(version)}",
        )
    shown = version or "missing"
    return (
        False,
        "",
        f"VERSION {shown} is not a final version and no test was requested",
    )


def merge_request_url(env: Mapping[str, str]) -> str:
    """The merge request's URL on a merge request pipeline, otherwise ``""``."""
    iid = env.get("CI_MERGE_REQUEST_IID", "").strip()
    project = env.get("CI_MERGE_REQUEST_PROJECT_URL", "").strip().rstrip("/")
    if iid and project:
        return f"{project}/-/merge_requests/{iid}"
    return ""


#: Characters Slack reads as markup in a workflow message: ``<...>`` links and
#: mentions (``<!here>``, ``<@U123>``), ``&`` entities, a bare ``@`` mention, and
#: the ``|`` that gives a link its own text.
#: Zero-width and bidirectional controls go too, so text cannot be reordered.
_MARKUP_RE = re.compile(r"[<>&@|\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
#: ``://``, and a full stop unless it sits between two digits or ends a word.
_LINKABLE_RE = re.compile(r"://|\.(?=[^\s\d])|(?<=[^\d\s])\.(?=\S)")
PLAIN_LIMIT = 120


def plain(text: str) -> str:
    """``text`` as plain words: Slack markup removed, whitespace folded, truncated.

    Applied to the values a merge request's author controls in free text (its
    title and its branch name), so neither can mention a person or a channel, or
    show a link whose text differs from its target. A ``://`` and any full stop
    that could join a domain name go too, so Slack finds no bare URL or domain to
    link; a full stop between two digits (``1.2.3``) or before a space stays.
    ``VERSION`` is posted only when it has a version's shape
    (:data:`VERSION_SHAPE_RE`), and as ``unknown`` otherwise.
    """
    text = _LINKABLE_RE.sub(" ", _MARKUP_RE.sub(" ", text))
    folded = " ".join(text.split())
    if len(folded) > PLAIN_LIMIT:
        folded = folded[: PLAIN_LIMIT - 3].rstrip() + "..."
    return folded


def request_payload(
    env: Mapping[str, str], version: str, status: str, reason: str
) -> dict[str, str]:
    """The request workflow's payload: :data:`REQUEST_KEYS`, every value a string."""
    branch = plain(env.get("CI_COMMIT_REF_NAME", ""))
    title = plain(env.get("CI_MERGE_REQUEST_TITLE", ""))
    if title:
        reason = f"{reason} ({title})"
    return {
        "status": status,
        "version": version if VERSION_SHAPE_RE.fullmatch(version) else "unknown",
        "commit": env.get("CI_COMMIT_SHA", "")[:8],
        "branch": branch,
        "pipeline_url": env.get("CI_PIPELINE_URL", ""),
        "mr_url": merge_request_url(env),
        "reason": reason,
        "instructions": INSTRUCTIONS,
    }


def result_workflow_payload(request: Mapping[str, str]) -> dict[str, str]:
    """The same request in the result workflow's four keys, for the fallback."""
    lines = [
        f"{request['reason']}: version {request['version']} on {request['branch']}.",
    ]
    if request["mr_url"]:
        lines.append(f"Merge request: {request['mr_url']}")
    lines.append(f"{request['instructions']}.")
    return {
        "status": f"{request['status']} (a request, not a result)",
        "commit": request["commit"],
        "job_url": request["pipeline_url"],
        "summary": " ".join(lines),
    }


def choose_webhook(env: Mapping[str, str]) -> tuple[str, str]:
    """The webhook URL to use and the variable it came from; ``("", "")`` if none."""
    for name in (REQUEST_WEBHOOK_ENV, RESULT_WEBHOOK_ENV):
        url = env.get(name, "").strip()
        if url:
            return url, name
    return "", ""


# The webhook checks and the no-redirect post follow `edge_sweep_slack`'s
# (`usable_webhook`, `post_slack`), which in turn follow `ai_ux_test_stories`'.
# They are restated rather than imported because that module needs PyYAML and
# the repository's test modules, and this job runs on the bare Python image with
# nothing installed. `take_webhook` (which pops the URL out of the environment so
# a child process cannot inherit it) is not needed: this script starts none.


class _RedirectRefused(HTTPRedirectHandler):
    """A redirect answers the post as the error it is, and is never followed, so a
    redirect cannot move the request off the host the variable names."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_OPENER = build_opener(_RedirectRefused)
_WEBHOOK_CHARS = 2048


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


def post(url: str, payload: Mapping[str, str]) -> bool:
    """POST ``payload`` as JSON. Prints only an outcome, never the URL."""
    if not usable_webhook(url):
        print("The webhook is not a usable https URL; not posting")
        return False
    request = Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            status = response.status
    except HTTPError as error:
        with contextlib.suppress(Exception):
            error.close()
        print(f"GovCloud test request was not posted: Slack answered {error.code}")
        return False
    except Exception as error:  # noqa: BLE001 - a failed post never fails the job
        # The class name only: the text of a URL error can quote the URL.
        print(f"GovCloud test request was not posted ({type(error).__name__})")
        return False
    if 200 <= status < 300:
        return True
    print(f"GovCloud test request was not posted: Slack answered {status}")
    return False


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    version_file: Path = Path("VERSION"),
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the payload and the variable it would go to, and post nothing",
    )
    args = parser.parse_args(argv)
    env = os.environ if env is None else env

    version = read_version(version_file)
    should_post, status, reason = decide(env, version)
    if not should_post:
        print(f"No GovCloud test request: {reason}")
        return 0

    request = request_payload(env, version, status, reason)
    url, source = choose_webhook(env)
    payload = (
        request if source != RESULT_WEBHOOK_ENV else result_workflow_payload(request)
    )

    if args.dry_run:
        target = (
            source or f"nothing ({REQUEST_WEBHOOK_ENV} and {RESULT_WEBHOOK_ENV} unset)"
        )
        print(f"Dry run: would post to {target}:")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if not url:
        print(
            f"{REQUEST_WEBHOOK_ENV} and {RESULT_WEBHOOK_ENV} are not set; "
            f"GovCloud test request not posted ({reason})"
        )
        return 0

    if post(url, payload):
        print(f"GovCloud test request posted through {source} ({reason})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
