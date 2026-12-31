#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Decide whether this pipeline wants a GovCloud test, and ask the testers in Slack.

Why this exists
---------------
The GovCloud deploy test runs in the GovCloud runners as the person who starts it,
and only a person on the GovCloud access list can start it: the GovCloud runners
refuse a project access token or a bot account before the repository is cloned. So
the GovCloud part is a manual button, ``govcloud_validation`` in the GovCloud child
pipeline (``.gitlab/govcloud.yml``), and **no automation may press it**: not this
script, not a CI job, not a script calling the GitLab API. What is automated is
everything before the button. When a test is requested, ``govcloud_prepare`` in
``.gitlab-ci.yml`` starts that child pipeline automatically; it builds the images on
a commercial runner, and only after the build has succeeded does this script tell
the right people which pipeline holds the button, with a link to it.

It runs twice in the child pipeline, on the standard runner:

* ``--check``, in ``govcloud_test_check``, before the image build. It exits 0 when a
  test is requested and 1 when it is not, so a pipeline whose ``VERSION`` change is
  not a final version builds nothing and offers no button.
* with no option, in ``govcloud_test_request``, after the image build succeeded. It
  posts the request.

When a test is requested
------------------------
The parent's ``govcloud_prepare`` rules decide that the child pipeline exists at all,
and say why in ``GOVCLOUD_TEST_REASON``, one value per kind of rule:

* ``explicit``: ``REQUEST_GOVCLOUD_TEST`` was ``true`` (for example a variable set on
  "Run pipeline");
* ``label``: the merge request carries the ``govcloud-test`` label;
* ``candidate``: a push to ``develop``, or a merge request to it, changed
  ``VERSION``. Requested only when ``./VERSION`` holds a final version (``x.y.z``):
  that is the **release candidate**, which has to pass in GovCloud before it is
  tagged. A ``.dev1`` or release-candidate version is not a request;
* ``release``: the ``main`` push that ``make release`` makes changed ``VERSION``.
  Requested on a final version, as the **release** itself.

The three kinds of request differ in both ``status`` (:data:`STATUS_CANDIDATE`,
:data:`STATUS_RELEASE`, :data:`STATUS_REQUESTED`) and ``reason`` (``release
candidate v1.2.3``, ``release v1.2.3``, ``requested via ...``).

What it posts
-------------
A flat JSON object whose values are all strings, because a Slack Workflow Builder
webhook variable is a string. To ``GOVCLOUD_REQUEST_WEBHOOK_URL`` (the request
workflow) it sends the keys in :data:`REQUEST_KEYS`. When that variable is unset it
falls back to ``SLACK_WEBHOOK_URL``, the workflow ``govcloud_notification`` posts the
GovCloud *result* to, and sends that workflow's own four keys (``status``,
``commit``, ``job_url``, ``summary``) instead, so the existing workflow renders the
request without being edited; its ``status`` says plainly that this is a request and
not a result. ``pipeline_url`` is this child pipeline's URL, the one pipeline that
holds the button, and ``instructions`` names the button.

Neither webhook URL is ever printed, and nothing in the posting run can fail the
pipeline: a missing or refused webhook is one line in the job log and exit status 0.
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

#: The variable the parent's ``govcloud_prepare`` rules set, and its values.
REASON_ENV = "GOVCLOUD_TEST_REASON"
REASON_EXPLICIT = "explicit"
REASON_LABEL = "label"
REASON_CANDIDATE = "candidate"
REASON_RELEASE = "release"

#: The merge request context the parent passes down. A child pipeline is not a
#: merge request pipeline, so it has no ``CI_MERGE_REQUEST_*`` variables of its own.
PARENT_MR_IID_ENV = "GOVCLOUD_PARENT_MR_IID"
PARENT_MR_PROJECT_URL_ENV = "GOVCLOUD_PARENT_MR_PROJECT_URL"

#: The manual job in the child pipeline that a GovCloud tester presses. Only a
#: person presses it; no automation does.
BUTTON_JOB = "govcloud_validation"

#: How long the image build's artifact is kept (``expire_in`` on
#: ``govcloud_build_images``); the button needs it, so it must be pressed sooner.
ARTIFACT_DAYS = 7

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
    "The images for this commit are built. Click ▶ on "
    f"{BUTTON_JOB} in this pipeline: it deploys, tests and tears down in GovCloud "
    "as you, and the result posts here when teardown finishes. Only a person on "
    "the GovCloud access list can start it; no automation presses it. Press it "
    f"within {ARTIFACT_DAYS} days, before the built images expire; after that, run "
    "a new pipeline with REQUEST_GOVCLOUD_TEST=true. "
    f"{RUNNER_CAVEAT}"
)
TIMEOUT_SECONDS = 15

#: ``--check``'s exit status when no test is requested: the check job fails, so
#: the image build, the request and the button never start.
NOT_REQUESTED_EXIT = 1


def read_version(path: Path) -> str:
    """The stripped contents of ``VERSION``, or ``""`` when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def decide(env: Mapping[str, str], version: str) -> tuple[bool, str, str]:
    """Whether a test is requested, the ``status`` line, and the reason for the log."""
    kind = env.get(REASON_ENV, "").strip()
    # An explicit request outranks the release/candidate reading on purpose: whoever
    # asked chose this pipeline, and the post says so whatever VERSION holds. The
    # parent's rules give the explicit rule precedence over the others too.
    if kind == REASON_EXPLICIT:
        return True, STATUS_REQUESTED, "requested via REQUEST_GOVCLOUD_TEST"
    if kind == REASON_LABEL:
        return True, STATUS_REQUESTED, f"requested via {REQUEST_LABEL} label"
    if kind in (REASON_CANDIDATE, REASON_RELEASE):
        if FINAL_VERSION_RE.fullmatch(version):
            if kind == REASON_RELEASE:
                return True, STATUS_RELEASE, f"release v{plain(version)}"
            return True, STATUS_CANDIDATE, f"release candidate v{plain(version)}"
        shown = plain(version) or "missing"
        return (
            False,
            "",
            f"VERSION {shown} is not a final version and no test was requested",
        )
    # Fail safe: a child pipeline started without a reason requests nothing.
    shown = plain(kind) or "unset"
    return False, "", f"{REASON_ENV} is {shown}, so no test was requested"


def merge_request_url(env: Mapping[str, str]) -> str:
    """The parent merge request's URL when the parent passed one, otherwise ``""``.

    GitLab leaves a reference to an unset variable either empty or as its literal
    ``$NAME`` text, so anything but a number and an https URL is treated as absent.
    """
    iid = env.get(PARENT_MR_IID_ENV, "").strip()
    project = env.get(PARENT_MR_PROJECT_URL_ENV, "").strip().rstrip("/")
    if iid.isdigit() and project.startswith("https://") and "$" not in project:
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

    Applied to the values a merge request's author controls in free text (the
    branch name, and ``VERSION`` wherever it is shown), so neither can mention a
    person or a channel, or show a link whose text differs from its target. A
    ``://`` and any full stop that could join a domain name go too, so Slack finds
    no bare URL or domain to link; a full stop between two digits (``1.2.3``) or
    before a space stays.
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
        "--check",
        action="store_true",
        help=(
            "post nothing; exit 0 when a GovCloud test is requested and "
            f"{NOT_REQUESTED_EXIT} when it is not"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the payload and the variable it would go to, and post nothing",
    )
    args = parser.parse_args(argv)
    env = os.environ if env is None else env

    version = read_version(version_file)
    should_post, status, reason = decide(env, version)
    if args.check:
        if should_post:
            print(f"GovCloud test requested ({reason}): building the images")
            return 0
        print(
            f"No GovCloud test requested: {reason}. Stopping the GovCloud child "
            "pipeline here, so no images are built, no request is posted and no "
            f"{BUTTON_JOB} button is offered. govcloud_prepare allows this failure."
        )
        return NOT_REQUESTED_EXIT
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
