# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli terraform ...`` — commands that apply only to Terraform deployments.

``idp-cli terraform migrate-from-genai-idp-terraform <phase>`` moves a deployment
of the separate ``awslabs/genai-idp-terraform`` implementation onto this
repository's published Terraform module in place, keeping its buckets, tables,
KMS key and Cognito user pool. Each phase is a thin call into
``IDPClient.terraform.migrate_from_genai_idp_terraform``; see
``docs/terraform-migration.md``. Machine-readable output (``--json``) goes to
stdout verbatim; everything else goes to stderr.
"""

from __future__ import annotations

import sys
from typing import Any, Callable, Dict, NoReturn, Optional, Tuple

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

err_console = Console(stderr=True)

# The per-region default templates and the region resolver live in `idp_cli.cli`,
# which imports this module to register the group; `cli` hands them over with
# `configure` rather than this module importing `cli` back.
_TEMPLATE_URLS: Dict[str, str] = {}
_REGION_RESOLVER: Optional[Callable[[Optional[str]], str]] = None


def configure(
    template_urls: Dict[str, str], resolve_region: Callable[[Optional[str]], str]
) -> None:
    global _REGION_RESOLVER
    _TEMPLATE_URLS.clear()
    _TEMPLATE_URLS.update(template_urls)
    _REGION_RESOLVER = resolve_region


def _resolve_region(region: Optional[str]) -> str:
    if _REGION_RESOLVER is None:
        raise RuntimeError("idp_cli.terraform used before idp_cli.cli configured it")
    return _REGION_RESOLVER(region)


GROUP_HELP = "Commands for Terraform deployments of the accelerator."
MIGRATE_HELP = """Move a genai-idp-terraform deployment onto this module, in place.

For deployments made with the separate awslabs/genai-idp-terraform repository.
The new deployment adopts the old one's buckets, tables, KMS key and Cognito user
pool (users keep their passwords) and recreates everything else. Run the phases
in order: plan, check-retention, freeze, fix-config, adopt-user-pool, apply,
then (after verifying the new deployment) detach and check-destroy. An old
deployment with upstream's MCP integration runs remove-mcp before plan. Every
phase that changes something is a dry run unless given --apply. See
docs/terraform-migration.md.
"""


def _client(stack_name: str, region: Optional[str]):
    from idp_sdk import IDPClient

    return IDPClient(stack_name=stack_name, region=_resolve_region(region))


def _migration(stack_name: str, region: Optional[str]):
    return _client(stack_name, region).terraform.migrate_from_genai_idp_terraform


def _fail(message: str, code: int = 1) -> NoReturn:
    err_console.print(f"[red]✗ {escape(message)}[/red]")
    sys.exit(code)


def _emit_json(model: Any) -> None:
    click.echo(model.model_dump_json(indent=2))


def _print_step(result, apply_flag: bool) -> None:
    """Human output for a phase result, on stderr."""
    review = result.details.get("review") or []
    if review:
        err_console.print("[bold]In-place changes to review:[/bold]")
        for line in review:
            err_console.print(f"  {escape(line)}")
    if result.changes:
        head = (
            "Changed"
            if result.applied
            else ("Would change" if not apply_flag else "Planned")
        )
        err_console.print(f"[bold]{head}:[/bold]")
        for line in result.changes:
            err_console.print(f"  {escape(line)}")
    elif not result.findings:
        err_console.print("Nothing to change.")
    for line in result.notes:
        err_console.print(f"[dim]{escape(line)}[/dim]")
    if result.backup_path:
        err_console.print(f"Backup: {escape(result.backup_path)}")
    if result.back_out:
        err_console.print("[bold]To undo:[/bold]")
        for line in result.back_out:
            err_console.print(f"  {escape(line)}")
    for line in result.findings:
        err_console.print(f"[red]✗ {escape(line)}[/red]")
    if result.ok:
        if result.changes and not result.applied and not apply_flag:
            err_console.print(
                "[yellow]Dry run: pass --apply to make these changes.[/yellow]"
            )
        else:
            err_console.print(f"[green]✓ {escape(result.phase)}: OK[/green]")


def _finish(result, as_json: bool, apply_flag: bool = False) -> None:
    if as_json:
        _emit_json(result)
    else:
        _print_step(result, apply_flag)
    if not result.ok:
        sys.exit(1)


stack_option = click.option(
    "--stack-name",
    required=True,
    help="Name of the NEW deployment (its label stack; at most 25 characters)",
)
region_option = click.option("--region", help="AWS region")
dir_option = click.option(
    "--terraform-dir",
    help="The new deployment's root configuration directory "
    "(default: ./idp-terraform/<stack-name>)",
)
bin_option = click.option(
    "--terraform-bin",
    default="terraform",
    show_default=True,
    help="Terraform binary: terraform, tofu, or a path",
)
apply_option = click.option(
    "--apply", "apply_", is_flag=True, help="Make the changes (default is a dry run)"
)
json_option = click.option(
    "--json", "as_json", is_flag=True, help="Print JSON to stdout"
)
accept_option = click.option(
    "--accept-expiry",
    multiple=True,
    metavar="KIND",
    help="Adopt a bucket even though the module's expiry rules would delete objects "
    "or noncurrent versions already in it, or have a period this command cannot "
    "evaluate (KIND is the bucket kind, e.g. logging_bucket). Repeatable.",
)
ignore_document_option = click.option(
    "--ignore-document",
    "ignore_documents",
    multiple=True,
    metavar="KEY",
    help="A document (its object key) that has not finished and that you have "
    "decided to abandon, so it does not block. Repeatable.",
)


@click.group(name="terraform", help=GROUP_HELP)
def terraform():
    pass


@terraform.command(name="adopt-awscc")
@click.option(
    "--terraform-dir",
    required=True,
    type=click.Path(exists=True, file_okay=False),
    help="Your root configuration directory (where you run terraform plan)",
)
@click.option(
    "--module",
    "module_path",
    required=True,
    type=click.Path(exists=True),
    help="The NEW module: its directory, its zip, or its idp-terraform.json",
)
@click.option(
    "--module-address",
    default="module.idp",
    show_default=True,
    help="Where your root configuration calls the module",
)
@bin_option
@apply_option
@json_option
def adopt_awscc_cmd(
    terraform_dir: str,
    module_path: str,
    module_address: str,
    terraform_bin: str,
    apply_: bool,
    as_json: bool,
):
    """Prepare your own root configuration for a module without awscc resources.

    Only for a deployment whose root configuration you wrote yourself;
    `idp-cli deploy --terraform` does this on its own. Earlier modules created some
    resources through the awscc provider, and newer ones write them with the aws
    provider, which Terraform cannot move between. This writes
    idp-adopt-awscc.tf (one import block per adopted resource) into
    --terraform-dir and, with --apply, removes the old awscc addresses from state.
    Nothing in AWS changes. Then run terraform plan: it must import every address
    in that file and replace none, and apply it. See docs/terraform.md.
    """
    from idp_sdk import IDPClient, IDPError

    try:
        result = IDPClient().terraform.adopt_awscc(
            terraform_dir,
            module_path,
            module_address=module_address,
            terraform_bin=terraform_bin,
            apply=apply_,
        )
    except (IDPError, ValueError) as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@terraform.command(name="rewrite-dependencies")
@click.option(
    "--terraform-dir",
    required=True,
    type=click.Path(exists=True, file_okay=False),
    help="Your root configuration directory (where you run terraform plan)",
)
@bin_option
@apply_option
@click.option(
    "--awscc-adopted",
    is_flag=True,
    help="Confirm `terraform adopt-awscc --apply` has already run. Needed only when "
    "the state holds awscc resources and the installed module carries no "
    "idp-terraform.json saying which of them it adopts",
)
@click.option(
    "--clear-declared",
    is_flag=True,
    help="The second rewrite, for a plan that still reports Error: Cycle after the "
    "first (a state written by 0.6.15 or 0.6.16): remove every recorded "
    "dependency of each resource the configuration declares",
)
@json_option
def rewrite_dependencies_cmd(
    terraform_dir: str,
    terraform_bin: str,
    apply_: bool,
    awscc_adopted: bool,
    clear_declared: bool,
    as_json: bool,
):
    """Clear the Error: Cycle an upgrade's plan reports, for your own root configuration.

    Only for a deployment whose root configuration you wrote yourself;
    `idp-cli deploy --terraform` does this on its own. Run it after terraform
    plan reports Error: Cycle on an upgrade: it removes the dependencies the state
    recorded on resources the configuration no longer declares (with --apply,
    after writing a backup of the state; without, it counts them), reading the
    modules terraform init installed. Run terraform adopt-awscc --apply first
    when the deployment held awscc resources. Then plan again; if it still
    reports the cycle, run this again with --clear-declared, which removes every
    recorded dependency of the resources the configuration declares. See
    docs/terraform.md.
    """
    from idp_sdk import IDPClient, IDPError

    try:
        result = IDPClient().terraform.rewrite_dependencies(
            terraform_dir,
            terraform_bin=terraform_bin,
            apply=apply_,
            awscc_adopted=awscc_adopted,
            clear_declared=clear_declared,
        )
    except (IDPError, ValueError) as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@terraform.group(name="migrate-from-genai-idp-terraform", help=MIGRATE_HELP)
def migrate():
    pass


@migrate.command(name="remove-mcp")
@stack_option
@region_option
@bin_option
@click.option(
    "--old-terraform-dir",
    required=True,
    type=click.Path(exists=True, file_okay=False),
    help="The old deployment's directory, where the targeted destroy runs",
)
@apply_option
@json_option
def remove_mcp_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_bin: str,
    old_terraform_dir: str,
    apply_: bool,
    as_json: bool,
):
    """Before plan: destroy the old deployment's MCP integration (checked first)."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).remove_mcp(
            old_terraform_dir, terraform_bin, apply=apply_
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="plan")
@stack_option
@region_option
@click.option(
    "--old-state",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="The old deployment's terraform.tfstate, or `terraform state pull` output",
)
@click.option(
    "--admin-email",
    required=True,
    help="The new deployment's admin user. An existing user of exactly this name "
    "(case-sensitive) in the old pool is adopted.",
)
@click.option("--parameters", help="Stack parameters, as for `idp-cli deploy`")
@click.option(
    "--terraform-module-url",
    help="Terraform module zip URL (default: the latest module for the region)",
)
@dir_option
@bin_option
@click.option(
    "--terraform-assume-role-arn", help="An IAM role the aws and awscc providers assume"
)
@json_option
def plan_cmd(
    stack_name: str,
    region: Optional[str],
    old_state: str,
    admin_email: str,
    parameters: Optional[str],
    terraform_module_url: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    terraform_assume_role_arn: Optional[str],
    as_json: bool,
):
    """Map the old state to the module and write adopt.tf (changes nothing in AWS).

    Writes the new deployment's main.tf and terraform.tfvars, runs `terraform
    init`, and writes adopt.tf plus genai-idp-terraform-migration/ (the plan the
    later phases read, and the addresses to detach from the old state). Refuses an
    old resource that holds data and has no verdict.
    """
    from idp_sdk import IDPError, default_terraform_pointer_url

    from .parameters import parse_parameters

    try:
        region = _resolve_region(region)
        pointer_url = None
        if not terraform_module_url:
            if region not in _TEMPLATE_URLS:
                _fail(
                    f"Region '{region}' has no published Terraform module; pass "
                    "--terraform-module-url"
                )
            pointer_url = default_terraform_pointer_url(_TEMPLATE_URLS[region], None)
        params = parse_parameters(
            parameters,
            on_warning=lambda m: err_console.print(f"[yellow]⚠ {escape(m)}[/yellow]"),
        )
        result = _migration(stack_name, region).plan(
            old_state,
            admin_email,
            params,
            module_url=terraform_module_url,
            pointer_url=pointer_url,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            assume_role_arn=terraform_assume_role_arn,
        )
    except (IDPError, ValueError) as e:
        _fail(str(e))
    if as_json:
        _emit_json(result)
        return
    table = Table(show_header=True, header_style="bold blue")
    table.add_column("Verdict")
    table.add_column("Old address", style="cyan")
    table.add_column("New address")
    table.add_column("Evidence")
    shown = [r for r in result.resources if r.verdict != "bucket-or-table-setting"]
    for r in shown:
        if r.verdict == "recreate" and r.kind == r.old_type:
            continue
        table.add_row(
            escape(r.verdict),
            escape(r.old_address),
            escape(r.new_address or "-"),
            escape(r.evidence),
        )
    err_console.print(table)
    generic = sum(
        1 for r in result.resources if r.verdict == "recreate" and r.kind == r.old_type
    )
    settings = sum(
        1 for r in result.resources if r.verdict == "bucket-or-table-setting"
    )
    err_console.print(
        f"{escape(str(result.import_count))} import blocks in adopt.tf; the user "
        f"pool is imported by adopt-user-pool. {escape(str(settings))} settings of "
        f"kept buckets and tables are detached with them; {escape(str(generic))} "
        "other resources are destroyed with the old "
        "deployment and recreated by the module."
    )
    if result.parameters:
        err_console.print(
            "Parameters written to terraform.tfvars: "
            + escape(
                ", ".join(f"{k}={v}" for k, v in sorted(result.parameters.items()))
            )
        )
    for w in result.warnings:
        err_console.print(f"[yellow]⚠ {escape(w)}[/yellow]")
    for role, path in result.files.items():
        err_console.print(f"  {escape(role)}: {escape(path)}")
    err_console.print(
        "[bold]After the new deployment is verified, detach these from the old state[/bold] "
        "(the `detach` phase runs this for you):"
    )
    for line in result.detach_commands:
        err_console.print(f"  {escape(line)}")


@migrate.command(name="check-retention")
@stack_option
@region_option
@dir_option
@accept_option
@json_option
def check_retention_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    accept_expiry: Tuple[str, ...],
    as_json: bool,
):
    """Compare each adopted bucket's oldest object with the module's expiry rule."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).check_retention(
            terraform_dir, accept_expiry
        )
    except IDPError as e:
        _fail(str(e))
    if not as_json:
        table = Table(show_header=True, header_style="bold blue")
        for col in (
            "Bucket kind",
            "Bucket",
            "Expires after (days)",
            "Oldest object (days)",
            "Noncurrent expire after (days)",
            "Oldest noncurrent (days)",
            "",
        ):
            table.add_column(col)

        def cell(value, none: str) -> str:
            return str(value if value is not None else none)

        for row in result.details.get("buckets", []):
            table.add_row(
                escape(row["kind"]),
                escape(row["bucket"]),
                escape(cell(row["expiryDays"], "never")),
                escape(cell(row["oldestObjectAgeDays"], "empty")),
                escape(cell(row.get("noncurrentExpiryDays"), "never")),
                escape(
                    cell(
                        row.get("oldestNoncurrentAgeDays"),
                        "none"
                        if row.get("versioning") != "never enabled"
                        else "unversioned",
                    )
                ),
                "[green]ok[/green]"
                if row["ok"]
                else (
                    "[red]cannot evaluate[/red]"
                    if row.get("unresolved")
                    else "[red]would expire[/red]"
                ),
            )
            # A rule scoped to a key prefix, checked against the objects under it.
            for scoped in row.get("prefixRules", []):
                table.add_row(
                    "",
                    escape(f"  under {scoped['prefix']}"),
                    escape(cell(scoped["expiryDays"], "never")),
                    escape(cell(scoped["oldestObjectAgeDays"], "empty")),
                    escape(cell(scoped["noncurrentExpiryDays"], "never")),
                    escape(cell(scoped["oldestNoncurrentAgeDays"], "none")),
                    "",
                )
        err_console.print(table)
    _finish(result, as_json)


@migrate.command(name="freeze")
@stack_option
@region_option
@dir_option
@apply_option
@click.option("--wait", is_flag=True, help="Wait until no document is in flight")
@click.option("--timeout", default=1800, show_default=True, help="Seconds to wait")
@ignore_document_option
@json_option
def freeze_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    apply_: bool,
    wait: bool,
    timeout: int,
    ignore_documents: Tuple[str, ...],
    as_json: bool,
):
    """Disable the old deployment's upload rule; report documents in flight."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).freeze(
            terraform_dir,
            apply=apply_,
            wait=wait,
            timeout_seconds=timeout,
            ignore_documents=ignore_documents,
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="fix-config")
@stack_option
@region_option
@dir_option
@apply_option
@click.option(
    "--restore",
    type=click.Path(exists=True, dir_okay=False),
    help="Write the rows of a backup this phase made back to the table",
)
@click.option(
    "--restore-after-apply",
    is_flag=True,
    help=(
        "With --restore, write the backup back even though the new deployment has "
        "already recorded a revision history for its profiles (after the first "
        "apply). That discards the history; restore-config is the usual remedy"
    ),
)
@json_option
def fix_config_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    apply_: bool,
    restore: Optional[str],
    restore_after_apply: bool,
    as_json: bool,
):
    """Back up, then remove the revision counters from the old Config# rows."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).fix_config(
            terraform_dir,
            apply=apply_,
            restore=restore,
            restore_after_apply=restore_after_apply,
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="adopt-user-pool")
@stack_option
@region_option
@dir_option
@bin_option
@apply_option
@json_option
def adopt_user_pool_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    apply_: bool,
    as_json: bool,
):
    """Import the user pool into the new state and normalise its schema there."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).adopt_user_pool(
            terraform_dir, terraform_bin, apply=apply_
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="apply")
@stack_option
@region_option
@dir_option
@bin_option
@apply_option
@accept_option
@click.option(
    "--accept-change",
    "accept_changes",
    multiple=True,
    metavar="ADDRESS:RULE",
    help="Allow one refused change the check found, exactly as the finding names "
    "it (for example module.idp.aws_dynamodb_table.agent_table:ttl-changed). "
    "Repeatable.",
)
@ignore_document_option
@json_option
def apply_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    apply_: bool,
    accept_expiry: Tuple[str, ...],
    accept_changes: Tuple[str, ...],
    ignore_documents: Tuple[str, ...],
    as_json: bool,
):
    """Plan the adoption, check it imports in place and destroys nothing, then apply."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).apply(
            terraform_dir,
            terraform_bin,
            apply=apply_,
            accept_expiry=accept_expiry,
            accept_changes=accept_changes,
            ignore_documents=ignore_documents,
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="restore-config")
@stack_option
@region_option
@dir_option
@apply_option
@json_option
def restore_config_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    apply_: bool,
    as_json: bool,
):
    """Put back each kept configuration profile the first deploy replaced with the preset."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).restore_config(
            terraform_dir, apply=apply_
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="detach")
@stack_option
@region_option
@dir_option
@bin_option
@click.option(
    "--old-terraform-dir",
    required=True,
    type=click.Path(exists=True, file_okay=False),
    help="The old deployment's directory, where `terraform state` commands run",
)
@apply_option
@json_option
def detach_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    old_terraform_dir: str,
    apply_: bool,
    as_json: bool,
):
    """Remove the adopted and kept resources from the old state (backup first)."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).detach(
            old_terraform_dir, terraform_dir, terraform_bin, apply=apply_
        )
    except IDPError as e:
        _fail(str(e))
    _finish(result, as_json, apply_)


@migrate.command(name="check-destroy")
@stack_option
@region_option
@dir_option
@click.option(
    "--destroy-plan",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="`terraform show -json` of `terraform plan -destroy -out=<file>` in the old "
    "deployment's directory",
)
@json_option
def check_destroy_cmd(
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    destroy_plan: str,
    as_json: bool,
):
    """Check the old deployment's destroy plan deletes nothing that was kept."""
    from idp_sdk import IDPError

    try:
        result = _migration(stack_name, region).check_destroy(
            destroy_plan, terraform_dir
        )
    except IDPError as e:
        _fail(str(e))
    if not as_json:
        err_console.print(
            "The destroy plan deletes "
            f"{escape(str(result.details.get('deletions', 0)))} resources."
        )
    _finish(result, as_json)
