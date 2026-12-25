# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
`idp-cli` prints ids, names, paths and error text that contain square brackets as
written.

Rich reads every string it prints, and every table cell, as markup. A batch id such
as `[red]x` therefore lost its first word from the output (`[red]` was taken for a
style), and one holding a closing tag with no opener, such as the `[/INST]` token of
an instruction-tuned model's prompt, raised `MarkupError` and turned a successful
command into `✗ Error:`.

Two kinds of test. The behavioural ones run commands of `cli.py`, `chat.py` and
`mcp.py` with a bracketed id and read the output. The structural one reads the source
of every module of `idp_cli` and fails on any value interpolated into Rich markup
without `escape(...)`, because the defect is a property of every print site and the
behavioural tests only see a few of them. Counts and other numbers need no escape, so
a value with a format spec, a `len(...)` or arithmetic in the format slot is not
reported; everything else is, whatever its type, since the source does not say which
names hold text, with two exceptions the source does settle: a name every binding of
which is a literal or an `escape(...)`, and a Rich renderable. A count that reaches
markup through a variable is therefore escaped, because the scan cannot prove it is a
count. A name's kind is decided over the whole module, so one binding of it to
anything else, anywhere in the module, makes every print of it a finding.

What the scan does not see: a string built into a variable first and printed later
is checked only where it is printed, as a bare value, so its interpolations are not
read, and a variable handed to a `Panel` is not checked at all; and a print function
reached through a name other than those in `MARKUP_CALLS` is not recognised.
"""

from __future__ import annotations

import ast
import io
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from rich.console import Console

from idp_cli.cli import cli
from idp_sdk.models import BatchInfo, BatchListResult, BatchProcessResult

BRACKETED = "[red]x"
UNOPENED_CLOSE = "run-[/INST]-1"

PACKAGE = Path(__file__).resolve().parents[1] / "idp_cli"
# Every module of the package, so a module added later is checked without an edit.
CHECKED_MODULES = tuple(
    sorted(p.relative_to(PACKAGE).as_posix() for p in PACKAGE.rglob("*.py"))
)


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


@pytest.mark.parametrize("identifier", [BRACKETED, UNOPENED_CLOSE])
def test_chat_prints_a_streamed_answer_and_its_error_as_written(
    monkeypatch, identifier
):
    """The answer is the model's own text, which can hold `[/INST]` as readily as
    any id can, and a streaming failure prints the exception's text."""
    from idp_cli import chat

    out = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=out, width=200))

    class Orchestrator:
        def stream_async(self, prompt):
            async def events():
                yield {"data": f"answer {identifier}"}
                raise RuntimeError(f"failed on {identifier}")

            return events()

    chat._handle_prompt(Orchestrator(), "hello")

    text = out.getvalue()
    assert f"answer {identifier}" in text, text
    assert f"Error: failed on {identifier}" in text, text


@pytest.mark.parametrize("identifier", [BRACKETED, UNOPENED_CLOSE])
def test_chat_session_header_names_the_stack_as_written(monkeypatch, identifier):
    from idp_cli import chat

    out = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=out, width=200))

    class Session:
        session_id = "s1"
        agent_names = [f"Agent {identifier}"]

    client = MagicMock()
    client.chat.start_session.return_value = Session()
    with patch("idp_sdk.IDPClient", return_value=client):
        monkeypatch.setattr(chat.console, "input", MagicMock(side_effect=EOFError))
        chat.run_chat(identifier)

    text = out.getvalue()
    assert f"Stack: {identifier}" in text, text
    assert f"Agents: Agent {identifier}" in text, text


@pytest.mark.parametrize("identifier", [BRACKETED, UNOPENED_CLOSE])
def test_mcp_credentials_list_shows_the_client_id_as_written(monkeypatch, identifier):
    import idp_cli.mcp as mcp_module
    from idp_sdk.models.mcp import McpCredential

    holder = MagicMock()
    holder.list_credentials.return_value = [
        McpCredential(client_id=identifier, name=f"n{identifier}", role="Viewer")
    ]
    monkeypatch.setattr(
        mcp_module, "_client", lambda stack, region: MagicMock(mcp=holder)
    )
    monkeypatch.setattr(mcp_module, "err_console", Console(stderr=True, width=200))
    result = CliRunner().invoke(
        cli, ["mcp", "credentials", "list", "--stack-name", "s"]
    )

    assert result.exit_code == 0, result.output
    assert identifier in result.stderr, result.stderr
    assert f"n{identifier}" in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# Every interpolation into Rich markup in the package is escaped
# ---------------------------------------------------------------------------

# Calls whose string arguments Rich reads as markup: Console.print, .status, .rule
# and .input, Progress.print, .add_task and .update(description=...),
# Table(title=...), a table's add_row and add_column, a Panel's text, and `emit`,
# the name `upgrade.py` gives the print function it is handed.
MARKUP_CALLS = {
    "print",
    "status",
    "rule",
    "input",
    "add_task",
    "update",
    "add_row",
    "add_column",
    "emit",
}
# Rich renderables. A Text is never read as markup, so what is inside one is not
# reported; a Panel's string is, so its arguments are checked like a print's.
RENDERABLES = {"Panel", "Text", "Table", "Markdown", "Group", "Columns", "Syntax"}
NOT_MARKUP = {"escape", "Text"}


def _name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _is_hint_command(node: ast.AST) -> bool:
    """`hints.command(...)`, which escapes the command it returns unless it is
    called with `markup=` something other than the literal True."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "command"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "hints"
        and all(
            k.arg != "markup"
            or (isinstance(k.value, ast.Constant) and k.value.value is True)
            for k in node.keywords
        )
    )


def _is_escape(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and _name(node) == "escape") or _is_hint_command(
        node
    )


def _is_number(value: ast.FormattedValue) -> bool:
    expr = value.value
    return (
        value.format_spec is not None
        or isinstance(expr, (ast.BinOp, ast.Constant))
        or (isinstance(expr, ast.Call) and _name(expr) == "len")
    )


def _is_literal(node: ast.AST) -> bool:
    """A string or number literal, or a choice between literals."""
    if isinstance(node, ast.IfExp):
        return _is_literal(node.body) and _is_literal(node.orelse)
    return isinstance(node, ast.Constant)


def _tuple_branches(value: ast.AST, size: int) -> list[ast.Tuple]:
    """The tuples a value can be: itself, or each branch of a choice of tuples."""
    if isinstance(value, ast.IfExp):
        body = _tuple_branches(value.body, size)
        orelse = _tuple_branches(value.orelse, size)
        return body + orelse if body and orelse else []
    if isinstance(value, ast.Tuple) and len(value.elts) == size:
        return [value]
    return []


class _Module:
    """What one module's source says about the names it binds.

    A name is *safe-bound* when every binding of it in the module binds a literal
    or an `escape(...)`: an assignment of one (position by position for a tuple
    assigned to a tuple), or the loop variable of a `for` over a tuple or list of
    literals (for an unpacking target, also position by position). It is
    *renderable-bound* when every binding is a call to a Rich renderable or to a
    function of the module annotated as returning one. Any other binding -- a
    parameter, an `except ... as`, an augmented assignment -- makes the name
    neither, so a name is never trusted on the strength of one binding among
    several.
    """

    def __init__(self, tree: ast.AST):
        self.renderable_functions = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and isinstance(node.returns, ast.Name)
            and node.returns.id in RENDERABLES
        }
        # Filled once every binding is read; empty while they are, so a name bound
        # to another name is "other".
        self.safe: set[str] = set()
        self.renderable: set[str] = set()
        kinds: dict[str, set[str]] = {}

        def bind(name: str, kind: str) -> None:
            kinds.setdefault(name, set()).add(kind)

        def bind_target(target: ast.AST, kind_of) -> None:
            if isinstance(target, ast.Name):
                bind(target.id, kind_of(None))
            elif isinstance(target, (ast.Tuple, ast.List)):
                for i, element in enumerate(target.elts):
                    bind_target(element, lambda _, i=i: kind_of(i))
            else:
                for node in ast.walk(target):
                    if isinstance(node, ast.Name):
                        bind(node.id, "other")

        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                kind = self._kind(node.value)
                for target in targets:
                    if isinstance(target, ast.Name):
                        bind(target.id, kind)
                    elif isinstance(target, ast.Tuple) and _tuple_branches(
                        node.value, len(target.elts)
                    ):
                        branches = _tuple_branches(node.value, len(target.elts))
                        for i, element in enumerate(target.elts):
                            kinds_at = {self._kind(b.elts[i]) for b in branches}
                            kind_at = "safe" if kinds_at == {"safe"} else "other"
                            bind_target(element, lambda _, k=kind_at: k)
                    else:
                        bind_target(target, lambda _: "other")
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                bind_target(node.target, self._loop_kind(node.iter))
            elif isinstance(node, ast.arg):
                bind(node.arg, "other")
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bind(node.name, "other")
            elif isinstance(node, (ast.AugAssign, ast.NamedExpr, ast.withitem)):
                target = (
                    node.optional_vars
                    if isinstance(node, ast.withitem)
                    else node.target
                )
                if target is not None:
                    bind_target(target, lambda _: "other")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bind(node.name, "other")
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bind((alias.asname or alias.name).split(".")[0], "other")
        self.safe = {n for n, k in kinds.items() if k == {"safe"}}
        self.renderable = {n for n, k in kinds.items() if k == {"renderable"}}

    def _kind(self, value: ast.AST) -> str:
        if _is_literal(value) or _is_escape(value):
            return "safe"
        if self.is_renderable(value):
            return "renderable"
        return "other"

    def _loop_kind(self, iterable: ast.AST):
        elements = (
            iterable.elts if isinstance(iterable, (ast.Tuple, ast.List)) else None
        )

        def kind_of(position):
            if elements is None:
                return "other"
            for element in elements:
                if position is not None:
                    if (
                        not isinstance(element, (ast.Tuple, ast.List))
                        or len(element.elts) <= position
                    ):
                        return "other"
                    element = element.elts[position]
                if not _is_literal(element):
                    return "other"
            return "safe"

        return kind_of

    def is_renderable(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.renderable
        if not isinstance(node, ast.Call):
            return False
        name = _name(node)
        if name in RENDERABLES or name in self.renderable_functions:
            return True
        # Table.grid(...) builds a Table.
        return (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "Table"
        )

    def is_safe_value(self, node: ast.AST) -> bool:
        """A value that may be interpolated into markup as it is."""
        return (
            _is_escape(node)
            or _is_literal(node)
            or (isinstance(node, ast.Name) and node.id in self.safe)
        )

    def is_safe_cell(self, node: ast.AST) -> bool:
        """A table cell that is safe as it is: a safe value, an f-string (whose
        values are checked on their own), a count, a renderable, a concatenation
        or a choice of such cells."""
        if isinstance(node, ast.IfExp):
            return self.is_safe_cell(node.body) and self.is_safe_cell(node.orelse)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.is_safe_cell(node.left) and self.is_safe_cell(node.right)
        return (
            self.is_safe_value(node)
            or isinstance(node, (ast.JoinedStr, ast.Starred))
            or self.is_renderable(node)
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
    if name in {"add_task", "Panel"}:
        arguments += [
            k.value for k in call.keywords if k.arg in {"description", "title"}
        ]
    return arguments


def _markup_nodes(node: ast.AST):
    """Every node of `node` that Rich reads as markup: not inside an escape(...)
    or a Text(...)."""
    if isinstance(node, ast.Call) and _name(node) in NOT_MARKUP:
        return
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _markup_nodes(child)


def unescaped_markup_values(source: str) -> list[str]:
    """Each value that reaches Rich markup unescaped, as `<line>: <expression>`."""
    tree = ast.parse(source)
    module = _Module(tree)
    found = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = _name(call)
        # The builtin print reads no markup; only a method call does.
        if name not in MARKUP_CALLS | {"Table", "Panel"} or (
            name == "print" and isinstance(call.func, ast.Name)
        ):
            continue
        for argument in _markup_arguments(call):
            for node in _markup_nodes(argument):
                if isinstance(node, ast.JoinedStr):
                    for value in node.values:
                        if (
                            isinstance(value, ast.FormattedValue)
                            and not module.is_safe_value(value.value)
                            and not _is_number(value)
                        ):
                            found.append(value.value)
            if name in {"add_row", "add_column"}:
                if not module.is_safe_cell(argument):
                    found.append(argument)
            elif (
                name in {"print", "status", "rule", "input", "emit"}
                and isinstance(argument, (ast.Name, ast.Attribute, ast.Subscript))
                and not module.is_safe_value(argument)
                and not module.is_renderable(argument)
            ):
                # A bare value printed on its own is read as markup too.
                found.append(argument)
    return [f"{node.lineno}: {ast.get_source_segment(source, node)}" for node in found]


def test_every_module_of_the_package_is_checked():
    """The scan below covers every module, so a new one is checked unasked."""
    import pkgutil

    import idp_cli

    # Every module Python can import from the package, found by the import
    # system rather than by the glob that builds CHECKED_MODULES, subpackages
    # included.
    importable = {
        info.name.split(".", 1)[1].replace(".", "/")
        + ("/__init__.py" if info.ispkg else ".py")
        for info in pkgutil.walk_packages(idp_cli.__path__, "idp_cli.")
    }
    assert importable, "no module of idp_cli was found"
    assert importable <= set(CHECKED_MODULES), sorted(importable - set(CHECKED_MODULES))
    assert "chat.py" in CHECKED_MODULES and "display.py" in CHECKED_MODULES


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
        # Inside escape(...) or Text(...) nothing is read as markup.
        ('table.add_row(escape(f"under {prefix}"))', False),
        ('console.print(Text(f"Monitoring {batch_id}"))', False),
        # A Panel's string is markup; a call returning a renderable is a cell.
        ('layout.add_row(Panel(f"Batch {batch_id}"))', True),
        (
            "def t() -> Table:\n    return Table()\nlayout.add_row(t(), Panel(x))",
            False,
        ),
        # A concatenation of safe cells is safe; one unsafe part is not.
        ('table.add_row(escape(q.id) + (" (default)" if d else ""))', False),
        ("table.add_row(escape(q.id) + q.name)", True),
        # A bare value printed on its own.
        ("console.print(text, end='')", True),
        ("console.print(text, end='', markup=False)", False),
        ("emit(line)", True),
        ("console.print(table)\ntable = Table()", False),
        # Names bound only to literals, and loop variables over literals.
        ('verb = "would" if d else "did"\nconsole.print(f"[b]{verb}[/b]")', False),
        ('for col in ("A", "B"):\n    table.add_column(col)', False),
        ("for col in names:\n    table.add_column(col)", True),
        (
            'for t, e in (("A", x), ("B", y)):\n    console.print(f"{t}: {e}")',
            True,
        ),
        (
            'for t, e in (("A", x), ("B", y)):\n    console.print(f"{t}: {escape(e)}")',
            False,
        ),
        # A second, non-literal binding makes the name untrusted.
        ('h = "x"\nh = arg\nconsole.print(f"[b]{h}[/b]")', True),
        ('HINT = "x"\nconsole.print(f"[b]{HINT}[/b]")', False),
        ('a, b = escape(x), escape(y)\nconsole.print(f"[b]{a} {b}[/b]")', False),
        ('a, b = escape(x), y\nconsole.print(f"[b]{a} {b}[/b]")', True),
        # hints.command escapes the command it builds, unless told not to.
        (
            "console.print(f\"[cyan]{hints.command('status', stack_name=s)}[/cyan]\")",
            False,
        ),
        (
            'c = hints.command("status", region=r)\nconsole.print(f"[cyan]{c}[/cyan]")',
            False,
        ),
        (
            'c = hints.command("status", region=r, markup=False)\n'
            'console.print(f"[cyan]{c}[/cyan]")',
            True,
        ),
        ('console.print(f"[cyan]{other.command(x)}[/cyan]")', True),
        (
            'c, m = ("g", "ok") if ok else ("r", "no")\nemit(f"[{c}]{m}[/{c}]")',
            False,
        ),
        (
            'c, m = ("g", "ok") if ok else ("r", v)\nemit(f"[{c}]{m}[/{c}]")',
            True,
        ),
    ],
)
def test_the_scan_reports_what_it_should(snippet, reported):
    """The structural test above is only as good as this reader of the source."""
    assert bool(unescaped_markup_values(snippet)) is reported


def test_no_command_prints_a_debug_line_to_the_user():
    """Diagnostics go to the logger: `deploy` used to print `DEBUG: CustomConfig = ...`
    on every run that passed a custom configuration."""
    found = []
    for module in CHECKED_MODULES:
        tree = ast.parse((PACKAGE / module).read_text(encoding="utf-8"))
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or _name(call) not in MARKUP_CALLS:
                continue
            for node in ast.walk(call):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and "DEBUG:" in node.value
                ):
                    found.append(f"{module}:{node.lineno}")
    assert not found, found
