# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The 'PII tokenize and restore' deployment-variant probe (``piitok``).

It runs scripts/pii_tokenize_live_check.py against the probe's own host stack and
must pass only on a complete run of every required check, never on an exit code
alone.
"""

import os
import shlex
from types import SimpleNamespace

import pytest

FULL = """PII tokenize live check on stack (us-west-2)
  [PASS ] document-completes: status COMPLETED
  [PASS ] no-value-in-output-artifacts: 9 text artifacts scanned
  [PASS ] tokenized-fields: every field holds a token of its type
  [PASS ] restored-fields: every field restored to its value
4/4 PASS
"""


@pytest.fixture
def probe(cbd, monkeypatch):
    calls = []

    def run(stdout, returncode=0, stderr=""):
        def run_command(cmd, check=False, timeout=None):
            calls.append((cmd, timeout))
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

        monkeypatch.setattr(cbd, "run_command", run_command)
        return cbd.validate_pii_tokenize("stack")

    return cbd, run, calls


@pytest.mark.unit
def test_the_probe_is_registered_on_a_default_stack(cbd):
    row = next(p for p in cbd.PROBE_VARIANTS if p.stack_suffix == "piitok")
    assert row.deploy_params == {}
    assert row.requires_vpc is False
    assert row.validate_fn is cbd.validate_pii_tokenize


@pytest.mark.unit
def test_the_harness_is_the_manual_check_and_installs_and_removes_the_extension(probe):
    cbd, run, calls = probe
    assert run(FULL)["success"] is True
    argv = shlex.split(calls[0][0])
    assert argv[1] == cbd.PII_TOKENIZE_HARNESS
    assert os.path.isfile(cbd.PII_TOKENIZE_HARNESS)
    assert argv[argv.index("--stack-name") + 1] == "stack"
    assert "--install" in argv and "--uninstall" in argv
    assert calls[0][1] == cbd.PII_TOKENIZE_TIMEOUT_SECONDS


@pytest.mark.unit
def test_a_failing_check_fails_and_names_it(probe):
    _, run, _ = probe
    out = FULL.replace(
        "[PASS ] tokenized-fields: every field holds a token of its type",
        "[FAIL ] tokenized-fields: BranchOffice2 holds CITY, not ADDRESS",
    )
    result = run(out.replace("4/4 PASS", "3/4 PASS"), returncode=1)
    assert result["success"] is False
    assert "BranchOffice2 holds CITY" in result["error"]


@pytest.mark.unit
def test_an_exit_0_without_a_tally_fails(probe):
    _, run, _ = probe
    result = run(FULL.replace("4/4 PASS\n", ""))
    assert result["success"] is False and "without a complete run" in result["error"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "dropped",
    [
        "document-completes",
        "no-value-in-output-artifacts",
        "tokenized-fields",
        "restored-fields",
    ],
)
def test_an_exit_0_missing_a_required_check_fails(probe, dropped):
    _, run, _ = probe
    lines = [line for line in FULL.splitlines() if f"] {dropped}:" not in line]
    result = run("\n".join(lines).replace("4/4 PASS", "3/3 PASS") + "\n")
    assert result["success"] is False and dropped in result["error"]


@pytest.mark.unit
def test_the_row_pattern_reads_the_harness_report_format(cbd):
    """The rows the harness prints come from review_queues_live_check.Report.add,
    which pads the outcome to five characters; ERROR fills them."""
    import sys

    sys.path.insert(0, os.path.dirname(cbd.PII_TOKENIZE_HARNESS))
    import io
    from contextlib import redirect_stdout

    from review_queues_live_check import Report

    report = Report()
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        report.add("document-completes", "PASS", "status COMPLETED")
        report.add("cleanup-profile", "ERROR", "denied")
    rows = cbd._PII_TOKENIZE_ROW_RE.findall(buffer.getvalue())
    assert rows == [
        ("PASS", "document-completes", "status COMPLETED"),
        ("ERROR", "cleanup-profile", "denied"),
    ]
