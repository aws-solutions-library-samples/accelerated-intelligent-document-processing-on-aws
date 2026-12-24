# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
`idp-cli` prints ids, names, paths and error text that contain square brackets as
written.

Rich reads every string it prints, and every table cell, as markup. A batch id such
as `[red]x` therefore lost its first word from the output (`[red]` was taken for a
style), and one holding a closing tag with no opener, such as the `[/INST]` token of
an instruction-tuned model's prompt, raised `MarkupError` and turned a successful
command into `✗ Error:`. `display.py` escapes what it prints since #3014; these tests
cover `cli.py`.

Two kinds of test. The behavioural ones run three commands through the `cli` group with
a bracketed id and read the output. The structural one reads `cli.py`'s source and
fails on any value interpolated into Rich markup without `escape(...)`, because the
defect is a property of every print site and the behavioural tests only see a few of
them. Counts and other numbers need no escape, so a value with a format spec, a
`len(...)` or arithmetic is not reported; everything else is, whatever its type, since
the source does not say which names hold text.
"""

from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from idp_cli.cli import cli
from idp_sdk.models import BatchInfo, BatchListResult, BatchProcessResult

BRACKETED = "[red]x"
UNOPENED_CLOSE = "run-[/INST]-1"

PACKAGE = Path(__file__).resolve().parents[1] / "idp_cli"
# cli.py, and the tracking-table search that `status --batch-id` prints through.
CHECKED_MODULES = ("cli.py", "search_tracking_table.py")


@pytest.fixture
def runner():
    return CliRunner()


@pytest.mark.parametrize("batch_id", [BRACKETED, UNOPENED_CLOSE])
def test_process_prints_the_submitted_batch_id_as_written(runner, tmp_path, batch_id):
    directory = tmp_path / "documents"
    directory.mkdir()
    with patch("idp_sdk.IDPClient") as client_cls:
        client = MagicMock()
        client.batch.process.return_value = BatchProcessResult(
            batch_id=batch_id,
            document_ids=[f"{batch_id}/doc.pdf"],
            queued=1,
            uploaded=0,
            failed=0,
            source="./docs",
            output_prefix="cli-batch",
            timestamp=datetime(2025, 1, 2, 3, 4, 5),
        )
        client_cls.return_value = client
        result = runner.invoke(
            cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
        )

    assert result.exit_code == 0, result.output
    assert f"Batch ID: {batch_id}" in result.output


@pytest.mark.parametrize(
    ("option", "label"), [("--batch-id", "Batch"), ("--document-id", "Document")]
)
@pytest.mark.parametrize("identifier", [BRACKETED, UNOPENED_CLOSE])
def test_status_names_the_batch_or_document_as_written(
    runner, option, label, identifier
):
    with (
        patch("idp_sdk.IDPClient"),
        patch("idp_cli.search_tracking_table.TrackingTableSearcher") as searcher,
        patch(
            "idp_cli.cli._with_single_document_review", side_effect=lambda c, s, d: s
        ),
        patch("idp_cli.cli._batch_status_to_display_dicts", return_value=({}, {})),
        patch("idp_cli.cli.display") as display,
    ):
        # The batch form finds its documents with a tracking-table search first;
        # that search's own output is covered in test_tracking_table_searcher.py.
        searcher.return_value.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 1,
            "items": [{"ObjectKey": {"S": f"{identifier}/doc.pdf"}}],
        }
        display.create_statistics_panel.return_value = ""
        display.show_final_status_summary.return_value = 0
        result = runner.invoke(
            cli, ["status", "--stack-name", "my-stack", option, identifier]
        )

    assert "Error" not in result.output, result.output
    assert f"{label}: {identifier}" in result.output


@pytest.mark.parametrize("batch_id", [BRACKETED, UNOPENED_CLOSE])
def test_list_batches_shows_the_batch_id_cell_as_written(runner, batch_id):
    with patch("idp_sdk.IDPClient") as client_cls:
        client = MagicMock()
        client.batch.list.return_value = BatchListResult(
            batches=[
                BatchInfo(
                    batch_id=batch_id,
                    document_ids=["a.pdf"],
                    queued=1,
                    failed=0,
                    timestamp="2025-10-15T14:30:00.123456+00:00",
                )
            ],
            count=1,
        )
        client_cls.return_value = client
        result = runner.invoke(cli, ["list-batches", "--stack-name", "my-stack"])

    assert result.exit_code == 0, result.output
    assert batch_id in result.output


# ---------------------------------------------------------------------------
# Every interpolation into Rich markup in cli.py is escaped
# ---------------------------------------------------------------------------

# Calls whose string arguments Rich reads as markup: Console.print and .status,
# Progress.print, .add_task and .update(description=...), Table(title=...) and a
# table's add_row and add_column.
MARKUP_CALLS = {"print", "status", "add_task", "update", "add_row", "add_column"}


def _name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _is_escape(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and _name(node) == "escape"


def _is_number(value: ast.FormattedValue) -> bool:
    expr = value.value
    return (
        value.format_spec is not None
        or isinstance(expr, (ast.BinOp, ast.Constant))
        or (isinstance(expr, ast.Call) and _name(expr) == "len")
    )


def _is_literal_choice(node: ast.AST) -> bool:
    """`"[bold]A[/bold]" if flag else ""`: markup chosen from literals."""
    return isinstance(node, ast.IfExp) and all(
        isinstance(branch, ast.Constant) for branch in (node.body, node.orelse)
    )


def _is_safe_cell(node: ast.AST) -> bool:
    """A table cell that is a literal, escaped, an f-string (whose values are
    checked on their own), a count, or a choice between such cells."""
    if isinstance(node, ast.IfExp):
        return _is_safe_cell(node.body) and _is_safe_cell(node.orelse)
    return (
        isinstance(node, (ast.Constant, ast.JoinedStr, ast.Starred))
        or _is_escape(node)
        or (
            isinstance(node, ast.Call)
            and _name(node) == "str"
            and bool(node.args)
            and isinstance(node.args[0], ast.Call)
            and _name(node.args[0]) == "len"
        )
    )


def _markup_arguments(call: ast.Call) -> list[ast.expr]:
    name = _name(call)
    if name == "Table":
        return [k.value for k in call.keywords if k.arg == "title"]
    if name == "update":
        return [k.value for k in call.keywords if k.arg == "description"]
    if any(
        k.arg == "markup"
        and isinstance(k.value, ast.Constant)
        and k.value.value is False
        for k in call.keywords
    ):
        return []
    arguments = list(call.args)
    if name == "add_task":
        arguments += [k.value for k in call.keywords if k.arg == "description"]
    return arguments


def unescaped_markup_values(source: str) -> list[str]:
    """Each value that reaches Rich markup unescaped, as `<line>: <expression>`."""
    found = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        name = _name(call)
        # The builtin print reads no markup; only a method call does.
        if name not in MARKUP_CALLS | {"Table"} or (
            name == "print" and isinstance(call.func, ast.Name)
        ):
            continue
        for argument in _markup_arguments(call):
            for node in ast.walk(argument):
                if isinstance(node, ast.JoinedStr):
                    for value in node.values:
                        if (
                            isinstance(value, ast.FormattedValue)
                            and not _is_escape(value.value)
                            and not _is_number(value)
                            and not _is_literal_choice(value.value)
                        ):
                            found.append(value.value)
            if name in {"add_row", "add_column"} and not _is_safe_cell(argument):
                found.append(argument)
    return [f"{node.lineno}: {ast.get_source_segment(source, node)}" for node in found]


@pytest.mark.parametrize("module", CHECKED_MODULES)
def test_every_value_interpolated_into_markup_is_escaped(module):
    found = unescaped_markup_values((PACKAGE / module).read_text(encoding="utf-8"))
    assert not found, (
        f"These values reach Rich markup unescaped in idp_cli/{module}; wrap each in "
        "rich.markup.escape(str(...)), or print with markup=False when the line "
        "has no style tags:\n" + "\n".join(found)
    )


@pytest.mark.parametrize(
    ("snippet", "reported"),
    [
        ('console.print(f"[cyan]{stack_name}[/cyan]")', True),
        ('console.print(f"[cyan]{escape(stack_name)}[/cyan]")', False),
        ('console.print(f"{stack_name}", markup=False)', False),
        ('console.print(f"{len(ids)} queued, {rate:.1f}%")', False),
        ("table.add_row(batch.batch_id, str(len(ids)))", True),
        (
            'table.add_row(escape(batch.batch_id), "[green]ok[/green]" if ok else "")',
            False,
        ),
        ('table.add_row(f"r{escape(n)}" if n else "", name if n else "")', True),
        ('progress.update(task, description=f"Saving {version}")', True),
        ('Table(title=f"Runs for {name}")', True),
        ('print(f"{stack_name}")', False),
    ],
)
def test_the_scan_reports_what_it_should(snippet, reported):
    """The structural test above is only as good as this reader of the source."""
    assert bool(unescaped_markup_values(snippet)) is reported
