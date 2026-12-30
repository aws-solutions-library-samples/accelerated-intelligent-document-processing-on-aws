# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
IDP CLI - Main Command Line Interface

Command-line tool for batch document processing with the IDP Accelerator.
"""

import contextlib
import fnmatch
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

# Stdlib-only and in this package, so it belongs to neither import tier below: it
# cannot fail to import and nothing has to be stubbed for it.
from .parameters import parse_parameters

_SETUP_HELP = """\
Error: Required packages not found.

idp-cli requires idp-sdk, idp_common, and their dependencies to be installed.

To fix this, run one of:
  make setup          Install into your current Python environment
  make setup-venv     Create a .venv and install into it

If you already ran 'make setup-venv', activate it first:
  source .venv/bin/activate

If idp_sdk IS installed but fails to provide IDPClient, you likely have the
wrong package: idp-sdk and idp-common are first-party (they live in lib/ and are
not published to PyPI), but those names are squatted on public PyPI. Verify with:
  python scripts/check_first_party_deps.py

See docs/idp-cli.md for details.
"""

_IMPORT_ERROR: Optional[ImportError] = None

# Imports are split into two tiers, and the split is deliberate.
#
# Tier 1 — click / rich / boto3 — are used at MODULE level (the `@click.group()`
# and `@click.option(...)` decorators below, and `console = Console()`). They
# cannot be stubbed to None: the stub itself would blow up during import with
# `AttributeError: 'NoneType' object has no attribute 'group'` long before any
# handler could explain what went wrong. So report and exit here instead.
#
# `idp_common.models` is tier 1 for the same reason: the status choices of
# `delete-documents --status-filter` and `status --object-status` are its
# `DOCUMENT_STATUS_VALUES`, derived from the `Status` enum and shared with the
# SDK's `status_filter` check. It imports only the standard library.
try:
    import boto3
    import click
    from rich.console import Console
    from rich.live import Live
    from rich.markup import escape
    from rich.table import Table

    from idp_common.models import DOCUMENT_STATUS_VALUES

    # Needs only rich, imported above. Every printed `idp-cli` command is built
    # by hints.command, which names the --region and --profile the user ran with.
    from . import hints
except ImportError as exc:
    print(_SETUP_HELP, file=sys.stderr)
    print(f"Underlying import error: {exc}", file=sys.stderr)
    raise SystemExit(1) from exc

# Tier 2 — IDPClient / display — are only ever used INSIDE functions, so the
# module can finish importing without them. Stub them and keep the original
# exception for main() to report.
#
# Keep that exception: swallowing it makes a partially-broken install look like
# "nothing is installed". In particular, an `idp_sdk` that imports but does not
# export `IDPClient` means the squatted PyPI package is installed instead of the
# first-party one — a different problem needing a different fix — and any later
# use of a None stub would surface as an unrelated AttributeError far from the
# real cause.
try:
    from idp_common.run_plan import steps as run_steps
    from idp_sdk import IDPClient
    from idp_sdk.models import DocumentBucket, classify_document_state

    from . import display
except ImportError as exc:
    _IMPORT_ERROR = exc
    if not TYPE_CHECKING:
        IDPClient = None
        DocumentBucket = None
        classify_document_state = None
        display = None
        run_steps = None

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Console is guaranteed importable — a missing rich exits above, not stubs to None.
#
# `console` is for HUMAN output only. Anything a consumer parses — JSON, YAML, a
# schema someone redirects to a file — must go through emit_raw/emit_json below.
console = Console()

# `err_console` is human output on a command whose STDOUT carries a payload.
#
# On those paths the progress and header lines cannot share stdout with the
# payload: `idp-cli status --batch-id b --format json | jq` failed at char 0 on
# four lines of search progress, and `config-download > config.yaml` wrote
# "Downloading config from stack: my-stack" as the file's first line, which
# `yaml.safe_load` then accepted *silently* as an extra top-level key. Sending
# them to stderr is the conventional Unix split: an interactive user still sees
# every line, and a consumer reading stdout gets only the payload.
err_console = Console(stderr=True)


def emit_raw(text: str) -> None:
    """
    Write machine-readable output to stdout unrendered, with a trailing newline.

    "Unrendered" is the guarantee, not "byte-identical": `click.echo` appends a
    newline if the text lacks one (matching what `console.print` did, so no
    consumer sees a change) and strips ANSI escapes from the payload when stdout
    is not a tty. Neither applies to the JSON and YAML this carries. What it does
    NOT do is reformat, wrap, or reinterpret the text — which is the point.

    Do NOT route a payload a consumer parses through Rich. `console.print` alters
    it three ways, and only the third depends on colour being on:

    1. It hard-wraps at the console width. Rich takes that width from whichever
       standard stream is a tty, falling back to 80 columns when none is, so
       `idp-cli config-download > config.yaml` breaks every line longer than the
       *terminal's* width — or 80 when there is no terminal at all — inside the
       redirected file, and the YAML then fails to parse. Styling need not be on.
    2. It parses the payload as Rich markup, so `[foo]` inside a string value is
       silently deleted, and text like `[/x]` raises `MarkupError` outright.
    3. With styling on (a real terminal, a pty, or `FORCE_COLOR` in the
       environment) it syntax-highlights, putting ANSI escapes at char 0 so
       `json.loads` / `jq` fail immediately.

    See issue #905, where (3) was reported against `config-revisions --json`.
    """
    click.echo(text)


def emit_json(payload: Any) -> None:
    """
    Write a JSON payload to stdout, unstyled, unwrapped and unmodified.

    `payload` may be an already-serialized JSON string (e.g. pydantic's
    `model_dump_json()`) or any JSON-serializable object, which is pretty-printed
    so a human reading the same output is not punished for it.
    """
    emit_raw(
        payload
        if isinstance(payload, str)
        else json.dumps(payload, indent=2, default=str)
    )


def _build_terraform_module_from_local_code(
    from_code_dir: str,
    region: str,
    *,
    headless: bool = False,
    govcloud: bool = False,
    bucket_basename: Optional[str] = None,
    prefix: Optional[str] = None,
    public: bool = False,
    max_workers: Optional[int] = None,
    clean_build: bool = False,
    no_validate: bool = False,
    third_party_sources: Optional[bool] = None,
) -> str:
    """Build and publish the templates from a local checkout, translate them to
    a Terraform module (`idp-cli publish --terraform`), and return the module
    URL for `idp-cli deploy --terraform`.

    With `headless` or `govcloud`, that variant's module is returned. A build
    that publishes no module for the requested variant is refused, never
    replaced by the standard module.
    """
    console.print(
        "[bold cyan]Building project and Terraform module from source...[/bold cyan]"
    )
    console.print(f"[dim]Source: {escape(str(from_code_dir))}[/dim]")
    console.print(f"[dim]Region: {escape(str(region))}[/dim]")
    console.print()
    client = IDPClient(region=region)
    result = client.publish.build(
        third_party_sources=third_party_sources,
        source_dir=from_code_dir,
        bucket=bucket_basename,
        prefix=prefix,
        region=region,
        headless=headless,
        govcloud=govcloud,
        public=public,
        max_workers=max_workers,
        clean_build=clean_build,
        no_validate=no_validate,
        terraform=True,
    )
    if not result.success:
        console.print(f"[red]✗ Build failed: {escape(str(result.error))}[/red]")
        sys.exit(1)
    variant = "govcloud" if govcloud else ("headless" if headless else None)
    if variant:
        module_url = (
            (result.terraform_variant_modules or {}).get(variant, {}).get("moduleUrl")
        )
    else:
        module_url = result.terraform_module_url
    if not module_url:
        label = f"{variant} " if variant else ""
        console.print(
            f"[red]✗ Error: the build published no {escape(str(label))}Terraform module.[/red]"
        )
        sys.exit(1)
    console.print(f"[green]✓ Terraform module: {escape(str(module_url))}[/green]")
    console.print()
    return module_url


def _build_from_local_code(
    from_code_dir: str,
    region: str,
    stack_name: str,
    *,
    headless: bool = False,
    govcloud: bool = False,
    bucket_basename: Optional[str] = None,
    prefix: Optional[str] = None,
    public: bool = False,
    max_workers: Optional[int] = None,
    clean_build: bool = False,
    no_validate: bool = False,
    verbose: bool = False,
    lint: bool = True,
    third_party_sources: Optional[bool] = None,
) -> tuple:
    """
    Build project from local code using the SDK publish operation.

    Args:
        from_code_dir: Path to project root directory
        region: AWS region
        stack_name: CloudFormation stack name (unused but kept for signature compatibility)
        headless: If True, also generate a headless template variant.
        govcloud: If True, generate and deploy the GovCloud template variant
            (CloudFront removed, API Gateway UI hosting). Mutually exclusive
            with `headless` at the command layer.
        bucket: S3 bucket basename for artifacts (auto-generated if not provided).
        prefix: S3 key prefix for artifacts (default: idp-cli).
        public: If True, make artifacts publicly readable.
        max_workers: Max concurrent build workers.
        clean_build: Force full rebuild.
        no_validate: Skip CloudFormation template validation.
        verbose: Enable verbose output.
        lint: Enable linting (default: True).

    Returns:
        Tuple of (template_path, template_url) on success.
        If headless, returns the headless template path/url instead; if
        govcloud, the GovCloud path/url, which takes precedence.

    Raises:
        SystemExit: On build failure, and when `govcloud` was requested but the
            build produced no GovCloud template variant — deploying the
            commercial template into a GovCloud partition is refused rather
            than done silently.
    """
    console.print("[bold cyan]Building project from source...[/bold cyan]")
    console.print(f"[dim]Source: {escape(str(from_code_dir))}[/dim]")
    console.print(f"[dim]Region: {escape(str(region))}[/dim]")
    if headless:
        console.print("[dim]Mode: headless[/dim]")
    if bucket_basename:
        console.print(f"[dim]Bucket: {escape(str(bucket_basename))}[/dim]")
    if prefix:
        console.print(f"[dim]Prefix: {escape(str(prefix))}[/dim]")
    console.print()

    try:
        client = IDPClient(region=region)
        result = client.publish.build(
            third_party_sources=third_party_sources,
            source_dir=from_code_dir,
            bucket=bucket_basename,
            prefix=prefix,
            region=region,
            headless=headless,
            govcloud=govcloud,
            public=public,
            max_workers=max_workers,
            clean_build=clean_build,
            no_validate=no_validate,
            verbose=verbose,
            lint=lint,
        )

        if not result.success:
            console.print(f"[red]✗ Build failed: {escape(str(result.error))}[/red]")
            sys.exit(1)

        console.print()

        # Return govcloud template if govcloud mode.
        #
        # A build that reported success without emitting the variant is REFUSED
        # rather than falling back to the plain template. The fallback is not a
        # degraded outcome, it is a broken one: the commercial template declares
        # `AWS::CloudFront::*` resources, which no GovCloud partition has, so the
        # first sign of the ignored flag is a CloudFormation failure minutes into
        # the deploy on a resource that looks unrelated to it. Issue #1233.
        if govcloud:
            if not result.govcloud_template_path:
                # The path the publish build writes the variant to, named in full
                # so the remedy below can be pasted from whatever directory this
                # was run in rather than only from the source tree.
                expected = os.path.join(from_code_dir, ".aws-sam", "idp-govcloud.yaml")
                console.print(
                    "[red]✗ Error: --govcloud was requested but the build did not "
                    f"produce a GovCloud template variant ({escape(str(expected))}).[/red]"
                )
                console.print(
                    "  Refusing to deploy the commercial template instead: its "
                    "CloudFront resources do not exist in a GovCloud partition."
                )
                console.print("  To produce the GovCloud template, run:")
                publish_command = hints.command(
                    "publish",
                    "--source-dir",
                    from_code_dir,
                    "--govcloud",
                    region=region,
                )
                console.print(f"    [cyan]{publish_command}[/cyan]", soft_wrap=True)
                console.print(
                    "  which reports why the transform produced nothing. To deploy "
                    "a transformed template you already have, pass it explicitly:"
                )
                deploy_command = hints.command(
                    "deploy", "--template-file", expected, "...", region=region
                )
                console.print(f"    [cyan]{deploy_command}[/cyan]", soft_wrap=True)
                sys.exit(1)
            console.print(
                f"[green]✓ Build complete (GovCloud). Template: {escape(str(result.govcloud_template_path))}[/green]"
            )
            return result.govcloud_template_path, result.govcloud_template_url

        # Return headless template if headless mode
        if headless and result.headless_template_path:
            console.print(
                f"[green]✓ Build complete (headless). Template: {escape(str(result.headless_template_path))}[/green]"
            )
            return result.headless_template_path, result.headless_template_url

        console.print(
            f"[green]✓ Build complete. Template: {escape(str(result.template_path))}[/green]"
        )
        console.print()
        return result.template_path, result.template_url

    except Exception as e:
        console.print(f"[red]✗ Error during build: {escape(str(e))}[/red]")
        sys.exit(1)


def _display_deployment_failure(client, stack_name: str, result):
    """
    Display detailed failure analysis when a deployment fails.

    Recursively collects failure events from main and nested stacks
    to identify and display root causes.

    Args:
        client: IDPClient instance
        stack_name: Stack name
        result: StackMonitorResult or StackDeploymentResult
    """
    operation = (
        result.operation
        if hasattr(result, "operation")
        else result.get("operation", "UNKNOWN")
    )
    status = (
        result.status if hasattr(result, "status") else result.get("status", "UNKNOWN")
    )
    error = result.error if hasattr(result, "error") else result.get("error", "Unknown")

    console.print(f"\n[red]✗ Stack {escape(str(operation))} failed![/red]")
    console.print(f"Status: {escape(str(status))}")
    console.print()

    # Get detailed failure analysis
    # Pass deploy_start_time if available to filter stale events from previous deployments
    try:
        deploy_start_time = (
            result.deploy_start_time
            if hasattr(result, "deploy_start_time")
            else result.get("deploy_start_time")
            if isinstance(result, dict)
            else None
        )
        analysis = client.stack.get_failure_analysis(
            stack_name, deploy_start_time=deploy_start_time
        )

        if analysis.root_causes:
            console.print("[bold red]Root Cause Analysis:[/bold red]")
            console.print("━" * 70)
            for i, cause in enumerate(analysis.root_causes, 1):
                # Build the location string
                if cause.stack_path:
                    location = f"{cause.stack_path} → {cause.resource}"
                else:
                    location = cause.resource

                # Add resource type if available
                type_hint = f" ({cause.resource_type})" if cause.resource_type else ""

                console.print(
                    f"  [red]✗[/red] {escape(str(location))}{escape(str(type_hint))}"
                )
                console.print(f"    [yellow]{escape(str(cause.reason))}[/yellow]")
                if i < len(analysis.root_causes):
                    console.print()

            console.print("━" * 70)

            # Show count of cascade/other failures for context
            if analysis.cascade_count > 0:
                console.print(
                    f"[dim]  ({escape(str(analysis.cascade_count))} additional resource(s) cancelled due to the above failure(s))[/dim]"
                )

            console.print()
        else:
            # No root causes found - fall back to simple error
            console.print(f"Error: {escape(str(error or 'Unknown'))}")
            console.print()

    except Exception as e:
        # If analysis fails, fall back to simple error message
        logger.debug(f"Failure analysis error: {e}")
        console.print(f"Error: {escape(str(error or 'Unknown'))}")
        console.print()


# Region-specific template URLs. One entry per Region `scripts/aws-release.sh`
# publishes to: this dict and that script are the two halves of the same claim,
# and a Region in one but not the other is the failure to avoid — an entry here
# with no published artifact serves a 404 to `idp-cli deploy`, and a published
# Region missing here is refused by all three deploy paths that read this dict
# (`--govcloud`, `--headless` and the plain deploy below) while the README and
# `docs/deployment.md` Launch Stack buttons still offer it.
TEMPLATE_URLS = {
    "us-west-2": "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp/idp-main.yaml",
    "us-east-1": "https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/idp-main.yaml",
    "eu-central-1": "https://s3.eu-central-1.amazonaws.com/aws-ml-blog-eu-central-1/artifacts/genai-idp/idp-main.yaml",
    # Canada publishes to a different bucket basename; see scripts/aws-release.sh.
    "ca-central-1": "https://s3.ca-central-1.amazonaws.com/aws-bigdata-blog-replica-ca-central-1/artifacts/genai-idp/idp-main.yaml",
}


def _resolve_region(region: Optional[str]) -> str:
    """``--region``, else the Region boto3 resolves; refuses when there is none.

    ``idp_sdk.resolve_region``: ``--region``, then boto3's Region, then
    ``AWS_REGION``. The answer is passed to the SDK client explicitly, which is
    what makes an ``AWS_REGION``-only shell work although boto3 does not read it.
    """
    from idp_sdk import resolve_region

    found = resolve_region(region)
    if not found:
        raise ValueError(
            "Region could not be determined. Please specify --region, or set "
            "AWS_DEFAULT_REGION, AWS_REGION or a region in your AWS profile."
        )
    return found


def _region_or_exit(region: Optional[str]) -> str:
    """``_resolve_region``, printing its refusal and exiting 1 instead of raising."""
    try:
        return _resolve_region(region)
    except ValueError as e:
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _deploy_terraform(
    *,
    stack_name: str,
    admin_email: Optional[str],
    parameters: Optional[str],
    region: Optional[str],
    module_url: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    unsupported: List[str],
    module_version: Optional[str] = None,
    headless: bool = False,
    govcloud: bool = False,
    assume_role_arn: Optional[str] = None,
    allow_replace_retained: bool = False,
    tags: Optional[Dict[str, str]] = None,
    terraform_state: Optional[str] = None,
    terraform_label: Optional[bool] = None,
    allow_stale_extensions: bool = False,
    plan_only: bool = False,
) -> bool:
    """`idp-cli deploy --terraform`. The work is in the SDK's
    `client.stack.deploy_terraform`; this resolves the default module the way
    the CloudFormation deploy resolves its default template, and prints.

    `--headless` / `--govcloud` select that variant's latest module (its own
    pointer, `idp-terraform-<variant>-latest.json`) instead of the standard one.

    With `plan_only` it plans and stops (`idp-cli deploy --terraform
    --terraform-plan-only`, and `idp-cli upgrade check --terraform-dir`), and
    returns False when the plan was refused instead of exiting, so the caller
    decides. Otherwise it returns True or exits 1."""
    from idp_sdk import default_terraform_pointer_url

    if unsupported:
        console.print(
            "[red]✗ Error: "
            + escape(", ".join(unsupported))
            + " cannot be used with --terraform. Pass stack parameters with "
            "--parameters.[/red]"
        )
        sys.exit(1)
    if headless and govcloud:
        console.print(
            "[red]✗ Error: --headless and --govcloud are mutually exclusive. "
            "Each selects its own Terraform module.[/red]"
        )
        sys.exit(1)
    variant = "headless" if headless else "govcloud" if govcloud else None
    if variant and module_url:
        console.print(
            f"[red]✗ Error: --{escape(str(variant))} selects the latest {escape(str(variant))} module, and "
            "--terraform-module-url names a module itself; pass one of them.[/red]"
        )
        sys.exit(1)
    if headless and admin_email:
        console.print(
            "[yellow]--admin-email is ignored with --headless "
            "(no Cognito in the headless module)[/yellow]"
        )
        admin_email = None
    try:
        region = _resolve_region(region)
        pointer_url = None
        if not module_url:
            if region not in TEMPLATE_URLS:
                supported = ", ".join(TEMPLATE_URLS)
                raise ValueError(
                    f"Region '{region}' has no published Terraform module. "
                    f"Supported regions: {supported}. Pass --terraform-module-url "
                    "explicitly for other regions."
                )
            pointer_url = default_terraform_pointer_url(TEMPLATE_URLS[region], variant)
            kind = f"{variant} " if variant else ""
            which = (
                f"version {module_version} of the" if module_version else "the latest"
            )
            console.print(
                f"[bold]Using {escape(str(which))} {escape(str(kind))}Terraform module for {escape(str(region))}[/bold]"
            )
        additional = parse_parameters(
            parameters,
            on_warning=lambda message: console.print(
                f"[yellow]⚠ {escape(str(message))}[/yellow]"
            ),
        )
        client = IDPClient(stack_name=stack_name, region=region)
        console.print(
            f"[bold blue]{'Planning' if plan_only else 'Deploying'} {escape(str(stack_name))} "
            f"with {escape(str(terraform_bin))}[/bold blue]"
        )
        result = client.stack.deploy_terraform(
            stack_name=stack_name,
            admin_email=admin_email,
            parameters=additional,
            module_url=module_url,
            pointer_url=pointer_url,
            module_version=module_version,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            assume_role_arn=assume_role_arn,
            allow_replace_retained=allow_replace_retained,
            tags=tags,
            terraform_state=terraform_state,
            cfn_stack_label=terraform_label,
            allow_stale_extensions=allow_stale_extensions,
            plan_only=plan_only,
        )
        from .upgrade import print_lines, print_reapply_results

        if plan_only:
            _print_terraform_plan(result)
            return True
        console.print(
            f"\n[green]✓ Terraform {escape(str(result.operation))} complete![/green]\n"
        )
        for note in result.notes:
            console.print(f"[yellow]⚠ {escape(note)}[/yellow]")

        if result.host_value_lines:
            console.print("[bold]Host values for extensions[/bold]")
            print_lines(result.host_value_lines, console.print)
        if result.extension_reapply is not None:
            console.print(
                "[bold]Re-applying extensions whose host values changed[/bold]"
            )
            if not print_reapply_results(
                result.extension_reapply, stack_name, console.print, region=region
            ):
                sys.exit(1)
        if result.extension_reapply_error:
            console.print(f"[red]✗ {escape(result.extension_reapply_error)}[/red]")
            sys.exit(1)
        outputs = result.outputs
        if outputs:
            console.print("[bold]Important Outputs:[/bold]")
            console.print(
                f"  Application URL: [cyan]{escape(str(outputs.get('ApplicationWebURL', 'N/A')))}[/cyan]"
            )
            console.print(
                f"  Input Bucket: {escape(str(outputs.get('S3InputBucketName', 'N/A')))}"
            )
            console.print(
                f"  Output Bucket: {escape(str(outputs.get('S3OutputBucketName', 'N/A')))}"
            )
            console.print()
    except Exception as e:
        logger.error(f"Error deploying with Terraform: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        if plan_only:
            return False
        sys.exit(1)
    return True


def _print_terraform_plan(result: Any) -> None:
    """Print a plan-only deploy's result."""
    from .upgrade import print_lines

    counts = result.plan_summary or {}
    shown = (
        ", ".join(f"{counts[k]} to {k}" for k in counts if counts[k]) or "no changes"
    )
    console.print(
        f"\n[green]✓ Terraform plan ({escape(str(result.planned_operation))}): "
        f"{escape(shown)}. Nothing was applied.[/green]"
    )
    if result.plan_file:
        console.print(f"  The plan is in {escape(result.plan_file)}")
    for note in result.notes:
        console.print(f"[yellow]⚠ {escape(note)}[/yellow]")
    if result.host_value_lines:
        console.print("[bold]Host values for extensions[/bold]")
        print_lines(result.host_value_lines, console.print)


_KMS_KEY_TYPES = ("AWS::KMS::Key", "aws_kms_key", "awscc_kms_key")


def _print_retained_kms_keys(
    key_ids: List[str],
    stack_id: Optional[str] = None,
    supplied_key_arn: Optional[str] = None,
    key_users: Optional[Dict[str, Dict[str, List[str]]]] = None,
) -> None:
    """Say that the deployment's KMS key was kept, what it costs and how to
    schedule its deletion. With no ``key_ids``, say how to find the key.

    ``key_users`` is the SDK's ``kms_key_users``: for each key, the tables and
    buckets still encrypted with it and what could not be checked. The command
    that schedules a key's deletion is printed only for a key that check found
    unused; for any other key the resources are named instead, because
    scheduling the key makes each of them unreadable. Without ``key_users`` the
    steps name every kind of retained resource the key encrypts.

    A stack deployed with ``CustomerManagedKmsKeyArn`` created no key: its data
    is encrypted with the supplied one, which is the customer's and may protect
    other data too, so nothing here may suggest deleting it."""
    if supplied_key_arn:
        console.print(
            "[bold]KMS key:[/bold] this stack encrypted its data with the key you "
            "supplied (CustomerManagedKmsKeyArn). The stack did not create it and "
            "did not delete it, and whatever data the stack wrote that still "
            "exists stays encrypted with it:"
        )
        console.print(f"    - {escape(str(supplied_key_arn))}")
        console.print(
            "    Keep it while any of that data is needed; managing it is up to you."
        )
        return
    console.print(
        "[bold]KMS key kept:[/bold] the key that encrypts the deployment's retained "
        "buckets and tables is retained so their data stays readable. It costs "
        "about $1 a month ($3 "
        "once automatic rotation has run twice)."
    )
    if key_ids:
        for key_id in key_ids:
            console.print(f"    - {escape(str(key_id))}")
    else:
        console.print(
            "    Its id is the KMSMasterKeyID of a retained bucket's default "
            "encryption:"
        )
        console.print(
            "  [cyan]aws s3api get-bucket-encryption --bucket <retained-bucket-name>"
            "[/cyan]"
        )
        if stack_id:
            console.print("    or the CustomerManagedEncryptionKey row of:")
            console.print(
                f"  [cyan]aws cloudformation list-stack-resources --stack-name "
                f"{escape(str(stack_id))}[/cyan]"
            )
    if key_ids and key_users is not None:
        unused = []
        for key_id in key_ids:
            found = key_users.get(key_id)
            users = (found or {}).get("users") or []
            # A key the check did not report on was not checked.
            unchecked = (
                (found.get("unchecked") or []) if found else ["this key (no report)"]
            )
            if not users and not unchecked:
                unused.append(key_id)
                continue
            if users:
                console.print(
                    f"    Still encrypted with {escape(str(key_id))}, and unreadable "
                    "once the key is deleted:"
                )
                for user in users:
                    console.print(f"      - {escape(str(user))}")
            if unchecked:
                console.print(
                    f"    Not checked for {escape(str(key_id))} (could not be read):"
                )
                for what in unchecked:
                    console.print(f"      - {escape(str(what))}")
            console.print(
                "    Do not schedule this key's deletion while any of these is "
                "needed: delete them first, or keep them and the key. See "
                '"The retained KMS key" in the idp-cli documentation.'
            )
        if unused:
            console.print(
                "    No table or bucket the deployment left is encrypted with it "
                "any more. "
                "Once you no longer need data copied elsewhere with its "
                "encryption intact, schedule the key's deletion (7 to 30 days; it "
                "can be cancelled until then):"
            )
            for key_id in unused:
                console.print(
                    f"  [cyan]aws kms schedule-key-deletion --key-id "
                    f"{escape(str(key_id))} --pending-window-in-days 7[/cyan]"
                )
        return
    console.print(
        "    Once no retained data encrypted with it is needed, delete every "
        "retained resource it encrypts: the retained buckets, the nested stacks' "
        "retained DynamoDB tables (the FeaturePlatformStack's "
        "InstalledFeaturesTable, and the workflows stack's tables when it was "
        "enabled) and an extension stack's retained bucket. Then schedule the "
        "key's deletion (7 to 30 days; it can be cancelled until then):"
    )
    for key_id in key_ids or ["<key-id>"]:
        console.print(
            f"  [cyan]aws kms schedule-key-deletion --key-id {escape(str(key_id))} "
            "--pending-window-in-days 7[/cyan]"
        )


def _print_retained(
    retained: Optional[Dict[str, Any]],
    retained_kms_keys: Optional[Dict[str, Any]] = None,
) -> None:
    labels = {
        "s3_buckets": "S3 Buckets",
        "dynamodb_tables": "DynamoDB Tables",
        "log_groups": "CloudWatch Log Groups",
        "other": "Other",
    }
    entries = {k: (retained or {}).get(k) or [] for k in labels}
    service_groups = (retained or {}).get("service_log_groups") or []
    if not any(entries.values()):
        console.print("No resources were retained.")
    else:
        console.print(
            "[bold]Retained resources (kept, as CloudFormation would):[/bold]"
        )
        for key, label in labels.items():
            if entries[key]:
                console.print(f"  • {escape(str(label))}: {len(entries[key])}")
                for r in entries[key]:
                    name = r.get("physical_id") or r.get("logical_id")
                    console.print(f"    - {escape(str(r.get('display_name') or name))}")
    if service_groups:
        console.print(
            "[bold]Log groups AWS services created for the deployment's resources, "
            "left behind (CloudFormation leaves them too):[/bold]"
        )
        for g in service_groups:
            if g.get("shared"):
                streams = ", ".join(g.get("log_streams") or [])
                console.print(
                    f"    - {escape(str(g['physical_id']))} (shared by every Glue crawler in "
                    f"the Region; delete only this deployment's log streams: "
                    f"{escape(str(streams))})"
                )
            else:
                console.print(f"    - {escape(str(g['physical_id']))}")
        console.print(
            "    Each exists only if its resource ran at least once; the service "
            "creates it with no retention, so it is kept until deleted."
        )
    if any(entries.values()) or service_groups:
        console.print("Delete them manually if no longer needed.")
    kms_keys = [
        r.get("physical_id") or r.get("logical_id")
        for r in entries["other"]
        if r.get("type") in _KMS_KEY_TYPES
    ]
    if kms_keys:
        _print_retained_kms_keys(
            kms_keys,
            key_users=(retained_kms_keys or {}).get("kms_key_users"),
        )


def _delete_terraform(
    *,
    stack_name: str,
    region: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    force: bool,
    assume_role_arn: Optional[str] = None,
) -> None:
    """`idp-cli delete --terraform`; the work is `client.stack.delete_terraform`."""
    try:
        region = _resolve_region(region)
        console.print("[bold red]⚠️  WARNING: Terraform Deployment Deletion[/bold red]")
        console.print("━" * 60)
        console.print(f"Deployment: [cyan]{escape(str(stack_name))}[/cyan]")
        console.print(f"Region: {escape(str(region))}")
        console.print(
            "Every bucket that will be destroyed is emptied first, except the "
            "custom-resource bridge buckets, which `destroy` empties after the "
            "custom resources are deleted; then `destroy` runs."
        )
        console.print("[bold red]This action cannot be undone.[/bold red]")
        console.print("━" * 60)
        if not force and not click.confirm(
            "Are you sure you want to delete this deployment?", default=False
        ):
            console.print("[yellow]Deletion cancelled[/yellow]")
            return
        client = IDPClient(stack_name=stack_name, region=region)
        result = client.stack.delete_terraform(
            stack_name=stack_name,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            assume_role_arn=assume_role_arn,
        )
        console.print("\n[green]✓ Deployment destroyed![/green]")
        console.print(f"Deployment: {escape(str(stack_name))}")
        console.print()
        _print_retained(result.retained_resources, result.retained_kms_keys)
        for warning in result.warnings or []:
            console.print(f"[yellow]⚠️  {escape(str(warning))}[/yellow]")
    except Exception as e:
        logger.error(f"Error deleting with Terraform: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _default_email_mutable_for_new_federated_stack(
    additional_params: Dict[str, str], *, stack_exists: bool, headless: bool
) -> Optional[str]:
    """Default ``ExternalIdPEmailMutable=true`` when CREATING a federated stack.

    Cognito rewrites the IdP-mapped ``email`` attribute on every federated
    sign-in, so a pool created with the template default (``Mutable: false``)
    lets each federated user sign in exactly once (#835). The flag is fixed at
    pool creation and changing it on an existing stack fails the update, which
    is why the template cannot simply default it to ``true``: that would flip it
    on every existing stack's next update. The CLI knows whether this is a
    create or an update, so it can supply the safe value for a new stack only.

    Mutates ``additional_params`` in place. Returns the value that was applied,
    or ``None`` when nothing was changed (update, headless, no external IdP, or
    the caller set the parameter explicitly).
    """
    if stack_exists or headless:
        return None
    if not additional_params.get("ExternalIdPType"):
        return None
    if "ExternalIdPEmailMutable" in additional_params:
        return None
    additional_params["ExternalIdPEmailMutable"] = "true"
    return "true"


def _parse_tags(tags: Optional[str]) -> Dict[str, str]:
    """Parse a --tags string (key=value,key2=value2) into a dict.

    Unlike --parameters, tag keys may contain spaces and characters like
    . : / + - _, so we split on commas then on the first '=' rather than
    using a key-name regex. Commas are not supported inside tag values.

    The comma split goes through `_comma_separated_values` like every other
    comma-separated option in this module, which is where the stripping and the
    dropping of blank segments now happen. That used to be two inlined lines here, and
    a second implementation of a rule is a second place for it to be wrong.

    Raises click.BadParameter on malformed input (missing '=' or empty key).
    """
    result: Dict[str, str] = {}
    if not tags:
        return result
    for pair in _comma_separated_values(tags):
        if "=" not in pair:
            raise click.BadParameter(
                f"Invalid tag '{pair}'. Expected key=value,key2=value2.",
                param_hint="--tags",
            )
        key, value = pair.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise click.BadParameter(
                f"Invalid tag '{pair}': empty key.",
                param_hint="--tags",
            )
        result[key] = value
    return result


def _print_unsent_classes(classes) -> None:
    """Name the classes a blueprint sync did not send, because none of their fields
    can be represented in a blueprint (issue #1755). Prints nothing when there are none.
    Worded for either blueprint service, since the result does not say which."""
    classes = list(classes or [])
    if not classes:
        return
    console.print(
        f"[yellow]⚠ {len(classes)} class(es) not sent to the blueprint service: "
        f"none of their fields can be represented in a blueprint, and a blueprint "
        f"with no fields is rejected[/yellow]"
    )
    for cls_name in classes:
        console.print(f"    • {escape(str(cls_name))}")


def _print_orphaned_blueprints(
    arns: Optional[List[str]],
    stack_name: Optional[str] = None,
    region: Optional[str] = None,
    config_profile: Optional[str] = None,
) -> None:
    """Report blueprints a BDA sync disassociated but could not delete.

    A replace-mode sync rewrites the project's blueprint list before deleting, because
    BDA refuses to delete a blueprint a project still associates. So a delete that
    fails leaves one that no project-scoped read can see, that still counts against the
    account's blueprint limit, and that a name-prefix match can still pick up. It is
    not a class failure — the classes may all have synced — so it is printed as its own
    warning beside the result rather than changing the counts.
    """
    if not arns:
        return
    console.print(
        f"  [yellow]⚠ {len(arns)} blueprint(s) were removed from the blueprint project but "
        f"could not be deleted, so they remain in the account:[/yellow]"
    )
    for arn in arns:
        console.print(f"    • {escape(str(arn))}")
    cleanup = hints.command(
        "config-sync-blueprints",
        "--direction",
        "cleanup-orphaned",
        *(("--config-profile", config_profile) if config_profile else ()),
        stack_name=stack_name or "<stack>",
        region=region,
    )
    console.print(
        "  [yellow]When this stack created the profile's project, they are removed "
        "by the orphaned-blueprint cleanup (otherwise delete them yourself): run "
        f"`{cleanup}` "
        "(or the syncBdaIdp API operation with direction 'cleanup_orphaned'). The "
        "cleanup deletes every blueprint this stack owns that the profile does "
        "not account for, so pass the same --config-profile.[/yellow]"
    )


@click.group()
@click.version_option(version="0.7.1")
def cli():
    """
    IDP CLI - Batch document processing for IDP Accelerator

    This tool provides commands for:
    - Stack deployment
    - Batch document upload and processing
    - Progress monitoring with live updates
    - Status checking and reporting

    Global Options:
      --profile PROFILE    AWS profile name to use for credentials.
                          Can be placed anywhere in the command, as
                          --profile NAME or --profile=NAME. Two different
                          names on one command line are refused.
                          Example: idp-cli --profile my-profile run-inference ...
                          Example: idp-cli run-inference --profile my-profile ...
    """
    pass


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--admin-email", help="Admin user email address (required for new stacks)"
)
@click.option(
    "--third-party-sources/--no-third-party-sources",
    "third_party_sources",
    default=None,
    help="With --from-code: check the images and publish their third-party sources, "
    "as idp-cli publish does (default: on; --no-third-party-sources for a "
    "development deploy)",
)
@click.option(
    "--from-code",
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
    help="Deploy from local code by building with publish.py (path to project root). With --terraform, also publishes the Terraform module from that checkout and deploys it",
)
@click.option(
    "--template-url",
    help="URL to CloudFormation template in S3 (default: auto-selected based on region)",
)
@click.option(
    "--template-file",
    type=click.Path(exists=True, dir_okay=False),
    help="Path to a local CloudFormation template file (e.g., .aws-sam/idp-main.yaml from a previous publish)",
)
@click.option(
    "--max-concurrent",
    default=100,
    type=int,
    help="Maximum concurrent workflows (default: 100)",
)
@click.option(
    "--log-level",
    default=None,
    type=click.Choice(["DEBUG", "INFO", "WARN", "ERROR"]),
    help=(
        "Logging level. Omit to use the template default (WARN) on a new stack, "
        "or to preserve the existing value on an update."
    ),
)
@click.option(
    "--enable-hitl",
    default="false",
    type=click.Choice(["true", "false"]),
    # Kept as an accepted-and-refused flag rather than removed: `--enable-hitl
    # false` is the default and has always been a no-op, so a script passing it
    # explicitly keeps working, while `true` — which has never deployed, since the
    # root template dropped EnableHITL in v0.4.11 — now says so instead of failing
    # at CreateStack with an undeclared-parameter error.
    help=(
        "Deprecated and refused if 'true'. Human review is a configuration setting, "
        "not a stack parameter: enable it in the Web UI under Configuration → "
        "Processing Settings → Review Routing, or in the config YAML."
    ),
)
@click.option(
    "--custom-config",
    help="Path to local config file or S3 URI (e.g., ./config.yaml or s3://bucket/config.yaml)",
)
@click.option("--parameters", help="Additional parameters as key=value,key2=value2")
@click.option(
    "--ecr-repository",
    help=(
        "An existing ECR repository in the stack's Region that holds this release's "
        "images, filled with 'idp-cli publish --ecr-repository'. Sets "
        "ExternalImageRepositoryUri: the stack creates no repository of its own and "
        "checks that every image is there. Pass an empty value to switch back."
    ),
)
@click.option(
    "--tags",
    help=(
        "Stack tags as key=value,key2=value2. Propagated by CloudFormation "
        "to all taggable resources and nested stacks. On update, providing "
        "tags replaces the stack's tag set; omitting them preserves existing tags. "
        "With --terraform, the module tags every taggable resource the same way, "
        "and omitting them keeps the tags of the previous deploy from "
        "--terraform-dir."
    ),
)
@click.option("--wait", is_flag=True, help="Wait for stack operation to complete")
@click.option(
    "--no-rollback", is_flag=True, help="Disable rollback on stack creation failure"
)
@click.option("--region", help="AWS region (optional)")
@click.option("--role-arn", help="CloudFormation service role ARN")
@click.option(
    "--headless",
    is_flag=True,
    help=(
        "Deploy headless (no UI/AppSync/Cognito/WAF) — for API-only or GovCloud "
        "deployments. With --terraform, deploys the headless Terraform module"
    ),
)
@click.option(
    "--govcloud",
    is_flag=True,
    help=(
        "Deploy the GovCloud template variant: removes all AWS::CloudFront::* "
        "resources (unavailable in GovCloud) and forces API Gateway Web UI "
        "hosting, keeping the full UI. Mutually exclusive with --headless. "
        "With --terraform, deploys the GovCloud Terraform module."
    ),
)
@click.option(
    "--bucket-basename",
    default=None,
    help="S3 bucket basename for artifacts — region is appended automatically (auto-generated if not provided, used with --from-code)",
)
@click.option(
    "--prefix",
    default=None,
    help="S3 key prefix for artifacts (default: idp-cli, used with --from-code)",
)
@click.option(
    "--public",
    is_flag=True,
    help="Make S3 artifacts publicly readable (used with --from-code)",
)
@click.option(
    "--build-max-workers",
    type=int,
    default=None,
    help="Concurrent build workers (used with --from-code)",
)
@click.option(
    "--clean-build",
    is_flag=True,
    help="Force full rebuild by deleting checksums (used with --from-code)",
)
@click.option(
    "--no-validate-template",
    is_flag=True,
    help="Skip CloudFormation template validation (used with --from-code)",
)
@click.option(
    "--terraform",
    is_flag=True,
    help=(
        "Deploy with Terraform instead of CloudFormation: write a root "
        "configuration that calls the published module, then run init and apply"
    ),
)
@click.option(
    "--terraform-module-url",
    default=None,
    help=(
        "Terraform module zip URL (used with --terraform; default: the latest "
        "module published for the region)"
    ),
)
@click.option(
    "--terraform-module-version",
    default=None,
    metavar="X.Y.Z",
    help=(
        "Deploy this published Terraform module version instead of the latest, "
        "looked up in the region's idp-terraform-versions.json index and held to "
        "its sha256 (used with --terraform; combines with --headless/--govcloud, "
        "not with --terraform-module-url or --from-code)"
    ),
)
@click.option(
    "--terraform-dir",
    default=None,
    help=(
        "Root configuration and local state directory (used with --terraform; "
        "default: ./idp-terraform/<stack-name>)"
    ),
)
@click.option(
    "--terraform-bin",
    default="terraform",
    show_default=True,
    help="Terraform binary: terraform, tofu, or a path (used with --terraform)",
)
@click.option(
    "--terraform-assume-role-arn",
    default=None,
    help=(
        "IAM role both Terraform providers assume, so the deployment's resources "
        "are created as that role (used with --terraform)"
    ),
)
@click.option(
    "--terraform-allow-replace-stateful",
    "--terraform-allow-replace-retained",
    "terraform_allow_replace_retained",
    is_flag=True,
    help=(
        "Apply even if the plan deletes or replaces a resource that holds data "
        "(a bucket, table, user pool, key or knowledge base) or that "
        "CloudFormation would retain, losing its data. Without it such a plan is "
        "refused and nothing is applied. --terraform-allow-replace-retained is "
        "the earlier name (used with --terraform)"
    ),
)
@click.option(
    "--terraform-label/--terraform-no-label",
    "terraform_label",
    default=None,
    help=(
        "Whether the Terraform deployment creates its read-only CloudFormation "
        "label stack (used with --terraform). --terraform-no-label creates none, "
        "so the deployment makes no CloudFormation call, for an account that "
        "denies cloudformation: actions; idp-cli and the SDK then address it by "
        "--stack-name through its Parameter Store values only, so the document "
        "commands work and those that read CloudFormation do not. Without either, a later deploy keeps the choice the "
        "directory's main.tf records (a new deployment gets the label)"
    ),
)
@click.option(
    "--terraform-state",
    type=click.Choice(["local", "s3"], case_sensitive=False),
    default=None,
    help=(
        "Where Terraform keeps the deployment's state (used with --terraform). "
        "s3: an encrypted, versioned bucket idp-tf-<stack-name>-<account>-<region>, "
        "created if missing and kept on delete, locked with the DynamoDB table "
        "idp-tf-lock-<stack-name>; a directory with a local terraform.tfstate has "
        "that state moved into it first. local: terraform.tfstate in "
        "--terraform-dir. Without it, a new directory gets s3 and an existing one "
        "keeps the backend it has"
    ),
)
@click.option(
    "--terraform-plan-only",
    is_flag=True,
    help=(
        "Make and check the plan, write it to idp-cli-plan.txt in --terraform-dir, "
        "and stop: nothing is applied and the state is put back as it was (used "
        "with --terraform)"
    ),
)
@click.option(
    "--allow-stale-extensions",
    is_flag=True,
    help=(
        "Update even when an installed extension that reads a host value the "
        "update changes cannot be applied again afterwards. The extensions and "
        "values left stale are printed. Without it such an update is refused "
        "and nothing is changed"
    ),
)
def deploy(
    stack_name: str,
    admin_email: Optional[str],
    third_party_sources: Optional[bool],
    from_code: Optional[str],
    template_url: str,
    template_file: Optional[str],
    max_concurrent: int,
    log_level: Optional[str],
    enable_hitl: str,
    custom_config: Optional[str],
    parameters: Optional[str],
    ecr_repository: Optional[str],
    tags: Optional[str],
    wait: bool,
    no_rollback: bool,
    region: Optional[str],
    role_arn: Optional[str],
    headless: bool,
    govcloud: bool,
    bucket_basename: Optional[str],
    prefix: Optional[str],
    public: bool,
    build_max_workers: Optional[int],
    clean_build: bool,
    no_validate_template: bool,
    terraform: bool,
    terraform_module_url: Optional[str],
    terraform_module_version: Optional[str],
    terraform_dir: Optional[str],
    terraform_bin: str,
    terraform_assume_role_arn: Optional[str],
    terraform_allow_replace_retained: bool,
    terraform_state: Optional[str],
    terraform_label: Optional[bool],
    terraform_plan_only: bool,
    allow_stale_extensions: bool,
):
    """
    Deploy or update IDP stack from command line
    
    For new stacks, --admin-email is required.
    For existing stacks, only specify parameters you want to update.
    
    Headless mode (--headless) deploys without UI, AppSync, Cognito, WAF,
    Agents, HITL, and Knowledge Base — suitable for API-only or GovCloud use.
    
    To build templates without deploying, use 'idp-cli publish' instead.
    
    Examples:
    
      # Create new stack
      idp-cli deploy --stack-name my-idp --admin-email user@example.com
      
      # Deploy from local code
      idp-cli deploy --stack-name my-idp --from-code . --admin-email user@example.com --wait
      
      # Deploy headless from local code
      idp-cli deploy --stack-name my-idp --from-code . --headless --wait
      
      # Deploy headless from pre-built template
      idp-cli deploy --stack-name my-idp --headless --wait
      
      # Deploy from code with custom bucket/prefix
      idp-cli deploy --stack-name my-idp --from-code . --bucket my-artifacts --prefix v1 --wait
      
      # Create with additional parameters
      idp-cli deploy --stack-name my-idp \\
          --admin-email user@example.com \\
          --parameters "DataRetentionInDays=90,ErrorThreshold=5"

      # Deploy with Terraform (root configuration in ./idp-terraform/my-idp)
      idp-cli deploy --terraform --stack-name my-idp --admin-email user@example.com

      # Deploy a specific published Terraform module version
      idp-cli deploy --terraform --terraform-module-version 0.6.15 --stack-name my-idp

      # Build and deploy with Terraform from a local checkout
      idp-cli deploy --terraform --from-code . --stack-name my-idp --admin-email user@example.com
    """
    if terraform:
        if terraform_module_version and (from_code or terraform_module_url):
            console.print(
                "[red]✗ Error: --terraform-module-version selects a published "
                "module; it cannot be combined with "
                + ("--from-code" if from_code else "--terraform-module-url")
                + ".[/red]"
            )
            sys.exit(1)
        if from_code and terraform_module_url:
            console.print(
                "[red]✗ Error: --from-code builds and publishes its own Terraform "
                "module; do not also pass --terraform-module-url.[/red]"
            )
            sys.exit(1)
        if from_code:
            build_region = _region_or_exit(region)
            if headless and govcloud:
                console.print(
                    "[red]✗ Error: --headless and --govcloud are mutually exclusive. "
                    "Each selects its own Terraform module.[/red]"
                )
                sys.exit(1)
            terraform_module_url = _build_terraform_module_from_local_code(
                from_code,
                build_region,
                headless=headless,
                govcloud=govcloud,
                bucket_basename=bucket_basename,
                prefix=prefix,
                public=public,
                max_workers=build_max_workers,
                clean_build=clean_build,
                no_validate=no_validate_template,
                third_party_sources=third_party_sources,
            )
            region = build_region
            # The build already chose the variant's module, which is what these
            # flags otherwise select; passing both would read as a conflict.
            headless = govcloud = False
        ignored = {
            "--template-url": template_url,
            "--template-file": template_file,
            "--custom-config": custom_config,
            "--role-arn": role_arn,
            "--no-rollback": no_rollback,
            "--log-level": log_level,
            "--max-concurrent": max_concurrent != 100,
            "--ecr-repository": ecr_repository is not None,
        }
        _deploy_terraform(
            stack_name=stack_name,
            admin_email=admin_email,
            parameters=parameters,
            region=region,
            module_url=terraform_module_url,
            module_version=terraform_module_version,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            unsupported=[k for k, v in ignored.items() if v],
            headless=headless,
            govcloud=govcloud,
            assume_role_arn=terraform_assume_role_arn,
            allow_replace_retained=terraform_allow_replace_retained,
            # As on the CloudFormation path, no tags (or only blank segments)
            # keeps the deployment's tags.
            tags=_parse_tags(tags) or None,
            terraform_state=terraform_state,
            terraform_label=terraform_label,
            allow_stale_extensions=allow_stale_extensions,
            plan_only=terraform_plan_only,
        )
        return
    if terraform_plan_only:
        upgrade_check = hints.command(
            "upgrade check",
            "--template-url <url>",
            stack_name=stack_name,
            region=region,
        )
        console.print(
            "[red]✗ Error: --terraform-plan-only is used with --terraform; for a "
            f"CloudFormation stack, `{upgrade_check}` creates a "
            "change set without executing it.[/red]"
        )
        sys.exit(1)
    if terraform_module_version:
        console.print(
            "[red]✗ Error: --terraform-module-version is used with --terraform.[/red]"
        )
        sys.exit(1)
    if terraform_label is not None:
        console.print(
            "[red]✗ Error: --terraform-label/--terraform-no-label is used with "
            "--terraform; a CloudFormation deployment is a stack.[/red]"
        )
        sys.exit(1)
    if terraform_state:
        console.print(
            "[red]✗ Error: --terraform-state is used with --terraform; a "
            "CloudFormation stack keeps no Terraform state.[/red]"
        )
        sys.exit(1)
    if terraform_assume_role_arn:
        console.print(
            "[red]✗ Error: --terraform-assume-role-arn is used with --terraform; "
            "for a CloudFormation deploy, pass the service role with --role-arn."
            "[/red]"
        )
        sys.exit(1)
    try:
        # Validate mutually exclusive options
        exclusive_count = sum(1 for x in [from_code, template_url, template_file] if x)
        if exclusive_count > 1:
            console.print(
                "[red]✗ Error: Cannot specify more than one of --from-code, --template-url, --template-file[/red]"
            )
            sys.exit(1)

        if headless and govcloud:
            console.print(
                "[red]✗ Error: --headless and --govcloud are mutually exclusive. "
                "--headless removes the UI entirely; --govcloud keeps the UI but "
                "removes CloudFront and uses API Gateway hosting.[/red]"
            )
            sys.exit(1)

        if enable_hitl == "true":
            # Refused up front rather than after a template build and upload. The
            # root template stopped declaring EnableHITL in v0.4.11, so this has
            # only ever ended in "Parameters: [EnableHITL] do not exist in the
            # template" at CreateStack, with nothing created.
            console.print(
                "[red]✗ Error: --enable-hitl is no longer a stack parameter.[/red]\n"
                "  Human review became a configuration setting in v0.4.11. Enable it "
                "in the Web UI under Configuration → Processing Settings → Review "
                "Routing, or in the config YAML passed to --custom-config."
            )
            sys.exit(1)

        # `--region`, else boto3's Region, else `AWS_REGION`; refuses when none.
        region = _resolve_region(region)

        if ecr_repository is not None:
            # Checked before any build: the stack would otherwise refuse it only
            # after a publish and an upload.
            try:
                IDPClient(region=region).stack.validate_ecr_repository(ecr_repository)
            except ValueError as error:
                console.print(f"[red]✗ Error: {escape(str(error))}[/red]")
                sys.exit(1)

        # Handle deployment from local code
        template_path = None
        if from_code:
            template_path, template_url = _build_from_local_code(
                from_code,
                region,
                stack_name,
                headless=headless,
                govcloud=govcloud,
                bucket_basename=bucket_basename,
                prefix=prefix,
                public=public,
                max_workers=build_max_workers,
                clean_build=clean_build,
                no_validate=no_validate_template,
                third_party_sources=third_party_sources,
            )

        # Handle local template file (from a previous publish)
        elif template_file:
            template_path = os.path.abspath(template_file)
            console.print(
                f"[bold]Using local template: {escape(str(template_path))}[/bold]"
            )

        # Handle govcloud mode for pre-built templates (no --from-code).
        # Download the default template, strip CloudFront + force API Gateway
        # hosting, upload the transformed template, and deploy that.
        elif govcloud and not template_url:
            console.print("[bold cyan]Generating GovCloud template...[/bold cyan]")
            if region in TEMPLATE_URLS:
                source_url = TEMPLATE_URLS[region]
            else:
                supported_regions = ", ".join(TEMPLATE_URLS.keys())
                raise ValueError(
                    f"Region '{region}' is not supported for --govcloud without "
                    f"--from-code/--template-url. Supported regions: {supported_regions}. "
                    f"Use --from-code or --template-url explicitly."
                )

            import tempfile

            import requests

            from idp_sdk.operations.publish import DEFAULT_GOVCLOUD_LINT_REGION

            with tempfile.TemporaryDirectory() as tmpdir:
                local_template = os.path.join(tmpdir, "idp-main.yaml")
                console.print(
                    f"[dim]Downloading template from {escape(str(source_url))}...[/dim]"
                )
                resp = requests.get(source_url, timeout=60)
                resp.raise_for_status()
                with open(local_template, "wb") as f:
                    f.write(resp.content)

                govcloud_template = os.path.join(tmpdir, "idp-govcloud.yaml")
                client_tmp = IDPClient(region=region)
                # Lint against the actual deploy region when it is GovCloud;
                # otherwise fall back to the default GovCloud lint region.
                gc_lint_region = (
                    region
                    if region and region.startswith("us-gov-")
                    else DEFAULT_GOVCLOUD_LINT_REGION
                )
                transform_result = client_tmp.publish.transform_template_govcloud(
                    source_template=local_template,
                    output_path=govcloud_template,
                    lint_region=gc_lint_region,
                )
                if not transform_result.success:
                    console.print(
                        f"[red]✗ GovCloud transformation failed: {escape(str(transform_result.error))}[/red]"
                    )
                    sys.exit(1)

                # The SDK creates the per-account artifacts bucket when it does
                # not exist yet, the same way `publish` does.
                template_url = client_tmp.publish.upload_variant_template(
                    govcloud_template, "govcloud", region=region
                )
                console.print(
                    f"[green]✓ GovCloud template uploaded: {escape(str(template_url))}[/green]"
                )

        # Handle headless mode for pre-built templates (no --from-code)
        elif headless and not template_url:
            # Download default template, transform to headless, upload to the
            # per-account artifacts bucket
            console.print("[bold cyan]Generating headless template...[/bold cyan]")
            if region in TEMPLATE_URLS:
                source_url = TEMPLATE_URLS[region]
            else:
                supported_regions = ", ".join(TEMPLATE_URLS.keys())
                raise ValueError(
                    f"Region '{region}' is not supported for headless mode. "
                    f"Supported regions: {supported_regions}. "
                    f"Please use --from-code or --template-url explicitly."
                )

            # Download template, transform, upload
            import tempfile

            import requests

            with tempfile.TemporaryDirectory() as tmpdir:
                # Download
                local_template = os.path.join(tmpdir, "idp-main.yaml")
                console.print(
                    f"[dim]Downloading template from {escape(str(source_url))}...[/dim]"
                )
                resp = requests.get(source_url, timeout=60)
                resp.raise_for_status()
                with open(local_template, "wb") as f:
                    f.write(resp.content)

                # Transform
                headless_template = os.path.join(tmpdir, "idp-headless.yaml")
                client_tmp = IDPClient(region=region)
                is_govcloud = region and region.startswith("us-gov-")
                transform_result = client_tmp.publish.transform_template_headless(
                    source_template=local_template,
                    output_path=headless_template,
                    update_govcloud_config=is_govcloud,
                )
                if not transform_result.success:
                    console.print(
                        f"[red]✗ Headless transformation failed: {escape(str(transform_result.error))}[/red]"
                    )
                    sys.exit(1)

                # Upload to the per-account artifacts bucket, which the SDK
                # creates when it does not exist yet.
                template_url = client_tmp.publish.upload_variant_template(
                    headless_template, "headless", region=region
                )
                # Note: template_path left as None — the temp file will be deleted
                # when this `with` block exits. Deploy will use template_url instead.
                console.print(
                    f"[green]✓ Headless template uploaded: {escape(str(template_url))}[/green]"
                )

        # Determine template URL (user-provided takes precedence)
        elif not template_url:
            if region in TEMPLATE_URLS:
                template_url = TEMPLATE_URLS[region]
                console.print(
                    f"[bold]Using template for region: {escape(str(region))}[/bold]"
                )
            else:
                supported_regions = ", ".join(TEMPLATE_URLS.keys())
                raise ValueError(
                    f"Region '{region}' is not supported. "
                    f"Supported regions: {supported_regions}. "
                    f"Please provide --template-url explicitly for other regions."
                )

        # Initialize SDK client
        client = IDPClient(stack_name=stack_name, region=region)

        # Check if stack has an operation in progress
        in_progress = client.stack.check_in_progress()
        if in_progress:
            # Stack has an operation in progress - switch to monitoring mode
            operation = in_progress.operation
            status = in_progress.status

            console.print(
                f"[bold yellow]Stack '{escape(str(stack_name))}' has an operation in progress[/bold yellow]"
            )
            console.print(f"Current status: [cyan]{escape(str(status))}[/cyan]")
            console.print()
            console.print("[bold]Switching to monitoring mode...[/bold]")
            console.print()

            # Monitor the existing operation
            with console.status(
                f"[bold cyan]Monitoring {escape(str(operation))}...[/bold cyan]"
            ):
                result = client.stack.monitor(operation=operation)

            # After a DELETE: what its cleanup has to say (#3135).
            for warning in result.warnings or []:
                console.print(f"[yellow]⚠️  {escape(str(warning))}[/yellow]")
            # Show results
            if result.success:
                console.print(
                    f"\n[green]✓ Stack {escape(str(result.operation))} completed successfully![/green]\n"
                )

                # Show outputs for non-delete operations
                if operation != "DELETE":
                    outputs = result.outputs
                    if outputs:
                        console.print("[bold]Important Outputs:[/bold]")
                        console.print(
                            f"  Application URL: [cyan]{escape(str(outputs.get('ApplicationWebURL', 'N/A')))}[/cyan]"
                        )
                        console.print(
                            f"  Input Bucket: {escape(str(outputs.get('S3InputBucketName', 'N/A')))}"
                        )
                        console.print(
                            f"  Output Bucket: {escape(str(outputs.get('S3OutputBucketName', 'N/A')))}"
                        )
                        console.print()

                console.print("[bold]Next Steps:[/bold]")
                console.print("1. Check your email for temporary admin password")
                console.print("2. Enable Bedrock model access (see README)")
                console.print("3. Process documents:")
                run_inference_command = hints.command(
                    "run-inference",
                    "--manifest",
                    "docs.csv",
                    stack_name=stack_name,
                    region=region,
                )
                console.print(
                    f"   [cyan]{run_inference_command}[/cyan]", soft_wrap=True
                )
                console.print()
            else:
                _display_deployment_failure(client, stack_name, result)
                sys.exit(1)

            return  # Exit after monitoring

        # Check if stack exists
        stack_exists = client.stack.exists()
        upgrade_plan = None
        host_value_plan = None

        if stack_exists:
            # Stack exists - updating (all parameters are optional)
            console.print(
                f"[bold blue]Updating existing IDP stack: {escape(str(stack_name))}[/bold blue]"
            )
            if admin_email:
                console.print(f"Admin Email: {escape(str(admin_email))}")
            # Refuse here what the update would refuse later (an importer of an
            # export this release changes, a function still carrying the upgrade
            # shim, a release older than the supported one), and say what the
            # update will do to the previous release's functions.
            from .upgrade import preflight as _upgrade_preflight

            upgrade_plan = _upgrade_preflight(
                client, stack_name, template_path, template_url, console.print
            )
            if upgrade_plan is not None and not upgrade_plan.ok:
                console.print(
                    "[red]✗ The update was not submitted; nothing was changed.[/red]"
                )
                sys.exit(1)
            # Name the installed extensions that read a host value this update
            # changes, and refuse when one cannot be applied again afterwards.
            from .upgrade import host_value_preflight as _host_value_preflight

            # The values this deploy submits, apart from the custom configuration
            # and the image repository, which change no host value.
            submitted = {
                key: value
                for key, value in (
                    ("AdminEmail", admin_email),
                    (
                        "MaxConcurrentWorkflows",
                        str(max_concurrent) if max_concurrent != 100 else None,
                    ),
                    ("LogLevel", log_level),
                )
                if value is not None
            }
            submitted.update(parse_parameters(parameters))
            host_value_plan, proceed = _host_value_preflight(
                client,
                stack_name,
                template_path,
                template_url,
                console.print,
                parameters=submitted,
                allow_stale=allow_stale_extensions,
                will_reapply=wait,
                region=region,
            )
            if not proceed:
                console.print(
                    "[red]✗ The update was not submitted; nothing was changed.[/red]"
                )
                sys.exit(1)
        else:
            # New stack - require admin_email unless --headless (headless template
            # strips Cognito and has no AdminEmail parameter, so the value is
            # unused and would cause a CFN ValidationError if passed through).
            console.print(
                f"[bold blue]Creating new IDP stack: {escape(str(stack_name))}[/bold blue]"
            )

            if headless:
                # Drop any user-supplied admin_email so it doesn't reach CFN.
                if admin_email:
                    console.print(
                        "[yellow]--admin-email is ignored with --headless "
                        "(no Cognito in headless template)[/yellow]"
                    )
                admin_email = None
            else:
                if not admin_email:
                    console.print(
                        "[red]✗ Error: --admin-email is required when creating a new stack[/red]"
                    )
                    sys.exit(1)

                console.print(f"Admin Email: {escape(str(admin_email))}")

        console.print()

        # Parse additional parameters. The grammar, the three shapes it used to
        # mis-read silently, and why it is committed twice are all in
        # idp_cli/parameters.py. Anything it could not read is printed here
        # rather than dropped: a parameter that never reached CloudFormation is
        # indistinguishable afterwards from one submitted at its default.
        additional_params = parse_parameters(
            parameters,
            on_warning=lambda message: console.print(
                f"[yellow]⚠ {escape(str(message))}[/yellow]"
            ),
        )

        if _default_email_mutable_for_new_federated_stack(
            additional_params, stack_exists=stack_exists, headless=headless
        ):
            console.print(
                "[yellow]ExternalIdPType is set and this is a new stack: "
                "defaulting ExternalIdPEmailMutable=true so federated users can "
                "sign in more than once. This flag is fixed at User Pool creation "
                "and must not be changed on a later update.[/yellow]"
            )

        # Parse stack tags (key=value,key2=value2), propagated by CloudFormation
        # to all taggable resources and nested stacks.
        tags_dict = _parse_tags(tags)

        # Note: --headless (the CLI flag) controls TEMPLATE TRANSFORMATION
        # — strip UI / AppSync / Cognito / WAF / Agents / HITL / KB from the
        # template. The CFN parameter `EnableJobsApi=true` is a separate,
        # additive opt-in for the Private API Gateway (/jobs REST API), which
        # by design requires a VPC + ApiGatewayVpcEndpointId. Users who want
        # the Jobs API must pass `--parameters EnableJobsApi=true,...VPC params`
        # explicitly.

        # Deploy stack via SDK (build_parameters is called internally by client.stack.deploy)
        if custom_config:
            logger.debug("CustomConfig = %s", custom_config)

        # Deploy stack
        with console.status("[bold green]Deploying stack..."):
            result = client.stack.deploy(
                template_url=template_url,
                template_path=template_path,
                admin_email=admin_email,
                max_concurrent=max_concurrent if max_concurrent != 100 else None,
                log_level=log_level,
                # No enable_hitl: "true" exits above, so this could only ever pass
                # None. The kwarg still exists on client.stack.deploy for callers
                # outside this CLI, where it raises with the same explanation.
                custom_config=custom_config,
                parameters=additional_params,
                tags=tags_dict or None,
                wait=wait,
                no_rollback=no_rollback,
                role_arn=role_arn,
                ecr_repository=ecr_repository,
            )

        # An upgrade that finished (or rolled back) leaves no function carrying the
        # upgrade shim unless the neutraliser's undo failed; say which.
        if (
            stack_exists
            and wait
            and upgrade_plan is not None
            and upgrade_plan.is_upgrade
        ):
            from .upgrade import after_update as _upgrade_after_update

            _upgrade_after_update(client, stack_name, console.print, region=region)

        # Apply again every extension that reads a host value the update changed,
        # with the template it runs now, so that it stops holding the old value.
        reapplied_ok = True
        if stack_exists and wait and result.success and host_value_plan is not None:
            from .upgrade import reapply_after_update as _reapply_after_update

            reapplied_ok = _reapply_after_update(
                client, stack_name, host_value_plan, console.print, region=region
            )
            for line in host_value_plan.stale_lines():
                console.print(f"[yellow]⚠ Still stale: {escape(line)}[/yellow]")

        # Show results
        # Success if operation completed successfully OR was successfully initiated
        is_success = result.success or result.status == "INITIATED"

        if is_success:
            if result.success:
                # Completed (with --wait)
                console.print(
                    f"\n[green]✓ Stack {escape(str(result.operation))} completed successfully![/green]\n"
                )

                # Show outputs
                outputs = result.outputs
                if outputs:
                    console.print("[bold]Important Outputs:[/bold]")
                    console.print(
                        f"  Application URL: [cyan]{escape(str(outputs.get('ApplicationWebURL', 'N/A')))}[/cyan]"
                    )
                    console.print(
                        f"  Input Bucket: {escape(str(outputs.get('S3InputBucketName', 'N/A')))}"
                    )
                    console.print(
                        f"  Output Bucket: {escape(str(outputs.get('S3OutputBucketName', 'N/A')))}"
                    )
                    console.print()

                console.print("[bold]Next Steps:[/bold]")
                console.print("1. Check your email for temporary admin password")
                console.print("2. Enable Bedrock model access (see README)")
                console.print("3. Process documents:")
                run_inference_command = hints.command(
                    "run-inference",
                    "--manifest",
                    "docs.csv",
                    stack_name=stack_name,
                    region=region,
                )
                console.print(
                    f"   [cyan]{run_inference_command}[/cyan]", soft_wrap=True
                )
                console.print()
            else:
                # Initiated (without --wait)
                console.print(
                    f"\n[green]✓ Stack {escape(str(result.operation))} initiated successfully![/green]\n"
                )
                console.print("[bold]Monitor progress:[/bold]")
                console.print(
                    f"  AWS Console: CloudFormation → Stacks → {escape(str(stack_name))}"
                )
                console.print()
                console.print("[bold]Or use --wait flag to monitor in CLI:[/bold]")
                deploy_wait = hints.command(
                    "deploy", "--wait", stack_name=stack_name, region=region
                )
                console.print(f"  [cyan]{deploy_wait}[/cyan]", soft_wrap=True)
                console.print()
            if not reapplied_ok:
                sys.exit(1)
        else:
            _display_deployment_failure(client, stack_name, result)
            sys.exit(1)

    except FileNotFoundError as e:
        console.print(f"[red]✗ {escape(str(e))}[/red]")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Error deploying stack: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--force", is_flag=True, help="Skip confirmation prompt")
@click.option(
    "--empty-buckets",
    is_flag=True,
    help="Empty S3 buckets before deletion (required if buckets contain data)",
)
@click.option(
    "--force-delete-all",
    is_flag=True,
    help="Force delete ALL remaining resources after CloudFormation deletion (S3 buckets, CloudWatch logs, DynamoDB tables). This cannot be undone.",
)
@click.option(
    "--wait",
    is_flag=True,
    help="Wait for deletion to complete (same as deploy)",
)
@click.option("--region", help="AWS region (optional)")
@click.option(
    "--terraform",
    is_flag=True,
    help=(
        "Destroy a Terraform deployment: empty its buckets, keep the resources "
        "CloudFormation retains, then run destroy"
    ),
)
@click.option(
    "--terraform-dir",
    default=None,
    help=(
        "Directory the deployment was applied from (used with --terraform; "
        "default: ./idp-terraform/<stack-name>)"
    ),
)
@click.option(
    "--terraform-bin",
    default="terraform",
    show_default=True,
    help="Terraform binary: terraform, tofu, or a path (used with --terraform)",
)
@click.option(
    "--terraform-assume-role-arn",
    default=None,
    help=(
        "IAM role both Terraform providers assume, so the deployment's resources "
        "are created as that role (used with --terraform)"
    ),
)
def delete(
    stack_name: str,
    force: bool,
    empty_buckets: bool,
    force_delete_all: bool,
    wait: bool,
    region: Optional[str],
    terraform: bool,
    terraform_dir: Optional[str],
    terraform_bin: str,
    terraform_assume_role_arn: Optional[str],
):
    """
    Delete an IDP CloudFormation stack

    ⚠️  WARNING: This permanently deletes all stack resources.

    S3 buckets configured with RetainExceptOnCreate will be deleted if empty.
    Use --empty-buckets to automatically empty buckets before deletion.
    Use --force-delete-all to delete ALL remaining resources after CloudFormation deletion.

    Examples:

      # Interactive deletion with confirmation
      idp-cli delete --stack-name test-stack

      # Automated deletion (skip confirmation)
      idp-cli delete --stack-name test-stack --force

      # Delete with automatic bucket emptying
      idp-cli delete --stack-name test-stack --empty-buckets --force

      # Force delete ALL remaining resources (S3, logs, DynamoDB)
      idp-cli delete --stack-name test-stack --force-delete-all --force

      # Wait for deletion to complete
      idp-cli delete --stack-name test-stack --force --wait

      # Destroy a Terraform deployment applied from ./idp-terraform/test-stack
      idp-cli delete --terraform --stack-name test-stack --force
    """
    if terraform:
        if force_delete_all:
            console.print(
                "[red]✗ Error: --force-delete-all does not apply with --terraform; "
                "retained resources are removed from the state and kept.[/red]"
            )
            sys.exit(1)
        _delete_terraform(
            stack_name=stack_name,
            region=region,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            force=force,
            assume_role_arn=terraform_assume_role_arn,
        )
        return
    if terraform_assume_role_arn:
        console.print(
            "[red]✗ Error: --terraform-assume-role-arn is used with --terraform.[/red]"
        )
        sys.exit(1)
    try:
        client = IDPClient(stack_name=stack_name, region=region)

        # Check if stack has an operation in progress
        in_progress = client.stack.check_in_progress()
        if in_progress:
            operation = in_progress.operation
            status = in_progress.status

            if operation == "DELETE":
                # Delete already in progress - monitor it
                console.print(
                    f"[bold yellow]Stack '{escape(str(stack_name))}' is already being deleted[/bold yellow]"
                )
                console.print(f"Current status: [cyan]{escape(str(status))}[/cyan]")
                console.print()
                console.print("[bold]Switching to monitoring mode...[/bold]")
                console.print()

                # Monitor the deletion
                with console.status("[bold cyan]Monitoring DELETE...[/bold cyan]"):
                    result = client.stack.monitor(operation="DELETE")

                # What the cleanup after the delete has to say, such as a
                # retained role it kept (#3135), as a delete this command started
                # prints it.
                for warning in result.warnings or []:
                    console.print(f"[yellow]⚠️  {escape(str(warning))}[/yellow]")
                if result.success:
                    console.print("\n[green]✓ Stack deleted successfully![/green]")
                    console.print(f"Stack: {escape(str(stack_name))}")
                    console.print(f"Status: {escape(str(result.status))}")
                else:
                    console.print("\n[red]✗ Stack deletion failed![/red]")
                    console.print(f"Status: {escape(str(result.status))}")
                    console.print(f"Error: {escape(str(result.error or 'Unknown'))}")
                    sys.exit(1)

                return  # Exit after monitoring
            else:
                # Non-delete operation in progress (CREATE/UPDATE) - offer to cancel and delete
                console.print(
                    f"[bold yellow]Stack '{escape(str(stack_name))}' has an operation in progress: {escape(str(status))}[/bold yellow]"
                )
                console.print()

                if not force:
                    console.print("[bold]Options:[/bold]")
                    console.print(
                        f"  \\[Y] Cancel the {escape(str(operation))} and proceed with deletion (default)"
                    )
                    console.print(
                        f"  \\[w] Wait for {escape(str(operation))} to complete first, then delete"
                    )
                    console.print("  \\[n] Abort - do not delete")
                    console.print()
                    console.print("Choose \\[Y/w/n]: ", end="")
                    response = input().strip().lower()
                    if not response:
                        response = "y"

                    if response in ["n", "no"]:
                        console.print("[yellow]Deletion cancelled[/yellow]")
                        sys.exit(0)
                    elif response in ["w", "wait"]:
                        console.print()
                        console.print(
                            f"[bold]Waiting for {escape(str(operation))} to complete...[/bold]"
                        )
                        console.print()

                        # Monitor the current operation
                        with console.status(
                            f"[bold cyan]Monitoring {escape(str(operation))}...[/bold cyan]"
                        ):
                            monitor_result = client.stack.monitor(operation=operation)

                        if not monitor_result.success:
                            console.print(
                                f"\n[red]✗ {escape(str(operation))} failed![/red]"
                            )
                            console.print(
                                f"Status: {escape(str(monitor_result.status))}"
                            )
                            # Continue to deletion - user may still want to delete failed stack
                        else:
                            console.print(
                                f"\n[green]✓ {escape(str(operation))} completed![/green]"
                            )

                        # Now proceed with deletion (fall through to normal deletion flow)
                        console.print()
                        console.print("[bold]Proceeding with stack deletion...[/bold]")
                        console.print()
                    else:  # yes - cancel and delete
                        console.print()
                        # CloudFormation allows deleting a stack even during CREATE_IN_PROGRESS
                        # It will stop creating resources and start deleting what was created
                        console.print(
                            f"[bold yellow]Deleting stack (will cancel {escape(str(operation))} in progress)...[/bold yellow]"
                        )
                else:
                    # Force mode - automatically cancel and delete
                    console.print(
                        "[bold yellow]Force mode: Canceling operation and proceeding with deletion...[/bold yellow]"
                    )
                    console.print()

                    if operation == "UPDATE":
                        cancel_result = client.stack.cancel_update()
                        if not cancel_result.success:
                            console.print(
                                f"[yellow]Warning: Could not cancel update: {escape(str(cancel_result.error))}[/yellow]"
                            )

                    # Wait for stable state
                    with console.status(
                        "[bold cyan]Waiting for stable state...[/bold cyan]"
                    ):
                        stable_result = client.stack.wait_for_stable_state(
                            timeout_seconds=1200
                        )

                    if not stable_result.success:
                        console.print(
                            f"[red]✗ Timeout waiting for stable state: {escape(str(stable_result.message))}[/red]"
                        )
                        sys.exit(1)

                    console.print(
                        f"[green]✓ Stack reached stable state: {escape(str(stable_result.status))}[/green]"
                    )
                    console.print()

        # Check if stack exists
        if not client.stack.exists():
            console.print(
                f"[red]✗ Stack '{escape(str(stack_name))}' does not exist[/red]"
            )
            sys.exit(1)

        # Get bucket information
        console.print(
            f"[bold blue]Analyzing stack: {escape(str(stack_name))}[/bold blue]"
        )
        bucket_info = client.stack.get_bucket_info()
        # Read before the stack is gone: a supplied key is reported as the
        # customer's, never as one to schedule for deletion.
        stack_parameters = client.stack.get_parameters()
        supplied = (
            stack_parameters.get("CustomerManagedKmsKeyArn")
            if isinstance(stack_parameters, dict)
            else None
        )
        supplied_key_arn = supplied if isinstance(supplied, str) and supplied else None

        # Show warning with bucket details
        console.print()
        if force_delete_all:
            console.print("[bold red]⚠️  WARNING: FORCE DELETE ALL RESOURCES[/bold red]")
        else:
            console.print("[bold red]⚠️  WARNING: Stack Deletion[/bold red]")
        console.print("━" * 60)
        console.print(f"Stack: [cyan]{escape(str(stack_name))}[/cyan]")
        console.print(f"Region: {escape(str(region or 'default'))}")

        if bucket_info:
            console.print()
            console.print("[bold]S3 Buckets:[/bold]")
            has_data = False
            for bucket in bucket_info:
                obj_count = bucket.object_count
                size = bucket.size_display
                logical_id = bucket.logical_id

                if obj_count > 0:
                    has_data = True
                    console.print(
                        f"  • {escape(str(logical_id))}: [yellow]{escape(str(obj_count))} objects ({escape(str(size))})[/yellow]"
                    )
                else:
                    console.print(
                        f"  • {escape(str(logical_id))}: [green]empty[/green]"
                    )

            if has_data and not empty_buckets and not force_delete_all:
                console.print()
                console.print("[bold red]⚠️  Buckets contain data![/bold red]")
                console.print("Deletion will FAIL unless you:")
                console.print("  1. Use --empty-buckets flag to auto-delete data, OR")
                console.print("  2. Use --force-delete-all to delete everything, OR")
                console.print("  3. Manually empty buckets first")

        if force_delete_all:
            console.print()
            console.print("[bold red]⚠️  FORCE DELETE ALL will remove:[/bold red]")
            console.print("  • All S3 buckets (including LoggingBucket)")
            console.print("  • All CloudWatch Log Groups")
            console.print("  • All DynamoDB Tables")
            console.print("  • Any other retained resources")
            console.print()
            console.print(
                "[bold yellow]This happens AFTER CloudFormation deletion completes[/bold yellow]"
            )

        console.print()
        console.print("[bold red]This action cannot be undone.[/bold red]")
        console.print("━" * 60)
        console.print()

        # Confirmation unless --force
        if not force:
            if force_delete_all:
                response = click.confirm(
                    "Are you ABSOLUTELY sure you want to force delete ALL resources?",
                    default=False,
                )
            else:
                response = click.confirm(
                    "Are you sure you want to delete this stack?", default=False
                )

            if not response:
                console.print("[yellow]Deletion cancelled[/yellow]")
                return

            # Double confirmation if --empty-buckets (and not force-delete-all)
            if empty_buckets and not force_delete_all:
                console.print()
                console.print(
                    "[bold red]⚠️  You are about to permanently delete all bucket data![/bold red]"
                )
                response = click.confirm(
                    "Are you ABSOLUTELY sure you want to empty buckets and delete the stack?",
                    default=False,
                )
                if not response:
                    console.print("[yellow]Deletion cancelled[/yellow]")
                    return

        # Perform deletion
        console.print()
        with console.status("[bold red]Deleting stack..."):
            result = client.stack.delete(
                empty_buckets=empty_buckets,
                force_delete_all=force_delete_all,
                wait=wait,
            )

        # Show CloudFormation deletion results.
        #   status=INITIATED → deletion started, not waited on (no --wait)
        #   success=True     → deletion completed (waited to DELETE_COMPLETE)
        #   otherwise        → genuine failure
        #
        # The INITIATED test comes first and does NOT also require `success` to be
        # false. `StackOperation.delete` computes
        # `success = result.get("success", status == "INITIATED")` and the underlying
        # no-wait path sets no `success` key, so an initiated-but-unwaited deletion
        # arrives as `success=True, status="INITIATED"`: the old
        # `not result.success and result.status == "INITIATED"` could never be true.
        # A user omitting `--wait` was told "✓ Stack deleted successfully!" while
        # CloudFormation was still deleting, with "Status: INITIATED" as the only
        # hint, and never saw the console path or the `--force --wait` command below.
        initiated_only = result.status == "INITIATED"
        # What the delete could not clean up once the stack was gone, such as a
        # Lambda network interface still attached after the wait (#3071). Before
        # the status block, whose failure branch exits.
        for warning in result.warnings or []:
            console.print(f"[yellow]⚠️  {escape(str(warning))}[/yellow]")
        # Set when --force-delete-all suppresses the early exit so the cleanup phase
        # can run; exited on at the end of the command.
        deletion_failed = False

        if result.success and not initiated_only:
            console.print("\n[green]✓ Stack deleted successfully![/green]")
            console.print(f"Stack: {escape(str(stack_name))}")
            console.print(f"Status: {escape(str(result.status))}")
        elif initiated_only:
            console.print("\n[green]✓ Stack deletion initiated![/green]")
            console.print(f"Stack: {escape(str(stack_name))}")
            console.print(f"Region: {escape(str(region or 'default'))}")
            console.print()
            console.print("[bold]Monitor progress in the AWS Console:[/bold]")
            console.print(f"  CloudFormation → Stacks → {escape(str(stack_name))}")
            console.print()
            console.print("[bold]Or wait for it with:[/bold]")
            delete_wait = hints.command(
                "delete", "--force", "--wait", stack_name=stack_name, region=region
            )
            console.print(f"  [cyan]{delete_wait}[/cyan]", soft_wrap=True)
        else:
            console.print("\n[red]✗ Stack deletion failed![/red]")
            console.print(f"Status: {escape(str(result.status))}")
            console.print(f"Error: {escape(str(result.error or 'Unknown'))}")

            if result.error and "bucket" in result.error.lower():
                console.print()
                console.print(
                    "[yellow]Tip: Try again with --empty-buckets or --force-delete-all flag[/yellow]"
                )

            if not force_delete_all:
                sys.exit(1)
            else:
                # The early exit is skipped on purpose so the cleanup phase below
                # still runs — that is what --force-delete-all is for. But nothing
                # then set a failing code, so a stack that failed to delete was
                # indistinguishable to a caller from one that deleted cleanly
                # (#1230). Recorded here and exited on at the end, after the
                # cleanup has had its run.
                deletion_failed = True
                console.print()
                console.print(
                    "[yellow]Stack deletion failed, but continuing with force cleanup...[/yellow]"
                )

        # Post-deletion cleanup results from --force-delete-all.
        # The SDK already ran cleanup_retained_resources(); we just display the results.
        if force_delete_all:
            console.print()
            console.print("[bold blue]━" * 60 + "[/bold blue]")
            console.print(
                "[bold blue]Starting force cleanup of retained resources...[/bold blue]"
            )
            console.print("[bold blue]━" * 60 + "[/bold blue]")

            try:
                cleanup_result = result.cleanup_result or {}

                # Show cleanup summary
                console.print()
                console.print("[bold green]✓ Cleanup phase complete![/bold green]")
                console.print()

                total_deleted = (
                    len(cleanup_result.get("dynamodb_deleted", []))
                    + len(cleanup_result.get("logs_deleted", []))
                    + len(cleanup_result.get("buckets_deleted", []))
                )

                if total_deleted > 0:
                    console.print("[bold]Resources deleted:[/bold]")

                    if cleanup_result.get("dynamodb_deleted"):
                        console.print(
                            f"  • DynamoDB Tables: {len(cleanup_result['dynamodb_deleted'])}"
                        )
                        for table_name in cleanup_result["dynamodb_deleted"]:
                            console.print(f"    - {escape(str(table_name))}")

                    if cleanup_result.get("logs_deleted"):
                        console.print(
                            f"  • CloudWatch Log Groups: {len(cleanup_result['logs_deleted'])}"
                        )
                        for log_group in cleanup_result["logs_deleted"]:
                            console.print(f"    - {escape(str(log_group))}")

                    if cleanup_result.get("buckets_deleted"):
                        console.print(
                            f"  • S3 Buckets: {len(cleanup_result['buckets_deleted'])}"
                        )
                        for bucket in cleanup_result["buckets_deleted"]:
                            console.print(f"    - {escape(str(bucket))}")

                if cleanup_result.get("errors"):
                    console.print()
                    console.print(
                        "[bold yellow]⚠️  Some resources could not be deleted:[/bold yellow]"
                    )
                    for error in cleanup_result["errors"]:
                        console.print(
                            f"  • {escape(str(error['type']))}: {escape(str(error['resource']))}"
                        )
                        console.print(f"    Error: {escape(str(error['error']))}")

                if cleanup_result.get("kms_keys_retained") or supplied_key_arn:
                    console.print()
                    _print_retained_kms_keys(
                        cleanup_result.get("kms_keys_retained") or [],
                        supplied_key_arn=supplied_key_arn,
                        key_users=cleanup_result.get("kms_key_users"),
                    )

                console.print()

            except Exception as e:
                logger.error(f"Error during cleanup: {e}", exc_info=True)
                console.print(f"\n[red]✗ Cleanup phase error: {escape(str(e))}[/red]")
                console.print(
                    "[yellow]Some resources may remain - check AWS Console[/yellow]"
                )
        elif result.success and not initiated_only:
            # Standard deletion without force-delete-all — stack was fully deleted.
            # `not initiated_only` matters: this note reads as a post-mortem of a
            # finished deletion, and it was printing under a deletion that had only
            # been started, reinforcing the false "deleted successfully" above it.
            console.print()
            console.print(
                "[bold]Note:[/bold] LoggingBucket (if exists) is retained by design."
            )
            console.print("Delete it manually if no longer needed:")
            console.print("  [cyan]aws s3 rb s3://<logging-bucket-name> --force[/cyan]")
            console.print()
            found = result.retained_kms_keys or {}
            _print_retained_kms_keys(
                found.get("kms_keys_retained") or [],
                stack_id=result.stack_id,
                supplied_key_arn=supplied_key_arn,
                key_users=found.get("kms_key_users"),
            )
            console.print()

        if deletion_failed:
            console.print(
                "[red]✗ The stack was not deleted. The force cleanup above ran "
                "anyway; check the AWS Console for what remains.[/red]"
            )
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error deleting stack: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="delete-documents")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--document-ids",
    help="Comma-separated list of document IDs (S3 object keys) to delete",
)
@click.option(
    "--batch-id",
    help="Delete all documents in this batch (alternative to --document-ids)",
)
@click.option(
    "--pattern",
    help='Wildcard pattern to match document keys (e.g. "batch-123/*.pdf", "*invoice*")',
)
@click.option(
    "--status-filter",
    type=click.Choice(DOCUMENT_STATUS_VALUES),
    help=(
        "Only delete documents whose current status is exactly this value "
        "(use with --batch-id or --pattern). A document still being processed "
        "carries the name of its current step, such as OCR or EXTRACTING"
    ),
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be deleted without actually deleting",
)
@click.option(
    "--force",
    "-y",
    is_flag=True,
    help="Skip confirmation prompt",
)
@click.option("--region", help="AWS region (optional)")
def delete_documents_cmd(
    stack_name: str,
    document_ids: Optional[str],
    batch_id: Optional[str],
    pattern: Optional[str],
    status_filter: Optional[str],
    dry_run: bool,
    force: bool,
    region: Optional[str],
):
    """
    Delete documents and all associated data from the IDP system

    Permanently deletes documents including:
    - Source files from input bucket
    - Processed outputs from output bucket
    - DynamoDB tracking records
    - List entries in tracking table

    ⚠️  WARNING: This action cannot be undone.

    Examples:

      # Delete specific documents by ID
      idp-cli delete-documents --stack-name my-stack \\
          --document-ids "batch-123/doc1.pdf,batch-123/doc2.pdf"

      # Delete all documents in a batch
      idp-cli delete-documents --stack-name my-stack --batch-id cli-batch-20250123-091500-2b8e4d60

      # Delete only failed documents in a batch
      idp-cli delete-documents --stack-name my-stack --batch-id cli-batch-20250123-091500-2b8e4d60 --status-filter FAILED

      # Delete documents matching a wildcard pattern
      idp-cli delete-documents --stack-name my-stack --pattern "batch-123/*.pdf"

      # Delete all failed invoice documents
      idp-cli delete-documents --stack-name my-stack --pattern "*invoice*" --status-filter FAILED

      # Dry run to see what would be deleted
      idp-cli delete-documents --stack-name my-stack --batch-id cli-batch-20250123-091500-2b8e4d60 --dry-run

      # Force delete without confirmation
      idp-cli delete-documents --stack-name my-stack --document-ids "batch-123/doc1.pdf" --force
    """
    try:
        import boto3

        from idp_common.delete_documents import (
            delete_documents,
            get_documents_by_batch,
            get_documents_by_pattern,
        )
        from idp_sdk import IDPClient

        # Validate input - exactly one of document_ids, batch_id, or pattern required
        selector_count = sum(1 for x in [document_ids, batch_id, pattern] if x)
        if selector_count == 0:
            console.print(
                "[red]✗ Error: Must specify one of --document-ids, --batch-id, or --pattern[/red]"
            )
            sys.exit(1)

        if selector_count > 1:
            console.print(
                "[red]✗ Error: Cannot specify more than one of --document-ids, --batch-id, --pattern[/red]"
            )
            sys.exit(1)

        # Get stack resources
        console.print(
            f"[bold blue]Connecting to stack: {escape(str(stack_name))}[/bold blue]"
        )
        client = IDPClient(stack_name=stack_name, region=region)
        resources = client.stack.get_resources()

        input_bucket = resources.input_bucket
        output_bucket = resources.output_bucket
        tracking_table_name = resources.documents_table

        if not all([input_bucket, output_bucket, tracking_table_name]):
            console.print("[red]✗ Error: Could not find required stack resources[/red]")
            console.print(f"  InputBucket: {escape(str(input_bucket))}")
            console.print(f"  OutputBucket: {escape(str(output_bucket))}")
            console.print(f"  DocumentsTable: {escape(str(tracking_table_name))}")
            sys.exit(1)

        # Initialize AWS clients
        dynamodb = boto3.resource("dynamodb", region_name=region)
        s3_client = boto3.client("s3", region_name=region)
        tracking_table = dynamodb.Table(tracking_table_name)
        # The review queues' items of each document (item, drafts, history) are
        # purged with it, as the SDK and the UI delete do; a headless stack has none.
        review_store = None
        hitl_table = getattr(resources, "hitl_table", None)
        if hitl_table:
            from idp_common.review_queues.store import ReviewStore

            review_store = ReviewStore(hitl_table, region=region)

        # The section vector index (#2176). None means the host was resolved
        # through its Parameter Store contract, which does not carry it, so the
        # stack's outputs are asked; "" means the stack has none.
        section_vector_index = getattr(resources, "section_vector_index", None)
        if section_vector_index is None:
            section_vector_index = client.stack.section_vector_index()
        section_vector_index = section_vector_index or None

        # Get document list
        if document_ids:
            doc_list = _comma_separated_values(document_ids)
            if not doc_list:
                console.print(
                    "[red]✗ Error: --document-ids contains no document IDs. Give one "
                    "or more S3 object keys, comma-separated.[/red]"
                )
                sys.exit(1)
            console.print(f"Selected {len(doc_list)} document(s) for deletion")
        elif pattern:
            console.print(
                f"[bold blue]Finding documents matching pattern: {escape(str(pattern))}[/bold blue]"
            )
            doc_list = get_documents_by_pattern(
                tracking_table=tracking_table,
                pattern=pattern,
                status_filter=status_filter,
            )
            if not doc_list:
                console.print(
                    f"[yellow]No documents found matching pattern: {escape(str(pattern))}[/yellow]"
                )
                if status_filter:
                    console.print(
                        f"[yellow]  (with status filter: {escape(str(status_filter))})[/yellow]"
                    )
                sys.exit(0)
            console.print(f"Found {len(doc_list)} document(s) matching pattern")
            if status_filter:
                console.print(f"  (filtered by status: {escape(str(status_filter))})")
        else:
            console.print(
                f"[bold blue]Getting documents for batch: {escape(str(batch_id))}[/bold blue]"
            )
            doc_list = get_documents_by_batch(
                tracking_table=tracking_table,
                batch_id=batch_id,
                status_filter=status_filter,
            )
            if not doc_list:
                console.print(
                    f"[yellow]No documents found for batch: {escape(str(batch_id))}[/yellow]"
                )
                if status_filter:
                    console.print(
                        f"[yellow]  (with status filter: {escape(str(status_filter))})[/yellow]"
                    )
                sys.exit(0)
            console.print(f"Found {len(doc_list)} document(s) in batch")
            if status_filter:
                console.print(f"  (filtered by status: {escape(str(status_filter))})")

        # Show what will be deleted
        console.print()
        if dry_run:
            console.print(
                "[bold yellow]DRY RUN - No changes will be made[/bold yellow]"
            )
        console.print("[bold red]⚠️  Documents to be deleted:[/bold red]")
        console.print("━" * 60)
        for doc in doc_list[:10]:  # Show first 10
            console.print(f"  • {escape(str(doc))}")
        if len(doc_list) > 10:
            console.print(f"  ... and {len(doc_list) - 10} more")
        console.print("━" * 60)
        console.print()

        # Confirm unless --force or --dry-run
        if not force and not dry_run:
            response = click.confirm(
                f"Delete {len(doc_list)} document(s) permanently?",
                default=False,
            )
            if not response:
                console.print("[yellow]Deletion cancelled[/yellow]")
                return

        # Perform deletion
        console.print()
        with console.status(f"[bold red]Deleting {len(doc_list)} document(s)..."):
            result = delete_documents(
                object_keys=doc_list,
                tracking_table=tracking_table,
                s3_client=s3_client,
                input_bucket=input_bucket,
                output_bucket=output_bucket,
                dry_run=dry_run,
                continue_on_error=True,
                review_store=review_store,
                section_vector_index_arn=section_vector_index,
            )

        # Show results
        console.print()
        if dry_run:
            console.print("[bold yellow]DRY RUN COMPLETE[/bold yellow]")
            console.print(
                f"Would delete {escape(str(result['total_count']))} document(s)"
            )
        elif result["success"]:
            console.print(
                f"[green]✓ Successfully deleted {escape(str(result['deleted_count']))} document(s)[/green]"
            )
        else:
            console.print(
                f"[yellow]⚠ Deleted {escape(str(result['deleted_count']))}/{escape(str(result['total_count']))} document(s)[/yellow]"
            )
            console.print(f"[red]  {escape(str(result['failed_count']))} failed[/red]")

        # Show details for failures
        if result.get("results"):
            failures = [r for r in result["results"] if not r.get("success")]
            if failures and not dry_run:
                console.print()
                console.print("[bold red]Failed deletions:[/bold red]")
                for f in failures[:5]:
                    console.print(f"  • {escape(str(f['object_key']))}")
                    for err in f.get("errors", []):
                        console.print(f"    [red]{escape(str(err))}[/red]")
                if len(failures) > 5:
                    console.print(f"  ... and {len(failures) - 5} more failures")

        console.print()

        # A run that deleted nothing at all must not report success: an automated
        # cleanup step otherwise proceeds having removed no documents (#1230). The
        # reporting branch above had no `sys.exit`, so "⚠ Deleted 0/2 document(s)"
        # and "2 failed" were followed by exit 0.
        #
        # Scoped to the total failure the issue names. A *partial* failure still
        # exits 0, which is a residual rather than a decision anyone would defend:
        # see `test_a_partial_failure_still_exits_zero_and_that_is_the_residual`.
        if not dry_run and result["deleted_count"] == 0 and result["failed_count"] > 0:
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error deleting documents: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _read_attribute_options(
    attribute_pairs: Tuple[str, ...], attributes_file: Optional[str]
) -> Dict[str, Any]:
    """The `--attributes-file` object overlaid by each `--attribute key=value`.

    Values given as pairs are strings. A key given twice as a pair is refused
    rather than silently resolved. Raises ValueError (or OSError for the file).
    """
    attributes: Dict[str, Any] = {}
    if attributes_file:
        with open(attributes_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(f"{attributes_file}: must hold a JSON object")
        attributes.update(data)
    seen = set()
    for pair in attribute_pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise ValueError(f"--attribute {pair!r} is not in key=value form")
        key = key.strip()
        if key in seen:
            raise ValueError(f"--attribute {key!r} is given more than once")
        seen.add(key)
        attributes[key] = value
    return attributes


def _process_impl(
    stack_name: str,
    manifest: Optional[str],
    directory: Optional[str],
    s3_uri: Optional[str],
    test_set: Optional[str],
    context: Optional[str],
    batch_id: Optional[str],
    file_pattern: str,
    recursive: bool,
    config: Optional[str],
    batch_prefix: str,
    monitor: bool,
    refresh_interval: int,
    region: Optional[str],
    number_of_files: Optional[int],
    config_version: Optional[str],
    config_revision: Optional[int] = None,
    attribute_pairs: Tuple[str, ...] = (),
    attributes_file: Optional[str] = None,
    test_set_version: Optional[int] = None,
):
    """Implementation for process and run_inference commands"""
    try:
        # A test set version pins the labels a test set run is scored against, so
        # it means nothing for any other source. Refused rather than ignored, or a
        # caller who meant to pin would believe the batch was scored against it.
        if test_set_version is not None and not test_set:
            console.print(
                "[red]✗ Error: --test-set-version can only be used with "
                "--test-set[/red]"
            )
            sys.exit(1)

        # Caller-supplied document attributes (#1851): `--attributes-file`, then
        # each `--attribute key=value` on top. Only the input syntax is checked
        # here; the SDK validates the set against the attribute rules and refuses
        # an invalid one before anything is uploaded.
        attributes = None
        if attribute_pairs or attributes_file:
            if test_set:
                console.print(
                    "[red]✗ Error: --attribute/--attributes-file cannot be used "
                    "with --test-set[/red]"
                )
                sys.exit(1)
            try:
                attributes = _read_attribute_options(attribute_pairs, attributes_file)
            except (OSError, ValueError) as e:
                console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
                sys.exit(1)
        # Passed only when given, so a submission without attributes makes exactly
        # the SDK call it always did.
        attribute_kwargs = {"attributes": attributes} if attributes is not None else {}

        # Validate mutually exclusive options
        if not manifest and not directory and not s3_uri and not test_set:
            console.print(
                "[red]✗ Error: Must specify one of: --manifest, --dir, --s3-uri, or --test-set[/red]"
            )
            sys.exit(1)

        input_count = sum(
            1 for x in [manifest, directory, s3_uri, test_set] if x is not None
        )
        if input_count > 1:
            console.print("[red]✗ Error: Cannot specify multiple input sources[/red]")
            sys.exit(1)

        # `--config` cannot be honoured on a batch submission, so refuse rather
        # than submit the batch under a configuration the caller did not ask for.
        #
        # Forwarding the value would not honour it either. `batch.process` takes a
        # `config_path`, hands it to `BatchProcessor(config_path=...)`, which assigns
        # `self.config_path` and never reads it again — there is no read of that
        # attribute anywhere in `idp_sdk`. A wiring fix would therefore leave the
        # batch running under the stack's existing configuration exactly as before,
        # while making the option look plumbed to the next reader. Applying a local
        # YAML for real means writing it into the stack's configuration table, which
        # re-configures the stack for every later run rather than for this batch, and
        # is not something an unqualified `--config` should do.
        #
        # A batch is paid work whose results the caller will compare and act on, so
        # the wrong configuration is not a degraded outcome. The two-step form below
        # is the supported way to process under a file, and it is the one the run is
        # then recorded against.
        if config:
            console.print(
                "[red]✗ Error: --config is not applied to a batch submission.[/red]"
            )
            console.print(
                f"  Nothing in the submission path reads [cyan]{escape(str(config))}"
                "[/cyan], so the batch would run under the stack's existing "
                "configuration at full cost."
            )
            console.print(
                "[yellow]Upload the file as a configuration profile, then process "
                "under that profile:[/yellow]"
            )
            upload = hints.command(
                "config-upload",
                "--config-file",
                config,
                "--config-profile <name>",
                stack_name=stack_name,
                region=region,
            )
            process_again = hints.command(
                "process",
                "...",
                "--config-profile <name>",
                stack_name=stack_name,
                region=region,
            )
            console.print(f"   [cyan]{upload}[/cyan]", soft_wrap=True)
            console.print(f"   [cyan]{process_again}[/cyan]", soft_wrap=True)
            sys.exit(1)

        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        # Handle test set processing
        if test_set:
            # The SDK starts the run; this command prints what it reports.
            # `--config-revision` is forwarded too, or `--test-set --config-profile v2
            # --config-revision 7` would run under whatever v2 currently holds while
            # the run is recorded, and later compared, as r7.
            if test_set_version is not None:
                console.print(
                    f"[blue]Scoring against test set version {escape(str(test_set_version))}[/blue]"
                )
            result = client.batch.process_test_set(
                test_set,
                context=context,
                number_of_files=number_of_files,
                config_version=config_version,
                config_revision=config_revision,
                test_set_version=test_set_version,
                progress=_print_test_set_progress,
            )
            result_batch_id = result.batch_id
            result_queued = result.documents_queued
            result_uploaded = result.documents_uploaded
            result_failed = result.documents_failed
        else:
            # Handle manifest/directory/S3 processing via IDPClient
            if manifest:
                result = client.batch.process(
                    manifest=manifest,
                    batch_prefix=batch_prefix,
                    batch_id=batch_id,
                    number_of_files=number_of_files,
                    config_version=config_version,
                    config_revision=config_revision,
                    **attribute_kwargs,
                )
            elif directory:
                result = client.batch.process(
                    directory=directory,
                    file_pattern=file_pattern,
                    recursive=recursive,
                    batch_prefix=batch_prefix,
                    batch_id=batch_id,
                    number_of_files=number_of_files,
                    config_version=config_version,
                    config_revision=config_revision,
                    **attribute_kwargs,
                )
            elif s3_uri:
                result = client.batch.process(
                    s3_uri=s3_uri,
                    file_pattern=file_pattern,
                    recursive=recursive,
                    batch_prefix=batch_prefix,
                    batch_id=batch_id,
                    number_of_files=number_of_files,
                    config_version=config_version,
                    config_revision=config_revision,
                    **attribute_kwargs,
                )
            else:
                raise ValueError("No input source specified")

            result_batch_id = result.batch_id
            result_queued = result.documents_queued
            result_uploaded = result.documents_uploaded
            result_failed = result.documents_failed

        # Show results
        console.print()
        console.print(
            f"[bold blue]Batch ID: {escape(str(result_batch_id))}[/bold blue]"
        )
        console.print(f"Documents queued: {escape(str(result_queued))}")

        if result_uploaded > 0:
            console.print(f"Files uploaded: {escape(str(result_uploaded))}")
        if result_failed > 0:
            console.print(f"[red]Files failed: {escape(str(result_failed))}[/red]")

        console.print()

        # Monitor if requested
        if monitor and result_queued > 0:
            # The returned exit code is deliberately not propagated, and the
            # asymmetry with `status --wait` is the point. This command's work is
            # the submission, which succeeded; `--monitor` is a view of what
            # happens next. Exiting non-zero because 1 of 100 documents failed
            # would stop `process --monitor && download-results` from collecting
            # the 99 that worked. Ask for the batch's verdict with
            # `idp-cli status --batch-id <id>`, which answers exactly that.
            _monitor_progress(
                client=client,
                batch_id=result_batch_id,
                refresh_interval=refresh_interval,
                region=region,
            )

        # A test run is scored once its documents finish, and its scores are read
        # by its id with `test-result`, which `status` does not show.
        if test_set:
            display.show_test_result_instructions(stack_name, result_batch_id, region)

    except Exception as e:
        logger.error(f"Error processing batch: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--manifest",
    type=click.Path(exists=True),
    help="Path to manifest file (CSV or JSON)",
)
@click.option(
    "--dir",
    "directory",
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
    help="Local directory containing documents to process",
)
@click.option("--s3-uri", help="S3 URI to process (e.g., s3://bucket/prefix/)")
@click.option("--test-set", help="Test set ID to process from test set bucket")
@click.option(
    "--context", help="Context description for test run (used with --test-set)"
)
@click.option(
    "--batch-id",
    help="Custom batch ID (auto-generated if not provided, ignored with --test-set)",
)
@click.option(
    "--file-pattern",
    default="*.pdf",
    help="File pattern for directory/S3 scanning (default: *.pdf)",
)
@click.option(
    "--recursive/--no-recursive",
    default=True,
    help="Include subdirectories when scanning (default: recursive)",
)
@click.option(
    # Deliberately untyped. `click.Path(exists=True)` would make a mistyped path
    # exit 2 on the path before the refusal is reached, so the user would fix the
    # typo only to be told the option is not applied at all — two round trips for
    # one mistake. Nothing here opens the file, so its existence is irrelevant.
    "--config",
    help=(
        "Not applied to a batch, and refused rather than ignored. Upload the file "
        "with 'config-upload' and process under it with --config-profile."
    ),
)
@click.option(
    "--batch-prefix",
    default="cli-batch",
    help="Batch ID prefix (used only if --batch-id not provided, default: cli-batch)",
)
@click.option("--monitor", is_flag=True, help="Monitor progress until completion")
@click.option(
    "--refresh-interval",
    default=5,
    type=int,
    help="Seconds between status checks (default: 5)",
)
@click.option("--region", help="AWS region (optional)")
@click.option(
    "--number-of-files",
    type=int,
    help="Limit number of files to process (for testing purposes)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Configuration profile to use for processing (e.g., default, lending); --config-version is the former name and still works",
)
@click.option(
    "--config-revision",
    type=int,
    help=(
        "Revision of --config-profile to pin (e.g. 7). Omit to process under the "
        "profile's current configuration; pinning reproduces exactly what that "
        "revision recorded."
    ),
)
@click.option(
    "--test-set-version",
    type=click.IntRange(min=1),
    help=(
        "Published version of --test-set to score the run against (e.g. 3). Omit "
        "to score the set's current labels, including corrections still in "
        "progress."
    ),
)
@click.option(
    "--attribute",
    "attribute_pairs",
    multiple=True,
    metavar="KEY=VALUE",
    help=(
        "Document attribute stored with every document and returned with its "
        "results (repeatable), e.g. --attribute account_id=ACME-0042. Values are "
        "strings; use --attributes-file for numbers, booleans or lists. A "
        "manifest's 'attributes' column overrides these per key."
    ),
)
@click.option(
    "--attributes-file",
    type=click.Path(exists=True, dir_okay=False),
    help="JSON object of document attributes for every document (see --attribute).",
)
def process(
    stack_name: str,
    manifest: Optional[str],
    directory: Optional[str],
    s3_uri: Optional[str],
    test_set: Optional[str],
    context: Optional[str],
    batch_id: Optional[str],
    file_pattern: str,
    recursive: bool,
    config: Optional[str],
    batch_prefix: str,
    monitor: bool,
    refresh_interval: int,
    region: Optional[str],
    number_of_files: Optional[int],
    config_version: Optional[str],
    config_revision: Optional[int],
    test_set_version: Optional[int],
    attribute_pairs: Tuple[str, ...],
    attributes_file: Optional[str],
):
    """
    Process documents

    Specify documents using ONE of:
      --manifest: Explicit manifest file (CSV or JSON)
                 If manifest contains baseline_source column, automatically creates
                 "idp-cli" test set for Test Studio integration and evaluation
      --dir: Local directory (auto-generates manifest)
      --s3-uri: S3 URI (auto-generates manifest, any bucket)
      --test-set: Process existing test set from test set bucket (use test set ID)

    Test Studio Integration:
      - --test-set: Processes existing test sets and tracks results in Test Studio UI
      - --context: Adds descriptive labels to test runs (e.g., "Model v2.1", "Production validation")
      - Manifests with baselines: Automatically creates test sets for accuracy evaluation
      - All processing appears in Test Studio dashboard for analysis and comparison

    Examples:

      # Process from manifest file
      idp-cli process --stack-name my-stack --manifest docs.csv --monitor

      # Process all PDFs in local directory
      idp-cli process --stack-name my-stack --dir ./documents/ --monitor

      # Process with custom batch ID
      idp-cli process --stack-name my-stack --dir ./docs/ --batch-id my-experiment-v1 --monitor

      # Process S3 URI (any bucket)
      idp-cli process --stack-name my-stack --s3-uri s3://data-lake/archive/2024/ --monitor

      # Process with file pattern
      idp-cli process --stack-name my-stack --dir ./docs/ --file-pattern "invoice*.pdf"

      # Process test set (integrates with Test Studio UI - use test set ID)
      idp-cli process --stack-name my-stack --test-set fcc-example-test --monitor

      # Process test set with custom context
      idp-cli process --stack-name my-stack --test-set fcc-example-test --context "Experiment v2.1" --monitor

      # Process test set with limited files for quick testing
      idp-cli process --stack-name my-stack --test-set fcc-example-test --number-of-files 5 --monitor

      # Score a test set run against its published version 3, not its current labels
      idp-cli process --stack-name my-stack --test-set fcc-example-test --test-set-version 3 --monitor

      # Process with specific configuration profile
      idp-cli process --stack-name my-stack --dir ./documents/ --config-profile v2 --monitor

      # Process manifest with baselines (automatically creates "idp-cli" test set for Test Studio integration)
      idp-cli process --stack-name my-stack --manifest docs_with_baselines.csv --monitor
    """
    return _process_impl(
        stack_name,
        manifest,
        directory,
        s3_uri,
        test_set,
        context,
        batch_id,
        file_pattern,
        recursive,
        config,
        batch_prefix,
        monitor,
        refresh_interval,
        region,
        number_of_files,
        config_version,
        config_revision,
        attribute_pairs,
        attributes_file,
        test_set_version=test_set_version,
    )


def _start_step_choices() -> List[str]:
    """What `--step` accepts: the step ids, the alias `ocr`, and `resume`.

    Read from `idp_common.run_plan.steps`, the one declaration of the pipeline's
    steps, so this module holds no step list of its own. Empty when the packages
    are not installed: `main()` then reports that before any command runs.
    """
    return list(run_steps.start_values()) if run_steps else []


def _skippable_step_choices() -> List[str]:
    """What `--skip` accepts: the steps a run can leave out."""
    return list(run_steps.optional_step_ids()) if run_steps else []


def _reprocess_options(command):
    """The options `reprocess` and its deprecated alias `rerun-inference` share."""
    options = [
        click.option("--stack-name", required=True, help="CloudFormation stack name"),
        click.option(
            "--step",
            required=True,
            type=click.Choice(_start_step_choices()),
            help=(
                "Pipeline step to start at. 'ocr' is the beginning; 'resume' "
                "starts each document at the first step it has no output for"
            ),
        ),
        click.option(
            "--skip",
            multiple=True,
            type=click.Choice(_skippable_step_choices()),
            help="Optional step to leave out of the run (repeat for several)",
        ),
        # Named --config-profile, as on `process`: main() reads `--profile`
        # anywhere on the command line as the AWS profile and removes it before
        # Click sees it, so an option of that name here could never be set.
        click.option(
            "--config-profile",
            "profile",
            help=(
                "Configuration profile to process the documents under "
                "(default: the profile each document was processed with)"
            ),
        ),
        click.option(
            "--config-revision",
            "revision",
            type=int,
            help="Revision of --config-profile to process the documents under",
        ),
        click.option(
            "--document-ids",
            help="Comma-separated list of document IDs to reprocess",
        ),
        click.option(
            "--batch-id",
            help="Batch ID to get document IDs from (alternative to --document-ids)",
        ),
        click.option("--force", is_flag=True, help="Skip confirmation prompt"),
        click.option(
            "--monitor",
            is_flag=True,
            help="Monitor the documents this reprocess queued until they finish",
        ),
        click.option(
            "--refresh-interval",
            default=5,
            type=int,
            help="Seconds between status checks (default: 5)",
        ),
        click.option("--region", help="AWS region (optional)"),
    ]
    for option in reversed(options):
        command = option(command)
    return command


@cli.command(name="reprocess")
@_reprocess_options
def reprocess(
    stack_name: str,
    step: str,
    skip: tuple,
    profile: Optional[str],
    revision: Optional[int],
    document_ids: Optional[str],
    batch_id: Optional[str],
    force: bool,
    monitor: bool,
    refresh_interval: int,
    region: Optional[str],
):
    """
    Process documents again, starting at a step

    The stack decides, for each document, whether it can start at the step,
    clears the outputs the run will produce again and queues it. A document
    that cannot be processed again is reported with the reason and does not
    stop the others.

    A run produces the output of its start step and of every later step again.
    The outputs of the earlier steps are kept and read. --skip leaves an
    optional step out: its existing output is kept.

    Not every step exists in both processing modes: 'assessment' is a Pipeline
    mode step, and in Blueprint mode 'classification' and 'extraction' mean the
    beginning.

    Document ID Format: Use the S3 key format (e.g., "batch-id/document.pdf")

    Examples:

      # Start again at classification for specific documents
      idp-cli reprocess \\
          --stack-name my-stack \\
          --step classification \\
          --document-ids "batch-123/doc1.pdf,batch-123/doc2.pdf" \\
          --monitor

      # Run extraction again for a batch, without summarization and evaluation
      idp-cli reprocess \\
          --stack-name my-stack \\
          --step extraction \\
          --skip summarization --skip evaluation \\
          --batch-id cli-batch-20251015-143000-7f3a9c1e \\
          --monitor

      # Finish documents that stopped part-way, under a profile revision
      idp-cli reprocess \\
          --stack-name my-stack \\
          --step resume \\
          --config-profile claims --config-revision 4 \\
          --batch-id cli-batch-20251015-143000-7f3a9c1e
    """
    # Call the shared implementation directly. `rerun_inference` is the
    # `click.Command` the decorator stack leaves behind, not a function, so
    # calling that name here would invoke `Command.main()` instead.
    return _rerun_inference_impl(
        stack_name,
        step,
        document_ids,
        batch_id,
        force,
        monitor,
        refresh_interval,
        region,
        skip=skip,
        profile=profile,
        revision=revision,
    )


# Backward compatibility alias for run_inference
@cli.command(name="run-inference")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--manifest",
    type=click.Path(exists=True),
    help="Path to manifest file (CSV or JSON)",
)
@click.option(
    "--dir",
    "directory",
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
    help="Local directory containing documents to process",
)
@click.option("--s3-uri", help="S3 URI to process (e.g., s3://bucket/prefix/)")
@click.option("--test-set", help="Test set ID to process from test set bucket")
@click.option(
    "--context", help="Context description for test run (used with --test-set)"
)
@click.option(
    "--batch-id",
    help="Custom batch ID (auto-generated if not provided, ignored with --test-set)",
)
@click.option(
    "--file-pattern",
    default="*.pdf",
    help="File pattern for directory/S3 scanning (default: *.pdf)",
)
@click.option(
    "--recursive/--no-recursive",
    default=True,
    help="Include subdirectories when scanning (default: recursive)",
)
@click.option(
    # Deliberately untyped. `click.Path(exists=True)` would make a mistyped path
    # exit 2 on the path before the refusal is reached, so the user would fix the
    # typo only to be told the option is not applied at all — two round trips for
    # one mistake. Nothing here opens the file, so its existence is irrelevant.
    "--config",
    help=(
        "Not applied to a batch, and refused rather than ignored. Upload the file "
        "with 'config-upload' and process under it with --config-profile."
    ),
)
@click.option(
    "--batch-prefix",
    default="cli-batch",
    help="Batch ID prefix (used only if --batch-id not provided, default: cli-batch)",
)
@click.option("--monitor", is_flag=True, help="Monitor progress until completion")
@click.option(
    "--refresh-interval",
    default=5,
    type=int,
    help="Seconds between status checks (default: 5)",
)
@click.option("--region", help="AWS region (optional)")
@click.option(
    "--number-of-files",
    type=int,
    help="Limit number of files to process (for testing purposes)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Configuration profile to use for processing (e.g., default, lending); --config-version is the former name and still works",
)
@click.option(
    "--config-revision",
    type=int,
    help=(
        "Revision of --config-profile to pin (e.g. 7). Omit to process under the "
        "profile's current configuration; pinning reproduces exactly what that "
        "revision recorded."
    ),
)
@click.option(
    "--test-set-version",
    type=click.IntRange(min=1),
    help=(
        "Published version of --test-set to score the run against (e.g. 3). Omit "
        "to score the set's current labels, including corrections still in "
        "progress."
    ),
)
@click.option(
    "--attribute",
    "attribute_pairs",
    multiple=True,
    metavar="KEY=VALUE",
    help=(
        "Document attribute stored with every document and returned with its "
        "results (repeatable), e.g. --attribute account_id=ACME-0042. Values are "
        "strings; use --attributes-file for numbers, booleans or lists. A "
        "manifest's 'attributes' column overrides these per key."
    ),
)
@click.option(
    "--attributes-file",
    type=click.Path(exists=True, dir_okay=False),
    help="JSON object of document attributes for every document (see --attribute).",
)
def run_inference(
    stack_name: str,
    manifest: Optional[str],
    directory: Optional[str],
    s3_uri: Optional[str],
    test_set: Optional[str],
    context: Optional[str],
    batch_id: Optional[str],
    file_pattern: str,
    recursive: bool,
    config: Optional[str],
    batch_prefix: str,
    monitor: bool,
    refresh_interval: int,
    region: Optional[str],
    number_of_files: Optional[int],
    config_version: Optional[str],
    config_revision: Optional[int],
    test_set_version: Optional[int],
    attribute_pairs: Tuple[str, ...],
    attributes_file: Optional[str],
):
    """
    Run inference on a batch of documents

    ⚠️  DEPRECATED: This command is maintained for backward compatibility.
    Please use 'idp-cli process' instead for new workflows.

    Equivalent command:
      idp-cli process --stack-name <stack> --manifest <file> [options]
    """
    return _process_impl(
        stack_name,
        manifest,
        directory,
        s3_uri,
        test_set,
        context,
        batch_id,
        file_pattern,
        recursive,
        config,
        batch_prefix,
        monitor,
        refresh_interval,
        region,
        number_of_files,
        config_version,
        config_revision,
        attribute_pairs,
        attributes_file,
        test_set_version=test_set_version,
    )


@cli.command(name="rerun-inference")
@_reprocess_options
def rerun_inference(
    stack_name: str,
    step: str,
    skip: tuple,
    profile: Optional[str],
    revision: Optional[int],
    document_ids: Optional[str],
    batch_id: Optional[str],
    force: bool,
    monitor: bool,
    refresh_interval: int,
    region: Optional[str],
):
    """
    DEPRECATED: Use 'reprocess' instead
    """
    # Call the new reprocess implementation
    return _rerun_inference_impl(
        stack_name,
        step,
        document_ids,
        batch_id,
        force,
        monitor,
        refresh_interval,
        region,
        skip=skip,
        profile=profile,
        revision=revision,
    )


def _mode_name(mode: str) -> str:
    return "Blueprint mode" if mode == run_steps.BDA else "Pipeline mode"


def _print_cleared_and_kept(
    cleared: List[str], kept: List[str], left_out: List[str]
) -> None:
    """One mode's inventory: what the run produces again, and what it reads."""
    console.print("[bold]What will be cleared and produced again:[/bold]")
    for name in cleared:
        console.print(f"  • {escape(str(name))}")
    console.print()
    console.print("[bold]What will be kept:[/bold]")
    for name in kept:
        console.print(f"  • {escape(str(name))}")
    for name in left_out:
        console.print(f"  • {escape(str(name))} (skipped)")
    if not kept and not left_out:
        console.print("  • Nothing: the run starts at the beginning")


def _describe_reprocess(step: str, skip: tuple) -> None:
    """Say what a reprocess from ``step`` clears and keeps, before it is confirmed.

    The inventory is the planned steps of the run (``planned.describe_start``),
    per processing mode. Which mode a document is in is the stack's to say, so
    both are shown: the first output has a different name in each, so the two
    never read the same.
    """
    from idp_common.run_plan.planned import describe_start

    console.print(f"[bold yellow]⚠️  Rerun Step: {escape(str(step))}[/bold yellow]")
    console.print("━" * 60)
    if step == run_steps.RESUME:
        console.print(
            "Each document starts at the first step it has no output for. "
            "What it already has is kept; that step and the later ones run."
        )
        if skip:
            console.print(f"Left out of the run: {escape(str(', '.join(skip)))}")
        console.print("━" * 60)
        console.print()
        return

    for index, mode in enumerate(run_steps.MODES):
        if index:
            console.print()
        console.print(f"[bold cyan]{escape(str(_mode_name(mode)))}[/bold cyan]")
        try:
            description = describe_start(step, mode, skip=skip)
        except run_steps.StepNotInMode:
            console.print(
                f"  The step '{escape(str(step))}' does not exist in {escape(str(_mode_name(mode)))}: "
                "such a document is refused"
            )
            continue
        _print_cleared_and_kept(
            description.cleared, description.kept, description.left_out
        )
    console.print("━" * 60)
    console.print()


# Implementation moved from rerun_inference - now used by re_process
def _rerun_inference_impl(
    stack_name: str,
    step: str,
    document_ids: Optional[str],
    batch_id: Optional[str],
    force: bool,
    monitor: bool,
    refresh_interval: int,
    region: Optional[str],
    skip: tuple = (),
    profile: Optional[str] = None,
    revision: Optional[int] = None,
):
    try:
        # Validate mutually exclusive options
        if not document_ids and not batch_id:
            console.print(
                "[red]✗ Error: Must specify either --document-ids or --batch-id[/red]"
            )
            sys.exit(1)

        if document_ids and batch_id:
            console.print(
                "[red]✗ Error: Cannot specify both --document-ids and --batch-id[/red]"
            )
            sys.exit(1)

        if revision is not None and not profile:
            console.print(
                "[red]✗ Error: --config-revision needs --config-profile[/red]"
            )
            sys.exit(1)

        from idp_sdk import IDPClient

        console.print(
            f"[bold blue]Initializing reprocess for stack: {escape(str(stack_name))}[/bold blue]"
        )
        client = IDPClient(stack_name=stack_name, region=region)

        # Get document count for confirmation display
        if document_ids:
            doc_id_list = _comma_separated_values(document_ids)
            if not doc_id_list:
                console.print(
                    "[red]✗ Error: --document-ids contains no document IDs. Give one "
                    "or more document IDs, comma-separated, or use --batch-id.[/red]"
                )
                sys.exit(1)
            console.print(f"Processing {len(doc_id_list)} specified documents")
            reprocess_doc_ids = doc_id_list
            reprocess_batch_id = None
        else:
            console.print(f"Getting document IDs from batch: {escape(str(batch_id))}")
            # Pre-fetch IDs for count display (SDK will re-fetch internally if batch_id passed)
            doc_id_list = client.batch.get_document_ids(batch_id)
            console.print(f"Found {len(doc_id_list)} documents in batch")
            reprocess_doc_ids = doc_id_list
            reprocess_batch_id = None  # Pass explicit list so SDK doesn't re-fetch

        # Show what will be cleared and kept, from the step list
        console.print()
        _describe_reprocess(step, skip)

        # Confirmation unless --force
        if not force:
            if not click.confirm(
                f"Reprocess {len(doc_id_list)} documents from {step} step?",
                default=True,
            ):
                console.print("[yellow]Rerun cancelled[/yellow]")
                return

        # Perform reprocess via SDK
        console.print()
        with console.status(
            f"[bold green]Reprocessing {len(doc_id_list)} documents..."
        ):
            result = client.batch.reprocess(
                step=step,
                document_ids=reprocess_doc_ids,
                batch_id=reprocess_batch_id,
                skip=list(skip),
                version=profile,
                revision=revision,
            )

        # Show results: the counts, then each document's own
        console.print()
        if result.documents_queued > 0:
            console.print(
                f"[green]✓ Queued {escape(str(result.documents_queued))} documents for {escape(str(step))} reprocessing[/green]"
            )
            for queued in result.results:
                if queued.queued:
                    console.print(
                        f"  • {escape(queued.document_id)}: starts at "
                        f"{escape(str(queued.start_step or step))}"
                    )

        if result.documents_failed > 0:
            console.print(
                f"[red]✗ Failed to queue {escape(str(result.documents_failed))} documents[/red]"
            )
            for failed in result.failed_documents:
                reason = failed.get("reason")
                console.print(
                    f"  • {escape(failed['object_key'])}: {escape(failed['error'])}"
                    + (
                        f" ({escape(reason)})"
                        if reason and reason != failed["error"]
                        else ""
                    )
                )

        console.print()

        # The documents this reprocess queued, and only those: one the server
        # refused keeps the status of its previous run, which is not this
        # reprocess's outcome. They are read as documents, so a `--document-ids`
        # reprocess, which has no batch, is not looked up as one (#3008).
        queued_ids = [queued.document_id for queued in result.results if queued.queued]
        if monitor and queued_ids:
            # Not propagated, for the reason given at the `process --monitor` call.
            _monitor_progress(
                client=client,
                batch_id=batch_id,
                refresh_interval=refresh_interval,
                document_ids=queued_ids,
                region=region,
            )

    except Exception as e:
        logger.error(f"Error rerunning documents: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--batch-id", help="Batch identifier or PK substring to search for")
@click.option("--document-id", help="Single document ID (alternative to --batch-id)")
@click.option(
    "--object-status",
    type=click.Choice(DOCUMENT_STATUS_VALUES),
    help=(
        "Filter by document status (e.g., COMPLETED, FAILED, QUEUED, RUNNING, "
        "EXTRACTING). Default: every status"
    ),
)
@click.option("--wait", is_flag=True, help="Wait for all documents to complete")
@click.option(
    "--refresh-interval",
    default=5,
    type=int,
    help="Seconds between status checks (default: 5)",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "json"]),
    default="table",
    help="Output format: table (default) or json",
)
@click.option(
    "--show-details",
    is_flag=True,
    help="Show detailed information about matching documents",
)
@click.option(
    "--get-time",
    is_flag=True,
    help="Calculate and display timing statistics (processing time, queue time, etc.)",
)
@click.option(
    "--include-metering",
    is_flag=True,
    help="Include Lambda metering statistics (GB-seconds by stage) when using --get-time",
)
@click.option("--region", help="AWS region (optional)")
def status(
    stack_name: str,
    batch_id: Optional[str],
    document_id: Optional[str],
    object_status: Optional[str],
    wait: bool,
    refresh_interval: int,
    output_format: str,
    show_details: bool,
    get_time: bool,
    include_metering: bool,
    region: Optional[str],
):
    """
    Check status of documents by batch ID, document ID, or search criteria

    Specify ONE of:
      --batch-id: Search for documents with PK containing this substring
      --document-id: Check status of a single document

    Optional filters and display options:
      --object-status: Filter by status (COMPLETED, FAILED, QUEUED, RUNNING, ...)
      --show-details: Show detailed document information
      --get-time: Calculate timing statistics
      --include-metering: Include Lambda metering data (requires --get-time)

    Examples:

      # Search for all documents in a batch (PK substring search)
      idp-cli status --stack-name my-stack --batch-id cli-batch-20250110-153045-abc12345

      # Search for completed documents in a batch
      idp-cli status --stack-name my-stack --batch-id batch-123 --object-status COMPLETED

      # Search with timing statistics
      idp-cli status --stack-name my-stack --batch-id batch-123 --object-status COMPLETED --get-time

      # Search with timing and Lambda metering
      idp-cli status --stack-name my-stack --batch-id test --object-status COMPLETED --get-time --include-metering

      # Check single document status
      idp-cli status --stack-name my-stack --document-id batch-123/invoice.pdf

      # Monitor documents until completion
      idp-cli status --stack-name my-stack --batch-id batch-123 --wait

      # Get JSON output for scripting
      idp-cli status --stack-name my-stack --batch-id batch-123 --format json
    """
    try:
        from .search_tracking_table import TrackingTableSearcher

        # Progress, headers and errors on this command go to stderr, because
        # `--format json` puts a payload on stdout and the batch-id search used to
        # print four lines ahead of it — so `status --batch-id b --format json | jq`
        # failed at char 0, the same symptom #905 reported for config-revisions.
        # The rendered table further down stays on stdout: there it IS the output.

        # Validate mutually exclusive options
        if not batch_id and not document_id:
            err_console.print(
                "[red]✗ Error: Must specify either --batch-id or --document-id[/red]"
            )
            sys.exit(1)

        if batch_id and document_id:
            err_console.print(
                "[red]✗ Error: Cannot specify both --batch-id and --document-id[/red]"
            )
            sys.exit(1)

        # Get document IDs to monitor
        if batch_id:
            # Use TrackingTableSearcher for PK substring search
            searcher = TrackingTableSearcher(stack_name=stack_name, region=region)

            # With no --object-status, one scan selects every record that carries a
            # status. It used to run one scan per status in a hand-written list,
            # which held `PROCESSING` (no record carries it) and none of the step
            # statuses, so a document mid-pipeline was left out of the result and
            # out of --wait.
            if not object_status:
                err_console.print(
                    f"[yellow]Searching for documents with PK containing '{escape(str(batch_id))}'...[/yellow]"
                )
            search_results = searcher.search_by_pk_and_status(
                pk=batch_id, object_status=object_status or None
            )
            if not object_status and search_results.get("success"):
                err_console.print(
                    f"[green]✓ Found {escape(str(search_results.get('count', 0)))} matching documents[/green]"
                )

            if not search_results.get("success"):
                err_console.print(
                    f"[red]✗ Search failed: {escape(str(search_results.get('error')))}[/red]"
                )
                sys.exit(1)

            if search_results.get("count", 0) == 0 and not (
                not object_status
                and not get_time
                and _batch_is_known(stack_name, region, batch_id)
            ):
                msg = f"No documents found matching batch-id '{batch_id}'"
                if object_status:
                    msg += f" with status '{object_status}'"
                err_console.print(f"[yellow]{escape(str(msg))}[/yellow]")
                sys.exit(1)

            # Extract document IDs from search results
            document_ids = []
            for item in search_results.get("items", []):
                # Extract ObjectKey from DynamoDB format
                object_key = item.get("ObjectKey", {}).get("S")
                if object_key:
                    document_ids.append(object_key)

            identifier = batch_id

            # Display search results summary if not waiting
            if not wait and not get_time:
                err_console.print()
                err_console.print(
                    f"[bold blue]Search Results for: {escape(str(batch_id))}[/bold blue]"
                )
                if object_status:
                    err_console.print(
                        f"[dim]Status filter: {escape(str(object_status))}[/dim]"
                    )
                err_console.print(f"[dim]Documents found: {len(document_ids)}[/dim]")
                err_console.print()

                # Show details if requested. Skipped for --format json: this renders
                # a Rich table through the searcher's own stdout console, which would
                # land in front of the payload, and a caller asking for JSON wants
                # the machine-readable document list, not a second rendered copy.
                if show_details and output_format != "json":
                    searcher.display_results(search_results, show_details=True)
                    err_console.print()

        else:
            # Single document
            document_ids = [document_id]
            identifier = document_id

        # Handle timing statistics display (only for batch-id searches)
        if get_time and batch_id:
            timing_stats = searcher.calculate_timing_statistics(
                search_results, include_metering=include_metering
            )
            if output_format == "json" and not wait:
                # The statistics dict is the payload. This branch used to render
                # the Rich tables whatever `--format` said, so `--get-time
                # --format json` never produced JSON at all.
                emit_json(timing_stats)
                sys.exit(0)
            console.print()
            searcher.display_timing_statistics(timing_stats)

            # If not waiting, we're done
            if not wait:
                sys.exit(0)

            console.print()

        if wait:
            # JSON format not compatible with live monitoring
            if output_format == "json":
                err_console.print(
                    "[yellow]Warning: --format json ignored with --wait (using table display for live monitoring)[/yellow]"
                )
                err_console.print()

            from idp_sdk import IDPClient as _IDPClient

            _client = _IDPClient(stack_name=stack_name, region=region)
            # Monitor until completion, and exit on what it found. `status` is a
            # query, so its exit code is its answer — and the polled branch below
            # has always exited on that answer. This branch discarded it, so the
            # same batch reported 1 when polled and 0 when waited on, and `--wait`
            # is the form a pipeline uses (#1230).
            sys.exit(
                _monitor_progress(
                    client=_client,
                    # A document id is not a batch id: the hints would name
                    # `--batch-id <document id>`, which is not found.
                    batch_id=None if document_id else identifier,
                    refresh_interval=refresh_interval,
                    document_id=document_id,
                    region=region,
                )
            )
        else:
            # Show current status once via IDPClient
            from idp_sdk import IDPClient as _IDPClient

            _client = _IDPClient(stack_name=stack_name, region=region)
            # A document id is read as one, never as a batch id: the batch lookup
            # answers "Batch not found" for it (#2961).
            batch_status = (
                _client.batch.get_documents_status([document_id])
                if document_id
                else _client.batch.get_status(identifier)
            )
            if document_id:
                batch_status = _with_single_document_review(
                    _client, batch_status, document_id
                )
            status_data, stats = _batch_status_to_display_dicts(batch_status)

            if output_format == "json":
                # JSON output for programmatic use
                json_output = display.format_status_json(status_data, stats)
                emit_json(json_output)

                # Determine exit code from JSON
                import json as json_module

                result = json_module.loads(json_output)
                sys.exit(result.get("exit_code", 2))
            else:
                # Table output for human viewing
                console.print()
                if batch_id:
                    console.print(
                        f"[bold blue]Batch: {escape(str(batch_id))}[/bold blue]"
                    )
                else:
                    console.print(
                        f"[bold blue]Document: {escape(str(document_id))}[/bold blue]"
                    )

                display.display_status_table(status_data)

                # Show statistics
                console.print(display.create_statistics_panel(stats))

                # Show final status summary and exit with appropriate code
                exit_code = display.show_final_status_summary(status_data, stats)
                sys.exit(exit_code)

    except Exception as e:
        logger.error(f"Error checking status: {e}", exc_info=True)
        err_console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--limit", default=10, type=int, help="Maximum number of batches to list")
@click.option("--region", help="AWS region (optional)")
def list_batches(stack_name: str, limit: int, region: Optional[str]):
    """
    List recent batch processing jobs

    Example:

      idp-cli list-batches --stack-name my-stack --limit 5
    """
    try:
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)
        result = client.batch.list(limit=limit)

        if not result.batches:
            console.print("[yellow]No batches found[/yellow]")
            return

        # Create table
        table = Table(
            title=f"Recent Batches (Last {escape(str(limit))})", show_header=True
        )
        table.add_column("Batch ID", style="cyan")
        table.add_column("Documents", justify="right")
        table.add_column("Queued", justify="right")
        table.add_column("Failed", justify="right")
        table.add_column("Timestamp")

        for batch in result.batches:
            table.add_row(
                escape(str(batch.batch_id)),
                str(len(batch.document_ids)),
                escape(str(batch.queued)),
                escape(str(batch.failed)),
                escape(str(batch.timestamp[:19])),  # Trim timestamp
            )

        console.print()
        console.print(table)
        console.print()

    except Exception as e:
        logger.error(f"Error listing batches: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--batch-id",
    help="Batch identifier (mutually exclusive with --document-id/--run-id)",
)
@click.option(
    "--document-id",
    help="Document object key — required with --run-id to download a specific version",
)
@click.option(
    "--run-id",
    help="Version run id (from `idp-cli list-versions`). Downloads the exact "
    "pinned bytes of that processing run. Requires --document-id.",
)
@click.option(
    "--output-dir",
    required=True,
    type=click.Path(),
    help="Output directory for downloaded results",
)
@click.option(
    "--file-types",
    default="all",
    help="File types to download: pages, sections, summary, evaluation, or 'all' (default: all)",
)
@click.option("--region", help="AWS region (optional)")
def download_results(
    stack_name: str,
    batch_id: Optional[str],
    document_id: Optional[str],
    run_id: Optional[str],
    output_dir: str,
    file_types: str,
    region: Optional[str],
):
    """
    Download processing results from OutputBucket

    Examples:

      # Download all results for a batch
      idp-cli download-results --stack-name my-stack --batch-id cli-batch-20251015-143000-7f3a9c1e --output-dir ./results/

      # Download only extraction results (sections)
      idp-cli download-results --stack-name my-stack --batch-id <id> --output-dir ./results/ --file-types sections

      # Download a specific document VERSION (exact bytes of one processing run)
      idp-cli download-results --stack-name my-stack --document-id loan-123/package.pdf \\
          --run-id 20250707T141530Z-exec-abc --output-dir ./results/
    """
    try:
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        # Version download path: pinned S3 object versions from a run manifest.
        if run_id:
            if not document_id:
                console.print("[red]✗ --run-id requires --document-id[/red]")
                sys.exit(1)
            console.print(
                f"[bold blue]Downloading version {escape(str(run_id))} of {escape(str(document_id))}[/bold blue]"
            )
            result = client.batch.download_version(
                document_id=document_id, run_id=run_id, output_dir=output_dir
            )
            console.print(
                f"\n[green]✓ Downloaded {escape(str(result.files_downloaded))} files to "
                f"{escape(str(result.output_dir))}[/green]"
            )
            console.print()
            return

        if not batch_id:
            console.print(
                "[red]✗ Provide either --batch-id or --document-id/--run-id[/red]"
            )
            sys.exit(1)

        console.print(
            f"[bold blue]Downloading results for batch: {escape(str(batch_id))}[/bold blue]"
        )

        # Parse file types
        if file_types == "all":
            types_list = ["all"]
        else:
            types_list = _comma_separated_values(file_types)
            if not types_list:
                console.print(
                    "[red]✗ Error: --file-types contains no file types. Give one or "
                    "more of pages, sections, summary, evaluation — comma-separated — "
                    "or 'all'.[/red]"
                )
                sys.exit(1)

        # Download results
        result = client.batch.download_results(
            batch_id=batch_id, output_dir=output_dir, file_types=types_list
        )

        console.print(
            f"\n[green]✓ Downloaded {escape(str(result.files_downloaded))} files to {escape(str(output_dir))}[/green]"
        )
        console.print(f"  Documents: {escape(str(result.documents_downloaded))}")
        console.print(f"  Output: {escape(str(output_dir))}/{escape(str(batch_id))}/")
        console.print()

    except Exception as e:
        logger.error(f"Error downloading results: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="use-as-baseline")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--document-id",
    required=True,
    help="Document object key (S3 key) of a processed document, e.g. "
    "'loan-123/package.pdf'",
)
@click.option("--region", help="AWS region (optional)")
def use_as_baseline(
    stack_name: str,
    document_id: str,
    region: Optional[str],
):
    """
    Promote a processed document's output to the evaluation baseline.

    Programmatic equivalent of the UI "Use as Evaluation Baseline" button:
    copies the document's output into the evaluation baseline bucket and sets
    its EvaluationStatus to BASELINE_AVAILABLE. Runs synchronously.

    Examples:

      idp-cli use-as-baseline --stack-name my-stack --document-id loan-123/package.pdf
    """
    try:
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        console.print(
            f"[bold blue]Copying '{escape(str(document_id))}' to evaluation baseline...[/bold blue]"
        )

        result = client.evaluation.use_as_baseline(document_id=document_id)

        console.print(
            f"\n[green]✓ Baseline created for {escape(str(result.document_id))}[/green]"
        )
        console.print(f"  Files copied: {escape(str(result.files_copied))}")
        console.print(f"  Evaluation status: {escape(str(result.evaluation_status))}")
        console.print()

    except Exception as e:
        logger.error(f"Error using document as baseline: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--document-id", required=True, help="Document object key (its tracking id)"
)
@click.option("--region", help="AWS region (optional)")
def list_versions(stack_name: str, document_id: str, region: Optional[str]):
    """
    List retained processing-run versions for a document, newest first.

    Each successful processing run of a document is retained as a version whose
    output bytes are pinned by S3 object VersionId. Use the RunId with
    `download-results --run-id` to fetch that exact version.

    Example:

      idp-cli list-versions --stack-name my-stack --document-id loan-123/package.pdf
    """
    try:
        from rich.table import Table

        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)
        versions = client.batch.list_versions(document_id=document_id)

        if not versions:
            console.print(
                f"[yellow]No versions found for {escape(str(document_id))}[/yellow]"
            )
            return

        table = Table(title=f"Versions for {escape(str(document_id))}")
        table.add_column("Run ID")
        table.add_column("Completed")
        table.add_column("Config Profile")
        table.add_column("Pages", justify="right")
        table.add_column("Files", justify="right")

        for v in versions:
            table.add_row(
                escape(str(v.get("RunId", ""))),
                escape(str(v.get("CompletionTime", ""))[:19]),
                escape(str(v.get("ConfigVersion", "N/A"))),
                escape(str(v.get("PageCount", "-"))),
                escape(str(v.get("FileCount", "-"))),
            )

        console.print()
        console.print(table)
        console.print()

    except Exception as e:
        logger.error(f"Error listing versions: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@contextlib.contextmanager
def _uploading_marker(s3_client, bucket: str, test_set_prefix: str):
    """Hold a test set's `.uploading` marker over an upload, and always remove it.

    The marker object exists so the test set resolver's auto-detection skips a folder
    that is still being filled (issue #193), which makes its *removal* the step that
    lets a finished test set be seen at all. It used to be removed by a plain statement
    after the upload loop, and that is the half of the contract that failed: every way
    out of the upload other than falling off the end left the object behind, and the
    resolver then skips a folder whose files are all present. The test set is complete
    in S3 and permanently invisible to the backend -- re-running the upload does not
    help, because the new run writes the marker again -- so the only recovery is
    deleting that object by hand, and nothing said so.

    The paths that did this are not interesting individually: a denied `PutObject`
    partway through the inputs, a baseline file that vanished between the scan and the
    upload, a manifest row with no `document_path`, a `copy_object` whose source key is
    gone, an `s3://` baseline source whose bucket does not exist. The point is that the
    next one added would not have been on the list either, so the marker's lifetime is
    a `try`/`finally` here rather than a set of failures somebody thought of.

    The two directions are treated differently, on purpose.

    - **The body raised.** The marker is removed and the original exception is
      re-raised unchanged. A removal that *also* fails is reported and swallowed: the
      caller needs the exception that caused the failure, not this one.
    - **The body succeeded.** Every file is uploaded, so a surviving marker is exactly
      the complete-and-invisible test set above, and reporting success would be false.
      A failed removal therefore **raises**, naming the object to delete. It used to be
      a yellow warning printed above a green "✓ Test set created successfully" and an
      exit 0 -- the one line of evidence, above the message that contradicted it.

    `BaseException` rather than `Exception` is caught, because `sys.exit` raises
    `SystemExit` and a command that refuses partway through an upload must not be the
    one case that leaves the marker.

    Args:
        s3_client: An S3 client for the test set bucket.
        bucket: The test set bucket's name.
        test_set_prefix: The test set's folder name, with no trailing slash.

    Yields:
        The marker object's key.

    Raises:
        RuntimeError: If the upload succeeded and the marker could not be removed.
    """
    marker_key = f"{test_set_prefix}/.uploading"
    s3_client.put_object(Bucket=bucket, Key=marker_key, Body=b"upload-in-progress")

    try:
        yield marker_key
    except BaseException:
        try:
            s3_client.delete_object(Bucket=bucket, Key=marker_key)
        except Exception as cleanup_error:
            console.print(
                f"[yellow]Warning: the upload failed and the "
                f"s3://{escape(str(bucket))}/{escape(str(marker_key))} marker could not be removed either "
                f"({escape(str(cleanup_error))}); delete that object before retrying, or the "
                f"test set stays hidden from the backend.[/yellow]"
            )
        raise

    try:
        s3_client.delete_object(Bucket=bucket, Key=marker_key)
    except Exception as removal_error:
        raise RuntimeError(
            f"every file was uploaded, but the upload marker "
            f"s3://{bucket}/{marker_key} could not be removed ({removal_error}). "
            "The test set resolver skips any folder carrying that marker, so this "
            "test set is complete in S3 and invisible to the backend until that "
            "object is deleted."
        ) from removal_error


def _file_pattern_matches(
    filename: str, file_pattern: str, *, case_sensitive: bool = False
) -> bool:
    """Decide whether one file name is selected by a `--file-pattern` value.

    One predicate serves both of `generate-manifest`'s scan paths on purpose. The
    local scan handed the pattern to `glob.glob` and the S3 scan to
    `fnmatch.fnmatch`, and on Linux both are case-sensitive, so a corpus exported
    from a system that uppercases extensions produced a manifest missing *every*
    document -- at exit 0, with no warning, and valid-looking -- because the pattern
    was the default `*.pdf` and every name ended `.PDF`. Two parallel filters can
    drift apart; there is one rule here instead, and it is stated in this docstring.

    The rule: the **whole pattern** is matched against the **base name**, ignoring
    case unless `case_sensitive` is set.

    Three parts of that are deliberate choices rather than side effects.

    - Case is folded over the whole pattern, not over an extension the pattern is
      first parsed out of, so `Invoice*.pdf` also selects `INVOICE01.PDF`. Folding
      only an extension would leave the reported defect in place for the prefix --
      a corpus that is uppercase throughout would still yield an empty manifest --
      and there is no general way to say which part of a glob is an extension
      (`W2*.pdf`, `*.[pP]df`, `lending_package.pdf`). A pattern whose case really is
      meant literally has `--case-sensitive`.
    - `fnmatch.fnmatchcase` is used, not `fnmatch.fnmatch`: the latter routes
      through `os.path.normcase`, which makes it case-sensitive on POSIX and
      case-insensitive on Windows. Which documents a manifest names must not depend
      on the host that generated it.
    - Only the base name is matched, which is what the S3 scan always did. A pattern
      naming a directory component is refused by the caller, so the local path's
      loss of that spelling is a message rather than an empty result.

    Two ways folding can **narrow** rather than widen, stated because narrowing is the
    failure mode this exists to prevent. A **negated** character class inverts:
    `[!A-Z]*.pdf` means "does not start with an uppercase letter", and folded against a
    lowered name it now rejects `report.pdf`, which it used to select. And `str.lower()`
    can change a string's *length* for a few characters (`"İ"` lowers to `i` plus a
    combining dot), so a `?` counting one character stops lining up: `?nvoice.pdf`
    matches `Invoice.pdf` but not `İnvoice.pdf`. Both are one-way, both are obscure, and
    both have `--case-sensitive` as the exact route -- special-casing either would make
    the rule harder to state than it is worth.

    Args:
        filename: One file's base name, with no directory components.
        file_pattern: The `--file-pattern` value, a glob.
        case_sensitive: Match exactly as written instead of ignoring case.

    Returns:
        True if the name is selected by the pattern.
    """
    if case_sensitive:
        return fnmatch.fnmatchcase(filename, file_pattern)
    return fnmatch.fnmatchcase(filename.lower(), file_pattern.lower())


@cli.command()
@click.option(
    "--dir",
    "directory",
    type=click.Path(exists=True, file_okay=False),
    help="Local directory to scan",
)
@click.option("--s3-uri", help="S3 URI to scan (e.g., s3://bucket/prefix/)")
@click.option(
    "--baseline-dir",
    type=click.Path(exists=True, file_okay=False),
    help="Baseline directory to auto-match (only with --dir)",
)
@click.option(
    "--output",
    type=click.Path(),
    help="Output manifest file path (CSV) - optional when using --test-set",
)
@click.option("--file-pattern", default="*.pdf", help="File pattern (default: *.pdf)")
@click.option(
    "--case-sensitive/--no-case-sensitive",
    default=False,
    help=(
        "Match --file-pattern exactly as written. The default ignores case, so "
        "*.pdf also selects .PDF (default: --no-case-sensitive)"
    ),
)
@click.option(
    "--recursive/--no-recursive",
    default=True,
    help="Include subdirectories (default: recursive)",
)
@click.option("--region", help="AWS region (optional)")
@click.option(
    "--test-set",
    help="Test set name - creates folder in test set bucket and uploads files (backend generates ID)",
)
@click.option(
    "--stack-name", help="CloudFormation stack name (required with --test-set)"
)
@click.option(
    "--force",
    "-y",
    is_flag=True,
    help="Overwrite an existing test set without the confirmation prompt (required to overwrite non-interactively)",
)
def generate_manifest(
    directory: Optional[str],
    s3_uri: Optional[str],
    baseline_dir: Optional[str],
    output: Optional[str],
    file_pattern: str,
    case_sensitive: bool,
    recursive: bool,
    region: Optional[str],
    test_set: Optional[str],
    stack_name: Optional[str],
    force: bool,
):
    """
    Generate a manifest file from directory or S3 URI

    The manifest can then be edited to add baseline_source or customize document_id values.
    Use --baseline-dir to automatically match baseline directories by document ID.
    Use --test-set to upload files to test set bucket and create test set folder structure.

    Examples:

      # Generate from local directory
      idp-cli generate-manifest --dir ./documents/ --output manifest.csv

      # With automatic baseline matching
      idp-cli generate-manifest --dir ./documents/ --baseline-dir ./baselines/ --output manifest.csv

      # Generate from S3 URI
      idp-cli generate-manifest --s3-uri s3://bucket/prefix/ --output manifest.csv

      # With file pattern. The pattern ignores case, so this also selects W2-2024.PDF
      idp-cli generate-manifest --dir ./docs/ --output manifest.csv --file-pattern "W2*.pdf"

      # Take the pattern's case literally (only lowercase .pdf is selected here)
      idp-cli generate-manifest --dir ./docs/ --output manifest.csv --file-pattern "*.pdf" --case-sensitive

      # Create test set and upload files (output optional) - use test set name
      idp-cli generate-manifest --dir ./documents/ --baseline-dir ./baselines/ --test-set "fcc example test" --stack-name IDP

      # Create test set with baseline matching and manifest output
      idp-cli generate-manifest --dir ./documents/ --baseline-dir ./baselines/ --test-set "fcc example test" --stack-name IDP --output manifest.csv

      # Overwrite an existing test set from a script or CI job (no prompt to answer)
      idp-cli generate-manifest --dir ./documents/ --baseline-dir ./baselines/ --test-set "fcc example test" --stack-name IDP --force
    """
    try:
        import csv
        import os

        # Validate test set requirements
        if test_set and not stack_name:
            console.print(
                "[red]✗ Error: --stack-name is required when using --test-set[/red]"
            )
            sys.exit(1)

        if test_set and not baseline_dir:
            console.print(
                "[red]✗ Error: --baseline-dir is required when using --test-set[/red]"
            )
            sys.exit(1)

        if test_set and s3_uri:
            console.print(
                "[red]✗ Error: --test-set requires --dir (not --s3-uri) to work with --baseline-dir[/red]"
            )
            sys.exit(1)

        # Validate output requirements
        if not test_set and not output:
            console.print(
                "[red]✗ Error: --output is required when not using --test-set[/red]"
            )
            sys.exit(1)

        # Validate mutually exclusive options
        if not directory and not s3_uri:
            console.print("[red]✗ Error: Must specify either --dir or --s3-uri[/red]")
            sys.exit(1)
        if directory and s3_uri:
            console.print("[red]✗ Error: Cannot specify both --dir and --s3-uri[/red]")
            sys.exit(1)

        # `--file-pattern` selects on a file's base name, on both scan paths. The S3
        # scan has always matched base names, so a pattern naming a directory matched
        # nothing there and the only report was "No documents found" -- true, and no
        # help at all in working out why. Say which option does the thing being asked
        # for instead, on both paths, rather than leaving an empty scan to explain it.
        # On POSIX all three of these collapse to `/`, so the extra terms are
        # unreachable here and no test on this platform can pin them; they are what
        # refuses a Windows backslash, where `os.sep` is `\\` and `os.altsep` is `/`.
        path_separators = {"/", os.sep, os.altsep} - {None}
        if any(separator in file_pattern for separator in path_separators):
            console.print(
                "[red]✗ Error: --file-pattern matches a file name, not a path, so "
                f"'{escape(str(file_pattern))}' selects nothing. Point --dir or --s3-uri at the "
                "directory and use --recursive/--no-recursive to choose the "
                "depth.[/red]"
            )
            sys.exit(1)

        # Import here to avoid circular dependency during scanning

        documents = []

        # Initialize test set bucket info if needed
        test_set_bucket = None
        s3_client = None
        if test_set:
            import boto3

            _client = IDPClient(stack_name=stack_name, region=region)
            resources = _client._get_stack_resources(stack_name)
            test_set_bucket = resources.get("TestSetBucket")
            if not test_set_bucket:
                console.print(
                    "[red]✗ Error: TestSetBucket not found in stack resources[/red]"
                )
                sys.exit(1)

            s3_client = boto3.client("s3", region_name=region)
            console.print(
                f"[bold blue]Test set bucket: {escape(str(test_set_bucket))}[/bold blue]"
            )

        if directory:
            console.print(
                f"[bold blue]Scanning directory: {escape(str(directory))}[/bold blue]"
            )

            # Import scan method directly
            import glob as glob_module

            dir_path = os.path.abspath(directory)

            # `glob` still does the walking, but the pattern is applied afterwards by
            # `_file_pattern_matches` rather than handed to glob, because glob is
            # case-sensitive on a case-sensitive filesystem and there is no way to ask
            # it not to be -- which is one half of the defect this is fixing, the
            # other half being the S3 scan's `fnmatch`.
            #
            # Enumerating with `*` inherits glob's own rule that `*` does not match a
            # leading dot, so hidden files stay out exactly as they did before. The
            # one case a bare `*` would newly miss is a pattern that deliberately
            # names hidden files, and `.*` is added to the enumeration for it.
            enumerated_leaves = ["*"]
            if file_pattern.startswith("."):
                enumerated_leaves.append(".*")

            for leaf in enumerated_leaves:
                if recursive:
                    search_pattern = os.path.join(dir_path, "**", leaf)
                else:
                    search_pattern = os.path.join(dir_path, leaf)

                for file_path in glob_module.glob(search_pattern, recursive=recursive):
                    if not os.path.isfile(file_path):
                        continue
                    if not _file_pattern_matches(
                        os.path.basename(file_path),
                        file_pattern,
                        case_sensitive=case_sensitive,
                    ):
                        continue
                    documents.append({"document_path": file_path})
        else:  # s3_uri
            console.print(
                f"[bold blue]Scanning S3 URI: {escape(str(s3_uri))}[/bold blue]"
            )

            # Parse S3 URI
            if not s3_uri.startswith("s3://"):
                console.print("[red]✗ Error: Invalid S3 URI[/red]")
                sys.exit(1)

            uri_parts = s3_uri[5:].split("/", 1)
            bucket = uri_parts[0]
            prefix = uri_parts[1] if len(uri_parts) > 1 else ""

            # List S3 objects
            import boto3

            s3 = boto3.client("s3", region_name=region)
            paginator = s3.get_paginator("list_objects_v2")

            if prefix and not prefix.endswith("/"):
                prefix = prefix + "/"

            pages = paginator.paginate(Bucket=bucket, Prefix=prefix)

            for page in pages:
                for obj in page.get("Contents", []):
                    key = obj["Key"]

                    if key.endswith("/"):
                        continue

                    if not recursive:
                        rel_key = key[len(prefix) :]
                        if "/" in rel_key:
                            continue

                    filename = os.path.basename(key)
                    if not _file_pattern_matches(
                        filename, file_pattern, case_sensitive=case_sensitive
                    ):
                        continue

                    full_uri = f"s3://{bucket}/{key}"

                    documents.append({"document_path": full_uri})

        if not documents:
            console.print("[yellow]No documents found[/yellow]")
            sys.exit(1)

        console.print(f"Found {len(documents)} documents")

        # Match baselines if baseline_dir provided.
        #
        # `baseline_map` is keyed on the **document's** base name, not on the baseline
        # directory's, and that is load-bearing rather than cosmetic. Two reasons.
        #
        # Selecting documents ignores case (see `_file_pattern_matches`), so matching
        # them to baselines has to ignore case by the same rule or the two disagree:
        # a `W2-A.PDF` corpus beside a `w2-a.pdf/` baseline directory would select both
        # and pair neither, producing a test set with a full `input/`, baselines under
        # keys nothing references, and every manifest row's `baseline_source` empty --
        # at exit 0, with `Matched 0/2` as the only sign. Before case folding that
        # combination could not arise, because the documents were never selected.
        #
        # And the backend pairs a baseline to its document by the exact prefix
        # `baseline/<input file name>/` (`src/lambda/test_file_copier`), so a baseline
        # uploaded under the directory's spelling rather than the document's is a
        # baseline nothing scores against. Keying on the document is what keeps that
        # convention true when the two spellings differ only in case.
        baseline_map = {}
        if baseline_dir:
            if s3_uri:
                console.print(
                    "[yellow]Warning: --baseline-dir only works with --dir, ignoring[/yellow]"
                )
            else:
                console.print(
                    f"[bold blue]Matching baselines from: {escape(str(baseline_dir))}[/bold blue]"
                )

                import os

                baseline_path = os.path.abspath(baseline_dir)

                # Scan for baseline subdirectories, indexed by the same rule that
                # selected the documents.
                baseline_dirs = {}
                for item in sorted(os.listdir(baseline_path)):
                    item_path = os.path.join(baseline_path, item)
                    if not os.path.isdir(item_path):
                        continue
                    index_key = item if case_sensitive else item.lower()
                    if index_key in baseline_dirs:
                        # Two directories that differ only in case are two candidate
                        # ground truths for one document, and picking either would be
                        # arbitrary. Refuse before anything is uploaded or cleared.
                        console.print(
                            f"[red]✗ Error: baseline directories "
                            f"'{escape(str(baseline_dirs[index_key][0]))}' and '{escape(str(item))}' differ only "
                            "in case, so which one a document should be scored against "
                            "is ambiguous. Rename one, or pass --case-sensitive to "
                            "match baselines exactly as named.[/red]"
                        )
                        sys.exit(1)
                    baseline_dirs[index_key] = (item, item_path)

                console.print(f"Found {len(baseline_dirs)} baseline directories")

                # Resolve each document to a baseline directory, keyed by the document.
                for doc in documents:
                    filename = os.path.basename(doc["document_path"])
                    index_key = filename if case_sensitive else filename.lower()
                    if index_key in baseline_dirs:
                        baseline_map[filename] = baseline_dirs[index_key][1]

                matched = len(baseline_map)
                console.print(
                    f"Matched {escape(str(matched))}/{len(documents)} documents to baselines"
                )

                # A baseline directory matching no document cannot be scored against
                # anything. It used to be uploaded anyway, inflating the object count
                # reported at the end; now it is named and skipped.
                matched_paths = set(baseline_map.values())
                unmatched_dirs = sorted(
                    item
                    for item, item_path in baseline_dirs.values()
                    if item_path not in matched_paths
                )
                if unmatched_dirs:
                    console.print(
                        f"[yellow]Warning: {len(unmatched_dirs)} baseline director"
                        f"{'y' if len(unmatched_dirs) == 1 else 'ies'} matched no "
                        f"document and will not be uploaded: "
                        f"{escape(str(', '.join(unmatched_dirs)))}[/yellow]"
                    )

                if baseline_dirs and not baseline_map:
                    # Baselines were supplied and none of them matched. On the
                    # `--test-set` path `--baseline-dir` is mandatory, so this is
                    # unambiguously a mistake rather than a deliberately unlabeled set,
                    # and continuing would clear an existing test set and upload one
                    # that cannot score. Refuse before either happens. Without
                    # `--test-set` the result is a manifest the user can still edit --
                    # which the command's own "Next steps" text tells them to do -- so
                    # that stays a warning.
                    message = (
                        f"{len(baseline_dirs)} baseline director"
                        f"{'y' if len(baseline_dirs) == 1 else 'ies'} were found and "
                        "none matched a document. A baseline directory must be named "
                        "after the document file it labels, extension included "
                        f"(for example '{os.path.basename(documents[0]['document_path'])}')."
                    )
                    if test_set:
                        console.print(f"[red]✗ Error: {escape(str(message))}[/red]")
                        sys.exit(1)
                    console.print(f"[yellow]Warning: {escape(str(message))}[/yellow]")

                console.print()

        # Upload to test set bucket if test_set is specified
        if test_set:
            # Check if test set already exists. The check and the confirmation are
            # kept apart on purpose: a failed listing is a tidy-up problem and warns,
            # but the confirmation is the only thing standing between this command and
            # a previous test set's baselines, so a failure to READ an answer must
            # never be absorbed by the listing's error handler. `input()` raises
            # EOFError on a closed or empty stdin, and EOFError is an Exception.
            test_set_exists = False
            try:
                response = s3_client.list_objects_v2(
                    Bucket=test_set_bucket, Prefix=f"{test_set}/", MaxKeys=1
                )
                test_set_exists = bool(response.get("Contents"))
            except Exception as e:
                console.print(
                    f"[yellow]Warning: Could not check existing test set: {escape(str(e))}[/yellow]"
                )

            if test_set_exists and not force:
                console.print(
                    f"[yellow]Warning: Test set '{escape(str(test_set))}' already exists in bucket[/yellow]"
                )
                console.print(
                    "[yellow]Files will be overwritten. Continue? \\[y/N][/yellow]",
                    end=" ",
                )

                try:
                    answer = input().strip().lower()
                except EOFError:
                    # Non-interactive stdin. Overwriting clears the test set's
                    # baselines, which are not recoverable from the CLI, so take the
                    # absence of an answer as "no" rather than as consent.
                    console.print()
                    console.print(
                        "[red]✗ Aborted: no answer read from stdin, so the existing "
                        f"test set '{escape(str(test_set))}' was left untouched. Re-run with "
                        "--force to overwrite it non-interactively.[/red]"
                    )
                    sys.exit(1)

                if answer not in ["y", "yes"]:
                    console.print("[red]✗ Aborted[/red]")
                    sys.exit(1)

            console.print(
                f"[bold blue]Uploading files to test set: {escape(str(test_set))}[/bold blue]"
            )

            # Clear existing test set folder if it exists
            try:
                cleared = _clear_s3_prefix(s3_client, test_set_bucket, f"{test_set}/")
                if cleared:
                    console.print(f"  Cleared {escape(str(cleared))} existing files")

            except Exception as e:
                console.print(
                    f"[yellow]Warning: Could not clear existing files: {escape(str(e))}[/yellow]"
                )

            # The `.uploading` marker stops the test set resolver's auto-detection
            # validating a folder that is still being filled (issue #193), so removing
            # it is what makes the finished test set visible. Its whole lifetime is the
            # context manager's, which is what makes the removal independent of how the
            # upload ends -- see `_uploading_marker` for the failures that used to
            # escape past it and leave a complete test set permanently hidden.
            #
            # Writing the manifest is deliberately *outside* the window. It touches the
            # local filesystem only, so by the time it runs the folder in S3 is already
            # complete and there is nothing left for the resolver to see half-done; an
            # unwritable `--output` path should not be able to hide a test set whose
            # files all arrived.
            baseline_objects = 0
            with _uploading_marker(s3_client, test_set_bucket, test_set):
                # Upload input documents
                for i, doc in enumerate(documents):
                    doc_path = doc["document_path"]
                    filename = os.path.basename(doc_path)
                    s3_key = f"{test_set}/input/{filename}"

                    s3_client.upload_file(doc_path, test_set_bucket, s3_key)
                    doc["document_path"] = f"s3://{test_set_bucket}/{s3_key}"
                    console.print(
                        f"  Uploaded input {i + 1}/{len(documents)}: {escape(str(filename))}"
                    )

                # Upload baseline files
                for filename, baseline_path in baseline_map.items():
                    # Upload all files in the baseline directory recursively
                    import glob as glob_module
                    import os

                    baseline_files = glob_module.glob(
                        os.path.join(baseline_path, "**", "*"), recursive=True
                    )
                    uploaded = 0
                    for baseline_file in baseline_files:
                        if os.path.isfile(baseline_file):
                            # Preserve directory structure relative to baseline_path
                            rel_path = os.path.relpath(baseline_file, baseline_path)
                            s3_key = f"{test_set}/baseline/{filename}/{rel_path}"
                            s3_client.upload_file(
                                baseline_file, test_set_bucket, s3_key
                            )
                            uploaded += 1

                    # Update baseline_map to point to S3 location
                    baseline_map[filename] = (
                        f"s3://{test_set_bucket}/{test_set}/baseline/{filename}/"
                    )
                    baseline_objects += uploaded

                    # Report the count, not the attempt. A baseline directory holding
                    # no files at its top level — empty, or one level deeper than
                    # expected — left this line claiming an upload that moved nothing,
                    # while the manifest row still named the `baseline/<document>/`
                    # prefix. The result is a test set an evaluation cannot score,
                    # described as ready.
                    if uploaded:
                        console.print(
                            f"  Uploaded baseline: {escape(str(filename))} ({escape(str(uploaded))} files)"
                        )
                    else:
                        console.print(
                            f"[yellow]  Warning: no baseline files found for {escape(str(filename))} "
                            f"in {escape(str(baseline_path))} - its baseline_source will name an "
                            f"empty prefix[/yellow]"
                        )

        # Write manifest (2 columns only)
        if output:
            with open(output, "w", newline="") as f:
                writer = csv.DictWriter(
                    f, fieldnames=["document_path", "baseline_source"]
                )
                writer.writeheader()
                for doc in documents:
                    # Match baseline using full filename (including extension)
                    filename = os.path.basename(doc["document_path"])
                    baseline_source = baseline_map.get(filename, "")

                    writer.writerow(
                        {
                            "document_path": doc["document_path"],
                            "baseline_source": baseline_source,
                        }
                    )

            console.print(f"[green]✓ Generated manifest: {escape(str(output))}[/green]")
            console.print()

        if test_set:
            # Auto-register test set in tracking table
            _invoke_test_set_resolver(stack_name, test_set, region)

            console.print(
                f"[green]✓ Test set '{escape(str(test_set))}' created successfully[/green]"
            )
            console.print(
                f"  Input files: s3://{escape(str(test_set_bucket))}/{escape(str(test_set))}/input/ "
                f"({len(documents)} documents)"
            )
            console.print(
                f"  Baseline files: s3://{escape(str(test_set_bucket))}/{escape(str(test_set))}/baseline/ "
                f"({escape(str(baseline_objects))} objects)"
            )
            console.print()
            console.print("[bold]Next Steps: Run inference[/bold]")

            limit = ("--number-of-files", "{N}", "--monitor")
            choices = [
                ("Using test set", ("--test-set", test_set, "--monitor")),
                ("With limited files", ("--test-set", test_set, *limit)),
            ]
            if output:
                choices += [
                    ("Using manifest", ("--manifest", output, "--monitor")),
                    ("With limited files", ("--manifest", output, *limit)),
                ]
            for label, args in choices:
                process_command = hints.command(
                    "process", *args, stack_name=stack_name, region=region
                )
                console.print(
                    f"  - {escape(label)}: [cyan]{process_command}[/cyan]",
                    soft_wrap=True,
                )
        elif baseline_map:
            console.print("[bold]Baseline matching complete[/bold]")
            console.print("Ready to process with evaluations!")
        else:
            console.print("[bold]Next steps:[/bold]")
            console.print(
                "  1. Edit manifest to add baseline_source or customize document_id"
            )
            if output:
                process_manifest = hints.command(
                    "process",
                    "--manifest",
                    output,
                    stack_name=stack_name or "<stack>",
                    region=region,
                )
                console.print(
                    f"  2. Process: [cyan]{process_manifest}[/cyan]", soft_wrap=True
                )
        console.print()

    except Exception as e:
        logger.error(f"Error generating manifest: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="validate-manifest")
@click.option(
    "--manifest",
    required=True,
    type=click.Path(exists=True),
    help="Path to manifest file to validate",
)
def validate_manifest_cmd(manifest: str):
    """
    Validate a manifest file without processing

    Example:

      idp-cli validate-manifest --manifest documents.csv
    """
    try:
        _client = IDPClient()
        result = _client.manifest.validate(manifest_path=manifest)
        is_valid = result.valid
        error = result.error

        if is_valid:
            console.print(
                f"[green]✓ Manifest is valid: {escape(str(manifest))}[/green]"
            )
        else:
            console.print("[red]✗ Manifest validation failed:[/red]")
            console.print(f"  {escape(str(error))}")
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error validating manifest: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _comma_separated_values(option_value: str) -> List[str]:
    """Split a comma-separated option value, dropping blank segments.

    **Every comma-separated option in this module parses through this function.**
    `str.split` never returns an empty list, and that is the whole reason it exists:
    `"".split(",")` is `[""]` and `"a,".split(",")` is `["a", ""]`, so a blank segment
    arrives as a *value* that is the empty string. Two consequences, and both have
    shipped here.

    A `if not values` guard after a plain split is **unreachable code** -- it reads like
    a check and can never run -- so the empty string went on to be used as if it were a
    real value: `--test-run-ids ""` asked the service to abort a run whose id was `""`,
    and `--document-ids ""` asked about a document whose S3 object key was `""`.

    And a length check counts a trailing comma as another value: `--test-run-ids
    "run-a,"` passed `test-compare`'s "at least 2 ids" check with one real id and then
    rendered a column for a run that does not exist.

    Dropping the blanks during parsing is what makes each caller's own guard reachable
    and mean what it says, instead of a separate blank check beside every one of them.
    That matters more than the individual fix: this was originally corrected at the two
    `--test-run-ids` sites only, and five others -- `--document-ids` twice,
    `--file-types`, `--check-stack-regions` and `--features` -- carried the identical
    bare split for a further release. A shared parser is the form of the fix that does
    not leave the next one behind, and there is **no** exception: `_parse_tags` splits
    each segment again on `=`, but its comma split comes through here too, so
    `str.split(",")` appears exactly once in this module and a test derived from the AST
    holds it that way.

    Args:
        option_value: The raw option value, as typed.

    Returns:
        The non-blank values, stripped, in the order given. Possibly empty -- which is
        the point, and which every caller must then refuse.
    """
    return [
        candidate.strip() for candidate in option_value.split(",") if candidate.strip()
    ]


def _timestamp_for_display(value) -> str:
    """Render an optional timestamp as a string, always -- never as a `datetime`.

    `BatchStatus` carries `datetime` fields that pydantic leaves as `None` when the
    tracking table has not written them yet, and the dicts `display.py` consumes are
    plain data that gets sorted and JSON-encoded. Substituting `""` for the absent
    case while passing the `datetime` through for the present one puts two types
    under one key, and both of the things `display.py` then does with that key fail
    on the mix rather than degrade:

    * `create_recent_completions_table` sorts the completed documents by `end_time`,
      and Python will not order a `datetime` against a `str`, so a batch holding one
      completed document with an end time and one without raised
      `'<' not supported between instances of 'datetime.datetime' and 'str'`. Both
      callers catch broadly, so `idp-cli status` printed that as an error and exited
      1 instead of showing the table, and `--monitor` abandoned the watch.
    * `format_status_json` puts the value straight into `json.dumps`, which has no
      encoder for `datetime`, so `status --format json` on a single completed
      document with an end time raised `Object of type datetime is not JSON
      serializable`.

    ISO 8601 is the representation to normalise to: it is what `json.dumps` would
    have needed anyway, and lexicographic order over it agrees with chronological
    order, so the sort is still the sort that was intended.
    """
    if not value:
        return ""
    isoformat = getattr(value, "isoformat", None)
    # `str(...)` around the call, not just around the fallback: `getattr` is untyped,
    # so without it this function's return type is `object | str` and every consumer
    # -- the sort key, `json.dumps` -- is back to not knowing what it has.
    return str(isoformat()) if callable(isoformat) else str(value)


def _with_single_document_review(client, batch_status, document_id: str):
    """``batch_status`` with the document's review read as single-document status.

    The batch listing carries the latest review result without its note;
    ``document.get_status`` adds the note and the earlier results from the
    document's review status object. Best-effort: on any error the listing's
    review stands.
    """
    listed = [doc for doc in batch_status.documents if doc.document_id == document_id]
    if not listed or listed[0].review is None:
        return batch_status
    try:
        review = client.document.get_status(document_id).review
    except Exception:  # noqa: BLE001 - the listing's review is still shown
        return batch_status
    if review is None:
        return batch_status
    documents = [
        doc.model_copy(update={"review": review}) if doc is listed[0] else doc
        for doc in batch_status.documents
    ]
    return batch_status.model_copy(update={"documents": documents})


def _batch_is_known(stack_name: str, region: Optional[str], batch_id: str) -> bool:
    """Whether the SDK knows ``batch_id`` as a batch or a test run.

    ``status --batch-id`` first searches the tracking table for document rows, and a
    batch has none until its documents are queued: a test run whose file copier has
    not copied them yet, or a batch submitted moments ago. Such a batch is still
    reported, as queued, through ``batch.get_status``, rather than as "No documents
    found". An id the SDK does not know, or cannot read, keeps that answer.

    The caller does not ask this for ``--object-status`` or ``--get-time``: with a
    status filter no match is a correct answer, and the timing statistics are
    computed from the search's own rows, of which there are none.
    """
    from idp_sdk import IDPClient as _IDPClient
    from idp_sdk.exceptions import IDPResourceNotFoundError

    try:
        _IDPClient(stack_name=stack_name, region=region).batch.get_document_ids(
            batch_id
        )
    except IDPResourceNotFoundError:
        return False
    except Exception as e:
        # Any other failure also keeps the search's answer, but is said, so that a
        # table the caller cannot read does not look like a mistyped id.
        err_console.print(
            f"[yellow]Could not check whether '{escape(batch_id)}' is a batch or "
            f"a test run: {escape(str(e))}[/yellow]"
        )
        return False
    return True


def _batch_status_to_display_dicts(batch_status):
    """
    Convert a BatchStatus Pydantic model to the legacy dict format expected by display.py.

    display.py functions (create_live_display, show_final_summary, etc.) consume:
      status_data = {"completed": [...], "running": [...], "queued": [...], "failed": [...],
                     "awaiting_review": [...], "total": N}
      stats       = {"total": N, "completed": N, "failed": N, "running": N, "queued": N,
                     "awaiting_review": N,
                     "all_complete": bool, "success_rate": float (0-100),
                     "completion_percentage": float, "avg_duration_seconds": float}
    """
    completed_docs = []
    running_docs = []
    queued_docs = []
    failed_docs = []
    awaiting_review_docs = []

    total_duration = 0.0
    duration_count = 0

    for doc in batch_status.documents:
        doc_dict = {
            "document_id": doc.document_id,
            "status": doc.status,
            "start_time": _timestamp_for_display(doc.start_time),
            "end_time": _timestamp_for_display(doc.end_time),
            "duration": doc.duration_seconds or 0,
            "num_pages": doc.num_pages,
            "num_sections": doc.num_sections,
            "error": doc.error or "",
            # in_review / complete / rejected (review queues); None if never routed.
            "review_status": getattr(doc.review_status, "value", doc.review_status),
        }
        review = getattr(doc, "review", None)
        if review is not None:
            # The queue as people know it, and what placed the document there.
            # Left out when the stack does not record them.
            queue = review.queue_name or review.queue
            if queue:
                doc_dict["review_queue"] = queue
            routed_by = display.routed_by_text(review.routed_by)
            if routed_by:
                doc_dict["routed_by"] = routed_by
            # What the reviewer reads, and the policy rules the document failed.
            if review.reason:
                doc_dict["routing_reason"] = review.reason
            # The latest review result, and (single-document status only) its
            # note and the earlier results.
            doc_dict.update(display.review_result_fields(review))
            if review.policy_failure_count or review.policy_failures:
                doc_dict["policy_failures"] = [
                    failure.model_dump() for failure in review.policy_failures
                ]
                # Of every failed policy rule; the list holds the first of them.
                doc_dict["policy_failure_count"] = max(
                    review.policy_failure_count, len(review.policy_failures)
                )
        # The producer's own verdict wins when it recorded one, and
        # `idp_sdk.models.classify_document_state` -- total over `DocumentState`
        # -- answers when it did not. The chain this replaced named eleven
        # members and sent the other twelve to `queued` by falling off the end,
        # which put `PREPROCESSING` (set for every document whenever a
        # preprocessing hook is registered) under "Queued" and left the terminal
        # `ABORTED` reporting "IN PROGRESS" forever.
        #
        # Deriving the bucket from `status` is right for every state except
        # `NOT_FOUND`, which is the one state whose bucket is not a function of
        # the status alone: inside `NOT_FOUND_GRACE_SECONDS` of the batch's
        # submission the SDK reports it as queued, because the QueueSender row
        # may still be in flight, and only the SDK holds the submission time
        # that decides it. Re-deriving here sent such a document to `failed`,
        # so the display read "Failed 1, 100% complete" -- with no error
        # message, since a provisional NOT_FOUND carries none -- for as long as
        # the window lasted, while `all_complete` came from the SDK and
        # correctly kept the loop polling. Two authorities, one of them blind to
        # the grace window, disagreeing about the same document.
        bucket = doc.bucket or classify_document_state(doc.status)
        if bucket is DocumentBucket.COMPLETED:
            completed_docs.append(doc_dict)
            if doc.duration_seconds:
                total_duration += doc.duration_seconds
                duration_count += 1
        elif bucket is DocumentBucket.FAILED:
            failed_docs.append(doc_dict)
        elif bucket is DocumentBucket.AWAITING_REVIEW:
            awaiting_review_docs.append(doc_dict)
        elif bucket is DocumentBucket.RUNNING:
            running_docs.append(doc_dict)
        else:
            queued_docs.append(doc_dict)

    total = batch_status.total
    completed = len(completed_docs)
    failed = len(failed_docs)
    running = len(running_docs)
    queued = len(queued_docs)
    awaiting_review = len(awaiting_review_docs)

    status_data = {
        "total": total,
        "completed": completed_docs,
        "running": running_docs,
        "queued": queued_docs,
        "failed": failed_docs,
        "awaiting_review": awaiting_review_docs,
    }

    avg_duration = total_duration / duration_count if duration_count > 0 else 0.0
    # Processing has stopped for a document awaiting review, so it counts towards
    # completion; a batch the monitor ends on then reads 100% rather than stalling.
    completion_pct = (
        (completed + failed + awaiting_review) / total * 100.0 if total > 0 else 0.0
    )
    # SDK returns success_rate as 0.0–1.0; display expects 0–100
    success_rate = batch_status.success_rate * 100.0

    stats = {
        "total": total,
        "completed": completed,
        "failed": failed,
        "running": running,
        "queued": queued,
        "awaiting_review": awaiting_review,
        "all_complete": batch_status.all_complete,
        "success_rate": success_rate,
        "completion_percentage": completion_pct,
        "avg_duration_seconds": avg_duration,
    }

    return status_data, stats


def _monitor_progress(
    client,
    batch_id: Optional[str],
    refresh_interval: int,
    # stack_name and resources are legacy, kept for callers not yet
    # migrated; document_ids and document_id say which documents to watch.
    stack_name: Optional[str] = None,
    document_ids: Optional[list] = None,
    region: Optional[str] = None,
    resources: Optional[dict] = None,
    document_id: Optional[str] = None,
) -> int:
    """
    Monitor batch progress with live updates using IDPClient.

    Args:
        client: IDPClient instance (preferred) OR pass stack_name+region for legacy callers
        batch_id: Batch identifier. ``None`` when the documents watched belong to
            no batch the caller knows of, such as ``reprocess --document-ids``;
            the hints then name each document instead of a batch.
        refresh_interval: Seconds between status checks
        stack_name: (legacy) CloudFormation stack name
        document_ids: Watch these documents instead of the whole batch, read with
            ``batch.get_documents_status``. A document id is never passed to
            ``batch.get_status``, which reads it as a batch id and answers
            "Batch not found" (#2961, #3008).
        region: The Region the command was given. The hints printed when the
            watch stops name it, so they read the same stack; a legacy caller
            passing ``stack_name`` instead of a client also builds the client in it
        resources: (legacy, unused) kept for signature compatibility
        document_id: Watch this one document (``status --document-id --wait``);
            the same as ``document_ids=[document_id]``

    Returns:
        The exit code the batch's outcome implies, on the same scale
        ``display.show_final_status_summary`` uses: 0 every document completed,
        1 at least one failed, 2 the outcome was not established.

        This function used to return nothing, so a caller had no value to
        propagate and `status --wait` exited 0 on a batch in which every document
        failed — while the *polled* form of the same command exited 1 (#1230). The
        exit code is frequently the only thing a pipeline reads, so 0 there was a
        confidently wrong success rather than a missing signal.

        2, not 0, for a watch that ended without a verdict — a monitoring error or
        a Ctrl-C. Nothing about the batch was measured on those paths, and 2 is
        already this CLI's code for "not established"; answering 1 would report
        documents as failed that may all have succeeded.
    """
    from idp_sdk import IDPClient as _IDPClient

    # Support legacy callers that still pass stack_name/region instead of a client
    if not isinstance(client, _IDPClient):
        # client arg was actually stack_name (positional from old callers)
        # Reconstruct: _monitor_progress(stack_name, batch_id, document_ids, ...)
        # Old signature: _monitor_progress(stack_name, batch_id, document_ids, refresh_interval, region, resources)
        # New callers pass client= as first arg; legacy code path below handles old callers
        _stack_name = stack_name or client
        idp_client = _IDPClient(stack_name=_stack_name, region=region)
    else:
        idp_client = client

    watched = [str(d) for d in (document_ids or []) if d]
    if document_id and document_id not in watched:
        watched.append(document_id)
    if not watched and not batch_id:
        raise ValueError("_monitor_progress needs a batch id or document ids")
    # One document is named; several are counted, since the label is a heading.
    label = batch_id or (
        watched[0] if len(watched) == 1 else f"{len(watched)} documents"
    )
    kind = "Batch" if batch_id else "Documents"

    def show_hints() -> None:
        if batch_id:
            display.show_monitoring_instructions(hint_stack_name, batch_id, region)
        else:
            display.show_document_monitoring_instructions(
                hint_stack_name, watched, region
            )

    display.show_monitoring_header(label, kind=kind)
    # The stack the hints below name. Every current caller passes a client and no
    # `stack_name`, so the client's stack is the one the command ran against.
    # A visible placeholder when there is none, so the hint reads as incomplete
    # rather than as a command whose --stack-name swallows the next flag.
    hint_stack_name = stack_name or idp_client.stack_name or "<stack-name>"

    start_time = time.time()
    status_data = {}
    stats = {}

    try:
        with Live(console=console, refresh_per_second=1) as live:
            while True:
                # Get current status via SDK
                batch_status = (
                    idp_client.batch.get_documents_status(watched)
                    if watched
                    else idp_client.batch.get_status(batch_id)
                )
                status_data, stats = _batch_status_to_display_dicts(batch_status)
                elapsed_time = time.time() - start_time

                # Update display (display.py receives legacy dict format)
                layout = display.create_live_display(
                    batch_id=label,
                    kind=kind,
                    status_data=status_data,
                    stats=stats,
                    elapsed_time=elapsed_time,
                )
                live.update(layout)

                # Every document is in a state that will not change again.
                #
                # There is deliberately no second grace period here. One used to
                # sit at this spot -- `MIN_WAIT_BEFORE_COMPLETE = 60`, commented
                # "gives time for documents to be picked up by the queue and
                # tracked in DynamoDB" -- and it could never fire: it was reached
                # only via `has_terminal_docs or waited_long_enough`, and
                # `all_complete` was then `completed + failed == total`, so for any
                # non-empty batch `all_complete` already implies
                # `has_terminal_docs` and the first operand always won. The wait
                # it described never happened once.
                #
                # Waiting for the queue is now the monitor's job, where the
                # information needed to do it correctly lives: a document with no
                # tracking row is reported as queued until the batch is older
                # than `NOT_FOUND_GRACE_SECONDS`, so it does not count towards
                # `all_complete` and this loop keeps polling without having to
                # second-guess the counts it is handed.
                #
                # A document awaiting human review is settled for this purpose:
                # its workflow has ended and only a reviewer moves it on, so the
                # monitor ends and the final summary says where to work it (#2022).
                if stats["all_complete"]:
                    break

                # Wait before next check
                time.sleep(refresh_interval)

    except KeyboardInterrupt:
        logger.info("Monitoring interrupted by user")
        console.print()
        console.print(
            "[yellow]Monitoring stopped. Processing continues in background.[/yellow]"
        )
        show_hints()
        return 2
    except Exception as e:
        logger.error(f"Monitoring error: {e}", exc_info=True)
        console.print()
        console.print(f"[red]Monitoring error: {escape(str(e))}[/red]")
        console.print("[yellow]You can check status later with:[/yellow]")
        show_hints()
        return 2

    # Show final summary
    logger.info("Showing final summary")
    elapsed_time = time.time() - start_time
    display.show_final_summary(status_data, stats, elapsed_time)
    # Derived by the same function the polled form of `status` reads, rather than
    # re-derived from `stats` here. Two implementations of one rule is how the two
    # forms of `status` came to disagree in the first place.
    #
    # `derive_exit_code` rather than `show_final_status_summary`, which also PRINTS
    # "FINAL STATUS: ... | Exit Code: N". Two of this function's three callers discard
    # the value it returns, so printing that line here would have
    # `process --monitor` and `rerun --monitor` state an exit code that contradicts
    # $?. The panel above already reports the failures.
    return display.derive_exit_code(status_data, stats)


def _print_test_set_progress(event: str, details: dict) -> None:
    """Print what `client.batch.process_test_set` reports while it starts a run."""
    if event == "resolver_lookup_failed":
        console.print(
            f"[yellow]Warning: Could not look up TestSetResolverFunction "
            f"({escape(str(details['error']))}), skipping auto-detection[/yellow]"
        )
    elif event == "resolver_not_found":
        console.print(
            "[yellow]Warning: TestSetResolverFunction not found, skipping auto-detection[/yellow]"
        )
    elif event == "resolver_started":
        if details.get("test_set"):
            console.print(
                f"[bold blue]Auto-detecting test set: {escape(str(details['test_set']))}[/bold blue]"
            )
        else:
            console.print("[bold blue]Auto-detecting test sets[/bold blue]")
    elif event == "resolver_completed":
        console.print("[green]✓ Test set auto-detection completed[/green]")
    elif event == "resolver_failed":
        console.print(
            f"[yellow]Warning: Test set resolver failed ({escape(str(details['error_type']))}): "
            f"{escape(str(details['error_message']))}[/yellow]"
        )
    elif event == "resolver_status":
        console.print(
            f"[yellow]Warning: Test set resolver invocation failed with status "
            f"{escape(str(details['status_code']))}[/yellow]"
        )
    elif event == "resolver_error":
        console.print(
            f"[yellow]Warning: Could not auto-detect test set: {escape(str(details['error']))}[/yellow]"
        )
    elif event == "run_starting":
        console.print(
            f"[bold blue]Starting test run for test set: {escape(str(details['test_set']))}[/bold blue]"
        )
        if details.get("number_of_files"):
            console.print(
                f"[blue]Limiting to {escape(str(details['number_of_files']))} files[/blue]"
            )
    elif event == "run_started":
        console.print(
            f"[green]✓ Test run started: {escape(str(details['test_run_id']))}[/green]"
        )
    elif event == "document_ids_failed":
        console.print(
            f"[yellow]Warning: Could not get document IDs from test set: "
            f"{escape(str(details['error']))}[/yellow]"
        )
    elif event == "no_stored_labels":
        # A pinned version with no stored labels is scored against the current
        # labels while the run records the version (#2951).
        console.print(f"[yellow]⚠ {escape(str(details['message']))}[/yellow]")


def _invoke_test_set_resolver(
    stack_name: str, test_set_name: str, region: Optional[str]
) -> None:
    """Have the stack register a newly uploaded test set (SDK `batch.detect_test_sets`).

    Best-effort: every failure is printed as a warning and nothing is raised, because
    it runs after `generate-manifest --test-set` has already uploaded the files.
    """
    from idp_sdk import IDPClient

    try:
        IDPClient(stack_name=stack_name, region=region).batch.detect_test_sets(
            test_set_name, progress=_print_test_set_progress
        )
    except Exception as e:
        console.print(
            f"[yellow]Warning: Could not auto-detect test set: {escape(str(e))}[/yellow]"
        )


#: The most keys one `DeleteObjects` request may carry. A request over this limit is
#: rejected outright by S3 (`MalformedXML`), and `moto` does not enforce it — so a
#: test asserting only that the objects are gone cannot see an unbatched delete.
_DELETE_OBJECTS_BATCH_SIZE = 1000


def _clear_s3_prefix(s3_client, bucket: str, prefix: str) -> int:
    """Delete every object under `prefix`, and return how many were deleted.

    Both halves of this are load-bearing on a test set larger than one page.
    `list_objects_v2` returns at most 1000 keys per response and reports the rest
    through `NextContinuationToken`, and `delete_objects` accepts at most 1000 keys per
    request. Reading a single response and deleting its keys in one call therefore
    removes the first 1000 objects of a larger test set and leaves the remainder
    behind, orphaned under a prefix the caller has been told it emptied — and the
    caller's next act is to upload a new test set over it, so the leftovers become
    baselines and inputs of an older set mixed into a newer one.
    """
    paginator = s3_client.get_paginator("list_objects_v2")
    deleted = 0
    failures: List[Dict[str, str]] = []
    batch: List[Dict[str, str]] = []

    def _send(keys):
        # Count what S3 says it deleted, not what was asked for. `DeleteObjects`
        # answers 200 with a per-key `Errors` array — an object under a legal hold, or
        # a key a policy denies — while deleting the rest, so a count of the request
        # would report a prefix as emptied that still holds objects, which is the same
        # harm as the unpaginated listing arriving by another route.
        nonlocal deleted
        response = s3_client.delete_objects(Bucket=bucket, Delete={"Objects": keys})
        deleted += len(response.get("Deleted", []))
        failures.extend(response.get("Errors", []))

    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            batch.append({"Key": obj["Key"]})
            if len(batch) == _DELETE_OBJECTS_BATCH_SIZE:
                _send(batch)
                batch = []

    if batch:
        _send(batch)

    if failures:
        first = failures[0]
        console.print(
            f"[yellow]Warning: {len(failures)} object(s) under {escape(str(prefix))} could not be "
            f"deleted, so it is not empty (first: {escape(str(first.get('Key')))}: "
            f"{escape(str(first.get('Code')))}). Files uploaded now will sit alongside them."
            "[/yellow]"
        )

    return deleted


def _copy_s3_baseline(
    s3_client, source_uri: str, dest_bucket: str, dest_prefix: str
) -> int:
    """Copy the baseline objects at `source_uri` under `dest_prefix`; return the count.

    A manifest's `baseline_source` is an `s3://` URI whenever it came from
    `generate-manifest --test-set`, which rewrites every baseline to point into the test
    set bucket. A local `glob` over such a value matches nothing, so feeding that
    manifest back produced a test set with a complete `input/` and an empty `baseline/`
    — an evaluation with nothing to score against, reported as created.

    The URI may name a prefix (what `generate-manifest` writes) or a single object, so
    the destination key is the remainder of the source key below the prefix, falling
    back to the object's basename when the URI names the object exactly. A key that
    merely *starts* with the same characters is not a member and is skipped: listing
    `gt/inv` would otherwise draw in `gt/inv2/other.json` and store it under a mangled
    name. Paginated for the same reason the clear is: a baseline directory can hold
    more than 1000 files.
    """
    source_bucket, _, source_key = source_uri[len("s3://") :].partition("/")
    if not source_bucket or not source_key:
        return 0

    member_prefix = source_key if source_key.endswith("/") else source_key + "/"
    paginator = s3_client.get_paginator("list_objects_v2")
    copied = 0

    for page in paginator.paginate(Bucket=source_bucket, Prefix=source_key):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.endswith("/"):
                continue  # a directory marker carries no baseline content
            if key == source_key:
                relative = os.path.basename(key)  # the URI names this object exactly
            elif key.startswith(member_prefix):
                relative = key[len(member_prefix) :]
            else:
                continue  # shares the leading characters without being under it
            s3_client.copy_object(
                CopySource={"Bucket": source_bucket, "Key": key},
                Bucket=dest_bucket,
                Key=f"{dest_prefix}{relative}",
            )
            copied += 1

    return copied


def _manifest_has_baselines(manifest_path: str) -> bool:
    """Check if manifest has baseline_source column populated"""
    import pandas as pd

    try:
        if manifest_path.endswith(".json"):
            df = pd.read_json(manifest_path)
        else:
            df = pd.read_csv(manifest_path)

        return "baseline_source" in df.columns and bool(
            df["baseline_source"].notna().any()
        )
    except Exception:
        return False


def _create_test_set_from_manifest(
    manifest_path: str,
    test_set_name: str,
    stack_name: str,
    region: Optional[str],
    resources: dict,
):
    """Create test set structure from manifest files"""
    import os

    import pandas as pd

    # Get test set bucket
    test_set_bucket = resources.get("TestSetBucket")
    if not test_set_bucket:
        raise ValueError("TestSetBucket not found in stack resources")

    s3_client = boto3.client("s3", region_name=region)

    # Read manifest
    if manifest_path.endswith(".json"):
        df = pd.read_json(manifest_path)
    else:
        df = pd.read_csv(manifest_path)

    console.print(
        f"[bold blue]Creating test set '{escape(str(test_set_name))}' from manifest...[/bold blue]"
    )

    # Clear existing test set folder if it exists
    try:
        cleared = _clear_s3_prefix(s3_client, test_set_bucket, f"{test_set_name}/")
        if cleared:
            console.print(f"  Cleared {escape(str(cleared))} existing test set files")

    except Exception as e:
        console.print(
            f"[yellow]Warning: Could not clear existing files: {escape(str(e))}[/yellow]"
        )

    baseline_sources = 0
    baseline_objects = 0

    # The `.uploading` marker keeps the resolver away from a half-filled folder
    # (issue #193), so removing it is what makes the test set visible. Every one of the
    # failures inside this block used to escape past the removal statement that followed
    # it, leaving a complete-and-invisible test set: a missing local input file, a
    # `copy_object` whose source key is gone, a manifest row with no `document_path`
    # column, a baseline file that vanished between the glob and the upload, and -- since
    # the `s3://` baseline source became a real copy rather than a glob that silently
    # matched nothing -- a baseline bucket that does not exist. See `_uploading_marker`.
    with _uploading_marker(s3_client, test_set_bucket, test_set_name):
        # Copy input files
        for _, row in df.iterrows():
            source_path = str(row["document_path"])
            filename = os.path.basename(source_path)

            # Upload to test set input directory
            s3_key = f"{test_set_name}/input/{filename}"

            if source_path.startswith("s3://"):
                # Copy from S3 to S3
                source_bucket, source_key = source_path[5:].split("/", 1)
                s3_client.copy_object(
                    CopySource={"Bucket": source_bucket, "Key": source_key},
                    Bucket=test_set_bucket,
                    Key=s3_key,
                )
            else:
                # Upload from local file
                s3_client.upload_file(source_path, test_set_bucket, s3_key)

            # Copy baseline if exists
            if "baseline_source" in row and pd.notna(row["baseline_source"]):
                baseline_path = str(row["baseline_source"])
                baseline_sources += 1
                copied = 0

                if baseline_path.startswith("s3://"):
                    # An `s3://` baseline is what `generate-manifest --test-set` writes,
                    # so this is the ordinary shape of a manifest fed back in, not an
                    # exotic one. It is copied within S3 rather than globbed locally.
                    copied = _copy_s3_baseline(
                        s3_client,
                        baseline_path,
                        test_set_bucket,
                        f"{test_set_name}/baseline/{filename}/",
                    )
                else:
                    # Upload all files in the baseline directory recursively
                    import glob as glob_module

                    baseline_files = glob_module.glob(
                        os.path.join(baseline_path, "**", "*"), recursive=True
                    )
                    for baseline_file in baseline_files:
                        if os.path.isfile(baseline_file):
                            # Preserve directory structure relative to baseline_path
                            rel_path = os.path.relpath(baseline_file, baseline_path)
                            s3_key = f"{test_set_name}/baseline/{filename}/{rel_path}"
                            s3_client.upload_file(
                                baseline_file, test_set_bucket, s3_key
                            )
                            copied += 1

                baseline_objects += copied
                if copied == 0:
                    # A test set whose baselines are missing cannot score anything, and
                    # the row count printed at the end cannot show it, so say so per row.
                    console.print(
                        f"[yellow]Warning: no baseline files found for {escape(str(filename))} at "
                        f"{escape(str(baseline_path))} - nothing was uploaded for it[/yellow]"
                    )

    console.print(
        f"[green]✓ Test set '{escape(str(test_set_name))}' created with {len(df)} files[/green]"
    )
    if baseline_sources:
        # Objects uploaded, not manifest rows: the row count above cannot distinguish a
        # test set with baselines from one whose baseline step copied nothing.
        console.print(
            f"  Baseline objects uploaded: {escape(str(baseline_objects))} "
            f"(from {escape(str(baseline_sources))} baseline sources)"
        )


@cli.command(name="stop-workflows")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--skip-purge",
    is_flag=True,
    help="Skip purging the SQS queue",
)
@click.option(
    "--skip-stop",
    is_flag=True,
    help="Skip stopping Step Function executions",
)
@click.option("--region", help="AWS region (optional)")
def stop_workflows(
    stack_name: str,
    skip_purge: bool,
    skip_stop: bool,
    region: Optional[str],
):
    """
    Stop all running workflows for a stack

    This command purges the SQS document queue and stops all running
    Step Function executions. Use this to halt processing when needed.

    Examples:

      # Stop all workflows (purge queue + stop executions)
      idp-cli stop-workflows --stack-name my-stack

      # Only purge the queue
      idp-cli stop-workflows --stack-name my-stack --skip-stop

      # Only stop executions (don't purge queue)
      idp-cli stop-workflows --stack-name my-stack --skip-purge
    """
    try:
        from idp_sdk import IDPClient

        console.print(
            f"[bold blue]Stopping workflows for stack: {escape(str(stack_name))}[/bold blue]"
        )
        console.print()

        client = IDPClient(stack_name=stack_name, region=region)
        result = client.batch.stop_workflows(skip_purge=skip_purge, skip_stop=skip_stop)

        # Show executions stopped result
        if result.executions_stopped:
            exec_result = result.executions_stopped
            if exec_result.error:
                console.print(f"[red]✗ Failed: {escape(str(exec_result.error))}[/red]")
                sys.exit(1)

            console.print(
                f"\n[green]✓ Stopped {escape(str(exec_result.total_stopped))} executions[/green]"
            )
            if exec_result.total_failed > 0:
                console.print(
                    f"[yellow]  {escape(str(exec_result.total_failed))} failed to stop[/yellow]"
                )

            # Show verification result
            if exec_result.remaining > 0:
                console.print(
                    f"[red]⚠ Warning: {escape(str(exec_result.remaining))} executions still running[/red]"
                )
                console.print(
                    "[yellow]  New executions may have started during stop operation[/yellow]"
                )
                console.print(
                    "[yellow]  Run command again to stop remaining executions[/yellow]"
                )
            else:
                console.print(
                    "[green]✓ Verified: No running executions remaining[/green]"
                )

        # Show documents aborted result
        if result.documents_aborted:
            abort_result = result.documents_aborted
            if abort_result.error:
                console.print(
                    f"[yellow]⚠ Could not abort waiting documents: {escape(str(abort_result.error))}[/yellow]"
                )
            else:
                if abort_result.documents_aborted > 0:
                    console.print(
                        f"\n[green]✓ Updated {escape(str(abort_result.documents_aborted))} waiting "
                        "documents (queued or held for a malware scan) to ABORTED "
                        "status[/green]"
                    )
                if abort_result.documents_moved_on > 0:
                    console.print(
                        f"  {escape(str(abort_result.documents_moved_on))} documents had already "
                        "moved on (admitted, started or re-uploaded) and were left "
                        "as they were"
                    )
                if abort_result.documents_failed > 0:
                    console.print(
                        f"[yellow]⚠ {escape(str(abort_result.documents_failed))} waiting documents "
                        "could not be updated[/yellow]"
                    )

    except Exception as e:
        logger.error(f"Error stopping workflows: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="load-test")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--source-file",
    required=True,
    type=str,
    help="Source file to copy (local path or s3://bucket/key)",
)
@click.option(
    "--rate",
    default=100,
    type=int,
    help="Files per minute (default: 100)",
)
@click.option(
    "--duration",
    default=1,
    type=int,
    help="Duration in minutes (default: 1)",
)
@click.option(
    "--schedule",
    type=click.Path(exists=True),
    help="CSV schedule file (minute,count) - overrides --rate and --duration",
)
@click.option(
    "--dest-prefix",
    default="load-test",
    help="Destination prefix in input bucket (default: load-test)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Configuration profile to use for processing (default: active profile); --config-version is the former name and still works",
)
@click.option("--region", help="AWS region (optional)")
def load_test(
    stack_name: str,
    source_file: str,
    rate: int,
    duration: int,
    schedule: Optional[str],
    dest_prefix: str,
    config_version: Optional[str],
    region: Optional[str],
):
    """
    Run load test by copying files to input bucket

    Use this to test system performance under load. The source file is copied
    multiple times to the input bucket, triggering document processing.

    Examples:

      # Constant rate: 100 files/minute for 5 minutes
      idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --rate 100 --duration 5

      # High volume: 2500 files/minute for 1 minute
      idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --rate 2500

      # Use schedule file for variable rates
      idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --schedule schedule.csv

      # Use S3 source file
      idp-cli load-test --stack-name my-stack --source-file s3://my-bucket/test.pdf --rate 500

      # Load test with a specific config profile
      idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --rate 100 --config-profile v2

    Schedule file format (CSV):
      minute,count
      1,100
      2,200
      3,500
    """
    try:
        _client = IDPClient(stack_name=stack_name, region=region)
        result = _client.testing.load_test(
            source_file=source_file,
            stack_name=stack_name,
            rate=rate,
            duration=duration,
            schedule_file=schedule,
            dest_prefix=dest_prefix,
            config_version=config_version,
        )

        if not result.success:
            console.print(f"[red]✗ Load test failed: {escape(str(result.error))}[/red]")
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error running load test: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="remove-deleted-stack-resources")
@click.option(
    "--region",
    default="us-west-2",
    help="Primary AWS region for regional resources like log groups (default: us-west-2)",
)
@click.option("--profile", help="AWS profile to use")
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview changes without making them (RECOMMENDED first step)",
)
@click.option(
    "--yes",
    "-y",
    "auto_approve",
    is_flag=True,
    help="Auto-approve all deletions (skip confirmations)",
)
@click.option(
    "--check-stack-regions",
    default=None,
    help="Comma-separated list of regions to check for IDP stacks (default: every region enabled for the account). Limiting it leaves the other regions unchecked, which the summary reports",
)
def remove_residual_resources_from_deleted_stacks(
    region: str,
    profile: Optional[str],
    dry_run: bool,
    auto_approve: bool,
    check_stack_regions: Optional[str],
):
    """
    Remove residual AWS resources left behind from deleted IDP stacks

    ⚠️  CAUTION: This command permanently deletes AWS resources.
    Always run with --dry-run first to review what will be deleted.

    WHAT THIS COMMAND DOES:
    When IDP CloudFormation stacks are deleted, some resources may remain
    (CloudFront distributions, IAM policies, log groups, etc.). This command
    safely identifies and removes ONLY those residual resources.

    HOW IT IDENTIFIES IDP RESOURCES:
    1. Scans CloudFormation for IDP stacks in every region enabled for the
       account, or in the --check-stack-regions you name
    2. Identifies IDP stacks only by a Description beginning with
       "AWS GenAI IDP Accelerator", never by the stack's name
    3. Tracks both ACTIVE stacks (protected) and DELETED stacks (cleanup targets)
    4. Only targets resources that belong to stacks in DELETE_COMPLETE state
    5. Resources from active stacks are NEVER touched
    6. Deletes a global resource (CloudFront distribution, response headers
       policy, IAM policy, S3 bucket) only when every enabled region's stacks
       were listed in full, or when you limited the regions with
       --check-stack-regions, and then confirms in EVERY enabled region that
       no stack of that name still exists. A region that cannot be read leaves
       the resource in place and is reported as an error (exit 1). With
       --check-stack-regions, the regions left out are reported under STACK
       DISCOVERY as not checked: a live stack there whose name differs only in
       letter case does not protect its global resources.

    PERMISSIONS:
    Discovery needs ec2:DescribeRegions and cloudformation:ListStacks in
    every region it checks.
    Besides delete permissions for what it cleans, the region confirmation
    needs ec2:DescribeRegions and cloudformation:DescribeStacks in every
    enabled region. The network interface cleanup needs
    ec2:DescribeNetworkInterfaces, ec2:DeleteNetworkInterface,
    lambda:GetFunction, cloudformation:ListStackResources and
    cloudformation:DescribeStackEvents.

    SAFETY FEATURES:
    - Stack discovery in every enabled region (limit with --check-stack-regions)
    - Resources from ACTIVE stacks are protected and skipped
    - Resources from UNKNOWN stacks (not verified as IDP) are skipped
    - A live stack of any solution protects the resources named after it
    - If a region's stack listing fails part-way, nothing whose owner
      depends on that region is deleted; it is reported as an error (exit 1),
      even when no deleted IDP stack was found
    - Interactive confirmation for each resource (unless --yes)
    - Options: y=yes, n=no, a=yes to all of type, s=skip all of type
    - --dry-run mode shows exactly what would be deleted

    RESOURCES CLEANED UP:
    - CloudFront distributions
    - CloudFront response header policies
    - CloudWatch log groups
    - AppSync APIs
    - IAM policies
    - CloudWatch Logs resource policy entries
    - S3 buckets and DynamoDB tables
    - Lambda network interfaces left in the VPC by a stack deployed with
      DeployInVPC=true: only an available interface whose description names
      exactly a function the deleted stack (or a nested stack) held, read from
      CloudFormation, and whose function no longer exists. Never detached.
      What cannot be resolved is listed under Warnings

    CLOUDFRONT TWO-PHASE CLEANUP:
    CloudFront requires distributions to be disabled before deletion:
    1. First run: Disables orphaned distributions
    2. Wait 15-20 minutes for CloudFront propagation
    3. Second run: Deletes the disabled distributions

    Examples:

      # RECOMMENDED: Always dry-run first
      idp-cli remove-deleted-stack-resources --dry-run

      # Interactive cleanup with confirmations
      idp-cli remove-deleted-stack-resources

      # Use specific AWS profile
      idp-cli remove-deleted-stack-resources --profile my-profile

      # Auto-approve all deletions (USE WITH CAUTION)
      idp-cli remove-deleted-stack-resources --yes

      # Check only some regions for stacks (the others are reported as not checked)
      idp-cli remove-deleted-stack-resources --check-stack-regions us-east-1,us-west-2
    """
    try:
        # Parse regions list; None scans every region enabled for the account
        regions_list = (
            None
            if check_stack_regions is None
            else _comma_separated_values(check_stack_regions)
        )
        if regions_list is not None and not regions_list:
            console.print(
                "[red]✗ Error: --check-stack-regions contains no regions. Give one or "
                "more region names, comma-separated.[/red]"
            )
            sys.exit(1)

        client = IDPClient(region=region)
        cleanup_result = client.stack.cleanup_orphaned(
            dry_run=dry_run,
            auto_approve=auto_approve,
            regions=regions_list,
            # main() takes every --profile out of the arguments as the global
            # option, so this command's own --profile is never set by Click;
            # the profile main() recorded is the one it was given.
            profile=profile or hints.invocation_profile(),
        )
        results = cleanup_result.results

        # Print summary
        console.print()
        console.print("[bold]CLEANUP SUMMARY[/bold]")
        console.print("=" * 60)

        has_errors = False
        has_disabled = False

        for resource_type, result in results.items():
            resource_name = resource_type.upper().replace("_", " ")
            console.print(f"\n[bold]{escape(str(resource_name))}:[/bold]")

            if result.get("deleted"):
                console.print(f"  [green]Deleted ({len(result['deleted'])}):[/green]")
                for item in result["deleted"]:
                    console.print(f"    - {escape(str(item))}")

            if result.get("disabled"):
                has_disabled = True
                console.print(
                    f"  [yellow]Disabled ({len(result['disabled'])}):[/yellow]"
                )
                for item in result["disabled"]:
                    console.print(f"    - {escape(str(item))}")

            if result.get("updated"):
                console.print(f"  [cyan]Updated ({len(result['updated'])}):[/cyan]")
                for item in result["updated"]:
                    console.print(f"    - {escape(str(item))}")

            if result.get("errors"):
                has_errors = True
                console.print(f"  [red]Errors ({len(result['errors'])}):[/red]")
                for error in result["errors"]:
                    console.print(f"    - {escape(str(error))}")

            # Without this a resource left alone (its stack still exists, here or
            # in another Region, or the user declined) read as "No resources
            # found", indistinguishable from an account with nothing there.
            if result.get("skipped"):
                console.print(f"  [dim]Skipped ({len(result['skipped'])}):[/dim]")
                for item in result["skipped"]:
                    console.print(f"    - {escape(str(item))}")

            # What could not be resolved, such as a deleted stack whose
            # functions could not be read. Reported, and not a failure.
            if result.get("warnings"):
                console.print(
                    f"  [yellow]Warnings ({len(result['warnings'])}):[/yellow]"
                )
                for item in result["warnings"]:
                    console.print(f"    - {escape(str(item))}")

            if not any(
                result.get(key)
                for key in [
                    "deleted",
                    "disabled",
                    "updated",
                    "errors",
                    "skipped",
                    "warnings",
                ]
            ):
                console.print("  No resources found")

        # Show next steps if CloudFront distributions were disabled
        if has_disabled:
            console.print()
            console.print("[bold yellow]NEXT STEPS[/bold yellow]")
            console.print("=" * 60)
            console.print(
                "CloudFront distributions have been disabled and are deploying."
            )
            console.print("Wait 15-20 minutes, then re-run this command to:")
            console.print("  • Delete the disabled distributions")
            console.print("  • Retry failed policy deletions")
            console.print()
            console.print("Re-run command:")
            rerun = hints.command("remove-deleted-stack-resources", region=region)
            console.print(f"  [cyan]{rerun}[/cyan]", soft_wrap=True)
            console.print("=" * 60)

        if has_errors:
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error cleaning up orphaned resources: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-create")
@click.option(
    "--features",
    default="min",
    help="Feature set: 'min' (classification, extraction; summarization and evaluation switched off, confidence scoring left on), 'core' (adds ocr, and keeps summarization and evaluation at their defaults), 'all' (every section except hitl, chat, rule_validation and routing; on upload every setting it writes resets that deployment's value to the default, so edit it first), or one or more section names, comma-separated. An unknown section name is refused",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    help="Output file path (default: stdout)",
)
@click.option(
    "--include-prompts",
    is_flag=True,
    help="Include full prompt templates (default: stripped for readability)",
)
@click.option(
    "--no-comments",
    is_flag=True,
    help="Omit explanatory header comments",
)
def config_create(
    features: str,
    output: Optional[str],
    include_prompts: bool,
    no_comments: bool,
):
    """
    Generate an IDP configuration template

    Creates a YAML configuration file based on system defaults. Users only need
    to customize the values they want to change - unspecified fields use defaults.

    Feature sets:
      min:  classification, extraction (simplest); switches
            summarization and evaluation off and leaves confidence scoring on
      core: min + ocr, with summarization and evaluation left at their defaults
      all:  every section except hitl, chat, rule_validation and routing. Uploaded
            unedited, every setting it writes resets the deployment's value
            to the default (summarization and evaluation switch back on where
            a preset turned them off; prompts left out keep their own)

    Or name one or more sections, comma-separated (an unknown name is refused):
      --features summarization
      --features "classification,extraction,summarization"

    Examples:

      # Generate minimal config to stdout
      idp-cli config-create

      # Generate a config with every section except hitl, chat, rule_validation and routing
      idp-cli config-create --features all --output full-config.yaml

      # Include full prompts (verbose)
      idp-cli config-create --features core --include-prompts --output config.yaml

      # Custom section selection
      idp-cli config-create --features "classification,extraction,summarization" --output config.yaml
    """
    try:
        from idp_sdk.exceptions import IDPValidationError

        # The SDK parses --features (a preset, or one or more section names,
        # comma-separated) and writes --output, so this command and
        # client.config.create cannot read the same value differently.
        try:
            result = IDPClient().config.create(
                features=features,
                pattern="pattern-2",
                output=output,
                include_prompts=include_prompts,
                include_comments=not no_comments,
            )
        except IDPValidationError as e:
            err_console.print(f"[red]✗ Error (--features): {escape(str(e))}[/red]")
            sys.exit(1)
        yaml_content = result.yaml_content

        if output:
            console.print(
                f"[green]✓ Configuration template written to: {escape(str(output))}[/green]"
            )
            console.print()
            console.print("[bold]Next steps:[/bold]")
            console.print(
                f"  1. Edit {escape(str(output))} to add your document classes"
            )
            validate_command = hints.command("config-validate", "--config-file", output)
            deploy_with = hints.command(
                "deploy", "--custom-config", output, stack_name="<name>"
            )
            console.print(
                f"  2. Validate: [cyan]{validate_command}[/cyan]", soft_wrap=True
            )
            console.print(f"  3. Deploy: [cyan]{deploy_with}[/cyan]", soft_wrap=True)
        else:
            # Write to stdout — raw, since this is normally redirected to a file
            emit_raw(yaml_content)

    except FileNotFoundError as e:
        # stderr, like config-download: without --output this command's stdout is
        # the YAML, and a diagnostic does not belong in a redirected config file.
        err_console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        err_console.print(
            "[yellow]Tip: Run from the project root directory or set IDP_PROJECT_ROOT[/yellow]"
        )
        sys.exit(1)
    except Exception as e:
        logger.error(f"Error creating config: {e}", exc_info=True)
        err_console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-validate")
@click.option(
    "--config-file",
    "-f",
    required=True,
    type=click.Path(exists=True),
    help="Path to configuration file to validate",
)
@click.option(
    "--show-merged",
    is_flag=True,
    help="Show the full merged configuration",
)
@click.option(
    "--strict",
    is_flag=True,
    help="Fail validation if config contains unknown or deprecated fields",
)
@click.option(
    "--emit-migrated",
    type=click.Path(),
    default=None,
    help=(
        "Write the config migrated to the current format (e.g. v0.5 -> v0.6) to this "
        "path. Useful for pre-migrating a saved older config file before import."
    ),
)
@click.option(
    "--region",
    default=None,
    help=(
        "Region of the stack the config is for. When given, a model ID whose "
        "cross-Region inference-profile prefix that Region cannot call (an eu. "
        "profile for us-east-1) fails validation. config-upload checks this "
        "against the stack's Region on its own."
    ),
)
def config_validate(
    config_file: str,
    show_merged: bool,
    strict: bool,
    emit_migrated: Optional[str],
    region: Optional[str],
):
    """
    Validate a configuration file against system defaults

    Checks that the configuration:
      - Has valid YAML syntax
      - Merges correctly with system defaults
      - Passes Pydantic model validation
      - Has valid model IDs and settings

    Examples:

      # Validate a config file
      idp-cli config-validate --config-file ./my-config.yaml

      # Show the full merged config
      idp-cli config-validate --config-file ./config.yaml --show-merged

      # Strict mode - fail if unknown/deprecated fields are present
      idp-cli config-validate --config-file ./config.yaml --strict

      # Also refuse model IDs a us-east-1 stack cannot call
      idp-cli config-validate --config-file ./config.yaml --region us-east-1
    """
    try:
        import yaml

        from idp_sdk import IDPClient

        # The SDK loads, migrates and validates and this command only reports,
        # so it and client.config.validate cannot read one file differently.
        client = IDPClient()

        console.print(f"[bold blue]Validating: {escape(str(config_file))}[/bold blue]")
        console.print()

        # No pattern: the SDK validates against the defaults the file's own
        # processing mode selects, as config-upload does (#2905).
        result = client.config.validate(
            config_file=config_file,
            show_merged=show_merged,
            region=region,
        )
        if not result.document_loaded:
            # A file that is not YAML, or cannot be read, or an installation that
            # cannot run the checks: each error says which.
            for error in result.errors:
                console.print(f"[red]✗ {escape(str(error))}[/red]")
            sys.exit(1)
        console.print("[green]✓ YAML syntax valid[/green]")

        # Emit the migrated (current-format) config if requested. Before the
        # strict and validity verdicts below, so it is written even when the file
        # is an older format that fails them — the whole point is to hand the user
        # a pre-migrated file.
        if emit_migrated:
            client.config.migrate(config_file=config_file, output=emit_migrated)
            console.print(
                f"[green]✓ Migrated config written to: {escape(str(emit_migrated))}[/green]"
            )

        # --strict keeps its contract: top-level fields only. A nested finding is
        # reported either way (in the warnings below, with the path and often the
        # field it was meant to be), and failing on one would fail configurations
        # that pass today, which is a decision for a release rather than a fix.
        top_level_extras = sorted(
            path
            for path in [*result.deprecated_fields, *result.unknown_fields]
            if "." not in path and "[" not in path
        )
        if strict and top_level_extras:
            console.print()
            console.print("[red]✗ Strict mode: config contains extra fields[/red]")
            console.print(
                f"[yellow]Extra top-level fields: {escape(str(top_level_extras))}[/yellow]"
            )
            console.print(
                "[yellow]Remove these fields or run without --strict[/yellow]"
            )
            sys.exit(1)

        if result.valid:
            console.print("[green]✓ Config merges with system defaults[/green]")
            console.print("[green]✓ Pydantic validation passed[/green]")

            # Show warnings
            _print_config_warnings(result.warnings)

            # Check for document classes
            if result.class_count:
                console.print(
                    f"[green]✓ {escape(str(result.class_count))} document class(es) defined[/green]"
                )
            else:
                console.print(
                    "[yellow]⚠ No document classes defined - add at least one[/yellow]"
                )

            console.print()
            console.print("[bold green]Config is valid![/bold green]")

            if show_merged:
                console.print()
                console.print("[bold]Merged configuration:[/bold]")
                console.print("-" * 60)
                merged_yaml = yaml.dump(
                    result.merged_config,
                    default_flow_style=False,
                    sort_keys=False,
                    allow_unicode=True,
                )
                # Configuration text (prompts, rule text) holds brackets and long
                # lines, which Rich would read as markup and re-wrap: written raw.
                emit_raw(merged_yaml)

        else:
            console.print("[red]✗ Validation failed[/red]")
            console.print()
            for error in result.errors:
                console.print(f"  [red]• {escape(error)}[/red]")
            # The unread-key findings belong on this branch too, not only on the
            # passing one. They are the likely explanation for the error above rather
            # than a separate observation: a key at the wrong depth is accepted in
            # silence while its correctly-nested sibling raises, so `ocr.dpi: "abc"`
            # validates and `ocr.image.dpi: "abc"` does not — and the finding names
            # which of the two the author wrote. On this path `warnings` holds these
            # findings and nothing else, since every other check runs only after the
            # configuration validates, so there is no duplication with the block above.
            _print_config_warnings(result.warnings)
            sys.exit(1)

    except FileNotFoundError as e:
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        console.print(
            "[yellow]Tip: Run from the project root directory or set IDP_PROJECT_ROOT[/yellow]"
        )
        sys.exit(1)
    except Exception as e:
        logger.error(f"Error validating config: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _print_config_warnings(warnings: list[str]) -> None:
    """Print validation warnings for `config-validate` and `config-upload`.

    Each warning is escaped. Warnings quote what the user wrote (a key path, a
    `fallback_class` value), so text such as `[bold]` would otherwise be swallowed
    as a style tag, misnaming the key, and a `[/x]` would raise and turn a valid
    configuration into exit 1.
    """
    if not warnings:
        return
    console.print()
    console.print("[bold yellow]Warnings:[/bold yellow]")
    for warning in warnings:
        console.print(f"  ⚠ {escape(warning)}")


@cli.command(name="config-routing-export")
@click.option(
    "--config-file",
    "-f",
    required=True,
    type=click.Path(exists=True),
    help="Configuration file (YAML or JSON) whose routing section is exported",
)
@click.option(
    "--output",
    "-o",
    required=True,
    type=click.Path(),
    help="File to write the DMN XML to ('-' writes it to stdout)",
)
@click.option(
    "--dmn-version",
    type=click.Choice(["1.5", "1.3"]),
    default="1.5",
    show_default=True,
    help="DMN version to write",
)
@click.option(
    "--table-id",
    default=None,
    help="The routing table to export (default: the Review Routing step's table)",
)
def config_routing_export(
    config_file: str, output: str, dmn_version: str, table_id: Optional[str]
):
    """
    Write one routing table of a configuration as a DMN file

    Reads the routing section of a configuration file and writes one of its
    tables as a DMN decision table, which a DMN editor can open. The conversion
    is local: no stack is read and no AWS call is made.

    Examples:

      # Export the Review Routing table of a configuration file
      idp-cli config-routing-export --config-file ./config.yaml --output routing.dmn

      # Export the table a profile runs after OCR
      idp-cli config-routing-export -f ./config.yaml -o after-ocr.dmn \\
          --table-id ocr-quality

      # Write DMN 1.3, for a tool that does not read 1.5
      idp-cli config-routing-export -f ./config.yaml -o routing.dmn --dmn-version 1.3
    """
    try:
        from idp_sdk import IDPClient

        xml = IDPClient().config.routing_to_dmn(
            config_file, dmn_version=dmn_version, table_id=table_id
        )
        if output == "-":
            emit_raw(xml)
            return
        Path(output).write_text(xml, encoding="utf-8")
        console.print(
            f"[green]✓ Wrote the routing table as DMN to {escape(str(output))}[/green]"
        )
    except Exception as e:
        logger.error(f"Error exporting the routing table: {e}", exc_info=True)
        err_console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-routing-import")
@click.option(
    "--dmn-file",
    required=True,
    type=click.Path(exists=True),
    help="DMN file that holds a review routing decision table",
)
@click.option(
    "--output",
    "-o",
    required=True,
    type=click.Path(),
    help=(
        "Configuration file to write the routing section to: YAML, or JSON when "
        "the name ends in .json ('-' writes YAML to stdout)"
    ),
)
@click.option(
    "--table-id",
    default=None,
    help=(
        "The id the table gets (default: the id in the file, the Review Routing "
        "table's for a file exported from it)"
    ),
)
@click.option(
    "--config-file",
    "-f",
    default=None,
    type=click.Path(exists=True),
    help=(
        "Configuration file whose routing section the table goes into: it "
        "replaces the table with its id, and the other tables are kept"
    ),
)
def config_routing_import(
    dmn_file: str, output: str, table_id: Optional[str], config_file: Optional[str]
):
    """
    Read a DMN file as a routing section

    Writes a configuration file that holds only the routing section. Upload it
    with config-upload, which replaces the profile's routing section: the
    queues its rules name are checked against the stack then. Without
    --config-file the section holds the one table, so pass the profile's
    configuration to keep its other tables. The conversion is local: no stack
    is read and no AWS call is made.

    Examples:

      # Read a DMN file and upload the routing table to a profile
      idp-cli config-routing-import --dmn-file routing.dmn --output routing.yaml
      idp-cli config-upload --stack-name my-stack \\
          --config-file routing.yaml --config-profile claims

      # Replace one table of a profile and keep its other tables
      idp-cli config-routing-import --dmn-file after-ocr.dmn \\
          --config-file ./claims.yaml --output routing.yaml
    """
    try:
        import yaml

        from idp_sdk import IDPClient

        section = IDPClient().config.routing_from_dmn(
            Path(dmn_file).read_text(encoding="utf-8"),
            table_id=table_id,
            into=config_file,
        )
        if output.endswith(".json"):
            text = json.dumps(section, indent=2) + "\n"
        else:
            text = yaml.safe_dump(section, sort_keys=False)
        if output == "-":
            emit_raw(text)
            return
        Path(output).write_text(text, encoding="utf-8")
        tables = len(section["routing"]["tables"])
        console.print(
            f"[green]✓ Wrote the routing section ({escape(str(tables))} table(s)) to "
            f"{escape(str(output))}[/green]"
        )
    except Exception as e:
        logger.error(f"Error importing the routing table: {e}", exc_info=True)
        err_console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-upload")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--config-file",
    "-f",
    required=True,
    type=click.Path(exists=True),
    help="Path to configuration file (YAML or JSON)",
)
@click.option(
    "--validate/--no-validate",
    default=True,
    help="Validate config before uploading (default: validate)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    required=True,
    help="Configuration profile to update (e.g., default, lending). If the profile doesn't exist, it will be created from the default profile with the file applied over it; if the profile cannot be read, the upload is refused and nothing is written. --config-version is the former name and still works.",
)
@click.option(
    "--version-description",
    help="Description for the configuration profile (used when creating new profiles)",
)
@click.option(
    "--revision-notes",
    help=(
        "What this upload changed, recorded on the revision it cuts and shown as "
        "Notes in the revision history (e.g. 'raised topK to 20'). Distinct from "
        "--version-description, which sets the profile's description and is "
        "overwritten by every save."
    ),
)
@click.option("--region", help="AWS region (optional)")
def config_upload(
    stack_name: str,
    config_file: str,
    validate: bool,
    config_version: Optional[str],
    version_description: Optional[str],
    revision_notes: Optional[str],
    region: Optional[str],
):
    """
    Upload a configuration file to a deployed IDP stack

    Reads a local YAML or JSON configuration file and uploads it to the
    stack's ConfigurationTable in DynamoDB. The config is merged with
    system defaults just like configurations saved through the Web UI.

    Supports configuration profiles - can update existing profiles or
    create new profiles with optional descriptions.

    Examples:

      # Upload config with validation (updates the active profile)
      idp-cli config-upload --stack-name my-stack --config-file ./config.yaml

      # Update an existing profile
      idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --config-profile Production

      # Create a new profile with a description
      idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --config-profile NewProfile --version-description "Test configuration for new feature"

      # Skip validation (use with caution)
      idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --no-validate
    """
    try:
        from idp_sdk import IDPClient

        # `--config-profile ""` is *present* as far as click is concerned, so
        # `required=True` passes it and `resolve_config_profile(..., required=True)`
        # — which tests for None — passes it too. `ConfigurationManager` then builds
        # its key as f"Config#{version}" only when the version is truthy, so the
        # configuration landed on the bare `Config` key: a record `config-list` cannot
        # see (it filters on begins_with(Configuration, "Config#")) and nothing reads,
        # reported as "Configuration is now active!" with exit 0 (#1230). Refuse here,
        # before anything is written.
        if config_version is not None and not config_version.strip():
            config_list_command = hints.command(
                "config-list", stack_name=stack_name, region=region
            )
            console.print(
                "[red]✗ Error: --config-profile is empty. Name the profile to "
                f"update or create; `{config_list_command}` shows the existing "
                "ones.[/red]"
            )
            sys.exit(1)

        console.print(
            f"[bold blue]Uploading config to stack: {escape(str(stack_name))}[/bold blue]"
        )
        console.print(f"Config file: {escape(str(config_file))}")
        console.print()

        client = IDPClient(stack_name=stack_name, region=region)

        # Warn for the default profile
        if config_version and config_version.lower() == "default":
            console.print(
                "[yellow]⚠️  Warning: This will update the default "
                "\\[system default] config profile[/yellow]"
            )

        result = client.config.upload(
            config_file=config_file,
            validate=validate,
            config_version=config_version,
            description=version_description,
            revision_notes=revision_notes,
        )

        if not result.success:
            console.print(
                f"[red]✗ Failed to upload configuration: {escape(str(result.error))}[/red]"
            )
            # Printed on a refusal too: an unread key is often why a value the
            # author set did not take, and the finding names the field it was meant
            # to be. `config-validate` does the same on its failing branch.
            _print_config_warnings(result.warnings)
            if result.error and "Validation" in result.error:
                console.print(
                    "[yellow]Use --no-validate to skip validation (not recommended)[/yellow]"
                )
            sys.exit(1)

        console.print("[green]✓ Configuration uploaded successfully[/green]")
        # Warnings are non-fatal: the configuration was stored and the exit code
        # stays 0. They are the findings `config-validate` prints for the same file,
        # which this command used to drop.
        _print_config_warnings(result.warnings)
        console.print()
        if config_version:
            action = "created" if result.version_created else "updated"
            console.print(
                f"[bold]Configuration profile '{escape(str(config_version))}' {escape(str(action))}![/bold]"
            )
            if result.revision is not None:
                # Printed so a script can pin the run to exactly what it just
                # uploaded instead of naming a new profile per iteration.
                console.print(f"Revision: r{escape(str(result.revision))}")
                console.print(
                    f"Process under it with: --config-profile {escape(str(config_version))} "
                    f"--config-revision {escape(str(result.revision))}"
                )
            else:
                console.print(
                    "Use --config-profile to process documents with this profile."
                )
        # There is deliberately no `else` here. `--config-profile` is `required=True`
        # and the blank-value guard above rejects the only other way `config_version`
        # could be falsy, so this branch is always taken. The `else` that used to sit
        # here printed "Configuration is now active!" and was reachable *only* through
        # the #1230 defect the guard closes — an empty profile name writing to a key
        # nothing reads. Keeping it would leave a message that can only ever be wrong.

    except Exception as e:
        logger.error(f"Error uploading config: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-download")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    help="Output file path (default: stdout)",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["full", "minimal"]),
    default="full",
    help="Output format: 'full' (complete config) or 'minimal' (only differences from defaults)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Configuration profile to download (e.g., default, lending). If not specified, downloads the active profile. --config-version is the former name and still works.",
)
@click.option(
    "--config-revision",
    type=int,
    help=(
        "Download an exact revision of the profile (e.g. 7) instead of its "
        "current configuration. Requires --config-profile."
    ),
)
@click.option("--region", help="AWS region (optional)")
def config_download(
    stack_name: str,
    output: Optional[str],
    output_format: str,
    config_version: Optional[str],
    config_revision: Optional[int],
    region: Optional[str],
):
    """
    Download configuration from a deployed IDP stack

    Retrieves the current configuration from DynamoDB and optionally
    shows only the values that differ from system defaults.

    Examples:

      # Download full config
      idp-cli config-download --stack-name my-stack --output config.yaml

      # Download minimal config (only customizations)
      idp-cli config-download --stack-name my-stack --format minimal --output config.yaml

      # Print to stdout
      idp-cli config-download --stack-name my-stack

      # Download an exact revision of a profile (what an earlier run used)
      idp-cli config-download --stack-name my-stack --config-profile lending \\
          --config-revision 7 --output r7.yaml
    """
    try:
        from idp_sdk import IDPClient

        if config_revision is not None and not config_version:
            # Revisions belong to a profile; "revision 7 of whatever is active"
            # would silently change meaning the moment someone activates
            # another profile.
            err_console.print(
                "[red]Error: --config-revision requires --config-profile[/red]"
            )
            sys.exit(1)

        # Progress goes to stderr: without --output the YAML goes to stdout, and
        # `config-download > config.yaml` must not put a progress line in the file.
        err_console.print(
            f"[bold blue]Downloading config from stack: {escape(str(stack_name))}[/bold blue]"
        )
        if config_revision is not None:
            err_console.print(
                f"Profile: {escape(str(config_version))} (revision r{escape(str(config_revision))})"
            )

        client = IDPClient(stack_name=stack_name, region=region)
        result = client.config.download(
            format=output_format,
            config_version=config_version,
            config_revision=config_revision,
            output=output,
        )

        if output:
            console.print(
                f"[green]✓ Configuration saved to: {escape(str(output))}[/green]"
            )
        else:
            err_console.print()
            emit_raw(result.yaml_content)

    except Exception as e:
        logger.error(f"Error downloading config: {e}", exc_info=True)
        err_console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-activate")
@click.option(
    "--stack-name",
    required=True,
    help="CloudFormation stack name",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    required=True,
    help="Configuration profile to activate; --config-version is the former name and still works",
)
@click.option("--region", help="AWS region (optional)")
def config_activate(
    stack_name: str,
    config_version: str,
    region: str = None,
):
    """
    Activate a configuration profile in a deployed IDP stack

    Sets the specified configuration profile as the active one.
    All new document processing will use this configuration.

    If the configuration has use_aws_blueprints enabled, it will automatically sync
    to BDA before activation (matching UI behavior).

    Examples:
      # Activate a specific profile
      idp-cli config-activate --stack-name my-stack --config-profile v2

      # Activate the default profile
      idp-cli config-activate --stack-name my-stack --config-profile default
    """
    try:
        from idp_sdk import IDPClient

        console.print(
            f"[bold blue]Activating config profile in stack: {escape(str(stack_name))}[/bold blue]"
        )
        console.print(f"Version: {escape(str(config_version))}")
        console.print()

        client = IDPClient(stack_name=stack_name, region=region)
        result = client.config.activate(config_version=config_version)

        if not result.success:
            console.print(
                f"[red]✗ Failed to activate configuration profile '{escape(str(config_version))}': {escape(str(result.error))}[/red]"
            )
            if result.error and "does not exist" in result.error:
                config_list_command = hints.command(
                    "config-list", stack_name=stack_name, region=region
                )
                console.print(
                    f"Use '{config_list_command}' to see available versions",
                    soft_wrap=True,
                )
            # Before the exit, and not inside the `bda_synced` branch below. A failed
            # activation is the outcome most likely to have left a blueprint behind —
            # the deletes run whatever happened to the classes — and it is the one
            # where nothing else printed says so. `bda_synced` is False on every
            # failing path, so gating on it would have hidden exactly those.
            _print_unsent_classes(result.bda_unsent_classes)
            _print_orphaned_blueprints(
                result.bda_orphaned_blueprint_arns,
                stack_name,
                region,
                config_version,
            )
            sys.exit(1)

        # Show BDA sync results if performed
        if result.bda_synced:
            if result.bda_classes_failed > 0:
                console.print(
                    f"[yellow]⚠ Blueprint sync partial: {escape(str(result.bda_classes_synced))} succeeded, "
                    f"{escape(str(result.bda_classes_failed))} failed[/yellow]"
                )
            else:
                console.print(
                    f"[green]✓ Successfully synced {escape(str(result.bda_classes_synced))} classes to the blueprint project[/green]"
                )
            _print_unsent_classes(result.bda_unsent_classes)
        _print_orphaned_blueprints(
            result.bda_orphaned_blueprint_arns, stack_name, region, config_version
        )

        console.print(
            f"[green]✓ Successfully activated configuration profile: {escape(str(config_version))}[/green]"
        )
        console.print("New documents will use this configuration immediately.")

    except Exception as e:
        logger.error(f"Error activating config: {e}", exc_info=True)
        console.print(
            f"[red]✗ Failed to activate configuration: {escape(str(e))}[/red]"
        )
        sys.exit(1)


@cli.command(name="config-list")
@click.option(
    "--stack-name",
    required=True,
    help="CloudFormation stack name",
)
@click.option("--region", help="AWS region (optional)")
def config_list(stack_name: str, region: str = None):
    """
    List all configuration profiles in a deployed IDP stack

    Shows all available configuration profiles with their status,
    creation dates, and descriptions.

    Examples:
      # List all configuration profiles
      idp-cli config-list --stack-name my-stack
    """
    try:
        from idp_sdk import IDPClient

        console.print(
            f"[bold blue]Listing configuration profiles in stack: {escape(str(stack_name))}[/bold blue]"
        )

        client = IDPClient(stack_name=stack_name, region=region)
        result = client.config.list()

        if not result.versions:
            console.print("[yellow]No configuration profiles found[/yellow]")
            return

        console.print(
            f"\n[bold]Found {escape(str(result.count))} configuration profile(s):[/bold]\n"
        )

        table = Table(show_header=True, header_style="bold blue")
        table.add_column("Profile Name", style="cyan")
        table.add_column("Status", justify="center")
        table.add_column("Rev", justify="right")
        table.add_column("Created", style="dim")
        table.add_column("Updated", style="dim")
        table.add_column("Description", style="green")

        for version in sorted(result.versions, key=lambda v: v.version_name):
            created = (
                version.created_at.replace("T", " ").replace("Z", "")
                if version.created_at
                else ""
            )
            updated = (
                version.updated_at.replace("T", " ").replace("Z", "")
                if version.updated_at
                else ""
            )
            # The current revision, so `config-list` alone tells a script what to
            # pin. A profile with no history shows nothing rather than "r0".
            current = (
                version.published_revision
                if version.published_revision is not None
                else version.latest_revision
            )
            table.add_row(
                escape(str(version.version_name)),
                "[bold green]ACTIVE[/bold green]" if version.is_active else "",
                f"r{escape(str(current))}" if current is not None else "",
                escape(str(created)),
                escape(str(updated)),
                escape(str(version.description or "")),
            )

        console.print(table)
        revisions = hints.command(
            "config-revisions",
            "--config-profile <name>",
            stack_name=stack_name,
            region=region,
        )
        console.print(
            "\n[dim]Rev = the revision each profile's current configuration "
            f"reflects. See revision history with: {revisions}[/dim]",
            soft_wrap=True,
        )

    except Exception as e:
        logger.error(f"Error listing configs: {e}", exc_info=True)
        console.print(f"[red]✗ Failed to list configurations: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-revisions")
@click.option(
    "--stack-name",
    required=True,
    help="CloudFormation stack name",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    required=True,
    help="Configuration profile whose revision history to list; --config-version is the former name and still works",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit JSON instead of a table (for scripting)",
)
@click.option("--region", help="AWS region (optional)")
def config_revisions(
    stack_name: str,
    config_version: str,
    as_json: bool,
    region: Optional[str] = None,
):
    """
    List the revision history of a Configuration Profile

    Every save of a profile cuts an immutable revision. This shows the ones still
    retained: the last 20, plus anything labeled, pinned by a test run, or
    currently in use.

    Pair it with `config-download --config-revision` to fetch an earlier
    configuration, and with `--config-revision` on `process` / `run-inference` to
    process under an exact revision. Together those let an automated tuning loop
    keep ONE profile and track its iterations as revisions, instead of minting a
    new named profile per iteration.

    Examples:

      # Revision history of a profile
      idp-cli config-revisions --stack-name my-stack --config-profile lending

      # Machine-readable, e.g. to pick the newest revision
      idp-cli config-revisions --stack-name my-stack --config-profile lending --json
    """
    try:
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)
        result = client.config.revisions(config_profile=config_version)

        if as_json:
            emit_json(result.model_dump_json(indent=2))
            return

        console.print(
            f"[bold blue]Revision history of configuration profile "
            f"'{escape(str(result.profile))}' in stack: {escape(str(stack_name))}[/bold blue]"
        )

        if not result.revisions:
            # Distinguish "no history" from "profile does not exist" — the first is
            # normal on a profile untouched since the stack was upgraded.
            console.print(
                "\n[yellow]No revisions recorded for this profile.[/yellow] "
                "A profile has no history until it is saved on a release that "
                "records revisions."
            )
            return

        console.print(
            f"\n[bold]{escape(str(result.count))} revision(s) retained:[/bold]\n"
        )

        table = Table(show_header=True, header_style="bold blue")
        table.add_column("Rev", justify="right", style="cyan")
        table.add_column("Current", justify="center")
        table.add_column("Created", style="dim")
        table.add_column("By")
        table.add_column("Label")
        table.add_column("Notes", style="green")
        table.add_column("Keep", justify="center")

        for revision in result.revisions:
            created = (
                revision.created_at.replace("T", " ").replace("Z", "")
                if revision.created_at
                else ""
            )
            # "Keep" is why a revision survives pruning; without it a user cannot
            # tell which of their revisions the retention cap will drop next.
            keep = []
            if revision.label:
                keep.append("labeled")
            if revision.pinned:
                keep.append("test run")
            table.add_row(
                f"r{escape(str(revision.revision))}",
                "[bold green]←[/bold green]" if revision.published else "",
                escape(str(created)),
                escape(str(revision.created_by or "")),
                escape(str(revision.label or "")),
                escape(str(revision.notes or "")),
                escape(str(", ".join(keep))),
            )

        console.print(table)
        download = hints.command(
            "config-download",
            "--config-profile",
            result.profile,
            "--config-revision <n>",
            stack_name=stack_name,
            region=region,
        )
        console.print(f"\n[dim]Download one: {download}[/dim]", soft_wrap=True)

    except Exception as e:
        logger.error(f"Error listing config revisions: {e}", exc_info=True)
        console.print(f"[red]✗ Failed to list revisions: {escape(str(e))}[/red]")
        sys.exit(1)


def _profile_is_managed(client, profile: str) -> bool:
    """
    Whether `profile` is stack-managed, best effort.

    Only consulted on the interactive path, so the extra listing costs nothing in
    scripts. A failure here must never block a delete — the answer is advisory.
    """
    try:
        return any(
            v.version_name == profile and v.managed
            for v in client.config.list().versions
        )
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Could not determine whether {profile} is managed: {e}")
        return False


@cli.command(name="config-delete")
@click.option(
    "--stack-name",
    required=True,
    help="CloudFormation stack name",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    required=True,
    help="Configuration profile to delete; --config-version is the former name and still works",
)
@click.option(
    "--force",
    is_flag=True,
    help="Skip confirmation prompt",
)
@click.option("--region", help="AWS region (optional)")
def config_delete(
    stack_name: str,
    config_version: str,
    force: bool,
    region: str = None,
):
    """
    Delete a configuration profile from a deployed IDP stack

    Removes the specified configuration profile, and its revision history, from
    the stack. Cannot delete the 'default' profile or the currently active one.

    Cannot delete a profile that a configuration prefix mapping or an attribute
    mapping names, enabled or disabled: delete or repoint the mapping first. A
    profile whose mappings cannot be read is refused too. The refusal is the Web
    UI's, and nothing is deleted when it applies.

    A Bedrock Data Automation or Textract Insights project the profile links is
    deleted with it, as the Web UI deletes it: only when this deployment created
    it for the profile and no other profile links it. Its blueprints go with it
    when this stack created them and no other project uses them.

    Unlike the Web UI, this can delete a **stack-managed** profile. That is
    deliberate: an extension that installed profiles and was then uninstalled can
    leave managed profiles behind, and the UI refuses them because normally the
    owning stack would recreate them. You are warned before confirming.

    Examples:
      # Delete a profile with confirmation
      idp-cli config-delete --stack-name my-stack --config-profile old-profile

      # Delete without confirmation prompt
      idp-cli config-delete --stack-name my-stack --config-profile old-profile --force
    """
    try:
        from idp_sdk import IDPClient

        console.print(
            f"[bold blue]Deleting config profile from stack: {escape(str(stack_name))}[/bold blue]"
        )
        console.print(f"Profile: {escape(str(config_version))}")

        client = IDPClient(stack_name=stack_name, region=region)

        # Confirmation prompt
        if not force:
            # A stack-managed profile is the interesting case: the Web UI refuses to
            # delete one, so anyone here is probably cleaning up after an extension
            # that installed profiles and left them behind. Say which it is rather
            # than deleting a built-in preset the next stack update would restore.
            if _profile_is_managed(client, config_version):
                console.print(
                    f"[yellow]⚠ '{escape(str(config_version))}' is a stack-managed profile.[/yellow] "
                    "If its owning stack (an extension, or this stack's built-in "
                    "presets) is still installed, it will be recreated on the next "
                    "update. Deleting is the right move only when that stack is gone."
                )
            if not click.confirm(
                f"Are you sure you want to delete configuration profile '{config_version}'?"
            ):
                console.print("[yellow]Deletion cancelled[/yellow]")
                return

        result = client.config.delete(config_version=config_version)

        if not result.success:
            console.print(
                f"[red]✗ Failed to delete configuration profile '{escape(str(config_version))}': {escape(str(result.error))}[/red]"
            )
            sys.exit(1)

        console.print(
            f"[green]✓ Successfully deleted configuration profile: {escape(str(config_version))}[/green]"
        )
        # What happened to the profile's Blueprint mode project and its
        # blueprints, worded as the web UI reports it.
        message = getattr(result, "message", None)
        if isinstance(message, str) and message:
            if "Warning" in message:
                console.print(f"[yellow]{escape(message)}[/yellow]")
            else:
                console.print(f"[green]{escape(message)}[/green]")

    except Exception as e:
        logger.error(f"Error deleting config profile: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="config-sync-blueprints")
@click.option(
    "--stack-name",
    required=True,
    help="CloudFormation stack name",
)
@click.option(
    "--direction",
    type=click.Choice(
        ["bidirectional", "bda-to-idp", "idp-to-bda", "cleanup-orphaned"]
    ),
    default="bidirectional",
    help=(
        "Sync direction (default: bidirectional). 'cleanup-orphaned' is not a sync: "
        "it deletes every blueprint this stack owns that the profile's classes do "
        "not account for and no other project uses"
    ),
)
@click.option(
    "--mode",
    type=click.Choice(["replace", "merge"]),
    default="replace",
    help="Sync mode: 'replace' (full alignment) or 'merge' (additive, don't delete) (default: replace)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Configuration profile to sync (default: active profile); --config-version is the former name and still works",
)
@click.option(
    "--force",
    is_flag=True,
    help=(
        "Skip the confirmation prompt. Only --direction cleanup-orphaned prompts, "
        "because only it deletes blueprints outside a sync"
    ),
)
@click.option("--region", help="AWS region (optional)")
def config_sync_blueprints(
    stack_name: str,
    direction: str,
    mode: str,
    config_version: Optional[str],
    force: bool,
    region: Optional[str],
):
    """
    Synchronize IDP document classes with the profile's blueprints

    Performs bidirectional or one-way synchronization between the IDP
    configuration's document classes and the blueprints of its Blueprint mode
    project, on the service the profile's blueprint_service selects: Amazon
    Bedrock Data Automation (default) or Amazon Textract Insights. A profile
    with no linked project, or linked to a project on the other service, gets a
    new project on the selected service. config-sync-bda is this command's
    former name and still works.

    Sync directions ("bda" names the blueprint service, whichever it is):
      bidirectional:    Full two-way sync (default)
      bda-to-idp:       Import the project's blueprints into IDP config
      idp-to-bda:       Push IDP classes to the project's blueprints
      cleanup-orphaned: Delete orphaned blueprints (see below)

    Sync modes:
      replace: Target is aligned to match source exactly (default)
      merge:   Source items are added without removing existing items

    \b
    Orphaned-blueprint cleanup:
      A replace-mode sync removes a blueprint from the BDA project before deleting
      it, so a delete that fails leaves one that no project-scoped read can see,
      that still counts against the account's blueprint limit. The sync records
      those, and --direction cleanup-orphaned is the only thing that removes them.
      It is DESTRUCTIVE: it deletes every blueprint this stack owns (its project
      associates it, or a sync recorded it) that the named profile's classes do not
      account for, not just the ones a sync reported, and keeps any blueprint
      another project in the account uses. So the profile decides what survives --
      naming the wrong one deletes live blueprints. It prompts for confirmation
      unless --force is given, and --mode is not read.

    Examples:

      # Bidirectional sync (default)
      idp-cli config-sync-blueprints --stack-name my-stack

      # Import BDA blueprints to IDP
      idp-cli config-sync-blueprints --stack-name my-stack --direction bda-to-idp

      # Push IDP to BDA (merge mode)
      idp-cli config-sync-blueprints --stack-name my-stack --direction idp-to-bda --mode merge

      # Sync specific config profile
      idp-cli config-sync-blueprints --stack-name my-stack --config-profile v2

      # Delete blueprints a previous sync left orphaned
      idp-cli config-sync-blueprints --stack-name my-stack --direction cleanup-orphaned \\
          --config-profile v2
    """
    try:
        from idp_sdk import IDPClient

        # Normalize direction for SDK (CLI uses dashes, SDK uses underscores)
        sdk_direction = direction.replace("-", "_")
        is_cleanup = sdk_direction == "cleanup_orphaned"

        if is_cleanup:
            console.print(
                f"[bold blue]Orphaned blueprint cleanup for stack: "
                f"{escape(str(stack_name))}[/bold blue]"
            )
            console.print(
                "[bold red]⚠️  This deletes every blueprint this stack owns that "
                "the configuration profile below does not account for and no other "
                "project uses.[/bold red]"
            )
            console.print(
                f"Profile deciding what survives: "
                f"{escape(str(config_version or 'the active profile'))}"
            )
            console.print("[bold red]This action cannot be undone.[/bold red]")
            console.print()
            if not force:
                try:
                    confirmed = click.confirm(
                        "Delete the orphaned blueprints?", default=False
                    )
                except click.Abort:
                    # No terminal to prompt on -- a CI runner, or stdin closed.
                    # `click.confirm` raises `Abort`, which carries no message, so the
                    # command's generic handler printed a bare "✗ Error: " and logged a
                    # traceback. Nothing was deleted, which is right; what was missing
                    # was saying how to proceed.
                    console.print(
                        "[yellow]Cleanup cancelled: there is no terminal to confirm "
                        "on. Pass --force to run it without a prompt.[/yellow]"
                    )
                    sys.exit(1)
                if not confirmed:
                    console.print("[yellow]Cleanup cancelled[/yellow]")
                    sys.exit(1)
        else:
            console.print(
                f"[bold blue]Blueprint sync for stack: {escape(str(stack_name))}[/bold blue]"
            )
            console.print(f"Direction: {escape(str(direction))}")
            console.print(f"Mode: {escape(str(mode))}")
            if config_version:
                console.print(f"Config profile: {escape(str(config_version))}")
            console.print()

        client = IDPClient(stack_name=stack_name, region=region)

        status_message = (
            "[cyan]Deleting orphaned blueprints...[/cyan]"
            if is_cleanup
            else "[cyan]Synchronizing with BDA...[/cyan]"
        )
        with console.status(status_message):
            result = client.config.sync_blueprints(
                direction=sdk_direction,
                mode=mode,
                config_version=config_version,
            )

        if is_cleanup:
            if result.refused:
                # Refused before it read anything: no count means "none found".
                console.print(
                    "[red]✗ Orphaned blueprint cleanup did not run; nothing was "
                    "deleted[/red]"
                )
                console.print(f"  [red]Error: {escape(str(result.error))}[/red]")
                sys.exit(1)
            deleted = result.cleanup_deleted_count or 0
            failed = result.cleanup_failed_count or 0
            if result.success:
                console.print(
                    f"[green]✓ Orphaned blueprint cleanup completed: "
                    f"{escape(str(deleted))} deleted[/green]"
                )
            else:
                console.print(
                    "[yellow]⚠ Orphaned blueprint cleanup did not complete[/yellow]"
                )
                console.print(f"  Blueprints deleted: {escape(str(deleted))}")
                console.print(f"  Blueprints failed:  {escape(str(failed))}")
                if result.error:
                    console.print(f"  [red]Error: {escape(str(result.error))}[/red]")
                _print_orphaned_blueprints(
                    result.orphaned_blueprint_arns,
                    stack_name,
                    region,
                    config_version,
                )
                sys.exit(1)
            return

        if result.success:
            console.print("[green]✓ Blueprint sync completed successfully[/green]")
            console.print(f"  Classes synced: {escape(str(result.classes_synced))}")
            if result.processed_classes:
                for cls_name in result.processed_classes:
                    if cls_name not in result.unsent_classes:
                        console.print(f"    • {escape(str(cls_name))}")
            _print_unsent_classes(result.unsent_classes)
            _print_orphaned_blueprints(
                result.orphaned_blueprint_arns, stack_name, region, config_version
            )
        elif result.refused:
            # Refused before anything was read or written (a profile that does not
            # exist, or none): nothing ran, so there are no counts to report, and
            # "completed with issues" over two zeros read as a sync that had run. A
            # sync that failed after it started keeps the branch below: it may have
            # deleted blueprints by then, so "nothing was changed" would be wrong.
            console.print(
                "[red]✗ Blueprint sync did not run; nothing was changed[/red]"
            )
            console.print(f"  [red]Error: {escape(str(result.error))}[/red]")
            sys.exit(1)
        else:
            console.print("[yellow]⚠ Blueprint sync completed with issues[/yellow]")
            console.print(f"  Classes synced: {escape(str(result.classes_synced))}")
            console.print(f"  Classes failed: {escape(str(result.classes_failed))}")
            if result.error:
                console.print(f"  [red]Error: {escape(str(result.error))}[/red]")
            _print_unsent_classes(result.unsent_classes)
            _print_orphaned_blueprints(
                result.orphaned_blueprint_arns, stack_name, region, config_version
            )
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error syncing BDA: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


#: ``config-sync-blueprints`` under its name from before Blueprint mode served two
#: services. The same options and behaviour; listed in the help as deprecated.
cli.add_command(
    click.Command(
        name="config-sync-bda",
        params=config_sync_blueprints.params,
        callback=config_sync_blueprints.callback,
        help="DEPRECATED: use 'config-sync-blueprints', which this runs.",
        short_help="DEPRECATED: use 'config-sync-blueprints'",
    )
)


@cli.command(name="discover")
@click.option(
    "--stack-name",
    help="CloudFormation stack name (optional — if omitted, runs in local mode without saving to config)",
)
@click.option(
    "--document",
    "-d",
    required=True,
    multiple=True,
    type=click.Path(exists=True),
    help="Path to document file(s). Specify multiple times for batch: -d doc1.pdf -d doc2.pdf",
)
@click.option(
    "--ground-truth",
    "-g",
    multiple=True,
    type=click.Path(exists=True),
    help="Path to JSON ground truth file(s). Auto-matched to documents by filename stem",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Configuration profile to save the discovered schema to (default: active profile); --config-version is the former name and still works",
)
@click.option("--region", help="AWS region (optional)")
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    help="Output path: file (single doc or JSON array for batch) or directory (one file per schema)",
)
@click.option(
    "--class-hint",
    help="Hint for the document class name (e.g., 'W2 Form'). The LLM will use this as $id.",
)
@click.option(
    "--page-range",
    multiple=True,
    help="Page range to discover (e.g., '1-3'). Repeatable for multi-section. Requires PDF document.",
)
@click.option(
    "--page-label",
    multiple=True,
    help=(
        "Label for corresponding --page-range (e.g., 'W2 Form'). Used as class name "
        "hint per range. Optional per range, but a label with no range is refused."
    ),
)
@click.option(
    "--auto-detect",
    is_flag=True,
    help=(
        "Auto-detect document section boundaries using AI, then discover each "
        "section. Cannot be combined with --page-range, --page-label, -g or "
        "--class-hint, none of which this mode applies."
    ),
)
@click.option(
    "--detect-only",
    is_flag=True,
    help=(
        "Only detect section boundaries. Requires --auto-detect, and is refused "
        "without it. Prints boundaries without running discovery."
    ),
)
@click.option(
    "--model-id",
    default=None,
    help=(
        "Override the Bedrock model ID used for discovery "
        "(e.g., 'us.anthropic.claude-opus-4-6-v1'). When omitted, the "
        "discovery model from the stack config (stack mode) or system "
        "defaults (local mode) is used."
    ),
)
def discover(
    stack_name: str,
    document: tuple,
    ground_truth: tuple,
    config_version: Optional[str],
    region: Optional[str],
    output: Optional[str],
    class_hint: Optional[str],
    page_range: tuple,
    page_label: tuple,
    auto_detect: bool,
    detect_only: bool,
    model_id: Optional[str],
):
    """
    Discover document class schema from sample document(s)

    Analyzes document(s) using Amazon Bedrock to automatically generate
    JSON Schema definitions for document classes.

    Ground truth files (-g) are auto-matched to documents (-d) by filename
    stem: invoice.pdf matches invoice.json. Unmatched documents run without
    ground truth.

    Special case: when exactly one document and one ground truth file are
    provided, they are paired by position regardless of filename stem. This
    supports the common case where ground truth files have generic names
    (e.g., baseline/<doc>/sections/1/result.json).

    If any -g files are provided in batch mode (multiple -d or multiple -g)
    and cannot be matched to a document by stem, discover exits non-zero
    with an error rather than silently falling back to no-GT discovery.
    ([#310](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/310))

    For --output (-o) in batch mode: if path is a directory, writes one
    JSON file per schema; if path is a file, writes all schemas as a
    JSON array.

    Option combinations that cannot be honoured are refused before any Bedrock
    call rather than resolved silently, since discovery is paid and its output is
    written to disk and consumed as configuration:

    \b
      --auto-detect with -g or --class-hint : this mode applies neither
      --auto-detect with --page-range       : both decide where the sections are
      --detect-only without --auto-detect   : otherwise a full discovery ran
      more --page-label than --page-range   : the extra labels had no range

    Examples:

      # Single document
      idp-cli discover -d ./invoice.pdf

      # With ground truth (matched by filename stem)
      idp-cli discover -d ./invoice.pdf -g ./invoice.json

      # With class name hint
      idp-cli discover -d ./form.pdf --class-hint "W2 Tax Form"

      # Multi-section: discover specific page ranges
      idp-cli discover -d ./lending_package.pdf \\
          --page-range "1-2" --page-label "Cover Letter" \\
          --page-range "3-5" --page-label "W2 Form" \\
          -o ./schemas/

      # Auto-detect sections then discover each
      idp-cli discover -d ./lending_package.pdf --auto-detect -o ./schemas/

      # Only detect section boundaries (no discovery)
      idp-cli discover -d ./lending_package.pdf --auto-detect --detect-only

      # Stack mode (saves to config)
      idp-cli discover --stack-name my-stack -d ./invoice.pdf --config-profile v2

      # Override the discovery model (e.g. use Claude Opus instead of the default)
      idp-cli discover -d ./invoice.pdf -g ./invoice.json \\
          --model-id us.anthropic.claude-opus-4-6-v1
    """
    import json
    from pathlib import Path

    # Contradictory or unusable option combinations are refused here, ahead of the
    # `try` block and therefore ahead of `IDPClient(...)`, so a refusal costs no
    # client construction and no Bedrock call. Each of these was previously accepted
    # and then ignored, and discovery is paid work whose output is written to disk and
    # consumed as configuration — so the wrong answer is not a degraded one, and a
    # warning the user reads after the charge is not a remedy.

    # `--auto-detect` cannot apply `-g` or `--class-hint`. The SDK's auto-detect arm
    # calls `_run_auto_detect_and_discover(doc, config_version, stack_name, model_id)`
    # and forwards neither, so there is nowhere for either to be applied — a wiring
    # fix is not available here. `--class-hint` is additionally a contradiction in
    # this mode: auto-detect infers one class per detected section, so a single class
    # name does not describe what the command produces.
    if auto_detect:
        _unusable = []
        if ground_truth:
            _unusable.append("--ground-truth/-g")
        # `is not None` rather than truthiness: `--class-hint ""` is an option the user
        # typed, and dropping it because it is empty is the same accepted-then-ignored
        # shape in miniature. An absent option is `None`.
        if class_hint is not None:
            _unusable.append("--class-hint")
        if _unusable:
            console.print(
                f"[red]✗ Error: --auto-detect cannot apply {escape(str(' or '.join(_unusable)))}."
                "[/red]"
            )
            console.print(
                "  Auto-detect infers one class per detected section and applies "
                "neither, so the run would cost the same and disregard them."
            )
            console.print(
                "[yellow]Drop --auto-detect to discover the whole document, where "
                "both apply:[/yellow]"
            )
            # Every document and every ground truth, not just the first: the
            # non-auto-detect form the hint suggests accepts all of them, and a hint
            # that quietly narrows the user's work to one file is its own small
            # version of this issue.
            _rerun_args: List[str] = []
            if config_version:
                _rerun_args += ["--config-profile", config_version]
            for _doc_path in document:
                _rerun_args += ["-d", _doc_path]
            for _gt_path in ground_truth:
                _rerun_args += ["-g", _gt_path]
            if class_hint is not None:
                _rerun_args.append(f'--class-hint "{class_hint}"')
            _rerun = hints.command(
                "discover", *_rerun_args, stack_name=stack_name, region=region
            )
            console.print(f"   [cyan]{_rerun}[/cyan]", soft_wrap=True)
            console.print(
                "[yellow]Or name each section yourself with --page-range and "
                "--page-label, whose labels are the per-section class names.[/yellow]"
            )
            sys.exit(1)

    # `--detect-only` is only consulted inside the auto-detect arm, so on its own it
    # fell through to standard discovery and ran a full schema inference — a *more*
    # expensive operation than the boundary detection that was asked for, and the
    # opposite of what the flag is for. That is why this refuses rather than warns.
    # The option's own help already says "use with --auto-detect"; this enforces the
    # dependency it documents instead of leaving it to be discovered from a bill.
    if detect_only and not auto_detect:
        console.print("[red]✗ Error: --detect-only requires --auto-detect.[/red]")
        console.print(
            "  On its own it was disregarded and a full schema discovery ran instead, "
            "which costs more than the boundary detection you asked for."
        )
        console.print("[yellow]Detect boundaries only:[/yellow]")
        detect_only_command = hints.command(
            "discover",
            *(("--config-profile", config_version) if config_version else ()),
            "-d",
            document[0],
            "--auto-detect",
            "--detect-only",
            stack_name=stack_name,
            region=region,
        )
        console.print(f"   [cyan]{detect_only_command}[/cyan]", soft_wrap=True)
        sys.exit(1)

    # `--auto-detect` and `--page-range` are two alternative answers to one question —
    # where the sections are. The auto-detect arm returned before the page-range arm
    # was reached, so hand-pinned ranges were discarded and the user paid for
    # AI-chosen boundaries while the header said "Auto-Detect Sections" and mentioned
    # nothing. This is the case a warning serves worst: the command has no basis on
    # which to pick one of the two, so resolving the contradiction by source order is
    # a guess, and refusing is what `--auto-detect` and `--page-range` already each do
    # when given more than one document.
    if auto_detect and page_range:
        console.print(
            "[red]✗ Error: --auto-detect and --page-range both decide where the "
            "sections are; give one.[/red]"
        )
        console.print(
            f"  {len(page_range)} page range(s) were given and would have been "
            "disregarded in favour of AI-detected boundaries."
        )
        console.print(
            "[yellow]Drop --page-range to let the model find the boundaries, or drop "
            "--auto-detect to use the ranges you pinned.[/yellow]"
        )
        sys.exit(1)

    # A `--page-label` with no `--page-range` to pair with was dropped by the
    # index pairing below, so that section lost its class-name hint and took a
    # model-chosen `$id` — which then becomes the schema's filename on disk. Both
    # options are repeated and order-dependent, so the usual cause is a missing range
    # rather than a deliberate extra label, and the run is paid.
    #
    # The rule is the comparison, not a list of shapes: *fewer* labels than ranges
    # stays legitimate, because a label is optional per range, and a label given with
    # no ranges at all (`--page-label X` on its own) is covered by the same comparison
    # rather than needing a case of its own.
    if len(page_label) > len(page_range):
        console.print(
            f"[red]✗ Error: {len(page_label)} --page-label(s) were given for "
            f"{len(page_range)} --page-range(s).[/red]"
        )
        console.print("  Labels pair with ranges in order, so these have no range:")
        for _orphan in page_label[len(page_range) :]:
            # An empty or whitespace label would otherwise render as a bare bullet,
            # which names nothing and is the hardest case to spot on a command line.
            console.print(
                f"    - {escape(_orphan)}" if _orphan.strip() else "    - (empty label)"
            )
        if auto_detect:
            # "Add the missing --page-range" is the wrong remedy here: the next guard
            # up refuses --auto-detect together with --page-range, so following it
            # would land the user on a second refusal.
            console.print(
                "[yellow]--auto-detect names each section itself, so drop the "
                "label.[/yellow]"
            )
        else:
            console.print(
                "[yellow]Add the missing --page-range, or drop the extra label. A "
                "range may be given without a label; a label may not be given "
                "without a range.[/yellow]"
            )
        sys.exit(1)

    try:
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        # --- Auto-detect mode ---
        if auto_detect:
            if len(document) > 1:
                console.print(
                    "[red]✗ Error: --auto-detect works with a single document only[/red]"
                )
                sys.exit(1)

            doc_path = document[0]
            console.print("[bold blue]IDP Discovery — Auto-Detect Sections[/bold blue]")
            if stack_name:
                console.print(f"Stack: {escape(str(stack_name))}")
            console.print(f"Document: {escape(str(doc_path))}")
            if model_id:
                console.print(f"Model ID override: {escape(str(model_id))}")
            console.print()

            if detect_only:
                # Only detect boundaries, don't run discovery
                with console.status(
                    "[cyan]Detecting section boundaries with AI...[/cyan]"
                ):
                    detect_result = client.discovery.auto_detect_sections(
                        document_path=doc_path,
                        model_id=model_id,
                    )

                if detect_result.status != "SUCCESS":
                    console.print(
                        f"[red]✗ Auto-detect failed: {escape(str(detect_result.error))}[/red]"
                    )
                    sys.exit(1)

                console.print(
                    f"[green]✓ Detected {len(detect_result.sections)} section(s):[/green]"
                )
                console.print()
                for s in detect_result.sections:
                    label = s.type or "Unknown"
                    console.print(
                        f"  Pages {escape(str(s.start))}-{escape(str(s.end))}: [cyan]{escape(str(label))}[/cyan]"
                    )

                # Print as JSON if output specified
                if output:
                    sections_json = [
                        {"start": s.start, "end": s.end, "type": s.type}
                        for s in detect_result.sections
                    ]
                    with open(output, "w", encoding="utf-8") as f:
                        f.write(json.dumps(sections_json, indent=2))
                    console.print()
                    console.print(
                        f"[green]✓ Section boundaries written to: {escape(str(output))}[/green]"
                    )
                return

            # Auto-detect + discover each section
            console.print("[bold]Step 1: Detecting section boundaries...[/bold]")
            with console.status("[cyan]Detecting section boundaries with AI...[/cyan]"):
                batch_result = client.discovery.run(
                    document_path=doc_path,
                    config_version=config_version,
                    auto_detect=True,
                    model_id=model_id,
                )

            # batch_result is DiscoveryBatchResult
            all_schemas = []
            for r in batch_result.results:
                doc_class = r.document_class or "Unknown"
                range_info = f" (pages {r.page_range})" if r.page_range else ""
                if r.status == "SUCCESS":
                    console.print(
                        f"  [green]✓ {escape(str(doc_class))}{escape(str(range_info))}[/green]"
                    )
                    if r.json_schema:
                        all_schemas.append(r.json_schema)
                else:
                    console.print(
                        f"  [red]✗ Failed{escape(str(range_info))}: {escape(str(r.error))}[/red]"
                    )

            console.print()
            console.print(
                f"[bold]Summary:[/bold] {escape(str(batch_result.succeeded))}/{escape(str(batch_result.total))} succeeded"
            )

            # Write output
            _write_discover_output(output, all_schemas, console)

            if stack_name and config_version and batch_result.succeeded > 0:
                console.print(
                    f"[green]✓ Schema(s) saved to configuration"
                    f" (version: {escape(str(config_version))})[/green]"
                )

            if batch_result.failed > 0:
                sys.exit(1)
            return

        # --- Multi-section page range mode ---
        if page_range:
            if len(document) > 1:
                console.print(
                    "[red]✗ Error: --page-range works with a single document only[/red]"
                )
                sys.exit(1)

            doc_path = document[0]
            console.print("[bold blue]IDP Discovery — Multi-Section[/bold blue]")
            if stack_name:
                console.print(f"Stack: {escape(str(stack_name))}")
            console.print(f"Document: {escape(str(doc_path))}")
            console.print(f"Page ranges: {len(page_range)}")
            if model_id:
                console.print(f"Model ID override: {escape(str(model_id))}")
            console.print()

            # Build page_ranges list
            page_ranges_list = []
            for idx, pr in enumerate(page_range):
                label = page_label[idx] if idx < len(page_label) else None
                # Parse "start-end" format
                parts = pr.strip().split("-")
                start = int(parts[0])
                end = int(parts[1]) if len(parts) > 1 else start
                page_ranges_list.append({"start": start, "end": end, "label": label})
                label_str = f" → {label}" if label else ""
                console.print(
                    f"  Range {idx + 1}: pages {escape(str(start))}-{escape(str(end))}{escape(str(label_str))}"
                )

            console.print()

            with console.status(
                "[cyan]Analyzing sections with Amazon Bedrock...[/cyan]"
            ):
                batch_result = client.discovery.run_multi_section(
                    document_path=doc_path,
                    page_ranges=page_ranges_list,
                    config_version=config_version,
                    model_id=model_id,
                )

            all_schemas = []
            for r in batch_result.results:
                doc_class = r.document_class or "Unknown"
                range_info = f" (pages {r.page_range})" if r.page_range else ""
                if r.status == "SUCCESS":
                    console.print(
                        f"  [green]✓ {escape(str(doc_class))}{escape(str(range_info))}[/green]"
                    )
                    if r.json_schema:
                        all_schemas.append(r.json_schema)
                else:
                    console.print(
                        f"  [red]✗ Failed{escape(str(range_info))}: {escape(str(r.error))}[/red]"
                    )

            console.print()
            console.print(
                f"[bold]Summary:[/bold] {escape(str(batch_result.succeeded))}/{escape(str(batch_result.total))} succeeded"
            )

            _write_discover_output(output, all_schemas, console)

            if stack_name and config_version and batch_result.succeeded > 0:
                console.print(
                    f"[green]✓ Schema(s) saved to configuration"
                    f" (version: {escape(str(config_version))})[/green]"
                )

            if batch_result.failed > 0:
                sys.exit(1)
            return

        # --- Standard discovery mode (original logic) ---
        # Special case: exactly one document + one ground truth → pair by
        # position regardless of filename stem. This supports the common case
        # where GT files have generic names (e.g. baseline/<doc>/sections/1/result.json).
        # See issue #310.
        if len(document) == 1 and len(ground_truth) == 1:
            doc_gt_pairs = [(document[0], ground_truth[0])]
        else:
            # Build ground truth map: filename stem → gt path.
            # Detect duplicate stems up front — silently overwriting them
            # would hide user errors (e.g. two baseline/.../result.json files).
            gt_map: dict = {}
            duplicate_stems: dict = {}
            for gt_path in ground_truth:
                stem = Path(gt_path).stem
                if stem in gt_map:
                    duplicate_stems.setdefault(stem, [gt_map[stem]]).append(gt_path)
                else:
                    gt_map[stem] = gt_path

            if duplicate_stems:
                console.print(
                    "[red]✗ Error: multiple ground truth files share the same filename stem. "
                    "Discover cannot determine which document each belongs to.[/red]"
                )
                for stem, paths in duplicate_stems.items():
                    console.print(f"  stem '{escape(str(stem))}':")
                    for p in paths:
                        console.print(f"    - {escape(str(p))}")
                console.print(
                    "[yellow]Hint: rename ground truth files to uniquely match each document's "
                    "filename stem, or run discover separately for each document.[/yellow]"
                )
                sys.exit(1)

            # Match ground truth to documents by filename stem
            doc_gt_pairs = []
            for doc_path in document:
                doc_stem = Path(doc_path).stem
                matched_gt = gt_map.pop(doc_stem, None)
                doc_gt_pairs.append((doc_path, matched_gt))

            # Unmatched ground truth files are a fatal error when -g was
            # explicitly provided. Previously this was a yellow warning that
            # silently fell back to without-GT discovery — which violated the
            # user's explicit request and produced subtly worse results that
            # were hard to diagnose. See issue #310.
            if gt_map:
                console.print(
                    "[red]✗ Error: ground truth file(s) could not be matched to "
                    "any document by filename stem:[/red]"
                )
                for gt_stem, gt_path in gt_map.items():
                    console.print(
                        f"    - {escape(str(gt_path))} (stem: '{escape(str(gt_stem))}')"
                    )
                doc_stems = sorted({Path(p).stem for p in document})
                console.print(f"  Document stems available: {escape(str(doc_stems))}")
                console.print(
                    "[yellow]Hint: for a single document + single ground truth, "
                    "filenames don't need to match (they will be paired by position). "
                    "For batch mode, rename each ground truth file to match its "
                    "corresponding document's stem.[/yellow]"
                )
                sys.exit(1)

        # Header
        is_batch = len(document) > 1
        if is_batch:
            console.print("[bold blue]IDP Discovery (batch)[/bold blue]")
        else:
            console.print("[bold blue]IDP Discovery[/bold blue]")
        if stack_name:
            console.print(f"Stack: {escape(str(stack_name))}")
        console.print(f"Documents: {len(document)}")
        gt_matched = sum(1 for _, gt in doc_gt_pairs if gt)
        if gt_matched:
            console.print(
                f"Ground truth matched: {escape(str(gt_matched))}/{len(document)}"
            )
        if class_hint:
            console.print(f"Class hint: {escape(str(class_hint))}")
        if config_version:
            console.print(f"Config profile: {escape(str(config_version))}")
        if model_id:
            console.print(f"Model ID override: {escape(str(model_id))}")
        console.print()

        # Process documents
        succeeded = 0
        failed = 0
        all_schemas = []

        for i, (doc_path, matched_gt) in enumerate(doc_gt_pairs, 1):
            if is_batch:
                gt_info = f" (with GT: {Path(matched_gt).name})" if matched_gt else ""
                console.print(
                    f"[bold cyan]Processing {escape(str(i))}/{len(document)}: "
                    f"{escape(str(doc_path))}[dim]{escape(gt_info)}[/dim][/bold cyan]"
                )
            else:
                console.print(f"Document: {escape(str(doc_path))}")
                if matched_gt:
                    console.print(f"Ground Truth: {escape(str(matched_gt))}")
                console.print()

            with console.status("[cyan]Analyzing with Amazon Bedrock...[/cyan]"):
                result = client.discovery.run(
                    document_path=doc_path,
                    ground_truth_path=matched_gt,
                    config_version=config_version,
                    class_name_hint=class_hint,
                    model_id=model_id,
                )

            if result.status == "SUCCESS":
                doc_class = result.document_class or "Unknown"
                if is_batch:
                    console.print(
                        f"  [green]✓ Discovered class: {escape(str(doc_class))}[/green]"
                    )
                else:
                    console.print("[green]✓ Discovery completed successfully[/green]")
                    console.print()
                    if result.document_class:
                        console.print(
                            f"[bold]Document Class:[/bold] {escape(str(result.document_class))}"
                        )
                    if result.json_schema:
                        properties = result.json_schema.get("properties", {})
                        console.print(
                            f"[bold]Properties:[/bold] {len(properties)} top-level fields"
                        )
                        console.print()
                        console.print("[bold]Generated JSON Schema:[/bold]")
                        emit_json(result.json_schema)
                        console.print()

                if result.json_schema:
                    all_schemas.append(result.json_schema)
                succeeded += 1
            else:
                if is_batch:
                    console.print(f"  [red]✗ Failed: {escape(str(result.error))}[/red]")
                else:
                    console.print("[red]✗ Discovery failed[/red]")
                    if result.error:
                        console.print(f"[red]Error: {escape(str(result.error))}[/red]")
                failed += 1

            if is_batch:
                console.print()

        # Write/print output
        _write_discover_output(output, all_schemas, console, is_batch)

        # Summary
        if is_batch:
            console.print("[bold]Summary:[/bold]")
            console.print(
                f"  Total: {len(document)}, Succeeded: {escape(str(succeeded))}, Failed: {escape(str(failed))}"
            )
            console.print("[green]✓ Batch discovery complete[/green]")

        if stack_name and config_version and succeeded > 0:
            console.print(
                f"[green]✓ Schema(s) saved to configuration"
                f" (version: {escape(str(config_version))})[/green]"
            )

        if failed > 0:
            sys.exit(1)

    except FileNotFoundError as e:
        console.print(f"[red]✗ File not found: {escape(str(e))}[/red]")
        sys.exit(1)
    except Exception as e:
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _schema_output_filename(class_name: str) -> str:
    """Reduce a discovered class id to a filename, dropping anything path-like.

    `class_name` is the schema's `$id` (or `x-aws-idp-document-type`), which a
    model generated from the content of the document being analysed. It is a
    label, not a path, and it is not trusted as one: a value holding `/` or `..`
    would name a file outside the directory `-o` asked for, and an absolute one
    would replace that directory altogether.

    The reduction goes through `sanitize_class_name`, which is this repository's
    canonical rule for a class id — `[a-zA-Z0-9_-]`, a set admitting no path
    separator, no `..` and no drive letter — rather than through a second rule
    written here that could drift from it.

    A class id with nothing usable in it falls back to `unknown`, the same name a
    schema carrying no id at all is given, so the schema is still written
    somewhere the operator can find rather than silently dropped.
    """
    from idp_common.config.class_names import sanitize_class_name

    return sanitize_class_name(class_name) or "unknown"


def _schema_output_path(output_path: Path, class_name: str) -> Path:
    """Decide where `class_name`'s schema is written, refusing to leave `-o`.

    The containment check is kept *after* the sanitising rather than instead of
    it. Sanitising decides what the name should be; this decides whether the
    result is the directory the operator asked for, which is the half that cannot
    be defeated by a spelling nobody anticipated. Reaching the refusal means the
    sanitising stopped holding, so it raises rather than quietly relocating the
    file: the command reports the error and exits non-zero.

    What is resolved is the **directory being written into**, not the file. A
    symlink the operator put at the target filename inside their own output
    directory — schemas linked into a configuration repository is the ordinary
    reason — is followed, exactly as it was before this check existed. Resolving
    the file instead would refuse that write for a class id as ordinary as
    `Invoice`, and would abandon the rest of the batch to do it. Every escaping
    class id is still refused: a separator or a `..` moves the *directory*, and an
    absolute id replaces it.
    """
    root = output_path.resolve()
    file_path = output_path / f"{_schema_output_filename(class_name)}.json"
    if file_path.parent.resolve() != root:
        raise ValueError(
            f"Refusing to write a discovered schema outside {root}: document "
            f"class id {class_name!r} names the directory {file_path.parent}"
        )
    return file_path


def _write_discover_output(output, all_schemas, console, is_batch=True):
    """Helper to write discovery output to file or stdout."""
    import json

    if not all_schemas:
        return

    if not output and is_batch:
        # No -o specified in batch mode → print schemas to stdout
        console.print()
        console.print("[bold]Discovered schemas:[/bold]")
        if len(all_schemas) == 1:
            emit_json(all_schemas[0])
        else:
            emit_json(all_schemas)
        console.print()
    elif output:
        output_path = Path(output)
        if len(all_schemas) == 1 and not output_path.is_dir():
            # Single schema → write directly to file
            with open(output, "w", encoding="utf-8") as f:
                f.write(json.dumps(all_schemas[0], indent=2))
            console.print(f"[green]✓ Schema written to: {escape(str(output))}[/green]")
        elif output_path.is_dir() or (is_batch and not output_path.suffix):
            # Directory mode → one file per schema
            output_path.mkdir(parents=True, exist_ok=True)
            for schema in all_schemas:
                class_name = (
                    schema.get("$id")
                    or schema.get("x-aws-idp-document-type")
                    or "unknown"
                )
                file_path = _schema_output_path(output_path, class_name)
                if file_path.stem != class_name:
                    console.print(
                        f"[yellow]  ↳ Class id {escape(repr(class_name))} is not a usable class "
                        f"id; written as {escape(str(file_path.name))}[/yellow]"
                    )
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(json.dumps(schema, indent=2))
                console.print(
                    f"[green]✓ Schema written to: {escape(str(file_path))}[/green]"
                )
        else:
            # File mode with multiple schemas → JSON array
            with open(output, "w", encoding="utf-8") as f:
                f.write(json.dumps(all_schemas, indent=2))
            console.print(
                f"[green]✓ {len(all_schemas)} schemas written to: {escape(str(output))}[/green]"
            )


@cli.command(name="discover-multidoc")
@click.option(
    "--dir",
    "document_dir",
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
    help="Directory containing documents to analyze (recursive scan)",
)
@click.option(
    "--document",
    "-d",
    "documents",
    multiple=True,
    type=click.Path(exists=True),
    help="Individual document files (repeatable: -d doc1.pdf -d doc2.png)",
)
@click.option(
    "--embedding-model",
    default=None,
    help="Bedrock embedding model ID (default: us.cohere.embed-v4:0; eu.cohere.embed-v4:0 in EU Regions, global.cohere.embed-v4:0 in Canada)",
)
@click.option(
    "--analysis-model",
    default=None,
    help="Bedrock LLM for cluster analysis (default: us.anthropic.claude-sonnet-4-6; eu.anthropic.claude-sonnet-4-6 in EU Regions)",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    help="Output directory for discovered JSON schemas",
)
@click.option(
    "--stack-name",
    default=None,
    help="CloudFormation stack name (required for --save-to-config)",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    default=None,
    help="Configuration profile to save schemas to; --config-version is the former name and still works",
)
@click.option(
    "--save-to-config",
    is_flag=True,
    default=False,
    help="Save discovered schemas to the stack's configuration",
)
@click.option("--region", default=None, help="AWS region")
def multi_discover(
    document_dir,
    documents,
    embedding_model,
    analysis_model,
    output,
    stack_name,
    config_version,
    save_to_config,
    region,
):
    """Discover document classes from a collection of documents.

    Analyzes a directory of documents using embedding-based clustering and
    agentic analysis to automatically discover document classes and generate
    JSON Schemas.

    Requires: make setup (or: pip install -e 'lib/idp_common_pkg[multi_document_discovery]')

    Note: Requires at least 2 documents per expected class. Clusters with
    fewer than 2 documents are filtered as noise. For discovering schemas
    from individual documents, use 'idp-cli discover' instead.

    \b
    Examples:
      # Discover from a directory of documents
      idp-cli discover-multidoc --dir ./samples/

      # Discover with explicit files
      idp-cli discover-multidoc -d doc1.pdf -d doc2.png -d doc3.jpg

      # Save schemas to output directory
      idp-cli discover-multidoc --dir ./samples/ -o ./schemas/

      # Save to stack configuration
      idp-cli discover-multidoc --dir ./samples/ --save-to-config \\
          --stack-name IDP --config-profile v2
    """
    from rich.console import Console
    from rich.progress import Progress, SpinnerColumn, TextColumn
    from rich.table import Table

    console = Console()

    if not document_dir and not documents:
        console.print(
            "[red]Error: Either --dir or --document/-d must be provided[/red]"
        )
        sys.exit(1)

    if save_to_config and not stack_name:
        console.print(
            "[red]Error: --stack-name is required when using --save-to-config[/red]"
        )
        sys.exit(1)

    if save_to_config and not config_version:
        console.print(
            "[red]Error: --config-profile is required when using --save-to-config[/red]"
        )
        sys.exit(1)

    try:
        from idp_sdk import IDPClient
    except ImportError as exc:
        # Never suggest `pip install idp-sdk`: idp-sdk is first-party (lib/idp_sdk)
        # and the PyPI name is a third-party squat. Point at the local install.
        console.print(
            "[red]Error: idp-sdk is required. Install it from the local checkout "
            "with 'make setup' (or: pip install -e lib/idp_common_pkg -e lib/idp_sdk, "
            "both on one command).[/red]"
        )
        console.print(f"[red]Underlying import error: {escape(str(exc))}[/red]")
        sys.exit(1)

    client = IDPClient(stack_name=stack_name, region=region)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task("Starting multi-document discovery...", total=None)

        def _progress_callback(step: str, data=None):
            data = data or {}
            if step == "documents_found":
                progress.update(
                    task,
                    description=f"Found {escape(str(data.get('count', '?')))} documents",
                )
            elif step == "generating_embeddings":
                progress.update(
                    task,
                    description=(
                        f"Generating embeddings for {escape(str(data.get('total', '?')))} documents..."
                    ),
                )
            elif step == "embedding_progress":
                done = data.get("done", 0)
                total = data.get("total", 0)
                progress.update(
                    task,
                    description=f"Embedding documents... {escape(str(done))}/{escape(str(total))}",
                )
            elif step == "clustering":
                progress.update(
                    task,
                    description=(
                        f"Clustering {escape(str(data.get('num_documents', '?')))} documents..."
                    ),
                )
            elif step == "clustering_complete":
                progress.update(
                    task,
                    description=(
                        f"Found {escape(str(data.get('num_clusters', '?')))} clusters"
                    ),
                )
            elif step == "analyzing_clusters":
                progress.update(
                    task,
                    description=(
                        f"Analyzing {escape(str(data.get('total', '?')))} clusters with AI agent..."
                    ),
                )
            elif step == "cluster_analysis_progress":
                done = data.get("done", 0)
                total = data.get("total", 0)
                cls = data.get("classification", "")
                label = f" → {cls}" if cls else ""
                progress.update(
                    task,
                    description=f"Analyzing clusters... {escape(str(done))}/{escape(str(total))}{escape(str(label))}",
                )
            elif step == "reflecting":
                progress.update(task, description="Generating reflection report...")
            elif step == "saving_to_config":
                progress.update(
                    task,
                    description=(
                        f"Saving to config profile '{escape(str(data.get('version', '?')))}'..."
                    ),
                )
            elif step == "pipeline_complete":
                progress.update(task, description="Pipeline complete ✓")

        result = client.discovery.run_multi_doc(
            document_dir=document_dir,
            document_paths=list(documents) if documents else None,
            embedding_model_id=embedding_model,
            analysis_model_id=analysis_model,
            save_to_config=save_to_config,
            config_version=config_version,
            output_dir=output,
            progress_callback=_progress_callback,
            region=region,
        )

    # Display results
    console.print()

    if result.status == "FAILED":
        console.print(f"[red]✗ Discovery failed: {escape(str(result.error))}[/red]")
        sys.exit(1)

    # Summary table
    table = Table(title="Multi-Document Discovery Results", show_lines=True)
    table.add_column("Cluster", style="cyan", justify="center")
    table.add_column("Classification", style="bold green")
    table.add_column("Documents", style="yellow", justify="center")
    table.add_column("Fields", style="magenta", justify="center")
    table.add_column("Status", justify="center")

    for dc in result.discovered_classes:
        if dc.error:
            table.add_row(
                escape(str(dc.cluster_id)),
                "—",
                escape(str(dc.document_count)),
                "—",
                "[red]✗ Error[/red]",
            )
        else:
            num_fields = (
                len(dc.json_schema.get("properties", {})) if dc.json_schema else 0
            )
            table.add_row(
                escape(str(dc.cluster_id)),
                escape(str(dc.classification or "Unknown")),
                escape(str(dc.document_count)),
                escape(str(num_fields)),
                "[green]✓[/green]",
            )

    console.print(table)
    console.print()

    # Stats line
    console.print(
        f"[bold]Summary:[/bold] {escape(str(result.total_documents))} documents → "
        f"{escape(str(result.total_clusters))} clusters → "
        f"{len([c for c in result.discovered_classes if not c.error])} schemas"
    )

    if result.noise_documents > 0:
        console.print(
            f"[yellow]⚠ {escape(str(result.noise_documents))} documents were left in no class "
            "(their cluster was too small and was dropped as noise)[/yellow]"
        )
        for key in result.noise_document_keys:
            console.print(f"[yellow]    {escape(key)}[/yellow]")

    if result.failed_embeddings > 0:
        console.print(
            f"[yellow]⚠ {escape(str(result.failed_embeddings))} documents failed embedding "
            "and were not clustered[/yellow]"
        )
        for key in result.failed_embedding_keys:
            console.print(f"[yellow]    {escape(key)}[/yellow]")

    if result.config_version:
        console.print(
            f"[green]✓ Schemas saved to config profile: {escape(str(result.config_version))}[/green]"
        )

    if output:
        console.print(f"[green]✓ Schemas written to: {escape(str(output))}[/green]")

    # Print schemas to stdout if no output specified
    if not output and not save_to_config:
        all_schemas = [
            dc.json_schema
            for dc in result.discovered_classes
            if dc.json_schema and not dc.error
        ]
        if all_schemas:
            console.print()
            console.print("[bold]Discovered schemas:[/bold]")
            emit_json(all_schemas)

    # Print reflection report if available
    if result.reflection_report:
        console.print()
        console.print("[bold]Reflection Report:[/bold]")
        from rich.markdown import Markdown

        console.print(Markdown(result.reflection_report))

    if result.status == "PARTIAL":
        console.print(
            "\n[yellow]⚠ Some clusters failed analysis. "
            "Check the errors above.[/yellow]"
        )
        sys.exit(1)


@cli.command()
@click.option(
    "--source-dir",
    default=".",
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
    help="Path to IDP project root directory",
)
@click.option(
    "--bucket-basename",
    default=None,
    help="S3 bucket basename for artifacts — region is appended automatically (auto-generated if not provided)",
)
@click.option(
    "--prefix", default=None, help="S3 key prefix for artifacts (default: idp-cli)"
)
@click.option("--region", required=True, help="AWS region for deployment")
@click.option(
    "--headless", is_flag=True, help="Also generate a headless (no-UI) template variant"
)
@click.option(
    "--govcloud",
    is_flag=True,
    help=(
        "Also generate a GovCloud template variant: removes all AWS::CloudFront::* "
        "resources (unavailable in GovCloud) and forces API Gateway Web UI hosting. "
        "Keeps the full UI."
    ),
)
@click.option("--public", is_flag=True, help="Make S3 artifacts publicly readable")
@click.option(
    "--max-workers",
    type=int,
    default=None,
    help="Maximum concurrent build workers (default: auto-detect)",
)
@click.option(
    "--clean-build",
    is_flag=True,
    help="Delete all checksum files to force full rebuild",
)
@click.option(
    "--no-validate", is_flag=True, help="Skip CloudFormation template validation"
)
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose build output")
@click.option(
    "--lint/--no-lint",
    default=True,
    help="Enable/disable ruff linting and cfn-lint (default: enabled)",
)
@click.option(
    "--terraform",
    is_flag=True,
    help=(
        "Also translate the published main template to a Terraform module and "
        "upload it beside the templates"
    ),
)
@click.option(
    "--ecr-repository",
    default=None,
    metavar="URI",
    help=(
        "After the publish, push every image it built to this ECR repository "
        "(<account>.dkr.ecr.<region>.amazonaws.com/<name>, in --region), "
        "byte-preserving, skipping blobs already there. Refused before anything is "
        "built when the templates declare no image in the digest form"
    ),
)
@click.option(
    "--python-index-url",
    default=None,
    metavar="URL",
    help="Python package index for every pip/uv the publish runs, the image build "
    "included (default: UV_INDEX_URL, PIP_INDEX_URL, PyPI)",
)
@click.option(
    "--python-extra-index-url",
    multiple=True,
    metavar="URL",
    help="Extra Python index; repeatable (default: UV_EXTRA_INDEX_URL, "
    "PIP_EXTRA_INDEX_URL)",
)
@click.option(
    "--npm-registry",
    default=None,
    metavar="URL",
    help="npm registry for every npm ci (default: npm_config_registry, "
    "NPM_CONFIG_REGISTRY)",
)
@click.option(
    "--node-mirror",
    default=None,
    metavar="URL",
    help="Node.js download mirror for scripts/setup_node.sh (default: NODE_MIRROR, "
    "N_NODE_MIRROR, NVM_NODEJS_ORG_MIRROR)",
)
@click.option(
    "--maven-mirror-url",
    default=None,
    metavar="URL",
    help="Maven repository mirror for the DMN engine build (default: MAVEN_MIRROR_URL)",
)
@click.option(
    "--lambda-python-base-image",
    default=None,
    metavar="REF",
    help="Replace the pinned Lambda Python base image (default: "
    "IDP_LAMBDA_PYTHON_BASE_IMAGE, then images/base-images.lock.json)",
)
@click.option(
    "--lambda-java-base-image",
    default=None,
    metavar="REF",
    help="Replace the pinned Lambda java21 base image (default: "
    "IDP_LAMBDA_JAVA_BASE_IMAGE, then the lock file)",
)
@click.option(
    "--maven-image",
    default=None,
    metavar="REF",
    help="Replace the pinned Maven image (default: IDP_MAVEN_IMAGE, then the lock file)",
)
@click.option(
    "--lambda-adapter-image",
    default=None,
    metavar="REF",
    help="Replace the pinned Lambda Web Adapter image (default: "
    "IDP_LAMBDA_ADAPTER_IMAGE, then the lock file)",
)
@click.option(
    "--buildkit-image",
    default=None,
    metavar="REF",
    help="BuildKit image for the idp-publish builder (default: BUILDKIT_IMAGE, then "
    "the lock file)",
)
@click.option(
    "--registry-mirror",
    multiple=True,
    metavar="PREFIX=REPLACEMENT",
    help="Rewrite every image reference starting with PREFIX, keeping its digest; "
    "repeatable (default: IDP_REGISTRY_MIRRORS, comma-separated)",
)
@click.option(
    "--remote-arm64-builder",
    type=click.Choice(["auto", "always", "never"]),
    default=None,
    help="Where an image whose build steps need native arm64 is built when this "
    "host cannot run them: auto builds it in an AWS CodeBuild arm64 build in this "
    "account, always does so even on an arm64 host, never refuses (default: "
    "IDP_REMOTE_ARM64_BUILDER, then auto). IDP_SKIP_DOCKERFILE_IMAGES=1 leaves "
    "those images out instead",
)
@click.option(
    "--third-party-sources/--no-third-party-sources",
    default=None,
    help="Check the images against third-party-sources.json and publish the source "
    "of their third-party components under <prefix>/<version>/sources/ (default: "
    "on; --no-third-party-sources is for developer publishes). The publish fails, "
    "naming the image and component, when an image holds a component the spec does "
    "not list or lacks its licence files",
)
def publish(
    source_dir: str,
    bucket_basename: Optional[str],
    prefix: Optional[str],
    region: str,
    headless: bool,
    govcloud: bool,
    public: bool,
    max_workers: Optional[int],
    clean_build: bool,
    no_validate: bool,
    verbose: bool,
    lint: bool,
    terraform: bool,
    ecr_repository: Optional[str],
    python_index_url: Optional[str],
    python_extra_index_url: tuple,
    npm_registry: Optional[str],
    node_mirror: Optional[str],
    maven_mirror_url: Optional[str],
    lambda_python_base_image: Optional[str],
    lambda_java_base_image: Optional[str],
    maven_image: Optional[str],
    lambda_adapter_image: Optional[str],
    buildkit_image: Optional[str],
    registry_mirror: tuple,
    remote_arm64_builder: Optional[str],
    third_party_sources: Optional[bool],
):
    """
    Build, package, and publish IDP CloudFormation artifacts to S3

    This command is the CLI equivalent of publish.py. It builds every Lambda
    function's container image and uploads the image layout, builds the SAM
    templates with the image digests stamped in, packages the UI, and uploads
    everything to S3. Optionally generates a headless template variant.

    Examples:

      # Standard build and publish
      idp-cli publish --source-dir . --region us-east-1

      # With custom bucket and prefix
      idp-cli publish --source-dir . --bucket my-artifacts --prefix v1 --region us-east-1

      # Build with headless template
      idp-cli publish --source-dir . --region us-east-1 --headless

      # Public artifacts (for shared deployments)
      idp-cli publish --source-dir . --region us-east-1 --public

      # Full rebuild with verbose output
      idp-cli publish --source-dir . --region us-east-1 --clean-build --verbose

      # Skip validation
      idp-cli publish --source-dir . --region us-east-1 --no-validate

      # Also publish the Terraform module
      idp-cli publish --source-dir . --region us-east-1 --terraform

      # Also push the images to your own ECR repository
      idp-cli publish --source-dir . --region us-east-1 \\
        --ecr-repository 123456789012.dkr.ecr.us-east-1.amazonaws.com/idp-images

      # Build through mirrors (each flag also defaults from its environment variable)
      idp-cli publish --source-dir . --region us-east-1 \\
        --python-index-url https://pypi.example.com/simple \\
        --npm-registry https://npm.example.com/ \\
        --registry-mirror public.ecr.aws=registry.example.com/ecr-public
    """
    try:
        client = IDPClient(region=region)
        result = client.publish.build(
            source_dir=source_dir,
            bucket=bucket_basename,
            prefix=prefix,
            region=region,
            headless=headless,
            govcloud=govcloud,
            public=public,
            max_workers=max_workers,
            clean_build=clean_build,
            no_validate=no_validate,
            verbose=verbose,
            lint=lint,
            terraform=terraform,
            ecr_repository=ecr_repository,
            python_index_url=python_index_url,
            python_extra_index_url=list(python_extra_index_url) or None,
            npm_registry=npm_registry,
            node_mirror=node_mirror,
            maven_mirror_url=maven_mirror_url,
            lambda_python_base_image=lambda_python_base_image,
            lambda_java_base_image=lambda_java_base_image,
            maven_image=maven_image,
            lambda_adapter_image=lambda_adapter_image,
            buildkit_image=buildkit_image,
            registry_mirrors=list(registry_mirror) or None,
            remote_arm64_builder=remote_arm64_builder,
            third_party_sources=third_party_sources,
        )

        if not result.success:
            push_failed = (result.error or "").startswith("Pushing images to")
            if push_failed and result.template_url:
                # Only the image push failed; everything else was published.
                console.print()
                client.publish.print_deployment_urls(
                    template_url=result.template_url,
                    region=region,
                    headless_template_url=result.headless_template_url,
                    govcloud_template_url=result.govcloud_template_url,
                    terraform_module_url=result.terraform_module_url,
                    terraform_pointer_url=result.terraform_pointer_url,
                    terraform_variant_modules=result.terraform_variant_modules,
                )
            console.print(f"[red]✗ Publish failed: {escape(str(result.error))}[/red]")
            sys.exit(1)

        if result.image_push:
            push = result.image_push
            console.print(
                f"[green]✓ {escape(str(push.verified))} images verified in "
                f"{escape(str(push.repository_uri))}[/green] ({escape(str(push.images_put))} new, "
                f"{push.images_present + push.images_tagged} already present; "
                f"{escape(str(push.blobs_uploaded))} of {escape(str(push.blobs_total))} blobs uploaded, "
                f"{push.bytes_uploaded / 1e6:.1f} MB, {push.seconds:.0f} s)"
            )
            if push.untagged:
                console.print(
                    f"[yellow]⚠ {len(push.untagged)} images have no content tag, "
                    "so a lifecycle rule expiring untagged images could remove "
                    "them[/yellow]"
                )

        if result.third_party_sources:
            sources = result.third_party_sources
            console.print(
                f"[green]✓ Third-party sources: {escape(str(sources.packages))} "
                f"packages ({sources.bytes_total / 1e6:.1f} MB), "
                f"{escape(str(sources.files_uploaded))} files uploaded, manifest "
                f"{escape(sources.manifest_key)}[/green]"
            )

        # Print deployment URLs
        console.print()
        client.publish.print_deployment_urls(
            template_url=result.template_url or "",
            region=region,
            headless_template_url=result.headless_template_url,
            govcloud_template_url=result.govcloud_template_url,
            terraform_module_url=result.terraform_module_url,
            terraform_pointer_url=result.terraform_pointer_url,
            terraform_variant_modules=result.terraform_variant_modules,
        )
        console.print()
        console.print("[bold green]✅ Publish complete![/bold green]")

    except Exception as e:
        logger.error(f"Error during publish: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command("backfill-compliance")
@click.option(
    "--version",
    "release_version",
    required=True,
    help="The published release, e.g. 0.7.0",
)
@click.option("--region", required=True, help="The release Region")
@click.option(
    "--source-dir",
    default=".",
    type=click.Path(file_okay=False),
    help="A checkout holding the release tag and CHANGELOG.md",
)
@click.option(
    "--bucket",
    default=None,
    help="The release bucket (default: from CHANGELOG.md's Templates for the release and Region)",
)
@click.option(
    "--prefix", default=None, help="The release key prefix (default: from CHANGELOG.md)"
)
@click.option(
    "--dry-run/--upload",
    default=True,
    help="Plan only (default), or upload with this shell's credentials",
)
@click.option(
    "--seed-layout",
    multiple=True,
    type=click.Path(file_okay=False),
    help="A local OCI layout whose blobs are used when they hash to the release's digests; repeatable",
)
def backfill_compliance(
    release_version, region, source_dir, bucket, prefix, dry_run, seed_layout
):
    """
    Add the third-party sources and notice to a published release

    Reads the release anonymously (its template, image list and every blob, each
    checked by digest), checks its images against third-party-sources.json as a
    publish does, and uploads only keys that do not exist yet under
    <prefix>/<version>/sources/ and each open-source extension's sources/ prefix. It
    refuses to replace an existing key and never touches the images, templates or
    catalog. Plans only unless --upload.

    Example:

      idp-cli backfill-compliance --version 0.7.0 --region us-west-2 --dry-run
    """
    try:
        client = IDPClient(region=region)
        result = client.publish.backfill_compliance(
            release_version, region, source_dir=source_dir, bucket=bucket, prefix=prefix,
            dry_run=dry_run, seed_layouts=list(seed_layout) or None,
            log=lambda line: console.print(escape(line), highlight=False),
        )  # fmt: skip
    except Exception as e:  # noqa: BLE001 - reported with its message
        console.print(f"[red]✗ {escape(str(e))}[/red]")
        sys.exit(1)
    console.print(escape(result.summary))
    console.print(f"Notice: {escape(str(result.notice))}")
    if result.failures:
        sys.exit(1)


@cli.command()
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--region", default=None, help="AWS region")
@click.option(
    "--prompt",
    default=None,
    help="Single-shot prompt (non-interactive mode)",
)
@click.option(
    "--enable-code-intelligence",
    is_flag=True,
    default=False,
    help="Enable Code Intelligence Agent (uses external third-party services)",
)
@click.option(
    "--enable-external-mcp-agents",
    is_flag=True,
    default=False,
    help="Enable the External MCP agents configured for the stack (send queries "
    "to servers outside the deployment)",
)
def chat(
    stack_name: str,
    region: Optional[str],
    prompt: Optional[str],
    enable_code_intelligence: bool,
    enable_external_mcp_agents: bool,
):
    """Interactive Agent Companion Chat from the terminal.

    Provides the multi-agent orchestrator with the Analytics and Error
    Analyzer agents, plus the Code Intelligence Agent and External MCP agents
    when their flags are given. The Quick Start agent is not included.

    \b
    Examples:
      # Interactive mode
      idp-cli chat --stack-name IDP

      # Single-shot mode
      idp-cli chat --stack-name IDP --prompt "How many documents were processed today?"

      # With Code Intelligence (external services)
      idp-cli chat --stack-name IDP --enable-code-intelligence

      # With the stack's External MCP agents (servers outside the deployment)
      idp-cli chat --stack-name IDP --enable-external-mcp-agents
    """
    try:
        from .chat import run_chat
    except ImportError:
        # `\[agents]` escapes the bracket for Rich, which otherwise reads
        # `[agents]` as a style tag, fails to resolve it as a style, and drops it
        # silently -- leaving the user told to run `pip install -e
        # 'lib/idp_common_pkg'`, which fixes nothing, because `idp_common` is
        # already installed in the situation that produces this message and the
        # missing piece is the extra. They run it, watch it succeed, retry, and get
        # the identical error. Same idiom as the `\[Y/w/n]` prompts above.
        console.print(
            "[red]✗ Chat requires idp_common\\[agents] to be installed.\n"
            "  Run: pip install -e 'lib/idp_common_pkg\\[agents]'[/red]"
        )
        sys.exit(1)

    run_chat(
        stack_name=stack_name,
        region=region,
        prompt=prompt,
        enable_code_intelligence=enable_code_intelligence,
        enable_external_mcp_agents=enable_external_mcp_agents,
    )


@cli.command(name="test-result")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--test-run-id", required=True, help="Test run ID")
@click.option("--region", default=None, help="AWS region")
@click.option("--wait", is_flag=True, help="Wait for evaluation to complete")
@click.option(
    "--timeout", default=600, type=int, help="Timeout in seconds (default: 600)"
)
@click.option(
    "--output-dir",
    type=click.Path(),
    help="Output directory for saving results JSON file",
)
def test_result(
    stack_name: str,
    test_run_id: str,
    region: Optional[str],
    wait: bool,
    timeout: int,
    output_dir: Optional[str],
):
    """Get test results for a specific test run.

    Invokes TestResultsResolverFunction to trigger evaluation if needed
    and retrieve test results including accuracy, precision, recall, F1 score, and cost.

    \b
    Examples:
      # Get results immediately (may show evaluating status)
      idp-cli test-result --stack-name my-stack --test-run-id fake-w2-20260409-123456

      # Wait for evaluation to complete
      idp-cli test-result --stack-name my-stack --test-run-id fake-w2-20260409-123456 --wait --timeout 900

      # Save results to file
      idp-cli test-result --stack-name my-stack --test-run-id fake-w2-20260409-123456 --wait --output-dir ./results
    """
    region = _region_or_exit(region)

    try:
        # Use SDK to get test result
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        if wait:
            console.print(
                f"[yellow]⏳ Waiting for test run to complete (up to {escape(str(timeout))}s)...[/yellow]"
            )

        test_result = client.testing.get_test_result(
            test_run_id=test_run_id,
            wait=wait,
            timeout=timeout,
            poll_interval=10,
            # Only the saved file carries the captured configuration; the
            # summary printed below does not use it.
            include_config=bool(output_dir),
        )

        # Save to file if output-dir specified
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
            output_file = os.path.join(output_dir, f"{test_run_id}-result.json")
            with open(output_file, "w") as f:
                # Use raw_data for complete JSON export
                json.dump(test_result.raw_data, f, indent=2, default=str)
            console.print(
                f"[green]✓ Results saved to: {escape(str(output_file))}[/green]\n"
            )

        # Display results using Rich formatting
        console.print("\n[bold green]✓ Test Results[/bold green]\n")
        console.print(f"[bold]Test Run:[/bold] {escape(str(test_result.test_run_id))}")
        console.print(
            f"[bold]Test Set:[/bold] {escape(str(test_result.test_set_name))}"
        )
        # What the run was pinned to, so two runs can be checked for the same test
        # set version and configuration revision before they are compared (#2951).
        if test_result.raw_data is not None:
            raw = test_result.raw_data
            pinned_version = raw.get("testSetVersion")
            draft_version = raw.get("testSetDraftVersion")
            if pinned_version is not None:
                labels = str(pinned_version)
            elif draft_version is not None:
                labels = f"current labels, draft toward version {draft_version}"
            else:
                labels = "current labels (not pinned)"
            console.print(f"[bold]Test Set Version:[/bold] {escape(labels)}")
            if raw.get("configVersion"):
                revision = raw.get("configRevision")
                profile = str(raw["configVersion"]) + (
                    f" (revision {revision})" if revision is not None else ""
                )
                console.print(f"[bold]Configuration:[/bold] {escape(profile)}")
        console.print(f"[bold]Status:[/bold] {escape(str(test_result.status))}")
        console.print(
            f"[bold]Files:[/bold] {escape(str(test_result.completed_files))}/{escape(str(test_result.files_count))} completed"
        )

        if test_result.failed_files > 0:
            console.print(
                f"[bold red]Failed Files:[/bold red] {escape(str(test_result.failed_files))}"
            )

        console.print()

        if test_result.overall_accuracy is not None:
            console.print(
                f"[bold cyan]Overall Accuracy:[/bold cyan] {test_result.overall_accuracy:.2%}"
            )

        if test_result.accuracy_breakdown:
            breakdown = test_result.accuracy_breakdown

            # ``.get(k, 0)`` doesn't help when the key IS present with
            # value ``None`` — the new Optional[float] contract on
            # accuracy_breakdown puts None at present keys on any
            # zero-denominator or error path, and ``.2%`` on None
            # raises TypeError.
            def _fmt_pct(v):
                return f"{v:.2%}" if isinstance(v, (int, float)) else "N/A"

            console.print(
                f"[bold cyan]Precision:[/bold cyan] {escape(str(_fmt_pct(breakdown.get('precision'))))}"
            )
            console.print(
                f"[bold cyan]Recall:[/bold cyan] {escape(str(_fmt_pct(breakdown.get('recall'))))}"
            )
            console.print(
                f"[bold cyan]F1 Score:[/bold cyan] {escape(str(_fmt_pct(breakdown.get('f1_score'))))}"
            )

        if test_result.total_cost:
            console.print(
                f"[bold yellow]Total Cost:[/bold yellow] ${test_result.total_cost:.4f}"
            )

        console.print()

        if test_result.created_at:
            console.print(f"[dim]Created: {escape(str(test_result.created_at))}[/dim]")
        if test_result.completed_at:
            console.print(
                f"[dim]Completed: {escape(str(test_result.completed_at))}[/dim]"
            )

        # The run's outcome has to reach the shell. This command reported the status
        # and never let it influence the exit code, so a run with status="FAILED"
        # and every file failed exited 0 exactly like a clean pass, and
        # `idp-cli test-result ... && deploy` proceeded on a failed evaluation
        # (#1230).
        #
        # Two conditions, because either alone leaves a real failure at 0: a run can
        # carry a terminal FAILED status with no per-file count, and a run whose
        # status is not FAILED can still have failed files (a partial run reports
        # COMPLETED). Reading the printed text was the only route before this, which
        # is what having an exit code is for.
        if str(test_result.status).upper() == "FAILED" or test_result.failed_files > 0:
            console.print(
                f"[red]✗ Test run {escape(str(test_result.test_run_id))} did not pass: "
                f"status {escape(str(test_result.status))}, "
                f"{escape(str(test_result.failed_files))} failed file(s)[/red]"
            )
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error getting test results: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="test-compare")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--test-run-ids",
    required=True,
    help="Comma-separated list of test run IDs to compare",
)
@click.option("--region", default=None, help="AWS region")
@click.option(
    "--output-dir",
    type=click.Path(),
    help="Output directory for saving comparison JSON and CSV files",
)
def test_compare(
    stack_name: str, test_run_ids: str, region: Optional[str], output_dir: Optional[str]
):
    """Compare results from multiple test runs.

    Shows side-by-side comparison of metrics and configuration differences
    between test runs.

    \b
    Examples:
      # Compare two test runs
      idp-cli test-compare --stack-name my-stack \\
        --test-run-ids "fake-w2-20260409-123456,fake-w2-20260409-234567"

      # Compare and save to files
      idp-cli test-compare --stack-name my-stack \\
        --test-run-ids "run1,run2,run3" --output-dir ./comparisons
    """
    import csv

    region = _region_or_exit(region)

    try:
        # Parse test run IDs. Blank segments are dropped, so a trailing comma no
        # longer counts as a second run and satisfy this check with one real id.
        test_run_id_list = _comma_separated_values(test_run_ids)

        if len(test_run_id_list) < 2:
            console.print(
                "[red]✗ At least 2 test run IDs required for comparison[/red]"
            )
            sys.exit(1)

        # Use SDK to compare test runs
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        console.print(f"[blue]Comparing {len(test_run_id_list)} test runs...[/blue]\n")

        comparison_result = client.testing.compare_test_runs(
            test_run_ids=test_run_id_list
        )

        metrics = comparison_result.metrics
        # `[]` and `None` are different answers here: `[]` means the captured
        # configurations were compared and matched, `None` means fewer than two of
        # the runs recorded one, so nothing was compared. Printing "no configuration
        # differences" for both is a claim about the configurations that was never
        # checked, which is exactly the question a user is asking when two runs
        # score differently.
        configs = comparison_result.configs

        if not metrics:
            console.print("[yellow]⚠ No metrics data available for comparison[/yellow]")
            sys.exit(1)

        # Save to files if output-dir specified
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
            # One id for both files, unique even when two comparisons are saved
            # to the same directory within one second.
            from idp_sdk import generate_timestamped_id

            comparison_id = generate_timestamped_id("comparison")

            # Save JSON (reconstruct result dict for compatibility)
            result_data = {
                "metrics": metrics,
                "configs": configs,
            }
            json_file = os.path.join(output_dir, f"{comparison_id}.json")
            with open(json_file, "w") as f:
                json.dump(result_data, f, indent=2, default=str)
            console.print(
                f"[green]✓ Comparison JSON saved to: {escape(str(json_file))}[/green]"
            )

            # Save CSV (metrics only)
            csv_file = os.path.join(output_dir, f"{comparison_id}.csv")
            with open(csv_file, "w", newline="") as f:
                writer = csv.writer(f)

                # Header row
                header = ["Metric"] + [tid[:30] for tid in test_run_id_list]
                writer.writerow(header)

                # Metric rows
                metric_names = [
                    ("Overall Accuracy", "overallAccuracy"),
                    ("Precision", "accuracyBreakdown.precision"),
                    ("Recall", "accuracyBreakdown.recall"),
                    ("F1 Score", "accuracyBreakdown.f1_score"),
                    ("Total Cost", "totalCost"),
                    ("Files Completed", "completedFiles"),
                    ("Files Failed", "failedFiles"),
                ]

                for display_name, metric_path in metric_names:
                    row = [display_name]
                    for test_run_id in test_run_id_list:
                        test_data = metrics.get(test_run_id, {})

                        # Navigate nested paths
                        value = test_data
                        for key in metric_path.split("."):
                            value = value.get(key) if isinstance(value, dict) else None

                        if value is not None:
                            row.append(
                                f"{value:.4f}"
                                if isinstance(value, float)
                                else str(value)
                            )
                        else:
                            row.append("N/A")

                    writer.writerow(row)

            console.print(
                f"[green]✓ Comparison CSV saved to: {escape(str(csv_file))}[/green]\n"
            )

        # Display metrics comparison table
        console.print("[bold green]Metrics Comparison[/bold green]\n")

        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("Metric", style="dim")

        for test_run_id in test_run_id_list:
            table.add_column(escape(str(test_run_id[:20])), justify="right")

        # Add rows for each metric
        metric_names = [
            ("Overall Accuracy", "overallAccuracy", "%"),
            ("Precision", "accuracyBreakdown.precision", "%"),
            ("Recall", "accuracyBreakdown.recall", "%"),
            ("F1 Score", "accuracyBreakdown.f1_score", "%"),
            ("Total Cost", "totalCost", "$"),
        ]

        for display_name, metric_path, format_type in metric_names:
            row = [display_name]
            for test_run_id in test_run_id_list:
                test_data = metrics.get(test_run_id, {})

                # Navigate nested paths
                value = test_data
                for key in metric_path.split("."):
                    value = value.get(key) if isinstance(value, dict) else None

                if value is not None:
                    if format_type == "%":
                        row.append(f"{value:.2%}")
                    elif format_type == "$":
                        row.append(f"${value:.4f}")
                    else:
                        row.append(str(value))
                else:
                    row.append("N/A")

            table.add_row(*row)

        console.print(table)
        console.print()

        # Display configuration differences. Three outcomes, kept distinct: some
        # settings differ, they were compared and matched, or too few runs captured
        # a configuration for there to be anything to compare.
        if configs:
            console.print("[bold green]Configuration Differences[/bold green]\n")

            config_table = Table(show_header=True, header_style="bold cyan")
            config_table.add_column("Setting", style="dim")

            for test_run_id in test_run_id_list:
                config_table.add_column(escape(str(test_run_id[:20])))

            # Every cell here is user-authored configuration text, and Rich reads
            # `[...]` in a table cell as markup exactly as it does in a printed
            # string. Two measured consequences if it is not escaped, both of them
            # the item this table was written for: a prompt containing
            # `[full log_group name]` — which five shipped `config_library` profiles
            # do — renders with that run gone, so a row asserting the two runs
            # *differ* displays two identical cells; and a value containing
            # `[/INST]`, the Llama and Mistral instruction token, raises
            # `MarkupError`, which the broad handler below turns into `✗ Error:` and
            # exit 1 after the metrics table has already printed. Truncated before
            # the escape, so the cut cannot fall inside an escape sequence such as
            # `\[`.
            for diff in configs:
                row = [escape(str(diff.get("setting", "")))]
                values = diff.get("values", {})
                for test_run_id in test_run_id_list:
                    value = str(values.get(test_run_id, "<missing>"))
                    if len(value) > 50:
                        value = value[:47] + "..."
                    row.append(escape(value))

                config_table.add_row(*row)

            console.print(config_table)
        elif configs is None:
            # Deliberately says nothing about whether the configurations match, and
            # does not promise that waiting will produce them. A run records its
            # configuration when it is created; what is conditional is that
            # `getTestRun` withholds it until the run's evaluation aggregate has been
            # written — and two other states land here too, a run this command could
            # not retrieve at all and one whose stored configuration would not
            # decompress, for which no amount of waiting helps.
            console.print(
                "[dim]Configurations not compared: fewer than two of these runs "
                "returned the configuration they ran under. A run returns it once "
                "its evaluation results have been aggregated, and not at all if it "
                "could not be retrieved.[/dim]"
            )
        else:
            console.print(
                "[dim]Configurations are identical across the compared runs "
                "(metadata such as save timestamps, and the class definitions, are "
                "not compared).[/dim]"
            )

        console.print()

    except Exception as e:
        logger.error(f"Error comparing test runs: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


@cli.command(name="abort-test-run")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option(
    "--test-run-ids",
    required=True,
    help="Comma-separated list of test run IDs to abort",
)
@click.option("--region", default=None, help="AWS region")
@click.option(
    "--force",
    "-y",
    is_flag=True,
    help="Skip confirmation prompt",
)
def abort_test_run(
    stack_name: str,
    test_run_ids: str,
    region: Optional[str],
    force: bool,
):
    """Abort one or more Test Studio runs.

    Stops all running document workflows and updates test run status to ABORTED.
    Only test runs with status QUEUED or RUNNING can be aborted. Completed
    documents within a test run are preserved.

    \b
    Examples:
      # Abort a single test run
      idp-cli abort-test-run --stack-name my-stack \\
        --test-run-ids "fake-w2-20260409-123456"

      # Abort multiple test runs
      idp-cli abort-test-run --stack-name my-stack \\
        --test-run-ids "run1,run2,run3"

      # Skip confirmation
      idp-cli abort-test-run --stack-name my-stack \\
        --test-run-ids "run1" --force
    """
    region = _region_or_exit(region)

    try:
        # Parse test run IDs. Blank segments are dropped, which is what makes the
        # guard below reachable: after a plain `split(",")` it never was, because
        # `"".split(",")` is `[""]`, and `--test-run-ids ""` went on to ask the
        # service to abort a run whose id is the empty string.
        test_run_id_list = _comma_separated_values(test_run_ids)

        if not test_run_id_list:
            console.print("[red]✗ No test run IDs provided[/red]")
            sys.exit(1)

        # Show warning and confirm
        if not force:
            console.print()
            console.print("[bold yellow]⚠️  WARNING: Abort Test Runs[/bold yellow]")
            console.print("━" * 60)
            console.print(f"Stack: [cyan]{escape(str(stack_name))}[/cyan]")
            console.print(f"Region: {escape(str(region))}")
            console.print(f"Test Runs: {len(test_run_id_list)}")
            for test_run_id in test_run_id_list:
                console.print(f"  • {escape(str(test_run_id))}")
            console.print()
            console.print(
                "[yellow]This will stop all running document workflows and mark test runs as ABORTED.[/yellow]"
            )
            console.print("[yellow]Completed documents will be preserved.[/yellow]")
            console.print()

            if not click.confirm("Do you want to proceed?"):
                console.print("[yellow]Aborted by user[/yellow]")
                sys.exit(0)

        # Use SDK to abort test runs
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)

        console.print(f"[blue]Aborting {len(test_run_id_list)} test run(s)...[/blue]\n")

        result = client.testing.abort_test_run(test_run_ids=test_run_id_list)

        # Display results
        if result.get("success"):
            aborted_count = result.get("abortedCount", 0)
            failed_count = result.get("failedCount", 0)

            console.print(f"[green]✓ {escape(str(result.get('message')))}[/green]")

            if aborted_count > 0:
                console.print(
                    f"[green]  Successfully aborted: {escape(str(aborted_count))} test run(s)[/green]"
                )

            if failed_count > 0:
                console.print(
                    f"[yellow]  Failed to abort: {escape(str(failed_count))} test run(s)[/yellow]"
                )

                errors = result.get("errors", [])
                if errors:
                    console.print("\n[bold red]Errors:[/bold red]")
                    for error in errors:
                        console.print(f"  • {escape(str(error))}")
        else:
            console.print(f"[red]✗ Failed: {escape(str(result.get('message')))}[/red]")

            errors = result.get("errors", [])
            if errors:
                console.print("\n[bold red]Errors:[/bold red]")
                for error in errors:
                    console.print(f"  • {escape(str(error))}")

            sys.exit(1)

    except Exception as e:
        logger.error(f"Error aborting test runs: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


def _date_option(value: Optional[str], name: str):
    """A ``YYYY-MM-DD`` option as a date, or None; exits on a malformed one."""
    if not value:
        return None
    import datetime as _datetime

    try:
        return _datetime.date.fromisoformat(value)
    except ValueError:
        console.print(f"[red]✗ {escape(name)} must be a date in YYYY-MM-DD form[/red]")
        sys.exit(1)


def _print_run_folders(runs) -> None:
    """List the folders clean-test-run-reporting treats as deleted test runs."""
    if not runs:
        return
    console.print(
        f"Folders treated as deleted test runs ({len(runs)}), matched by the "
        "run-id name shape and the absence of a run record:"
    )
    for run_id in runs[:50]:
        console.print(f"  • {escape(str(run_id))}")
    if len(runs) > 50:
        console.print(f"  … and {len(runs) - 50} more")


@cli.command(name="clean-test-run-reporting")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--region", default=None, help="AWS region")
@click.option(
    "--since",
    default=None,
    help="Only look at reporting partitions on or after this date (YYYY-MM-DD)",
)
@click.option(
    "--until",
    default=None,
    help="Only look at reporting partitions on or before this date (YYYY-MM-DD)",
)
@click.option(
    "--apply",
    is_flag=True,
    help="Delete the objects found. Without it, only report them",
)
@click.option(
    "--force",
    "-y",
    is_flag=True,
    help="Skip confirmation prompt (with --apply)",
)
def clean_test_run_reporting(
    stack_name: str,
    region: Optional[str],
    since: Optional[str],
    until: Optional[str],
    apply: bool,
    force: bool,
):
    """Remove the reporting rows of Test Studio runs deleted earlier.

    Deleting a test run deletes its rows from the reporting database. A run
    deleted before that left its rows in place. This finds the reporting objects
    whose documents all belong to runs that no longer exist, and with --apply
    deletes them. Other runs' rows and every other document's are left alone.
    It runs with your own AWS credentials.

    \b
    Examples:
      # Report what would be removed
      idp-cli clean-test-run-reporting --stack-name my-stack

      # Remove them
      idp-cli clean-test-run-reporting --stack-name my-stack --apply
    """
    region = _region_or_exit(region)
    since_date = _date_option(since, "--since")
    until_date = _date_option(until, "--until")

    def run_cleanup(dry_run: bool):
        with console.status("Listing the reporting bucket..."):
            return client.testing.delete_deleted_runs_reporting_rows(
                since=since_date, until=until_date, dry_run=dry_run
            )

    try:
        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)
        if apply and not force:
            # Show what would go, and how it was chosen, before asking.
            preview = run_cleanup(True)
            _print_run_folders(preview.get("runs") or [])
            if not preview["deletedCount"]:
                console.print("Nothing to delete.")
                sys.exit(0)
            console.print(
                f"[yellow]This deletes {escape(str(preview['deletedCount']))} "
                "reporting object(s). Folders are recognised as test runs by their "
                "name shape alone, so check that none of those listed is your own "
                "upload folder.[/yellow]"
            )
            if not click.confirm("Do you want to proceed?"):
                console.print("[yellow]Aborted by user[/yellow]")
                sys.exit(0)
        result = run_cleanup(not apply)
    except Exception as e:
        logger.error(f"Error cleaning test-run reporting rows: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)

    verb = "Deleted" if apply else "Would delete"
    console.print(
        f"[green]✓ {verb} {escape(str(result['deletedCount']))} reporting object(s) "
        f"of deleted test runs[/green] (listed {escape(str(result['listedCount']))} in "
        f"{escape(str(result['reportingBucket']))})"
    )
    if result["unverifiedCount"]:
        console.print(
            f"[yellow]  {escape(str(result['unverifiedCount']))} object(s) matched a deleted "
            "run's name but their rows could not be read to confirm it; they were "
            "left in place.[/yellow]"
        )
        if result.get("readerMissing"):
            install = escape("pip install -e 'lib/idp_common_pkg[reporting]'")
            console.print(
                "[yellow]  pyarrow is not installed, so no object's rows could be "
                f"read. Install it from this checkout with {install} and run the "
                "command again.[/yellow]"
            )
    if not (apply and not force):
        _print_run_folders(result.get("runs") or [])
    if not apply and result["deletedCount"]:
        console.print(
            "Check that none of those folders is your own upload folder, then run "
            "again with --apply to delete them."
        )


@cli.command(name="bootstrap")
@click.option(
    "--prompt",
    "-p",
    required=True,
    help="Natural-language description of the document type to bootstrap",
)
@click.option(
    "--stack-name",
    help="CloudFormation stack name (omit for local mode: print schema, no save)",
)
@click.option("--class-name", help="Document class name to use as $id / document type")
@click.option(
    "--field-hint",
    multiple=True,
    help="A field the schema must include. Repeatable: --field-hint X --field-hint Y",
)
@click.option(
    "--config-profile",
    "--config-version",
    "config_version",
    help="Existing configuration profile whose classes are searched for a template to adapt (nothing is written to it); --config-version is the former name and still works",
)
@click.option(
    "--target-profile",
    "--target-version",
    "target_version",
    help="Configuration profile to create or add the class to (default: bootstrap-<class>; default and stack-managed profiles are refused); --target-version is the former name and still works",
)
@click.option(
    "--count", "-c", default=3, show_default=True, help="Documents to generate"
)
@click.option(
    "--threshold",
    default=7,
    show_default=True,
    help="Generation quality threshold (1-10)",
)
@click.option(
    "--augment", is_flag=True, help="Apply image augmentation to generated docs"
)
@click.option("--model-id", help="Bedrock model id override for authoring/generation")
@click.option(
    "--model-lambda-hook-arn",
    help=(
        "Send every schema-authoring and catalog-matching model call to this "
        "Lambda function (name must start with GENAIIDP-) instead of Bedrock. "
        "Implies --model-id LambdaHook. The synthetic test set is skipped, because "
        "the document generator calls Bedrock directly"
    ),
)
@click.option("--region", help="AWS region (optional)")
def bootstrap(
    prompt,
    stack_name,
    class_name,
    field_hint,
    config_version,
    target_version,
    count,
    threshold,
    augment,
    model_id,
    model_lambda_hook_arn,
    region,
):
    """Bootstrap a config (and test set) from a prompt

    Authors a document-class schema from your description (reusing a catalog
    match when one fits), creates a config profile, and — when the document
    generator is available — generates a labeled synthetic test set.

    Local mode (no --stack-name) authors and prints the schema without saving.
    """
    import os as _os

    from idp_common.synthesis import bootstrap as bootstrap_mod
    from idp_common.synthesis import engine as synthesis_engine

    # Local mode prints the schema to stdout, so its progress lines have to go
    # elsewhere for `idp-cli bootstrap "..." > schema.json` to yield parseable
    # JSON. With --stack-name nothing machine-readable reaches stdout, so there
    # the lines stay on stdout as before.
    progress = console if stack_name else err_console

    progress.print("[bold blue]IDP Config Bootstrap[/bold blue]")
    progress.print(f"Prompt: {escape(str(prompt))}")
    if stack_name:
        progress.print(f"Stack: {escape(str(stack_name))}")
    else:
        progress.print("[yellow]Local mode — schema will not be saved[/yellow]")

    available, reason = synthesis_engine.generator_available()
    if not available:
        progress.print(
            f"[yellow]Note: document generator unavailable ({escape(str(reason))}).[/yellow]"
        )
        # `escape`, because INSTALL_HINT is shared text and Rich reads any `[...]` in
        # it (a pip extra, say) as a style tag and silently drops it. The constant is
        # shared with consumers that do not render through Rich (the bootstrap
        # module, the capability field), so the escape belongs at this call site
        # rather than in the constant.
        progress.print(f"[yellow]{escape(synthesis_engine.INSTALL_HINT)}[/yellow]")

    try:
        request = bootstrap_mod.BootstrapRequest(
            prompt=prompt,
            class_name=class_name,
            field_hints=list(field_hint),
            config_version=config_version,
            target_version=target_version,
            doc_count=count,
            quality_threshold=threshold,
            augment=augment,
            model_id=model_id,
            model_lambda_hook_arn=model_lambda_hook_arn,
        )
    except ValueError as e:
        raise click.BadParameter(str(e), param_hint="--model-id") from e

    def _status(pct, msg):
        progress.print(f"  [{pct:3.0f}%] {escape(str(msg))}")

    try:
        if not stack_name:
            schema, tier, matched = bootstrap_mod.resolve_schema(
                request, status_cb=_status
            )
            if schema is None:
                progress.print("[red]✗ Failed to author a schema[/red]")
                sys.exit(1)

            progress.print(
                f"[green]✓ Schema authored (tier: {escape(str(tier))})[/green]"
            )
            if matched:
                progress.print(f"  Catalog match: {escape(str(matched))}")
            emit_json(schema)
            return

        from idp_sdk import IDPClient

        client = IDPClient(stack_name=stack_name, region=region)
        # Table AND bucket: the bootstrap saves a configuration profile, and a
        # save without the bucket cannot record the profile's revision (refused
        # outright for a profile that already has history, #1778). Both are bound
        # for this command's context, with the Region, never written to
        # os.environ, and the table is also passed to the manager explicitly.
        config_table_name = client.config._configure_config_env(stack_name)

        from idp_common.config.configuration_manager import ConfigurationManager

        # The table name above was resolved in `region`; the manager must read
        # and write it there too (see ConfigurationManager's region docstring).
        config_manager = ConfigurationManager(
            table_name=config_table_name, region=region
        )
        test_set_bucket = _os.environ.get("TEST_SET_BUCKET")

        result = bootstrap_mod.run_bootstrap(
            request,
            config_manager=config_manager,
            test_set_bucket=test_set_bucket,
            status_cb=_status,
        )

        if not result.success:
            console.print(f"[red]✗ Bootstrap failed: {escape(str(result.error))}[/red]")
            sys.exit(1)

        console.print(
            f"[green]✓ Config profile: {escape(str(result.config_version))}[/green]"
        )
        console.print(f"  Resolution tier: {escape(str(result.resolution_tier))}")
        if result.catalog_match:
            console.print(f"  Catalog match: {escape(str(result.catalog_match))}")
        if result.test_set_id:
            console.print(
                f"[green]✓ Test set: {escape(str(result.test_set_id))} "
                f"({escape(str(result.docs_generated))} doc(s))[/green]"
            )
        elif not result.generator_available:
            console.print(
                "[yellow]Test set skipped (generator unavailable). "
                "Config is ready; upload your own docs to build a test set.[/yellow]"
            )
        if result.error:
            console.print(f"[yellow]Note: {escape(str(result.error))}[/yellow]")

    except Exception as e:
        logger.error(f"Error in bootstrap: {e}", exc_info=True)
        console.print(f"[red]✗ Error: {escape(str(e))}[/red]")
        sys.exit(1)


# `idp-cli tenancy ...` lives in its own module; registered here, after `cli`
# exists, so importing it cannot run ahead of the group it attaches to.
from .tenancy import tenancy as _tenancy_group  # noqa: E402

cli.add_command(_tenancy_group)

# `idp-cli upgrade ...`, likewise.
from .upgrade import configure as _configure_upgrade  # noqa: E402
from .upgrade import upgrade as _upgrade_group  # noqa: E402

_configure_upgrade(_deploy_terraform)
cli.add_command(_upgrade_group)

# `idp-cli mcp credentials ...`, likewise.
from .mcp import mcp as _mcp_group  # noqa: E402

cli.add_command(_mcp_group)

# `idp-cli fit-check`, likewise.
from .fit_check import fit_check as _fit_check_command  # noqa: E402

cli.add_command(_fit_check_command)

# `idp-cli review-queues ...`, likewise.
from .review_queues import review_queues as _review_queues_group  # noqa: E402

cli.add_command(_review_queues_group)

# `idp-cli attributes ...`, likewise.
from .attributes import attributes as _attributes_group  # noqa: E402

cli.add_command(_attributes_group)

# `idp-cli document-history`, likewise.
from .document_history import document_history as _history_command  # noqa: E402

cli.add_command(_history_command)

# `idp-cli terraform ...` (Terraform-only commands) likewise.
from .terraform import configure as _configure_terraform  # noqa: E402
from .terraform import terraform as _terraform_group  # noqa: E402

_configure_terraform(TEMPLATE_URLS, _resolve_region)
cli.add_command(_terraform_group)


def _take_global_profile(args: List[str]) -> Tuple[Optional[str], List[str]]:
    """Take the global ``--profile`` out of the command-line arguments.

    Returns the profile (``None`` when none was given) and the arguments with
    every ``--profile`` occurrence removed. Both spellings are accepted,
    ``--profile NAME`` and ``--profile=NAME``, anywhere before a ``--``, which
    ends option parsing as it does for Click, so a ``--profile`` after it is left
    for the command as an argument.

    Giving ``--profile`` more than once with the same name is accepted. Two
    different names are refused rather than resolved by position: the profile
    chooses the AWS account every call goes to, and a command line that names
    two accounts is a mistake to report, not one to guess about. A ``--profile``
    with no name, or followed by another option, is refused for the same reason,
    since running under the default credentials instead would reach the wrong
    account without saying so.
    """
    profiles: List[str] = []
    remaining: List[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            remaining.extend(args[i:])
            break
        if arg == "--profile":
            value = args[i + 1] if i + 1 < len(args) else ""
            if not value or value.startswith("-"):
                raise click.UsageError("--profile needs an AWS profile name.")
            profiles.append(value)
            i += 2
            continue
        if arg.startswith("--profile="):
            value = arg[len("--profile=") :]
            if not value:
                raise click.UsageError("--profile needs an AWS profile name.")
            profiles.append(value)
            i += 1
            continue
        remaining.append(arg)
        i += 1

    distinct = list(dict.fromkeys(profiles))
    if len(distinct) > 1:
        raise click.UsageError(
            "--profile is given more than once with different names ("
            + ", ".join(distinct)
            + "). Give it once, with the AWS profile to use."
        )
    return (distinct[0] if distinct else None), remaining


def main():
    """Main entry point for the CLI"""
    # Pre-flight check: report the underlying ImportError rather than only
    # "not installed". An `idp_sdk` that imports but lacks `IDPClient` means the
    # wrong (non first-party) package is installed — most likely the squatted
    # PyPI package — and that needs a different fix than "run make setup".
    #
    # This covers a missing idp_sdk too: the tier-2 import above fails either
    # way, so no separate `import idp_sdk` probe is needed.
    if _IMPORT_ERROR is not None:
        print(_SETUP_HELP, file=sys.stderr)
        print(f"Underlying import error: {_IMPORT_ERROR}", file=sys.stderr)
        sys.exit(1)

    # --profile may appear anywhere on the command line, so it is taken out of
    # sys.argv here, before Click parses the arguments, rather than being a
    # Click option of the group.
    try:
        profile, sys.argv[1:] = _take_global_profile(sys.argv[1:])
    except click.UsageError as error:
        console.print(f"[red]✗ Error: {escape(error.message)}[/red]")
        sys.exit(2)

    # Recorded so the commands the CLI prints name the same profile: --profile is
    # gone from the arguments by the time a command runs.
    hints.set_invocation_profile(profile)
    if profile:
        # Both variables: botocore reads AWS_DEFAULT_PROFILE first, while the AWS
        # CLI, SAM and Terraform processes some commands start read AWS_PROFILE,
        # so setting only one would leave an ambient value of the other in force
        # for part of the run.
        os.environ["AWS_DEFAULT_PROFILE"] = profile
        os.environ["AWS_PROFILE"] = profile
        console.print(f"[green]Using AWS profile: {escape(str(profile))}[/green]")

    cli()


if __name__ == "__main__":
    main()
