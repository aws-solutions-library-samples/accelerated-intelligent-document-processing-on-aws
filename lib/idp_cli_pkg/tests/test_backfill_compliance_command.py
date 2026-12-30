# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`idp-cli backfill-compliance`: its options reach the SDK call, and its exit code
follows the result. The backfill itself is tested in the SDK
(`lib/idp_sdk/tests/unit/test_sources_backfill.py`)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from idp_cli import cli as cli_module

pytestmark = pytest.mark.unit


def _invoke(args, result=None, error=None):
    client = MagicMock()
    if error is not None:
        client.publish.backfill_compliance.side_effect = error
    else:
        client.publish.backfill_compliance.return_value = result
    with patch.object(cli_module, "IDPClient", return_value=client):
        outcome = CliRunner().invoke(cli_module.cli, ["backfill-compliance", *args])
    return outcome, client.publish.backfill_compliance


def test_a_plan_passes_every_option_and_prints_the_summary():
    result = SimpleNamespace(summary="Plan for 0.7.0", notice="planned", failures=[])
    outcome, call = _invoke(
        ["--version", "0.7.0", "--region", "us-west-2", "--bucket", "b",
         "--prefix", "p", "--seed-layout", "/a", "--seed-layout", "/b"],
        result,
    )  # fmt: skip
    assert outcome.exit_code == 0, outcome.output
    args, kwargs = call.call_args
    assert args == ("0.7.0", "us-west-2")
    assert kwargs["dry_run"] is True and kwargs["bucket"] == "b"
    assert kwargs["prefix"] == "p" and kwargs["seed_layouts"] == ["/a", "/b"]
    kwargs["log"]("a line")
    assert "Plan for 0.7.0" in outcome.output and "Notice: planned" in outcome.output


def test_an_upload_with_failures_exits_one():
    result = SimpleNamespace(
        summary="Plan\n  UNRESOLVED release: x", notice=None, failures=["release: x"]
    )
    outcome, call = _invoke(
        ["--version", "0.7.0", "--region", "us-west-2", "--upload"], result
    )
    assert outcome.exit_code == 1
    assert outcome.output.count("UNRESOLVED") == 1
    assert call.call_args.kwargs["dry_run"] is False
    assert call.call_args.kwargs["seed_layouts"] is None


def test_an_error_is_printed_and_exits_one():
    outcome, _call = _invoke(
        ["--version", "0.7.0", "--region", "us-west-2"], error=RuntimeError("no tag")
    )
    assert outcome.exit_code == 1 and "no tag" in outcome.output
