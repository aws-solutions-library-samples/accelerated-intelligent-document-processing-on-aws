# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli upgrade`` — check an in-place upgrade before it runs, and recover after one.

``check`` prints the plan ``IDPClient.upgrade.check`` returns: what the update will do
to the previous release's functions, and every reason it would be refused.
``restore-shims`` removes the upgrade shim from functions a failed rollback left it on.
``idp-cli deploy`` runs the same check before it updates an existing stack
(:func:`preflight`). The logic is in ``idp_sdk._core.upgrade``.
"""

from __future__ import annotations

import sys
from typing import Any, Callable, Optional

import click
from rich.console import Console
from rich.markup import escape

console = Console()


def _client(stack_name: str, region: Optional[str]):
    from idp_sdk import IDPClient

    return IDPClient(stack_name=stack_name, region=region)


def print_plan(plan: Any, emit: Callable[[str], None]) -> None:
    for line in plan.lines():
        if line.startswith("Refused: "):
            emit(f"[red]✗ {escape(line[len('Refused: ') :])}[/red]")
        elif line.startswith("Note: "):
            emit(f"[yellow]⚠ {escape(line[len('Note: ') :])}[/yellow]")
        else:
            emit(escape(line))


def preflight(
    client: Any,
    stack_name: str,
    template_path: Optional[str],
    template_url: Optional[str],
    emit: Callable[[str], None],
) -> Any:
    """The upgrade check ``idp-cli deploy`` runs before updating ``stack_name``.

    Prints the plan and returns it; the caller stops when ``plan.ok`` is False. A
    check that cannot run (no permission, the template unreadable) is printed as a
    note and returns None: the stack's own preflight still refuses at the start of
    the update.
    """
    emit("[bold]Upgrade pre-flight[/bold]")
    try:
        plan = client.upgrade.check(
            stack_name=stack_name,
            template_path=template_path,
            template_url=template_url,
        )
    except Exception as error:  # noqa: BLE001 - the update itself still checks
        emit(
            f"[yellow]⚠ The upgrade pre-flight could not run ({escape(str(error))}); "
            "the stack's own preflight checks at the start of the update.[/yellow]"
        )
        return None
    print_plan(plan, emit)
    return plan


def after_update(client: Any, stack_name: str, emit: Callable[[str], None]) -> None:
    """After an update, report any function still carrying the shim."""
    try:
        left = client.upgrade.shimmed_functions(stack_name=stack_name)
    except Exception as error:  # noqa: BLE001 - a report, not a gate
        emit(
            f"[yellow]⚠ Could not check for the upgrade shim: {escape(str(error))}[/yellow]"
        )
        return
    if left:
        emit(
            f"[red]✗ {len(left)} functions still carry the upgrade shim: "
            + escape(", ".join(f.name for f in left))
            + f". Run `idp-cli upgrade restore-shims --stack-name {escape(stack_name)}`.[/red]"
        )
    else:
        emit("[green]✓ No function of the stack carries the upgrade shim.[/green]")


stack_option = click.option(
    "--stack-name", required=True, help="CloudFormation stack name"
)
region_option = click.option("--region", help="AWS region (optional)")


@click.group(name="upgrade")
def upgrade():
    """Check an in-place upgrade before it runs, and recover after a failed one.

    An upgrade is one ordinary stack update (`idp-cli deploy` on an existing stack,
    or the console). See docs/deployment.md, "Updating an Existing Stack".
    """


@upgrade.command(name="check")
@stack_option
@click.option(
    "--template-url", help="The template the update will deploy (S3 or HTTPS URL)"
)
@click.option(
    "--template-path",
    type=click.Path(exists=True, dir_okay=False),
    help="The template the update will deploy (local file)",
)
@region_option
def check(
    stack_name: str,
    template_url: Optional[str],
    template_path: Optional[str],
    region: Optional[str],
):
    """Print the upgrade plan for a stack; exit 1 if the update would be refused.

    Without a template only the stack-side checks run: its state, its release, and
    any function still carrying the upgrade shim.
    """
    client = _client(stack_name, region)
    plan = client.upgrade.check(
        stack_name=stack_name, template_path=template_path, template_url=template_url
    )
    print_plan(plan, console.print)
    if not plan.ok:
        sys.exit(1)
    console.print("[green]✓ Nothing refuses this update.[/green]")


@upgrade.command(name="restore-shims")
@stack_option
@click.option("--yes", is_flag=True, help="Do not ask for confirmation")
@region_option
def restore_shims(stack_name: str, yes: bool, region: Optional[str]):
    """Remove the upgrade shim from every function of the stack that carries it.

    A function carries the shim only during an upgrade, or after a rollback whose
    undo failed; while it does, CloudFormation's Deletes to it are skipped.
    """
    client = _client(stack_name, region)
    left = client.upgrade.shimmed_functions(stack_name=stack_name)
    if not left:
        console.print(
            "[green]✓ No function of the stack carries the upgrade shim.[/green]"
        )
        return
    for function in left:
        console.print(f"  {escape(function.identity)} ({escape(function.name)})")
    if not yes and not click.confirm(
        f"Remove the upgrade shim from these {len(left)} functions?"
    ):
        sys.exit(1)
    restored = client.upgrade.restore_shims(stack_name=stack_name)
    failed = [r for r in restored if r.get("status") != "Successful"]
    for record in restored:
        console.print(
            f"  {escape(record['name'])}: handler {escape(record['handler'])} ({record.get('status')})"
        )
    if failed:
        console.print(f"[red]✗ {len(failed)} restores did not complete.[/red]")
        sys.exit(1)
    console.print(f"[green]✓ Restored {len(restored)} functions.[/green]")
