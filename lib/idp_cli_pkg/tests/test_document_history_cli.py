# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli document-history`` (IDP-0015): a thin call into the SDK.

``--json`` writes only the payload to stdout; the table and the next-token hint go
to stderr; ``--region`` reaches the client; ``--all`` follows the tokens.
"""

import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from idp_cli.cli import cli
from idp_common.document_history import EVENT_LABELS
from idp_sdk import DocumentHistoryItem, DocumentHistoryResult, IDPValidationError

pytestmark = pytest.mark.unit

KEY = "batch/inv.pdf"


def _entry(i, event="completed", **kw):
    return DocumentHistoryItem(
        id=f"e{i}",
        at=f"2026-01-0{i}T00:00:00Z",
        event=event,
        label=EVENT_LABELS[event],
        source="queue",
        actor="rev@example.com",
        details={"note": "fine"},
        **kw,
    )


def _page(entries, token=None):
    return DocumentHistoryResult(document_id=KEY, entries=entries, next_token=token)


def _run(*args):
    return CliRunner().invoke(
        cli,
        ["document-history", "--stack-name", "s", "--document-id", KEY, *args],
    )


def test_json_writes_only_the_payload_to_stdout():
    with patch("idp_sdk.IDPClient") as cls:
        cls.return_value.document.get_history.return_value = _page(
            [_entry(1)], token="tok"
        )
        result = _run("--json", "--region", "eu-west-1", "--kind", "review_results")
    assert result.exit_code == 0, result.output
    cls.assert_called_once_with(stack_name="s", region="eu-west-1")
    cls.return_value.document.get_history.assert_called_once_with(
        KEY, kind="review_results", limit=50, next_token=None
    )
    payload = json.loads(result.stdout)
    assert payload["next_token"] == "tok"
    assert payload["entries"][0]["label"] == "Completed"
    assert result.stdout.lstrip().startswith("{")


def test_the_table_goes_to_stderr_with_labels():
    with patch("idp_sdk.IDPClient") as cls:
        cls.return_value.document.get_history.return_value = _page(
            [_entry(1), _entry(2, "field_edited", legacy=True)], token="tok"
        )
        result = _run()
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    assert EVENT_LABELS["completed"] in result.stderr
    assert "(legacy)" in result.stderr
    assert "--next-token tok" in result.stderr


def test_all_follows_the_tokens():
    with patch("idp_sdk.IDPClient") as cls:
        get = cls.return_value.document.get_history
        get.side_effect = [
            _page([_entry(1)], token="t1"),
            _page([], token="t2"),
            _page([_entry(2)]),
        ]
        result = _run("--all", "--json", "--limit", "1", "--next-token", "t0")
    assert result.exit_code == 0, result.output
    assert [c.kwargs["next_token"] for c in get.call_args_list] == ["t0", "t1", "t2"]
    payload = json.loads(result.stdout)
    assert [e["id"] for e in payload["entries"]] == ["e1", "e2"]
    assert payload["next_token"] is None


def test_an_sdk_error_exits_1_on_stderr():
    with patch("idp_sdk.IDPClient") as cls:
        cls.return_value.document.get_history.side_effect = IDPValidationError(
            "BAD_CURSOR: nextToken is not valid"
        )
        result = _run("--json", "--next-token", "bad")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "BAD_CURSOR" in result.stderr


def test_an_unknown_kind_is_refused_by_click():
    result = _run("--kind", "everything")
    assert result.exit_code == 2


def test_an_entry_with_no_run_or_cycle_shows_neither():
    """S2-F7: an ``overridden_by_routing`` entry has no run id while its run goes on,
    as a ``run_finished`` of a run that did not succeed has none."""
    entry = DocumentHistoryItem(
        id="e1",
        at="2026-01-01T00:00:00Z",
        event="overridden_by_routing",
        label=EVENT_LABELS["overridden_by_routing"],
        source="run",
        details={"override_keys": ["extraction.model"]},
        run_id=None,
        cycle_id=None,
    )
    with patch("idp_sdk.IDPClient") as cls:
        cls.return_value.document.get_history.return_value = _page([entry])
        result = _run()
    assert result.exit_code == 0, result.output
    # The table wraps the label in a narrow terminal; its first word is enough.
    assert "Settings" in result.stderr
    assert "arn:" not in result.stderr
    assert "None" not in result.stderr
