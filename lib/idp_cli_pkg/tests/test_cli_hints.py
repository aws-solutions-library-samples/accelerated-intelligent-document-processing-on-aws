# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
The ``idp-cli`` commands the CLI prints name the deployment the command read.

A printed follow-up command is pasted as it is. ``--stack-name`` alone does not say
which deployment it reads: a command run with ``--region`` (or ``--profile``) read
the stack of that name in that Region (or account), and a hint without them reads
the same-named stack in the default Region. That was #3128 for the monitoring
hints of ``process`` and ``status``, and it was true of every other printed hint
too: the next steps of ``deploy`` and ``generate-manifest``, the ``config-list``
pointer of ``config-activate``, the ``config-download`` line of
``config-revisions``, the ``delete --wait`` line, the ``upgrade`` remedies.

Two kinds of test. The structural one reads the source of every module of
``idp_cli`` and fails on any string that spells an ``idp-cli <command>`` outside a
docstring or a ``help=`` text, because the one place a printed command is built is
``idp_cli.hints.command``, which adds the Region and profile; a hint spelled out
by hand is the defect, whichever command prints it. The behavioural ones run a few
commands with ``--region`` and read the command they print.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from idp_cli import cli as cli_module
from idp_cli import hints
from idp_cli.cli import cli

pytestmark = pytest.mark.unit

PACKAGE = Path(cli_module.__file__).parent

# Keyword arguments whose text is what `--help` shows: examples of a command there
# are documentation, not something printed for the user to run next.
HELP_KEYWORDS = {"help", "epilog", "short_help"}


def _command_names() -> set[str]:
    """Every top-level `idp-cli` command and alias Click knows."""
    return set(cli.commands)


def _hint_pattern(names: set[str]) -> re.Pattern:
    """`idp-cli` followed by a command name, or ending a string: a command split
    across an implicit concatenation or an f-string part (`"... `idp-cli "` then
    `"upgrade restore-shims ..."`) leaves `idp-cli ` at the end of one literal."""
    alternatives = "|".join(
        sorted((re.escape(n) for n in names), key=len, reverse=True)
    )
    return re.compile(rf"idp-cli(?:\s+(?:{alternatives})(?![\w-])|\s+$)")


def _documentation_nodes(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            body = node.body
            if body and isinstance(body[0], ast.Expr):
                value = body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.add(id(value))
        if isinstance(node, ast.keyword) and node.arg in HELP_KEYWORDS:
            found.update(id(sub) for sub in ast.walk(node.value))
    return found


def handwritten_hints(source: str, names: set[str]) -> list[str]:
    """Each string literal of `source` that spells an `idp-cli` command, outside a
    docstring or help text, as `<line>: <text>`."""
    tree = ast.parse(source)
    documentation = _documentation_nodes(tree)
    pattern = _hint_pattern(names)
    return [
        f"{node.lineno}: {node.value.strip()[:100]}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in documentation
        and pattern.search(node.value)
    ]


MODULES = sorted(p.name for p in PACKAGE.glob("*.py"))


@pytest.mark.parametrize("module", MODULES)
def test_every_printed_idp_cli_command_is_built_by_hints_command(module):
    found = handwritten_hints(
        (PACKAGE / module).read_text(encoding="utf-8"), _command_names()
    )
    assert not found, (
        f"idp_cli/{module} spells out an `idp-cli` command for the user to run; "
        "build it with idp_cli.hints.command(<command>, ..., stack_name=..., "
        "region=...) so it names the Region and AWS profile the command was run "
        "with (#3128):\n  " + "\n  ".join(found)
    )


def test_the_scan_reads_the_package():
    """Non-vacuity: the modules are there, the command names resolve, and the
    pattern matches the command examples the help text does hold."""
    assert {"cli.py", "display.py", "upgrade.py", "hints.py"} <= set(MODULES)
    names = _command_names()
    assert {"status", "deploy", "config-list", "upgrade"} <= names
    pattern = _hint_pattern(names)
    source = (PACKAGE / "cli.py").read_text(encoding="utf-8")
    assert len(pattern.findall(source)) > 50


@pytest.mark.parametrize(
    "snippet, reported",
    [
        ('console.print(f"[cyan]idp-cli status --stack-name {s}[/cyan]")', True),
        ('console.print("Run `idp-cli upgrade restore-shims` now")', True),
        # Split over an implicit concatenation.
        ('emit("then run `idp-cli "\n    "upgrade reapply-extensions`")', True),
        ('raise ValueError("see idp-cli config-list")', True),
        # Documentation is not a printed hint.
        ('def f():\n    """idp-cli status --stack-name s"""', False),
        ('click.option("--x", help="as for `idp-cli deploy`")', False),
        # Not a command: prose about the tool, and a file name.
        ('print("idp-cli requires idp-sdk")', False),
        ('path = "idp-cli-plan.txt"', False),
        ("console.print(f\"[cyan]{hints.command('status', region=r)}[/cyan]\")", False),
    ],
)
def test_the_scan_reports_what_it_should(snippet, reported):
    names = {"status", "upgrade", "config-list", "deploy"}
    assert bool(handwritten_hints(snippet, names)) is reported


@pytest.mark.parametrize(
    "call, expected",
    [
        (
            lambda: hints.command("status", "--batch-id", "b"),
            "idp-cli status --batch-id b",
        ),
        (
            lambda: hints.command(
                "status", "--wait", stack_name="s", region="eu-west-1"
            ),
            "idp-cli status --stack-name s --region eu-west-1 --wait",
        ),
        (
            lambda: hints.command(
                "process", "--manifest", "m.csv", stack_name="<stack>"
            ),
            "idp-cli process --stack-name <stack> --manifest m.csv",
        ),
        # Brackets are escaped for Rich, and only with markup.
        (
            lambda: hints.command("status", stack_name="st[blue]ack"),
            "idp-cli status --stack-name st\\[blue]ack",
        ),
        (
            lambda: hints.command("status", stack_name="st[blue]ack", markup=False),
            "idp-cli status --stack-name st[blue]ack",
        ),
    ],
)
def test_command_names_the_stack_and_region_it_is_given(call, expected):
    assert call() == expected


def test_command_names_the_profile_main_recorded(monkeypatch):
    """`main()` takes --profile out of the arguments before Click sees them, and
    records it, so a printed command still names it."""
    # main() sets AWS_DEFAULT_PROFILE in the process environment; registering it
    # with monkeypatch first makes teardown remove it, so no later test on this
    # worker builds a boto3 session for a profile that does not exist.
    monkeypatch.setenv("AWS_DEFAULT_PROFILE", "placeholder")
    monkeypatch.delenv("AWS_DEFAULT_PROFILE")
    monkeypatch.setattr("sys.argv", ["idp-cli", "status", "--profile", "acct-b"])
    with patch.object(cli_module, "cli"):
        cli_module.main()
    assert hints.invocation_profile() == "acct-b"
    assert (
        hints.command("status", "--wait", stack_name="s", region="eu-west-1")
        == "idp-cli status --stack-name s --region eu-west-1 --profile acct-b --wait"
    )
    monkeypatch.setattr("sys.argv", ["idp-cli", "status"])
    with patch.object(cli_module, "cli"):
        cli_module.main()
    assert hints.command("status") == "idp-cli status"


def test_every_hint_names_a_command_that_exists():
    """A hint built by hints.command names a real command (with its group)."""
    names = []
    for path in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "command"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "hints"
                and node.args
            ):
                first = node.args[0]
                if isinstance(first, ast.Name) and first.id == "REAPPLY":
                    names.append("upgrade reapply-extensions")
                else:
                    assert isinstance(first, ast.Constant), ast.dump(first)
                    names.append(first.value)
    assert len(names) > 20
    for name in names:
        group, *rest = name.split()
        command = cli.commands.get(group)
        assert command is not None, name
        for part in rest:
            command = command.commands.get(part)  # type: ignore[attr-defined]
            assert command is not None, name


# --------------------------------------------------------------------------- #
# Behaviour: commands run with --region print commands that name it
# --------------------------------------------------------------------------- #


def _flat(result) -> str:
    return " ".join(result.output.split())


def _patched_client():
    client = MagicMock()
    return client, (
        patch.object(cli_module, "IDPClient", return_value=client),
        patch("idp_sdk.IDPClient", return_value=client),
    )


def _invoke(client_patches, args):
    first, second = client_patches
    with first, second:
        return CliRunner().invoke(cli, args)


def test_config_activate_points_at_config_list_in_the_same_region():
    client, patches = _patched_client()
    client.config.activate.return_value = SimpleNamespace(
        success=False,
        error="Configuration profile 'clams' does not exist",
        bda_unsent_classes=[],
        bda_orphaned_blueprint_arns=[],
        bda_synced=False,
    )
    result = _invoke(
        patches,
        [
            "config-activate",
            "--stack-name",
            "s",
            "--config-profile",
            "clams",
            "--region",
            "eu-west-1",
        ],
    )
    assert result.exit_code == 1, result.output
    assert "idp-cli config-list --stack-name s --region eu-west-1" in _flat(result)


def test_config_revisions_download_line_names_the_region():
    from idp_sdk.models import ConfigRevisionInfo, ConfigRevisionListResult

    client, patches = _patched_client()
    client.config.revisions.return_value = ConfigRevisionListResult(
        profile="lending",
        count=1,
        revisions=[ConfigRevisionInfo(revision=3, published=True)],
    )
    result = _invoke(
        patches,
        [
            "config-revisions",
            "--stack-name",
            "s",
            "--config-profile",
            "lending",
            "--region",
            "eu-west-1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (
        "idp-cli config-download --stack-name s --region eu-west-1 "
        "--config-profile lending --config-revision <n>" in _flat(result)
    )


def test_generate_manifest_next_steps_name_the_region(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.pdf").write_bytes(b"%PDF-1.4\n")
    output = tmp_path / "m.csv"
    result = CliRunner().invoke(
        cli,
        [
            "generate-manifest",
            "--dir",
            str(tmp_path / "docs"),
            "--output",
            str(output),
            "--region",
            "eu-west-1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (
        f"idp-cli process --stack-name <stack> --region eu-west-1 --manifest {output}"
        in _flat(result)
    )


def _deploy_update(*extra, initiated=False):
    from idp_sdk._core.host_value_drift import HostValuePlan
    from idp_sdk._core.upgrade import FunctionState, UpgradePlan

    plan = UpgradePlan(stack_name="S", status="UPDATE_COMPLETE")
    plan.deployed_version = (0, 6, 18)
    plan.target_version = (0, 7, 0)
    # An upgrade from zip functions, so the shim is checked for after a --wait.
    plan.to_shim = [
        FunctionState("F", "S-F-1", "Zip", "index.handler", "python3.12", [])
    ]
    client = MagicMock()
    client.stack.check_in_progress.return_value = None
    client.stack.exists.return_value = True
    client.stack.deploy.return_value = SimpleNamespace(
        success=not initiated,
        status="INITIATED" if initiated else "UPDATE_COMPLETE",
        operation="UPDATE",
        outputs={},
        error=None,
    )
    client.upgrade.check.return_value = plan
    client.upgrade.shimmed_functions.return_value = [SimpleNamespace(name="S-F-1")]
    client.upgrade.host_values.return_value = HostValuePlan(host="S")
    client.upgrade.reapply_extensions.return_value = []
    with patch.object(cli_module, "IDPClient", return_value=client):
        return CliRunner().invoke(
            cli,
            [
                "deploy",
                "--stack-name",
                "S",
                "--template-url",
                "https://x/t.yaml",
                "--region",
                "eu-west-1",
                *extra,
            ],
        )


def test_deploy_next_steps_name_the_region():
    result = _deploy_update("--wait")
    flat = _flat(result)
    assert (
        "idp-cli run-inference --stack-name S --region eu-west-1 --manifest docs.csv"
        in flat
    )
    # The shim report after an update names the remedy in the same Region.
    assert "idp-cli upgrade restore-shims --stack-name S --region eu-west-1" in flat


def test_deploy_without_wait_names_the_region_in_the_wait_command():
    result = _deploy_update(initiated=True)
    assert "idp-cli deploy --stack-name S --region eu-west-1 --wait" in _flat(result)
