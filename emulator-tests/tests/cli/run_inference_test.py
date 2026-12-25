# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The CLI submits a batch, watches it to its end and downloads its results."""

import json
import subprocess
import sys

from harness.stack import STACK
from harness.templates import REPO


def idp_cli(*arguments: str) -> str:
    """Run the checkout's CLI as a user does; returns what it printed."""
    packages = ("idp_sdk", "idp_cli_pkg", "idp_common_pkg")
    path = [str(REPO / "lib" / package) for package in packages]
    code = f"import sys; sys.path[:0] = {path}; from idp_cli.cli import main; main()"
    done = subprocess.run(
        [sys.executable, "-c", code, *arguments, "--stack-name", STACK],
        capture_output=True,
        text=True,
        timeout=120,
    )
    printed = done.stdout + done.stderr
    assert done.returncode == 0, printed
    return printed


def test_run_inference_then_download_results(scenario, tmp_path):
    profile = scenario.install_profile()
    documents = tmp_path / "documents"
    documents.mkdir()
    (documents / "letter.pdf").write_bytes(scenario.pdf("letter"))
    batch = f"{scenario.name}-{scenario.deployment.run}"

    progress = idp_cli(
        *("run-inference", "--dir", str(documents), "--batch-id", batch),
        *("--config-profile", profile, "--monitor", "--refresh-interval", "1"),
    )
    idp_cli(
        *("download-results", "--batch-id", batch),
        *("--output-dir", str(tmp_path / "results")),
    )

    results = list((tmp_path / "results").rglob("sections/1/result.json"))
    assert len(results) == 1, progress
    assert json.loads(results[0].read_text())["inference_result"] == {
        "sender": "Northwind Legal",
        "reference": "NL-2207",
    }
