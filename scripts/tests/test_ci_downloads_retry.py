# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every curl download written in a CI configuration file retries every error.

A single dropped connection while a job installs its tools fails the job before
it checks anything: a scheduled run lost its ``deployment_validation`` result to
``curl: (35) Recv failure: Connection reset by peer`` on the AWS CLI installer,
while a sibling job on the same runner fleet fetched the same file a second
later. Plain ``--retry`` does not cover that error (curl counts only timeouts and
some HTTP statuses as transient), so ``--retry-all-errors`` is required with it,
and ``-f`` so an HTTP error page is not saved as the archive and retried as
success.

What the scan reads, so a green run is not over-read: a curl command anywhere in
a shell segment of ``.gitlab-ci.yml``, ``.github/workflows/*.yml|*.yaml`` or
``.github/actions/**/action.yml|yaml`` (after ``run:``, ``sudo``, ``then``, an
environment assignment or inside ``$( )``), with backslash continuations joined,
that writes a file through ``-o``/``-O`` (alone or in a short-option cluster such
as ``-fsSLo`` or ``-oFILE``), ``--output``, ``--remote-name`` or a ``>``
redirect to anything but ``/dev/null``. It does not read a curl piped into
another program (``curl ... | bash``), which writes no file here, or a command
split by a YAML folded scalar rather than a backslash. Nor does it read the
scripts a CI job runs: a download inside one of those, such as the two in
``scripts/ux_runner/install.sh``, is outside this gate.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI_FILES = [
    ROOT / ".gitlab-ci.yml",
    # The child pipelines .gitlab-ci.yml includes, such as .gitlab/govcloud.yml.
    *sorted((ROOT / ".gitlab").glob("*.yml")),
    *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
    *sorted((ROOT / ".github" / "workflows").glob("*.yaml")),
    *sorted((ROOT / ".github" / "actions").glob("**/action.yml")),
    *sorted((ROOT / ".github" / "actions").glob("**/action.yaml")),
]

# The start of a curl command anywhere in a segment.
_CURL = re.compile(r"(?:^|[\s(`'\"])curl\s")
# A curl that writes its response to a file.
_WRITES_A_FILE = re.compile(
    r"(?:^|\s)(?:-(?!-)[a-zA-Z]*[oO]\S*|--output(?:\s|=)|--remote-name(?:-all)?\b|>\s*(?!/dev/null)\S)"
)
_FAIL_FLAG = re.compile(r"(?:^|\s)(?:-(?!-)[a-zA-Z]*f|--fail(?:\s|$))")
_RETRIES = re.compile(r"--retry(?:\s+|=)0*[1-9]\d*(?:\s|$)")


def _commands(text: str):
    """(line number, command) for each logical line, continuations joined."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start = i
        command = lines[i]
        while command.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            command = command.rstrip()[:-1] + " " + lines[i].strip()
        i += 1
        if not command.strip().startswith("#"):
            yield start + 1, command


def curl_downloads(text: str):
    """(line number, curl command) for every curl in ``text`` that writes a file."""
    for lineno, command in _commands(text):
        for segment in re.split(r"\|\||&&|;|\|", command):
            found = _CURL.search(segment)
            if not found:
                continue
            curl = segment[found.start() :].strip().lstrip("(`'\"").strip()
            if _WRITES_A_FILE.search(curl):
                yield lineno, curl


FOUND = [
    (path, lineno, command)
    for path in CI_FILES
    for lineno, command in curl_downloads(path.read_text())
]
DOWNLOADS = [
    pytest.param(path, lineno, command, id=f"{path.name}:{lineno}")
    for path, lineno, command in FOUND
]


def _verdict(command: str) -> list[str]:
    """What ``command`` lacks, as messages; empty when it retries every error."""
    missing = []
    if not _RETRIES.search(command):
        missing.append("--retry N with N of at least 1")
    if "--retry-all-errors" not in command:
        missing.append(
            "--retry-all-errors (plain --retry does not retry a reset connection, exit 35)"
        )
    if not _FAIL_FLAG.search(command):
        missing.append("-f (without it an HTTP error page is saved as the file)")
    return missing


@pytest.mark.unit
def test_the_scan_finds_the_known_downloads():
    """Non-vacuity: the AWS CLI installer downloads are among what is checked."""
    awscli = [command for _, _, command in FOUND if "awscli-exe" in command]
    assert len(awscli) >= 1, "no AWS CLI download found; the scan reads nothing"


GOOD = "curl -fsSL --retry 5 --retry-all-errors https://example.com/a.zip"

# Forms the scan must recognise as a download, each without retries.
DOWNLOAD_FORMS = {
    "yaml list item": '    - curl "https://example.com/a.zip" -o "a.zip"',
    "github run step": "        run: curl -sSL https://example.com/a.zip -o a.zip",
    "short cluster -sSLo": "  - curl -sSLo a.zip https://example.com/a.zip",
    "short cluster -fsSLO": "  - curl -fsSLO https://example.com/a.zip",
    "attached -oFILE": "  - curl -sS -oa.zip https://example.com/a.zip",
    "--output=": "  - curl -sS --output=a.zip https://example.com/a.zip",
    "redirect": "  - curl -sS https://example.com/a.zip > a.zip",
    "sudo prefix": "  - sudo curl https://example.com/a.zip -o a.zip",
    "then": "  - if true; then curl https://example.com/a.zip -o a.zip; fi",
    "env assignment": "  - HTTPS_PROXY=x curl https://example.com/a.zip -o a.zip",
    "command substitution": "  - X=$(curl -sS https://example.com/a -o a.zip)",
    "continuation": "  - curl -sS \\\n      -o a.zip https://example.com/a.zip",
}


@pytest.mark.unit
@pytest.mark.parametrize("form", sorted(DOWNLOAD_FORMS))
def test_the_scan_reads_every_download_form(form):
    """Each form is found, and found lacking: a form the scan cannot read would
    let an unretried download pass this gate."""
    found = list(curl_downloads(DOWNLOAD_FORMS[form]))
    assert len(found) == 1, f"{form}: the scan found {found}"
    assert _verdict(found[0][1]), f"{form}: an unretried download was accepted"


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "  - curl -fsSL https://example.com/setup.sh | bash -",
        "  - curl -sS -X POST -H 'Content-type: application/json' https://example.com",
        # A notification POST whose response is discarded: not a download, and
        # retrying a non-idempotent POST could deliver it twice.
        "  - curl -sS --fail -X POST --data @p.json https://example.com >/dev/null",
        "  # curl https://example.com/a.zip -o a.zip",
        "  - echo curling along",
    ],
)
def test_the_scan_does_not_read_a_non_download(text):
    assert list(curl_downloads(text)) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "command, ok",
    [
        (GOOD + " -o a.zip", True),
        (GOOD.replace("--retry 5", "--retry 0") + " -o a.zip", False),
        (GOOD.replace("--retry 5", "--retry=3") + " -o a.zip", True),
        (GOOD.replace(" --retry-all-errors", "") + " -o a.zip", False),
        (GOOD.replace("-fsSL", "-sSL") + " -o a.zip", False),
        (GOOD.replace("-fsSL", "-sSL --fail") + " -o a.zip", True),
    ],
)
def test_the_verdict(command, ok):
    assert (not _verdict(command)) is ok, _verdict(command)


@pytest.mark.unit
@pytest.mark.parametrize("path, lineno, command", DOWNLOADS)
def test_every_download_retries_every_error(path, lineno, command):
    where = f"{path.relative_to(ROOT)}:{lineno}"
    missing = _verdict(command)
    assert not missing, f"{where} downloads without {'; '.join(missing)}: {command}"
