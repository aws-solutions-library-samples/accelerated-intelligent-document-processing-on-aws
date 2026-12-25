# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Display Module

Rich UI components for displaying batch processing progress and status.
"""

import json
from typing import Dict, List, Optional

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    TaskProgressColumn,
    TextColumn,
    TimeRemainingColumn,
)
from rich.table import Table
from rich.text import Text

console = Console()

# How many documents the monitoring hints name one by one; a reprocess of a few
# hundred documents would otherwise print a few hundred commands.
MAX_DOCUMENT_HINTS = 5


def create_progress_bar(status_data: Dict) -> Progress:
    """
    Create overall progress bar

    Args:
        status_data: Status data from progress monitor

    Returns:
        Progress object with task
    """
    total = status_data["total"]
    completed = _settled_count(status_data)

    progress = Progress(
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
        console=console,
    )

    progress.add_task("Overall Progress", total=total, completed=completed)

    return progress


#: Where a reviewer works a document the monitor reports as awaiting review.
REVIEW_LOCATION_HINT = (
    "Work them in the web UI's review queues "
    "(Home › Queues, or Review Studio › Review Management for an Admin)."
)


def _awaiting_review(status_data: Dict) -> list:
    """Documents whose processing stopped to wait for a human reviewer.

    Read with `.get`, because `status_data` has producers that predate the
    bucket and do not set the key.
    """
    return status_data.get("awaiting_review") or []


def _settled_count(status_data: Dict) -> int:
    """Documents nothing more happens to without a person: finished, or in review."""
    return (
        len(status_data["completed"])
        + len(status_data["failed"])
        + len(_awaiting_review(status_data))
    )


def create_status_table(status_data: Dict) -> Table:
    """
    Create status summary table

    Args:
        status_data: Status data from progress monitor

    Returns:
        Rich Table object
    """
    table = Table(title="Status Summary", show_header=True, header_style="bold cyan")
    table.add_column("Status", style="cyan", width=18)
    table.add_column("Count", justify="right", width=10)
    table.add_column("Percentage", justify="right", width=12)

    total = status_data["total"]
    completed = len(status_data["completed"])
    running = len(status_data["running"])
    queued = len(status_data["queued"])
    failed = len(status_data["failed"])
    awaiting_review = len(_awaiting_review(status_data))

    if total == 0:
        return table

    table.add_row(
        "✓ Completed",
        escape(str(completed)),
        f"{completed / total * 100:.1f}%",
        style="green",
    )
    table.add_row(
        "⟳ Running",
        escape(str(running)),
        f"{running / total * 100:.1f}%",
        style="yellow",
    )
    table.add_row("⏸ Queued", escape(str(queued)), f"{queued / total * 100:.1f}%")
    table.add_row(
        "✗ Failed",
        escape(str(failed)),
        f"{failed / total * 100:.1f}%",
        style="red",
    )
    table.add_row(
        "◐ Awaiting Review",
        escape(str(awaiting_review)),
        f"{awaiting_review / total * 100:.1f}%",
        style="magenta",
    )

    return table


def routed_by_text(routed_by: Optional[Dict]) -> str:
    """What placed a document in its review queue, in a line.

    ``routed_by`` is the record the routing step writes: the rule that matched
    (``ruleLabel``, ``ruleId``), or neither when the table's default outcome
    applied, and ``fallbackReason`` when the document went to the Default queue
    because the queue the rule names was missing or disabled, or the table could
    not be evaluated. Empty for a document that carries no such record.
    """
    if not isinstance(routed_by, dict) or not routed_by:
        return ""
    rule = routed_by.get("ruleLabel") or routed_by.get("ruleId")
    text = f"rule '{rule}'" if rule else "the routing table's default outcome"
    fallback = routed_by.get("fallbackReason")
    if fallback:
        text += f" (fell back to the Default queue: {fallback})"
    return text


def review_cell(doc: Dict) -> str:
    """A document's review status, with its queue and latest review result."""
    status = doc.get("review_status")
    if not status:
        return "—"
    queue = doc.get("review_queue")
    cell = f"{status} ({queue})" if queue else status
    result = doc.get("review_result")
    return f"{cell} · {result}" if result else cell


#: The latest review result's fields, as ``status --format json`` names them.
REVIEW_RESULT_KEYS = (
    "review_result",
    "review_reason",
    "review_reason_label",
    "review_target",
    "review_note",
    "reviewed_by",
    "reviewed_at",
)


def review_result_fields(review) -> Dict:
    """A ``ReviewInfo``'s review result as display fields; empty without one.

    ``review_note`` and ``review_results`` are set on single-document status
    only (the SDK reads them from the review status object). The queue the
    latest review ended in is the document's ``review_queue``; each earlier
    result carries its own ``review_queue``.
    """
    if review is None or review.review_result is None:
        return {}
    fields = {
        "review_result": getattr(review.review_result, "value", review.review_result),
        "review_reason": review.review_reason,
        "review_reason_label": review.review_reason_label,
        "review_target": review.review_target,
        "review_note": review.review_note,
        "reviewed_by": review.reviewed_by,
        "reviewed_at": review.reviewed_at,
    }
    fields = {key: value for key, value in fields.items() if value}
    if review.review_results:
        fields["review_results"] = [
            entry.model_dump(mode="json") for entry in review.review_results
        ]
    return fields


def review_reason_text(doc: Dict) -> str:
    """The review reason as read: ``label → target``, or the key."""
    label = doc.get("review_reason_label") or doc.get("review_reason") or ""
    target = doc.get("review_target")
    return f"{label} → {target}" if target else label


def create_recent_completions_table(status_data: Dict, limit: int = 5) -> Table:
    """
    Create table of recent completions

    Args:
        status_data: Status data from progress monitor
        limit: Maximum number of completions to show

    Returns:
        Rich Table object
    """
    table = Table(
        title="Recent Completions", show_header=True, header_style="bold green"
    )
    table.add_column("Document ID", style="cyan", width=60)
    table.add_column("Status", width=10)
    table.add_column("Review", width=28)
    table.add_column("Duration", justify="right", width=12)

    completed = status_data.get("completed", [])

    # Sort by end_time (most recent first). The key is coerced to `str` so the
    # comparison has a total order whatever a producer of `status_data` put under
    # the key: a batch mixing a `datetime` with the `""` substituted for an absent
    # end time raised `'<' not supported between instances of 'datetime.datetime'
    # and 'str'` here, and since both callers catch broadly the user saw
    # `idp-cli status` exit 1 with that message instead of the table. The
    # `_batch_status_to_display_dicts` mapper now normalises to ISO 8601 strings, so
    # this coercion is a no-op on that path; it is here so that this function cannot
    # be made to raise by a caller that does not.
    sorted_completed = sorted(
        completed, key=lambda x: str(x.get("end_time", "") or ""), reverse=True
    )[:limit]

    for doc in sorted_completed:
        duration = doc.get("duration", 0)
        doc_id = doc.get("document_id", "unknown")

        # Truncate if still too long for display
        if len(doc_id) > 58:
            doc_id = doc_id[:55] + "..."

        # A table cell is read as markup: escaped, so an id or queue name holding
        # brackets is printed rather than taken for a style tag.
        table.add_row(
            escape(doc_id),
            "✓ Success",
            escape(review_cell(doc)),
            f"{duration:.1f}s",
            style="green",
        )

    if not sorted_completed:
        table.add_row("No completions yet", "", "", "", style="dim")

    return table


def create_failures_table(status_data: Dict) -> Table:
    """
    Create table of failed documents

    Args:
        status_data: Status data from progress monitor

    Returns:
        Rich Table object
    """
    table = Table(
        title="Rejected / Failed Documents", show_header=True, header_style="bold red"
    )
    table.add_column("Document ID", style="cyan", width=60)
    table.add_column("Error", width=60)

    failed = status_data.get("failed", [])

    for doc in failed:
        doc_id = doc.get("document_id", "unknown")
        error = doc.get("error", "Unknown error")

        # Truncate if still too long
        if len(doc_id) > 58:
            doc_id = doc_id[:55] + "..."
        if len(error) > 58:
            error = error[:55] + "..."

        table.add_row(escape(doc_id), escape(error), style="red")

    if not failed:
        table.add_row("No failures", "", style="dim")

    return table


def create_statistics_panel(stats: Dict) -> Panel:
    """
    Create statistics panel

    Args:
        stats: Statistics dictionary from progress monitor

    Returns:
        Rich Panel object
    """
    content = f"""[bold]Total Documents:[/bold] {stats["total"]}
[green]Completed:[/green] {stats["completed"]}
[red]Failed:[/red] {stats["failed"]}
[yellow]Running:[/yellow] {stats["running"]}
Queued: {stats["queued"]}
[magenta]Awaiting Review:[/magenta] {stats.get("awaiting_review", 0)}

[bold]Completion:[/bold] {stats["completion_percentage"]:.1f}%
[bold]Success Rate:[/bold] {stats["success_rate"]:.1f}%
[bold]Avg Duration:[/bold] {stats["avg_duration_seconds"]:.1f}s"""

    return Panel(content, title="Statistics", border_style="blue")


def display_status_table(status_data: Dict):
    """
    Display status as a single table (non-live mode)

    Args:
        status_data: Status data from progress monitor
    """
    console.print()
    console.print(create_status_table(status_data))
    console.print()

    # Show failures if any
    if status_data.get("failed"):
        console.print(create_failures_table(status_data))
        console.print()

    awaiting = _awaiting_review(status_data)
    if awaiting:
        _print_awaiting_review(awaiting)


def show_final_summary(status_data: Dict, stats: Dict, elapsed_time: float):
    """
    Show final summary when all documents complete

    Args:
        status_data: Status data from progress monitor
        stats: Statistics dictionary
        elapsed_time: Total elapsed time in seconds
    """
    awaiting = _awaiting_review(status_data)
    console.print()
    if awaiting:
        console.rule(
            "[bold magenta]Batch Processing Finished — Awaiting Human Review",
            style="magenta",
        )
    else:
        console.rule("[bold green]Batch Processing Complete", style="green")
    console.print()

    # Summary table
    summary_table = Table(show_header=False, box=None, padding=(0, 2))
    summary_table.add_column("Metric", style="cyan bold")
    summary_table.add_column("Value", justify="right")

    summary_table.add_row("Total Documents", escape(str(stats["total"])))
    summary_table.add_row(
        "Completed Successfully", escape(str(stats["completed"])), style="green"
    )
    summary_table.add_row("Failed", escape(str(stats["failed"])), style="red")
    summary_table.add_row(
        "Awaiting Review",
        escape(str(stats.get("awaiting_review", len(awaiting)))),
        style="magenta",
    )
    summary_table.add_row("Success Rate", f"{stats['success_rate']:.1f}%")
    summary_table.add_row("Average Duration", f"{stats['avg_duration_seconds']:.1f}s")
    summary_table.add_row("Total Time", f"{elapsed_time:.1f}s")

    console.print(Panel(summary_table, title="Summary", border_style="green"))
    console.print()

    # Show failed documents if any
    if status_data.get("failed"):
        console.print("[bold red]Failed Documents:[/bold red]")
        for doc in status_data["failed"]:
            doc_id = doc.get("document_id", "unknown")
            error = doc.get("error", "Unknown error")
            console.print(
                f"  • {escape(str(doc_id))}: {escape(str(error))}", style="red"
            )
        console.print()

    if awaiting:
        _print_awaiting_review(awaiting)


def _print_review_result(doc: Dict) -> None:
    """The latest review result and the earlier ones, printed as text.

    Reasons and notes are a reviewer's text: never read as markup.
    """
    console.print(f"Review result: {doc['review_result']}", markup=False)
    if doc.get("review_reason") or doc.get("review_reason_label"):
        console.print(f"Review reason: {review_reason_text(doc)}", markup=False)
    if doc.get("review_note"):
        console.print(f"Review note: {doc['review_note']}", markup=False)
    if doc.get("reviewed_by") or doc.get("reviewed_at"):
        console.print(
            f"Reviewed by: {doc.get('reviewed_by') or '—'}"
            f" at {doc.get('reviewed_at') or '—'}",
            markup=False,
        )
    earlier = doc.get("review_results") or []
    if earlier:
        console.print(f"Earlier reviews: {len(earlier)}")
        for entry in earlier:
            line = (
                f"  {entry.get('reviewed_at') or '—'}  {entry.get('review_result')}"
                f"  {entry.get('reviewed_by') or '—'}"
            )
            reason = review_reason_text(entry)
            if reason:
                line += f"  {reason}"
            if entry.get("review_note"):
                line += f"  “{entry['review_note']}”"
            console.print(line, markup=False)


def _print_awaiting_review(awaiting: list) -> None:
    """Say how many documents wait for a reviewer, which ones, and where to work them."""
    console.print(
        f"[bold magenta]{len(awaiting)} document(s) awaiting human review.[/bold magenta] "
        f"{REVIEW_LOCATION_HINT}"
    )
    for doc in awaiting:
        console.print(
            f"  • {escape(str(doc.get('document_id', 'unknown')))}", style="magenta"
        )
    console.print()


def show_batch_submission_summary(results: Dict):
    """
    Show summary after batch submission

    Args:
        results: Results dictionary from batch processor
    """
    console.print()

    if results["uploaded"] > 0:
        console.print(
            f"✓ Uploaded {escape(str(results['uploaded']))} documents to InputBucket",
            style="green",
        )

    if results["queued"] > 0:
        console.print(
            f"✓ Sent {escape(str(results['queued']))} messages to processing queue",
            style="green",
        )

    if results["failed"] > 0:
        console.print(
            f"✗ Failed to process {escape(str(results['failed']))} documents",
            style="red",
        )

    console.print()
    console.print(
        f"Batch ID: [bold cyan]{escape(str(results['batch_id']))}[/bold cyan]"
    )
    console.print()


def _region_flag(region: Optional[str]) -> str:
    """`` --region <region>`` for a hint, or nothing when the command was given none.

    A command run with ``--region`` reads the stack in that Region; a hint without
    it reads the stack in the default Region, which is another stack or none.
    """
    return f" --region {escape(str(region))}" if region else ""


def show_monitoring_instructions(
    stack_name: str, batch_id: str, region: Optional[str] = None
):
    """
    Show instructions for monitoring progress

    Args:
        stack_name: CloudFormation stack name
        batch_id: Batch identifier
        region: The Region the command was given, named in the hint when set
    """
    # Escaped: an id or stack name holding brackets would otherwise be read as a
    # style tag and dropped from the command the user copies.
    stack, batch = escape(str(stack_name)), escape(str(batch_id))
    where = _region_flag(region)
    console.print("To monitor progress:")
    console.print(
        f"  [cyan]idp-cli status --stack-name {stack}{where} --batch-id {batch}[/cyan]",
        soft_wrap=True,
    )
    console.print()
    console.print("Or to wait for completion:")
    console.print(
        f"  [cyan]idp-cli status --stack-name {stack}{where} --batch-id {batch} "
        "--wait[/cyan]",
        soft_wrap=True,
    )
    console.print()


def show_test_result_instructions(
    stack_name: str, test_run_id: str, region: Optional[str] = None
):
    """
    Show how to read a test run's results

    A test run is scored after its documents finish, by ``test-result``, which
    takes the run's id as ``--test-run-id``.

    Args:
        stack_name: CloudFormation stack name
        test_run_id: The test run's id
        region: The Region the command was given, named in the hint when set
    """
    console.print("To get the test run's results once it is evaluated:")
    console.print(
        f"  [cyan]idp-cli test-result --stack-name {escape(str(stack_name))}"
        f"{_region_flag(region)} --test-run-id {escape(str(test_run_id))} "
        "--wait[/cyan]",
        soft_wrap=True,
    )
    console.print()


def show_document_monitoring_instructions(
    stack_name: str, document_ids: List[str], region: Optional[str] = None
):
    """
    Show how to check documents that were watched without a batch id

    ``status --batch-id`` reads a batch id, so a document id passed to it answers
    "Batch not found"; each document is checked with ``--document-id`` instead.

    Args:
        stack_name: CloudFormation stack name
        document_ids: The documents watched
        region: The Region the command was given, named in the hint when set
    """
    shown = document_ids[:MAX_DOCUMENT_HINTS]
    console.print(
        "To check a document:" if len(shown) == 1 else "To check each document:"
    )
    for document_id in shown:
        # soft_wrap: a document id is long enough that a wrapped line would paste
        # as two commands.
        console.print(
            f"  [cyan]idp-cli status --stack-name {escape(str(stack_name))}"
            f"{_region_flag(region)} --document-id {escape(document_id)}[/cyan]",
            soft_wrap=True,
        )
    hidden = len(document_ids) - len(shown)
    if hidden > 0:
        console.print(f"  [dim]... and {escape(str(hidden))} more, the same way[/dim]")
    console.print()
    console.print("Add [cyan]--wait[/cyan] to wait for a document to finish.")
    console.print()


def show_monitoring_header(batch_id: str, kind: str = "Batch"):
    """
    Show monitoring session header

    Args:
        batch_id: Batch identifier, or the label of the documents watched
        kind: What is watched, ``Batch`` or ``Documents``
    """
    console.print()
    console.rule(
        f"[bold blue]Monitoring {escape(kind)}: {escape(batch_id)}", style="blue"
    )
    console.print()
    console.print(
        "[dim]Press Ctrl+C to stop monitoring (processing will continue)[/dim]"
    )
    console.print()


def create_live_display(
    batch_id: str,
    status_data: Dict,
    stats: Dict,
    elapsed_time: float,
    kind: str = "Batch",
) -> Table:
    """
    Create complete live display layout

    Args:
        batch_id: Batch identifier, or the label of the documents watched
        kind: What is watched, ``Batch`` or ``Documents``
        status_data: Status data from progress monitor
        stats: Statistics dictionary
        elapsed_time: Elapsed time in seconds

    Returns:
        Rich Table containing the full display
    """
    # Create main layout table
    layout = Table.grid(padding=1)
    layout.add_column(justify="left")

    # Header
    header = Text(f"Monitoring {kind}: {batch_id}", style="bold blue")
    layout.add_row(Panel(header, border_style="blue"))

    # Progress bar
    total = stats["total"]
    completed = _settled_count(status_data)
    progress_text = f"Overall Progress: {completed}/{total} ({stats['completion_percentage']:.1f}%) • Elapsed: {elapsed_time:.0f}s"
    layout.add_row(Panel(progress_text, border_style="green"))

    # Status summary
    layout.add_row(create_status_table(status_data))

    # Recent completions (stacked vertically for more horizontal space)
    layout.add_row(create_recent_completions_table(status_data))

    # Failed documents (stacked below completions)
    layout.add_row(create_failures_table(status_data))

    # Footer
    if not stats["all_complete"]:
        footer = "[dim]Press Ctrl+C to stop monitoring (processing continues in background)[/dim]"
        layout.add_row(Panel(footer, border_style="dim"))

    return layout


#: The progress buckets of a `status_data` dict, in the order a single-document
#: verdict reads them. Same names as `idp_sdk.models.DocumentBucket`, and the same
#: precedence `derive_exit_code` uses: a completed document outranks a failed one,
#: either outranks one waiting for a reviewer, and all three outrank work still in
#: flight. Spelled here rather than imported because this module depends
#: on nothing but `rich` and the dict `cli.py` hands it; `test_display_module.py`
#: asserts the two spellings and the two precedences agree.
_BUCKETS_IN_PRECEDENCE_ORDER = (
    "completed",
    "failed",
    "awaiting_review",
    "running",
    "queued",
)


def _single_document(status_data: Dict) -> tuple[Dict | None, str | None]:
    """The document a `total == 1` result is about, and the bucket holding it.

    The bucket is the producer's verdict. `idp_sdk`'s progress monitor chooses it,
    and for `NOT_FOUND` it is the *only* authority: within
    `NOT_FOUND_GRACE_SECONDS` of a batch's submission that status means the
    tracking row is still in flight (queued) and past the window it means there
    will never be one (failed), and only the SDK holds the submission time that
    separates them. So nothing here re-derives a verdict from the status string.

    Returns `(None, None)` when no bucket holds anything, which is a
    single-document lookup that found nothing (#1230).
    """
    for bucket in _BUCKETS_IN_PRECEDENCE_ORDER:
        docs = status_data.get(bucket)
        if docs:
            return docs[0], bucket
    return None, None


def format_status_json(status_data: Dict, stats: Dict) -> str:
    """
    Format status data as JSON for programmatic use

    Args:
        status_data: Status data from progress monitor
        stats: Statistics dictionary

    Returns:
        JSON string
    """
    # For single document, return simplified format
    if stats["total"] == 1:
        doc, bucket = _single_document(status_data)

        if doc:
            result = {
                "document_id": doc.get("document_id"),
                "status": doc.get("status"),
                "duration": doc.get("duration", 0),
                "start_time": doc.get("start_time", ""),
                "end_time": doc.get("end_time", ""),
                "review_status": doc.get("review_status"),
            }
            # Present when the document was placed in a review queue and the
            # stack records the queue, what placed it there, the reason its
            # reviewer reads and the policy rules it failed.
            for key in (
                "review_queue",
                "routed_by",
                "routing_reason",
                *REVIEW_RESULT_KEYS,
                "review_results",
            ):
                if doc.get(key):
                    result[key] = doc[key]
            if doc.get("policy_failure_count"):
                result["policy_failures"] = doc.get("policy_failures") or []
                result["policy_failure_count"] = doc["policy_failure_count"]

            # Bucket-specific fields. Keyed off the bucket, not off `status`: a
            # list of status literals here is a second verdict, and it disagreed
            # with the bucket for every status the list did not name -- a settled
            # `NOT_FOUND` is in the `failed` bucket and carries the error saying
            # the document has no tracking row, and that error used to be dropped
            # from the payload because `NOT_FOUND` is not spelled "FAILED"
            # (#1344).
            if bucket == "completed":
                result["num_sections"] = doc.get("num_sections", 0)
            elif bucket == "failed":
                result["error"] = doc.get("error", "Unknown error")
                result["failed_step"] = doc.get("failed_step", "Unknown")
            elif bucket in ("running", "awaiting_review"):
                # A held document read as running before it had its own bucket,
                # so it keeps the key a script may already read.
                result["current_step"] = doc.get("current_step", doc.get("status"))

            # One authority for the code, shared with the table output, so
            # `--format json` and the default output cannot disagree about the
            # same document. Deriving it again from status literals is what made
            # them disagree, for a document whose bucket is terminal while its
            # status string is not one of the three the derivation named:
            # `REDACTED_SUPERSEDED` in `completed`, and a settled `NOT_FOUND`,
            # `QUARANTINED` or `MALWARE_SCAN_FAILED` in `failed`, all exited 2
            # here -- "keep polling" -- while the table output answered 0 or 1.
            result["exit_code"] = derive_exit_code(status_data, stats)

            return json.dumps(result, indent=2)

        # A single-document lookup that found nothing must not fall through to the
        # batch summary. It did, and the summary derives its code from
        # `all_complete`, so `status --document-id <typo> --format json` answered
        # `exit_code: 0` — nothing was measured and the caller was told the document
        # succeeded (#1230). `show_final_status_summary` has no such fall-through and
        # answers UNKNOWN / 2 for the same input; 2 is this CLI's code for "outcome
        # not established", so the two paths now agree.
        #
        # The code is asked for rather than written as a 2, like every other
        # exit-code site in this module. It is a 2 for every input that reaches
        # here -- no bucket holds a document, so the resolver finds none -- and a
        # fourth site agreeing today with a rule it restates is the shape the other
        # three were in.
        return json.dumps(
            {
                "document_id": None,
                "status": "UNKNOWN",
                "error": "No document found matching the search criteria",
                "exit_code": derive_exit_code(status_data, stats),
            },
            indent=2,
        )

    # For batch, return full summary
    result = {
        "total": stats["total"],
        "completed": stats["completed"],
        "failed": stats["failed"],
        "running": stats["running"],
        "queued": stats["queued"],
        "awaiting_review": stats.get("awaiting_review", 0),
        "completion_percentage": stats["completion_percentage"],
        "success_rate": stats["success_rate"],
        "avg_duration_seconds": stats["avg_duration_seconds"],
        "all_complete": stats["all_complete"],
    }

    # Same single authority as the single-document arm above. This arm used to
    # restate the rule inline, which happened to agree -- measured identical over
    # every batch shape -- but a second statement of a rule agreeing today is the
    # state both #1230 and #1344 started from.
    result["exit_code"] = derive_exit_code(status_data, stats)

    return json.dumps(result, indent=2)


def derive_exit_code(status_data: Dict, stats: Dict) -> int:
    """The exit code a status result implies. Derives; prints nothing.

    0 every document completed, 1 at least one failed, 2 the outcome is not
    established (still running, waiting for a human reviewer, or nothing was
    found).

    A batch that has settled with documents awaiting review answers 2, not 0:
    its processing has finished, which is what ends `--monitor` and `--wait`, but
    "every document completed" is not yet true, and a pipeline reading the exit
    status must not take the review outcome for granted. A failure still answers
    1, since that outcome is established whatever the reviewers decide.

    Split out of `show_final_status_summary` so that a caller can have the code
    without the "FINAL STATUS:" line. `_monitor_progress` is that caller: it needs
    the code for `status --wait` to exit on, and it has already printed a summary
    panel of its own — and two of its three callers discard the code, so printing
    "Exit Code: 1" from there would state an exit code that contradicts `$?` for
    `process --monitor` and `rerun --monitor`.

    The rule lives here once, and both arms of `format_status_json` now ask for it
    rather than restating it. Two implementations of it is how the polled and waited
    forms of `status` came to disagree in the first place (#1230), and how the JSON
    and table outputs came to disagree again about four document statuses -- a
    settled `NOT_FOUND`, `QUARANTINED`, `MALWARE_SCAN_FAILED` and
    `REDACTED_SUPERSEDED` (#1344). The single-document arm reads the bucket through
    `_single_document`, the same resolver `format_status_json` and
    `show_final_status_summary` read, rather than walking the buckets a third time
    in a third order.

    """
    if stats["total"] == 1:
        _, bucket = _single_document(status_data)
        if bucket == "completed":
            return 0
        if bucket == "failed":
            return 1
        return 2

    if stats["all_complete"]:
        if stats["failed"] > 0:
            return 1
        if stats.get("awaiting_review", 0) > 0:
            return 2
        return 0
    return 2


def show_final_status_summary(status_data: Dict, stats: Dict) -> int:
    """
    Show final status summary for programmatic use and return exit code

    The code comes from `derive_exit_code`, so this function's printing and the
    code a caller acts on cannot drift apart.

    Args:
        status_data: Status data from progress monitor
        stats: Statistics dictionary

    Returns:
        Exit code (0=success, 1=failure, 2=still processing)
    """
    # The code is derived once, above, so that the line printed here and the value a
    # caller exits on cannot drift apart.
    exit_code = derive_exit_code(status_data, stats)

    # For single document
    if stats["total"] == 1:
        # Same resolver as `format_status_json` and `derive_exit_code`, so the
        # label printed here, the payload the JSON path returns and the code both
        # exit with are all about the same document.
        doc, bucket = _single_document(status_data)
        if bucket == "completed":
            status = "COMPLETED"
        elif bucket == "failed":
            # REJECTED (a reviewer rejected it) shares the failed bucket but is
            # reported by name, never collapsed to FAILED.
            status = "REJECTED" if doc and doc.get("status") == "REJECTED" else "FAILED"
        else:
            # Running, queued, or nothing found at all. The bucket does not name
            # the stage, so the document's own status does.
            status = doc.get("status", "UNKNOWN") if doc else "UNKNOWN"

        duration = doc.get("duration", 0) if doc else 0
        console.print()
        if doc and doc.get("review_queue"):
            console.print(f"Review queue: {doc['review_queue']}", markup=False)
        if doc and doc.get("routed_by"):
            console.print(f"Routed by: {doc['routed_by']}", markup=False)
        # The reason is a routing rule's text with the document's values in it:
        # printed as text, never read as markup.
        if doc and doc.get("routing_reason"):
            console.print(f"Reason: {doc['routing_reason']}", markup=False)
        if doc and doc.get("policy_failure_count"):
            console.print(
                f"Failed policy rules: {escape(str(doc['policy_failure_count']))}"
            )
        if doc and doc.get("review_result"):
            _print_review_result(doc)
        console.print(
            f"FINAL STATUS: {escape(status)} | Duration: {duration:.1f}s | "
            f"Exit Code: {escape(str(exit_code))}"
        )
        return exit_code

    # For batch
    awaiting_review = stats.get("awaiting_review", 0)
    if stats["all_complete"]:
        if stats["failed"] > 0:
            status = f"COMPLETED WITH FAILURES ({stats['failed']} failed)"
            if awaiting_review > 0:
                status += f", {awaiting_review} awaiting review"
        elif awaiting_review > 0:
            status = f"AWAITING REVIEW ({awaiting_review} awaiting review)"
        else:
            status = "ALL COMPLETED"
    else:
        finished = stats["completed"] + stats["failed"]
        status = f"IN PROGRESS ({finished}/{stats['total']} finished)"

    console.print()
    console.print(
        f"FINAL STATUS: {escape(status)} | Total: {escape(str(stats['total']))} | "
        f"Success Rate: {stats['success_rate']:.1f}% | "
        f"Exit Code: {escape(str(exit_code))}"
    )
    return exit_code
