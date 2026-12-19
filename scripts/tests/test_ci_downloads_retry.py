# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every file a CI job downloads with curl is fetched with retries.

A single dropped connection while a job installs its tools fails the job before
it checks anything: a scheduled run lost its ``deployment_validation`` result to
``curl: (35) Recv failure: Connection reset by peer`` on the AWS CLI installer,
while a sibling job on the same runner fleet fetched the same file a second
later. Plain ``--retry`` does not cover that error (curl counts only timeouts and
some HTTP statuses as transient), so ``--retry-all-errors`` is required with it,
and ``-f`` so an HTTP error page is not saved as the archive and retried as
success.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI_FILES = [
    ROOT / ".gitlab-ci.yml",
    *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
]

# A curl that writes its response to a file: -o / --output, or -O.
_WRITES_A_FILE = re.compile(r"(?:^|\s)(?:-o|--output|-O|--remote-name)(?:\s|=|$)")
_FAIL_FLAG = re.compile(r"(?:^|\s)(?:-f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*|--fail)(?:\s|$)")


def _curl_downloads(path: Path):
    """(line number, command) for every curl command in ``path`` that writes a file.

    Backslash continuations are joined, so a command split over lines is read
    whole.
    """
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        start = i
        command = lines[i]
        while command.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            command = command.rstrip()[:-1] + " " + lines[i].strip()
        i += 1
        stripped = command.strip()
        if stripped.startswith("#"):
            continue
        for segment in re.split(r"\|\||&&|;|\|", command):
            words = segment.strip().lstrip("-").strip()
            if re.match(r"^(?:if\s+)?curl\s", words) and _WRITES_A_FILE.search(segment):
                yield start + 1, segment.strip()


FOUND = [
    (path, lineno, command)
    for path in CI_FILES
    for lineno, command in _curl_downloads(path)
]
DOWNLOADS = [
    pytest.param(path, lineno, command, id=f"{path.name}:{lineno}")
    for path, lineno, command in FOUND
]


@pytest.mark.unit
def test_the_scan_finds_the_known_downloads():
    """Non-vacuity: the AWS CLI installer downloads are among what is checked."""
    awscli = [command for _, _, command in FOUND if "awscli-exe" in command]
    assert len(awscli) >= 1, "no AWS CLI download found; the scan reads nothing"


@pytest.mark.unit
@pytest.mark.parametrize("path, lineno, command", DOWNLOADS)
def test_every_download_retries_every_error(path, lineno, command):
    where = f"{path.relative_to(ROOT)}:{lineno}"
    assert re.search(r"--retry\s+\d+", command), (
        f"{where} downloads without --retry: {command}"
    )
    assert "--retry-all-errors" in command, (
        f"{where} retries only curl's default transient errors, not a reset "
        f"connection (exit 35): add --retry-all-errors: {command}"
    )
    assert _FAIL_FLAG.search(command), (
        f"{where} downloads without -f, so an HTTP error page is saved as the file: {command}"
    )
