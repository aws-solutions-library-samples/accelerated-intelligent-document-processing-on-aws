# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli document-history`` — print a document's history (IDP-0015).

A thin call into ``IDPClient.document.get_history``, which reads
``idp_common.document_history``: the same entries, event codes and labels as the
History report in the web UI. Machine-readable output (``--json``) goes to stdout
verbatim; everything else goes to stderr. It runs with your AWS credentials, which
a Cognito user's configuration scope does not limit.
"""

from __future__ import annotations

import json
import sys
from typing import Any, NoReturn, Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

err_console = Console(stderr=True)

KINDS = ("all", "field_edits", "review", "review_results")
#: The most pages ``--all`` reads before it stops and prints the next token.
MAX_PAGES = 1000
#: Longest details summary a table row shows.
MAX_DETAILS_CHARS = 120


def _fail(message: str, code: int = 1) -> NoReturn:
    err_console.print(f"[red]✗ {escape(message)}[/red]")
    sys.exit(code)


def _summary(details: dict[str, Any]) -> str:
    text = json.dumps(details, default=str, ensure_ascii=False) if details else ""
    if len(text) > MAX_DETAILS_CHARS:
        return text[: MAX_DETAILS_CHARS - 1] + "…"
    return text


@click.command(name="document-history")
@click.option("--stack-name", required=True, help="CloudFormation stack name")
@click.option("--document-id", required=True, help="Document ID (its S3 input key)")
@click.option(
    "--kind",
    type=click.Choice(KINDS),
    default="all",
    show_default=True,
    help="Which entries: every one, field edits, review events or review results",
)
@click.option(
    "--limit", type=int, default=50, show_default=True, help="Entries per page"
)
@click.option("--next-token", help="The next token a previous page printed")
@click.option("--all", "read_all", is_flag=True, help="Read every page")
@click.option(
    "--json", "as_json", is_flag=True, help="Print the result as JSON to stdout"
)
@click.option("--region", help="AWS region (optional)")
def document_history(
    stack_name: str,
    document_id: str,
    kind: str,
    limit: int,
    next_token: Optional[str],
    read_all: bool,
    as_json: bool,
    region: Optional[str],
):
    """Print a document's history, newest first, a page at a time.

    Every upload, run, review event, review result and field edit the server
    recorded, then the history the document had from before (marked legacy).
    Entries may hold review notes.

    Examples:

      idp-cli document-history --stack-name my-stack --document-id batch/inv.pdf

      idp-cli document-history --stack-name my-stack --document-id batch/inv.pdf \\
          --kind review_results --all --json
    """
    from idp_sdk import IDPClient, IDPError

    documents = IDPClient(stack_name=stack_name, region=region).document
    try:
        page = documents.get_history(
            document_id, kind=kind, limit=limit, next_token=next_token
        )
        entries = list(page.entries)
        pages = 1
        while read_all and page.next_token and pages < MAX_PAGES:
            page = documents.get_history(
                document_id, kind=kind, limit=limit, next_token=page.next_token
            )
            entries.extend(page.entries)
            pages += 1
    except IDPError as e:
        _fail(str(e))
    result = page.model_copy(update={"entries": entries})
    if as_json:
        click.echo(result.model_dump_json(indent=2))
        return
    if not entries:
        err_console.print("[yellow]No history entries on this page[/yellow]")
    else:
        table = Table(show_header=True, header_style="bold blue")
        table.add_column("Time", style="cyan")
        table.add_column("Event")
        table.add_column("By")
        table.add_column("Details")
        table.add_column("Run or cycle")
        for entry in entries:
            event = entry.label + (" (legacy)" if entry.legacy else "")
            table.add_row(
                escape(entry.at),
                escape(event),
                escape(entry.actor or ""),
                escape(_summary(entry.details)),
                escape(entry.run_id or entry.cycle_id or ""),
            )
        err_console.print(table)
    if result.next_token:
        err_console.print(f"More entries: --next-token {escape(result.next_token)}")
