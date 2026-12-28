# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli attributes`` — look documents up by a caller-supplied attribute.

Every command is a thin call into ``IDPClient.attributes``, which wraps
``idp_common.attribute_lookup``. Machine-readable output (``--json``) goes to
stdout verbatim; everything else goes to stderr. See docs/document-attributes.md.
"""

from __future__ import annotations

import json
import sys
from typing import Any, NoReturn, Optional, Tuple

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import hints

err_console = Console(stderr=True)

stack_option = click.option(
    "--stack-name", required=True, help="CloudFormation stack name"
)
region_option = click.option("--region", help="AWS region (optional)")
json_option = click.option(
    "--json", "as_json", is_flag=True, help="Print the result as JSON to stdout"
)


def _attributes(stack_name: str, region: Optional[str]):
    from idp_sdk import IDPClient

    return IDPClient(stack_name=stack_name, region=region).attributes


def _fail(message: str, code: int = 1) -> NoReturn:
    err_console.print(f"[red]✗ {escape(message)}[/red]")
    sys.exit(code)


def _typed_value(text: str, value_type: str) -> Any:
    """The lookup value as the type it was stored with."""
    if value_type == "string":
        return text
    if value_type == "boolean":
        lowered = text.strip().lower()
        if lowered not in ("true", "false"):
            _fail("--type boolean takes true or false")
        return lowered == "true"
    try:
        number = json.loads(text)
    except ValueError:
        number = None
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        _fail("--type number takes a number, for example 42 or 12.5")
    return number


@click.group(name="attributes")
def attributes():
    """Document attributes: indexed keys, lookups and the index backfill.

    Nothing is indexed by default. An Admin chooses the keys with
    `indexed-keys --set`, then runs `backfill-index` once for documents ingested
    before a key was added.
    """


@attributes.command(name="indexed-keys")
@stack_option
@region_option
@click.option(
    "--set",
    "new_keys",
    multiple=True,
    help="Replace the indexed keys with these (repeatable)",
)
@click.option("--clear", is_flag=True, help="Index no keys")
@json_option
def indexed_keys(
    stack_name: str,
    region: Optional[str],
    new_keys: Tuple[str, ...],
    clear: bool,
    as_json: bool,
):
    """Show, or replace, the attribute keys the stack indexes."""
    from idp_sdk import IDPError

    if clear and new_keys:
        _fail("Use --set or --clear, not both")
    ops = _attributes(stack_name, region)
    try:
        if clear or new_keys:
            keys = ops.set_indexed_keys(list(new_keys))
            backfill = hints.command(
                "attributes backfill-index", stack_name=stack_name, region=region
            )
            err_console.print(
                f"[green]✓ Indexed keys saved.[/green] Run `{backfill}` to index "
                "documents ingested before a key was added.",
                soft_wrap=True,
            )
        else:
            keys = ops.indexed_keys()
    except IDPError as e:
        _fail(str(e))
    if as_json:
        click.echo(json.dumps({"indexed_keys": keys}))
        return
    err_console.print(
        ", ".join(escape(k) for k in keys)
        if keys
        else "[yellow]No keys indexed[/yellow]"
    )


@attributes.command(name="lookup")
@stack_option
@region_option
@click.option("--key", required=True, help="An indexed attribute key")
@click.option("--value", required=True, help="The value to find")
@click.option(
    "--type",
    "value_type",
    type=click.Choice(["string", "number", "boolean"]),
    default="string",
    show_default=True,
    help='The value\'s type: 1, "1" and true are different values',
)
@click.option("--limit", type=int, default=50, show_default=True)
@click.option("--next-token", help="The next token a previous page printed")
@json_option
def lookup(
    stack_name: str,
    region: Optional[str],
    key: str,
    value: str,
    value_type: str,
    limit: int,
    next_token: Optional[str],
    as_json: bool,
):
    """List the documents whose attribute KEY holds VALUE, a page at a time."""
    from idp_sdk import IDPError

    typed = _typed_value(value, value_type)
    try:
        page = _attributes(stack_name, region).lookup(
            key, typed, limit=limit, next_token=next_token
        )
    except IDPError as e:
        _fail(str(e))
    if as_json:
        click.echo(page.model_dump_json(indent=2))
        return
    if not page.documents:
        err_console.print("[yellow]No matching documents on this page[/yellow]")
    else:
        table = Table(show_header=True, header_style="bold blue")
        table.add_column("Document", style="cyan")
        table.add_column("Status")
        table.add_column("Profile")
        table.add_column("Uploaded")
        for doc in page.documents:
            table.add_row(
                escape(doc.document_id),
                escape(doc.status or ""),
                escape(doc.config_version or ""),
                escape(doc.initial_event_time or ""),
            )
        err_console.print(table)
    if page.next_token:
        err_console.print(f"More results: --next-token {escape(page.next_token)}")


@attributes.command(name="backfill-index")
@stack_option
@region_option
@click.option("--dry-run", is_flag=True, help="Count what would change without writing")
@json_option
def backfill_index(
    stack_name: str, region: Optional[str], dry_run: bool, as_json: bool
):
    """Re-sync every document's lookup items with the current indexed keys.

    Scans the whole tracking table, so it costs read capacity in proportion to
    its size.
    """
    from idp_sdk import IDPError

    try:
        result = _attributes(stack_name, region).backfill_index(dry_run=dry_run)
    except IDPError as e:
        _fail(str(e))
    if as_json:
        click.echo(result.model_dump_json(indent=2))
        return
    verb = "would write" if dry_run else "wrote"
    err_console.print(
        f"{escape(str(result.documents))} document(s) examined; {verb} "
        f"{escape(str(result.written))} lookup item(s), "
        f"{'would delete' if dry_run else 'deleted'} {escape(str(result.deleted))}; "
        f"{escape(str(result.skipped_values))} value(s) too large to index."
    )
