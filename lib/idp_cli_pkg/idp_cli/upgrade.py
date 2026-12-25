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
from typing import Any, Callable, List, Optional, Tuple

import click
from rich.console import Console
from rich.markup import escape

from . import hints

console = Console()

#: ``idp_cli.cli._deploy_terraform``, set by :func:`configure` when the CLI is
#: assembled; ``upgrade check --terraform-dir`` runs it with ``plan_only=True``.
_TERRAFORM_DEPLOY: Optional[Callable[..., bool]] = None


def configure(deploy_terraform: Callable[..., bool]) -> None:
    global _TERRAFORM_DEPLOY
    _TERRAFORM_DEPLOY = deploy_terraform


def _client(stack_name: str, region: Optional[str]):
    from idp_sdk import IDPClient

    return IDPClient(stack_name=stack_name, region=region)


def print_plan(plan: Any, emit: Callable[[str], None]) -> None:
    print_lines(plan.lines(), emit)


def print_lines(lines: List[str], emit: Callable[[str], None]) -> None:
    for line in lines:
        if line.startswith("Refused: "):
            emit(f"[red]✗ {escape(line[len('Refused: ') :])}[/red]")
        elif line.startswith(("Note: ", "Left stale: ", "Still stale: ")):
            text = line.split(": ", 1)[1] if line.startswith("Note: ") else line
            emit(f"[yellow]⚠ {escape(text)}[/yellow]")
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


def _extension_args(*extension_ids: str) -> List[str]:
    """``--extension <id>`` for each id, for an `upgrade reapply-extensions` hint."""
    return [part for eid in extension_ids for part in ("--extension", str(eid))]


#: The command that applies extensions again after a host update.
REAPPLY = "upgrade reapply-extensions"


def print_host_value_plan(
    plan: Any, emit: Callable[[str], None], allow_stale: bool = False
) -> None:
    emit("[bold]Host values for extensions[/bold]")
    print_lines(plan.lines(allow_stale=allow_stale), emit)


def host_value_preflight(
    client: Any,
    stack_name: str,
    template_path: Optional[str],
    template_url: Optional[str],
    emit: Callable[[str], None],
    parameters: Optional[dict] = None,
    allow_stale: bool = False,
    will_reapply: bool = True,
    region: Optional[str] = None,
) -> Tuple[Any, bool]:
    """The host-value pre-flight ``idp-cli deploy`` runs before updating a host.

    Returns ``(plan, proceed)``. ``proceed`` is False when an affected extension
    cannot be applied again after the update (``will_reapply`` False means this run
    will not re-apply anything, which makes every affected extension such a case)
    and ``allow_stale`` is not set, or when CloudFormation would refuse the update.
    With ``allow_stale`` it prints exactly which extensions and values stay stale.
    A pre-flight that cannot run is a note and proceeds: it is a prediction, and the
    re-apply after the update compares the values themselves.
    """
    try:
        plan = client.upgrade.host_values(
            stack_name=stack_name,
            template_path=template_path,
            template_url=template_url,
            parameters=parameters,
        )
    except Exception as error:  # noqa: BLE001 - a prediction, not the update
        reapply = hints.command(REAPPLY, stack_name=stack_name, region=region)
        emit(
            f"[yellow]⚠ The host-value pre-flight could not run ({escape(str(error))}). "
            f"After the update, run `{reapply}`, which finds any extension left with "
            "an old value.[/yellow]"
        )
        return None, True
    if not will_reapply:
        for affected in plan.affected:
            if not affected.problem:
                reapply_text = hints.command(
                    REAPPLY, stack_name=stack_name, region=region, markup=False
                )
                affected.problem = (
                    "this deploy does not wait for the update, so it cannot re-apply "
                    f"it afterwards; pass --wait, or run `{reapply_text}` once the "
                    "update completes"
                )
    print_host_value_plan(plan, emit, allow_stale=allow_stale)
    if plan.hard_refusals:
        return plan, False
    if plan.blocked:
        if not allow_stale:
            emit(
                "[red]✗ Refused: an extension that reads a changing host value cannot "
                "be applied again after the update. Fix the cause above, or pass "
                "--allow-stale-extensions to update anyway and leave it with the old "
                "value.[/red]"
            )
            return plan, False
        emit(
            "[yellow]⚠ --allow-stale-extensions: the update goes ahead, and these "
            "extensions stay stale until they are applied again:[/yellow]"
        )
        for line in plan.stale_lines():
            emit(f"[yellow]  {escape(line)}[/yellow]")
    return plan, True


def reapply_after_update(
    client: Any,
    stack_name: str,
    plan: Any,
    emit: Callable[[str], None],
    region: Optional[str] = None,
) -> bool:
    """After a host update, re-apply each extension a changed value affects.

    Returns True when every re-apply succeeded (or none was needed)."""
    if plan is None or getattr(plan, "before", None) is None:
        return True
    emit("[bold]Re-applying extensions whose host values changed[/bold]")
    try:
        results = client.upgrade.reapply_extensions(stack_name=stack_name, plan=plan)
    except Exception as error:  # noqa: BLE001 - reported, with the command to retry
        emit(
            f"[red]✗ The re-apply could not run ({escape(str(error))}). Run "
            f"`{hints.command(REAPPLY, stack_name=stack_name, region=region)}`.[/red]"
        )
        return False
    return print_reapply_results(results, stack_name, emit, region=region)


def print_reapply_results(
    results: List[Any],
    stack_name: str,
    emit: Callable[[str], None],
    region: Optional[str] = None,
) -> bool:
    if not results:
        emit("[green]✓ No host value an installed extension reads changed.[/green]")
        return True
    for result in results:
        if result.outcome == "skipped":
            colour, mark = "yellow", "⚠"
        else:
            colour, mark = ("green", "✓") if result.ok else ("red", "✗")
        emit(f"[{colour}]{mark} {escape(result.text())}[/{colour}]")
    failed = [r for r in results if not r.ok]
    if failed:
        reapply = hints.command(
            REAPPLY,
            *_extension_args(*(r.feature_id for r in failed)),
            stack_name=stack_name,
            region=region,
        )
        emit(
            f"[red]✗ {len(failed)} extension(s) still hold the old values. Fix the "
            f"cause above, then run `{reapply}`.[/red]"
        )
    return not failed


def after_update(
    client: Any,
    stack_name: str,
    emit: Callable[[str], None],
    region: Optional[str] = None,
) -> None:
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
            + ". Run `"
            + hints.command(
                "upgrade restore-shims", stack_name=stack_name, region=region
            )
            + "`.[/red]"
        )
    else:
        emit("[green]✓ No function of the stack carries the upgrade shim.[/green]")


stack_option = click.option(
    "--stack-name", required=True, help="CloudFormation stack name"
)
region_option = click.option("--region", help="AWS region (optional)")
allow_stale_option = click.option(
    "--allow-stale-extensions",
    is_flag=True,
    help="Update even when an installed extension that reads a host value the "
    "update changes cannot be applied again afterwards; prints which extensions "
    "and values stay stale.",
)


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
@click.option(
    "--terraform-dir",
    type=click.Path(file_okay=False),
    help="For a Terraform deployment: the directory it is deployed from. The "
    "check then plans the update with `idp-cli deploy --terraform "
    "--terraform-plan-only` and applies nothing",
)
@click.option(
    "--terraform-module-url",
    help="The Terraform module zip the update will deploy (with --terraform-dir; "
    "default: the latest published module for the Region)",
)
@click.option(
    "--terraform-module-version",
    help="A published Terraform module version (X.Y.Z) the update will deploy "
    "(with --terraform-dir)",
)
@click.option(
    "--terraform-bin",
    default="terraform",
    show_default=True,
    help="Terraform binary: terraform, tofu, or a path (with --terraform-dir)",
)
@click.option(
    "--terraform-assume-role-arn",
    help="The IAM role the deployment's providers assume (with --terraform-dir)",
)
@allow_stale_option
@region_option
def check(
    stack_name: str,
    template_url: Optional[str],
    template_path: Optional[str],
    terraform_dir: Optional[str],
    terraform_module_url: Optional[str],
    terraform_module_version: Optional[str],
    terraform_bin: str,
    terraform_assume_role_arn: Optional[str],
    allow_stale_extensions: bool,
    region: Optional[str],
):
    """Print the upgrade plan for a stack; exit 1 if the update would be refused.

    With a template it also names the installed extensions that read a host value
    the update changes (from a change set of the update, deleted afterwards), and
    refuses when one of them cannot be applied again after the update.

    Without a template only the stack-side checks run: its state, its release, any
    function still carrying the upgrade shim, and any installed extension already
    holding a host value other than the one the stack publishes now.

    A Terraform deployment is checked with --terraform-dir: the update is planned
    against its state, with every guard `idp-cli deploy --terraform` applies
    (stateful and retained resources, the awscc adoption, dependency cycles,
    extensions' host values), the plan is written to idp-cli-plan.txt there, and
    nothing is applied. Without it, a Terraform deployment's label stack is
    refused, since the CloudFormation checks would read nothing of it.
    """
    if terraform_dir:
        if template_url or template_path:
            console.print(
                "[red]✗ --terraform-dir checks a Terraform deployment; "
                "--template-url and --template-path are for a CloudFormation stack. "
                "Pass --terraform-module-url for the module instead.[/red]"
            )
            sys.exit(1)
        if _TERRAFORM_DEPLOY is None:
            raise RuntimeError("idp_cli.upgrade used before idp_cli.cli configured it")
        ok = _TERRAFORM_DEPLOY(
            stack_name=stack_name,
            admin_email=None,
            parameters=None,
            region=region,
            module_url=terraform_module_url,
            module_version=terraform_module_version,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            unsupported=[],
            assume_role_arn=terraform_assume_role_arn,
            allow_stale_extensions=allow_stale_extensions,
            plan_only=True,
        )
        if not ok:
            sys.exit(1)
        console.print("[green]✓ Nothing refuses this update.[/green]")
        return
    if any((terraform_module_url, terraform_module_version, terraform_assume_role_arn)):
        console.print(
            "[red]✗ The --terraform-* options are used with --terraform-dir.[/red]"
        )
        sys.exit(1)
    client = _client(stack_name, region)
    plan = client.upgrade.check(
        stack_name=stack_name, template_path=template_path, template_url=template_url
    )
    print_plan(plan, console.print)
    if getattr(plan, "terraform", False):
        sys.exit(1)
    ok = plan.ok
    if template_path or template_url:
        _, proceed = host_value_preflight(
            client,
            stack_name,
            template_path,
            template_url,
            console.print,
            allow_stale=allow_stale_extensions,
            region=region,
        )
        ok = ok and proceed
    else:
        ok = _print_stale(client, stack_name, region) and ok
    if not ok:
        sys.exit(1)
    console.print("[green]✓ Nothing refuses this update.[/green]")


def _print_stale(client: Any, stack_name: str, region: Optional[str] = None) -> bool:
    """Report extensions already holding an old host value; False if any does."""
    try:
        stale = client.upgrade.stale_extensions(stack_name=stack_name)
    except Exception as error:  # noqa: BLE001 - a report
        console.print(
            f"[yellow]⚠ Whether an extension holds an old host value could not be "
            f"checked ({escape(str(error))}).[/yellow]"
        )
        return True
    for extension, names, unknown in stale:
        if names:
            console.print(
                f"[red]✗ {escape(extension.feature_id)} ({escape(extension.stack_name)}) "
                f"holds an old value of {escape(', '.join(names))}. Run "
                f"`{hints.command(REAPPLY, stack_name=stack_name, region=region)}`.[/red]"
            )
        if unknown:
            console.print(
                f"[yellow]⚠ {escape(extension.feature_id)}: whether its value of "
                f"{escape(', '.join(unknown))} is current is not known: its stack's "
                "last update rolled back, or Parameter Store's history no longer "
                "holds the value it read. Apply it again to be sure: "
                f"`{hints.command(REAPPLY, *_extension_args(extension.feature_id), stack_name=stack_name, region=region)}`."
                "[/yellow]"
            )
    return not any(names for _, names, _ in stale)


@upgrade.command(name="reapply-extensions")
@stack_option
@click.option(
    "--extension",
    "extension_ids",
    multiple=True,
    help="The feature id of an extension to re-apply (repeatable). Default: every "
    "extension holding a host value other than the one the stack publishes now.",
)
@click.option(
    "--host-value-source",
    type=click.Choice(["ssm"]),
    help="Also switch the extension to read host values from Parameter Store "
    "(HostValueSource=ssm). With equal values this replaces nothing.",
)
@click.option(
    "--keep-exports",
    is_flag=True,
    help="Without --extension, do not switch the extensions still on "
    "HostValueSource=exports to ssm. By default they are switched when the host "
    "publishes the Parameter Store contract.",
)
@region_option
def reapply_extensions(
    stack_name: str,
    extension_ids: tuple,
    host_value_source: Optional[str],
    keep_exports: bool,
    region: Optional[str],
):
    """Apply installed extensions again with the template each runs now.

    Each extension stack is updated with the template it is running
    (GetTemplate, Original stage, staged in S3) and every parameter's previous value,
    which makes CloudFormation read its host values from Parameter Store again. Run
    it after a host update made in the CloudFormation console; `idp-cli deploy` runs
    it itself. Without --extension it also switches every extension still on
    HostValueSource=exports to ssm once the host publishes the Parameter Store
    contract (/idp/<host>/ContractVersion), so it stops importing the host's exports;
    --keep-exports leaves them. Never uninstall and reinstall an extension to the
    same end: that deletes the data its stack holds.
    """
    client = _client(stack_name, region)
    if host_value_source and not extension_ids:
        console.print("[red]✗ --host-value-source needs --extension.[/red]")
        sys.exit(1)
    results = client.upgrade.reapply_extensions(
        stack_name=stack_name,
        extension_ids=list(extension_ids) or None,
        host_value_source=host_value_source,
        stale=not extension_ids,
        switch_to_ssm=not keep_exports,
    )
    if not print_reapply_results(results, stack_name, console.print, region=region):
        sys.exit(1)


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
            f"  {escape(record['name'])}: handler {escape(record['handler'])} "
            f"({escape(str(record.get('status')))})"
        )
    if failed:
        console.print(f"[red]✗ {len(failed)} restores did not complete.[/red]")
        sys.exit(1)
    console.print(f"[green]✓ Restored {len(restored)} functions.[/green]")
