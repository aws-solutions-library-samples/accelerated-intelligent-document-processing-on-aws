# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Tests for `idp_cli.display`, the module that renders batch/document status.

Most of this module is Rich rendering, but two functions carry decisions a caller
acts on rather than reads. `format_status_json` chooses the process exit code that
`idp-cli status --format json` exits with, and `show_final_status_summary` chooses
the exit code the default (table) output exits with. A wrong code there is the
difference between a CI pipeline passing and failing on a document that failed, so
the exit code of every single-document and batch shape is asserted here, and the
two functions are additionally compared against each other on the same input.
Both now ask `derive_exit_code` for the answer, so the comparison is a guard on
that staying true rather than a record of where they differ: it is exhaustive over
every status the SDK's enum admits in every bucket, because the two divergences it
caught last were in a list of status literals that was missing some, and a table of
hand-picked cases is what let them sit.

Two rendering conventions are used deliberately.

For anything whose value is the text an operator reads, the returned Rich object
(or the module console's output) is rendered through a 200-column non-terminal
`Console` and the assertion is on the resulting text -- that is what a reader
actually sees, including the style markup being resolved away.

For truncation, ordering and row counts the assertion is on the table's cell
values instead, because rendering cannot answer those questions: a 60-column
table column pads short cells and wraps long ones, so a rendered row cannot
distinguish an id `display.py` truncated to 55 characters plus an ellipsis from
one Rich wrapped for the column. The cells are where `display.py`'s own decision
is visible.

`display.py` has its own module-level `console`, which the autouse fixture in
`conftest.py` does not pin (that one covers `idp_cli.cli`), so it is pinned here.
"""

import json

import pytest
from rich.console import Console, RenderableType

from idp_cli import display

# Eight statuses the SDK buckets as running. `format_status_json` consults no status
# list -- `current_step` follows the `running` bucket, whose membership is
# `idp_sdk.models.base.IN_FLIGHT_DOCUMENT_STATES` and is wider than these eight -- so
# this tuple is a sample of that bucket for the per-status assertions below, not a
# definition of anything. The capability tests at the end of the file are what cover
# the bucket as a whole, from the enum.
IN_PROGRESS_STATUSES = (
    "RUNNING",
    "CLASSIFYING",
    "EXTRACTING",
    "ASSESSING",
    "RULE_VALIDATION",
    "RULE_VALIDATION_ORCHESTRATOR",
    "SUMMARIZING",
    "EVALUATING",
)


@pytest.fixture(autouse=True)
def pinned_display_console(monkeypatch):
    """
    Pin `display.console` to a 200-column non-terminal console.

    Without this the module console detects the environment: no tty means Rich
    falls back to 80 columns and ellipsizes the wider table columns, and
    `FORCE_COLOR=1` (or a pty, as some CI runners provide) puts ANSI escapes
    between a label and its value. Either one makes a content assertion fail for
    a reason that has nothing to do with the code under test.
    """
    console = Console(width=200, force_terminal=False)
    monkeypatch.setattr(display, "console", console)
    return console


def _render(renderable: RenderableType) -> str:
    """Render a Rich object to plain text the way an operator would see it."""
    out = Console(width=200, force_terminal=False)
    with out.capture() as capture:
        out.print(renderable)
    return capture.get()


def _cells(table, column: int) -> list[str]:
    """The raw cell values of one table column, before Rich lays them out."""
    return [str(cell) for cell in table.columns[column]._cells]


def _doc(**overrides) -> dict:
    """A document status dict shaped like the ones the status commands build."""
    doc = {
        "document_id": "batch-1/invoice.pdf",
        "status": "COMPLETED",
        "duration": 12.5,
        "start_time": "2025-01-10T10:00:00Z",
        "end_time": "2025-01-10T10:05:00Z",
    }
    doc.update(overrides)
    return doc


def _status_data(
    total=0, completed=(), running=(), queued=(), failed=(), awaiting_review=()
) -> dict:
    return {
        "total": total,
        "completed": list(completed),
        "running": list(running),
        "queued": list(queued),
        "failed": list(failed),
        "awaiting_review": list(awaiting_review),
    }


def _stats(
    total=0,
    completed=0,
    failed=0,
    running=0,
    queued=0,
    completion_percentage=0.0,
    success_rate=0.0,
    avg_duration_seconds=0.0,
    all_complete=False,
    awaiting_review=0,
) -> dict:
    return {
        "total": total,
        "completed": completed,
        "failed": failed,
        "running": running,
        "queued": queued,
        "awaiting_review": awaiting_review,
        "completion_percentage": completion_percentage,
        "success_rate": success_rate,
        "avg_duration_seconds": avg_duration_seconds,
        "all_complete": all_complete,
    }


# ---------------------------------------------------------------------------
# create_progress_bar
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_progress_bar_counts_both_terminal_buckets_as_finished():
    """
    "Finished" is completed plus failed, not completed alone.

    A bar that only counts successes never reaches 100% on a batch with a failure,
    so the caller's live display sits at less than full forever while nothing is
    still running.
    """
    status_data = _status_data(
        total=10, completed=[_doc()] * 3, failed=[_doc()] * 2, running=[_doc()] * 5
    )

    progress = display.create_progress_bar(status_data)

    task = progress.tasks[0]
    assert task.description == "Overall Progress"
    assert task.total == 10
    assert task.completed == 5


@pytest.mark.unit
def test_progress_bar_on_an_empty_batch_has_no_work_and_does_not_divide():
    """A zero-document batch must produce a bar, not a ZeroDivisionError."""
    progress = display.create_progress_bar(_status_data(total=0))

    task = progress.tasks[0]
    assert task.total == 0
    assert task.completed == 0


@pytest.mark.unit
def test_progress_bar_renders_through_the_module_console(pinned_display_console):
    """The bar is wired to the module console, which is what the caller prints to."""
    progress = display.create_progress_bar(_status_data(total=4, completed=[_doc()]))

    assert progress.console is pinned_display_console


# ---------------------------------------------------------------------------
# create_status_table
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_status_table_percentages_are_shares_of_the_total():
    status_data = _status_data(
        total=8,
        completed=[_doc()] * 4,
        running=[_doc()] * 2,
        queued=[_doc()],
        failed=[_doc()],
    )

    table = display.create_status_table(status_data)

    assert _cells(table, 0) == [
        "✓ Completed",
        "⟳ Running",
        "⏸ Queued",
        "✗ Failed",
        "◐ Awaiting Review",
    ]
    assert _cells(table, 1) == ["4", "2", "1", "1", "0"]
    assert _cells(table, 2) == ["50.0%", "25.0%", "12.5%", "12.5%", "0.0%"]


@pytest.mark.unit
def test_status_table_is_empty_when_the_total_is_zero():
    """
    The early return on `total == 0` is what keeps the percentage division safe.

    An empty batch is a real state -- `status --batch-id` on a batch whose
    documents have not been recorded yet -- so this must render an empty table
    rather than raise ZeroDivisionError out of the command.
    """
    table = display.create_status_table(_status_data(total=0))

    assert table.row_count == 0
    assert len(table.columns) == 3
    assert "Status Summary" in _render(table)


@pytest.mark.unit
def test_status_table_renders_the_counts_an_operator_reads():
    status_data = _status_data(total=2, completed=[_doc()], failed=[_doc()])

    rendered = _render(display.create_status_table(status_data))

    assert "Status Summary" in rendered
    assert "Completed" in rendered
    assert "50.0%" in rendered


# ---------------------------------------------------------------------------
# create_recent_completions_table
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_recent_completions_are_newest_first_and_capped_at_the_limit():
    status_data = _status_data(
        total=3,
        completed=[
            _doc(document_id="doc1", end_time="2025-01-10T10:00:00Z"),
            _doc(document_id="doc2", end_time="2025-01-10T10:05:00Z"),
            _doc(document_id="doc3", end_time="2025-01-10T10:03:00Z"),
        ],
    )

    table = display.create_recent_completions_table(status_data, limit=2)

    assert _cells(table, 0) == ["doc2", "doc3"]


@pytest.mark.unit
def test_recent_completions_defaults_to_five_rows():
    status_data = _status_data(
        total=7,
        completed=[
            _doc(document_id=f"doc{i}", end_time=f"2025-01-10T10:0{i}:00Z")
            for i in range(7)
        ],
    )

    table = display.create_recent_completions_table(status_data)

    assert table.row_count == 5
    assert _cells(table, 0) == ["doc6", "doc5", "doc4", "doc3", "doc2"]


@pytest.mark.unit
def test_recent_completions_truncates_an_over_long_document_id():
    """
    Document ids are S3 keys and can be far wider than the 60-column column.

    The cut is asserted on the cell rather than the rendered row because Rich
    would wrap an untruncated id across two lines, which reads as a pass.
    """
    long_id = "batch-1/" + "x" * 90
    status_data = _status_data(total=1, completed=[_doc(document_id=long_id)])

    table = display.create_recent_completions_table(status_data)

    (cell,) = _cells(table, 0)
    assert cell == long_id[:55] + "..."
    assert len(cell) == 58


@pytest.mark.unit
@pytest.mark.parametrize("length", [57, 58])
def test_recent_completions_keeps_an_id_at_or_below_the_threshold_intact(length):
    """58 characters is the boundary: `> 58` truncates, so 58 itself survives."""
    doc_id = "d" * length
    table = display.create_recent_completions_table(
        _status_data(total=1, completed=[_doc(document_id=doc_id)])
    )

    assert _cells(table, 0) == [doc_id]


@pytest.mark.unit
def test_recent_completions_shows_a_placeholder_row_when_there_are_none():
    """
    An empty table with only a header reads as a broken display, so a row says so.

    The `completed` key is absent here as well as empty, which is the `.get`
    default path -- a caller that built the dict from a partial lookup.
    """
    table = display.create_recent_completions_table({"total": 0})

    assert _cells(table, 0) == ["No completions yet"]
    assert "No completions yet" in _render(table)


@pytest.mark.unit
def test_recent_completions_falls_back_when_a_document_has_no_id_or_duration():
    table = display.create_recent_completions_table(
        _status_data(total=1, completed=[{"end_time": "2025-01-10T10:00:00Z"}])
    )

    assert _cells(table, 0) == ["unknown"]
    assert _cells(table, 1) == ["✓ Success"]
    # Review column: a document that was never routed to a review queue.
    assert _cells(table, 2) == ["—"]
    assert _cells(table, 3) == ["0.0s"]


@pytest.mark.unit
def test_recent_completions_renders_the_duration_to_one_decimal():
    table = display.create_recent_completions_table(
        _status_data(total=1, completed=[_doc(duration=123.456)])
    )

    assert _cells(table, 3) == ["123.5s"]


@pytest.mark.unit
def test_recent_completions_shows_the_review_status_of_a_routed_document():
    table = display.create_recent_completions_table(
        _status_data(total=1, completed=[_doc(review_status="rejected")])
    )

    assert _cells(table, 2) == ["rejected"]


@pytest.mark.unit
def test_recent_completions_names_the_review_queue_when_it_is_recorded():
    table = display.create_recent_completions_table(
        _status_data(
            total=1,
            completed=[_doc(review_status="complete", review_queue="Claims")],
        )
    )

    assert _cells(table, 2) == ["complete (Claims)"]
    assert "complete (Claims)" in _render(table)


@pytest.mark.unit
def test_recent_completions_shows_a_dash_for_a_document_that_was_never_routed():
    table = display.create_recent_completions_table(
        _status_data(total=1, completed=[_doc(review_queue="Claims")])
    )

    assert _cells(table, 2) == ["—"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("routed_by", "text"),
    [
        (
            {"ruleId": "claims-over-1000", "ruleLabel": "Claims over 1000"},
            "rule 'Claims over 1000'",
        ),
        ({"ruleId": "claims-over-1000", "ruleLabel": ""}, "rule 'claims-over-1000'"),
        (
            {"tableId": "review-routing", "ruleId": ""},
            "the routing table's default outcome",
        ),
        (
            {
                "ruleId": "r1",
                "ruleLabel": "Bank checks",
                "fallbackReason": "queue_missing",
            },
            "rule 'Bank checks' (fell back to the Default queue: queue_missing)",
        ),
        (None, ""),
        ({}, ""),
        ("claims", ""),
    ],
)
def test_routed_by_is_said_in_a_line(routed_by, text):
    assert display.routed_by_text(routed_by) == text


@pytest.mark.unit
def test_json_for_one_document_carries_its_queue_and_what_placed_it_there():
    doc = _doc(
        status="COMPLETED",
        num_sections=1,
        review_status="in_review",
        review_queue="Claims",
        routed_by="rule 'Claims over 1000'",
    )
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    )

    assert payload["review_queue"] == "Claims"
    assert payload["routed_by"] == "rule 'Claims over 1000'"


@pytest.mark.unit
def test_json_for_one_document_has_no_routing_keys_when_nothing_is_recorded():
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[_doc(num_sections=1)]),
            _stats(total=1, completed=1),
        )
    )

    assert "review_queue" not in payload and "routed_by" not in payload
    assert not {"routing_reason", "policy_failures", "policy_failure_count"} & set(
        payload
    )


_POLICY_FAILURES = [
    {
        "rule_id": "claims.max_amount",
        "policy": "claims",
        "name": "max_amount",
        "reason": "The amount is over the policy limit.",
        "pages": [2, 3],
    }
]


@pytest.mark.unit
def test_json_for_one_document_carries_its_reason_and_failed_policy_rules():
    doc = _doc(
        status="COMPLETED",
        num_sections=1,
        review_status="in_review",
        review_queue="Claims",
        routed_by="rule 'Claims over 1000'",
        routing_reason="Total 1200 is over 1000",
        policy_failures=_POLICY_FAILURES,
        policy_failure_count=14,
    )
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    )

    assert payload["routing_reason"] == "Total 1200 is over 1000"
    assert payload["policy_failures"] == _POLICY_FAILURES
    # Of every failed policy rule: the list holds the first of them.
    assert payload["policy_failure_count"] == 14


@pytest.mark.unit
def test_json_for_one_document_with_a_reason_and_no_failed_policy_rule():
    doc = _doc(num_sections=1, review_status="in_review", routing_reason="Check it")
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    )

    assert payload["routing_reason"] == "Check it"
    assert "policy_failures" not in payload and "policy_failure_count" not in payload


@pytest.mark.unit
def test_the_final_summary_of_one_document_prints_its_reason_and_failed_rules(capsys):
    doc = _doc(
        review_status="in_review",
        review_queue="Claims",
        routed_by="rule 'R'",
        routing_reason="Total 1200 is over 1000",
        policy_failures=_POLICY_FAILURES,
        policy_failure_count=14,
    )

    display.show_final_status_summary(
        _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
    )

    out = capsys.readouterr().out
    assert "Reason: Total 1200 is over 1000" in out
    assert "Failed policy rules: 14" in out
    assert (
        out.index("Routed by")
        < out.index("Reason:")
        < out.index("Failed policy rules")
        < out.index("FINAL STATUS")
    )


@pytest.mark.unit
def test_a_reason_is_printed_as_text_not_as_markup(capsys):
    """It holds a routing rule's text and extracted values; brackets in either
    are characters, not console styling."""
    doc = _doc(review_status="in_review", routing_reason="Code [bold]A1[/bold] [x]")

    display.show_final_status_summary(
        _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
    )

    assert "Reason: Code [bold]A1[/bold] [x]" in capsys.readouterr().out


@pytest.mark.unit
def test_the_final_summary_of_one_document_prints_its_queue_and_what_placed_it(capsys):
    doc = _doc(review_status="in_review", review_queue="Claims", routed_by="rule 'R'")

    display.show_final_status_summary(
        _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
    )

    out = capsys.readouterr().out
    assert "Review queue: Claims" in out
    assert "Routed by: rule 'R'" in out
    assert out.index("Review queue") < out.index("FINAL STATUS")


@pytest.mark.unit
def test_the_final_summary_prints_the_review_result_note_and_earlier_reviews(capsys):
    """Reasons and notes are a reviewer's text: printed as text, not markup."""
    doc = _doc(
        review_status="complete",
        review_result="accepted",
        review_reason="verified",
        review_reason_label="Verified [bold]ok[/bold]",
        review_note="Called [x] the customer",
        reviewed_by="second@example.com",
        reviewed_at="2026-12-01T10:00:00Z",
        review_results=[
            {
                "review_result": "rerouted",
                "review_reason": "fraud_team",
                "review_reason_label": "Reroute to Fraud team",
                "review_target": "Fraud team",
                "review_note": "Signature looks altered",
                "reviewed_by": "first@example.com",
                "reviewed_at": "2026-12-01T09:00:00Z",
                "review_queue": "default",
            }
        ],
    )

    display.show_final_status_summary(
        _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
    )

    out = capsys.readouterr().out
    assert "Review result: accepted" in out
    assert "Review reason: Verified [bold]ok[/bold]" in out
    assert "Review note: Called [x] the customer" in out
    assert "Reviewed by: second@example.com at 2026-12-01T10:00:00Z" in out
    assert "Earlier reviews: 1" in out
    assert "rerouted" in out and "Reroute to Fraud team → Fraud team" in out
    assert "Signature looks altered" in out
    assert out.index("Review result") < out.index("FINAL STATUS")


@pytest.mark.unit
def test_the_json_of_one_document_carries_its_review_result():
    import json

    doc = _doc(
        num_sections=1,
        review_status="complete",
        review_result="rerouted",
        review_reason="fraud_team",
        review_target="Fraud team",
    )
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    )
    assert (
        payload["review_result"],
        payload["review_reason"],
        payload["review_target"],
    ) == ("rerouted", "fraud_team", "Fraud team")
    assert "review_note" not in payload


@pytest.mark.unit
def test_the_review_cell_names_the_latest_result():
    assert (
        display.review_cell(
            {
                "review_status": "complete",
                "review_queue": "Fraud",
                "review_result": "rerouted",
            }
        )
        == "complete (Fraud) · rerouted"
    )


@pytest.mark.unit
def test_the_final_summary_prints_no_routing_line_when_nothing_is_recorded(capsys):
    display.show_final_status_summary(
        _status_data(total=1, completed=[_doc()]), _stats(total=1, completed=1)
    )

    out = capsys.readouterr().out
    assert "Review queue" not in out and "Routed by" not in out
    assert "Reason:" not in out and "Failed policy rules" not in out


# ---------------------------------------------------------------------------
# create_failures_table
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_failures_table_lists_every_failure_with_its_error():
    status_data = _status_data(
        total=2,
        failed=[
            _doc(document_id="doc1", status="FAILED", error="Classification timeout"),
            _doc(document_id="doc2", status="FAILED", error="Invalid format"),
        ],
    )

    table = display.create_failures_table(status_data)

    assert _cells(table, 0) == ["doc1", "doc2"]
    assert _cells(table, 1) == ["Classification timeout", "Invalid format"]
    rendered = _render(table)
    assert "Failed Documents" in rendered
    assert "Classification timeout" in rendered


@pytest.mark.unit
def test_failures_table_truncates_both_the_id_and_the_error():
    """A Bedrock or Textract error message routinely runs past 58 characters."""
    long_id = "y" * 70
    long_error = "z" * 70
    table = display.create_failures_table(
        _status_data(total=1, failed=[_doc(document_id=long_id, error=long_error)])
    )

    assert _cells(table, 0) == [long_id[:55] + "..."]
    assert _cells(table, 1) == [long_error[:55] + "..."]


@pytest.mark.unit
def test_failures_table_shows_a_placeholder_row_when_nothing_failed():
    table = display.create_failures_table({"total": 3})

    assert _cells(table, 0) == ["No failures"]
    assert "No failures" in _render(table)


@pytest.mark.unit
def test_failures_table_falls_back_when_a_failure_carries_no_detail():
    """
    A failure with no error text must still say something.

    `_batch_status_to_display_dicts` sets `error` to `""` when the tracking record
    has none, and an empty string is falsy but is not missing, so this covers the
    absent-key path where the default text is used.
    """
    table = display.create_failures_table(_status_data(total=1, failed=[{}]))

    assert _cells(table, 0) == ["unknown"]
    assert _cells(table, 1) == ["Unknown error"]


# ---------------------------------------------------------------------------
# create_statistics_panel
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_statistics_panel_reports_every_metric_it_is_given():
    stats = _stats(
        total=10,
        completed=6,
        failed=2,
        running=1,
        queued=1,
        completion_percentage=80.0,
        success_rate=75.0,
        avg_duration_seconds=42.55,
    )

    rendered = _render(display.create_statistics_panel(stats))

    assert "Statistics" in rendered
    assert "Total Documents: 10" in rendered
    assert "Completed: 6" in rendered
    assert "Failed: 2" in rendered
    assert "Running: 1" in rendered
    assert "Queued: 1" in rendered
    assert "Completion: 80.0%" in rendered
    assert "Success Rate: 75.0%" in rendered
    assert "Avg Duration: 42.5s" in rendered


# ---------------------------------------------------------------------------
# display_status_table
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_display_status_table_adds_the_failures_table_only_when_something_failed(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.display_status_table(
            _status_data(total=2, completed=[_doc()], failed=[_doc(error="boom")])
        )
    with_failures = capture.get()

    with pinned_display_console.capture() as capture:
        display.display_status_table(_status_data(total=1, completed=[_doc()]))
    without_failures = capture.get()

    assert "Failed Documents" in with_failures
    assert "boom" in with_failures
    assert "Status Summary" in without_failures
    assert "Failed Documents" not in without_failures


# ---------------------------------------------------------------------------
# show_final_summary
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_final_summary_reports_the_totals_and_the_wall_clock(pinned_display_console):
    stats = _stats(
        total=10, completed=8, failed=2, success_rate=80.0, avg_duration_seconds=30.25
    )

    with pinned_display_console.capture() as capture:
        display.show_final_summary(_status_data(total=10), stats, elapsed_time=95.4)
    rendered = capture.get()

    assert "Batch Processing Complete" in rendered
    assert "Total Documents" in rendered
    assert "Completed Successfully" in rendered
    assert "Success Rate" in rendered
    assert "80.0%" in rendered
    assert "30.2s" in rendered
    assert "95.4s" in rendered


@pytest.mark.unit
def test_final_summary_names_each_failed_document_and_its_error(pinned_display_console):
    status_data = _status_data(
        total=2,
        completed=[_doc()],
        failed=[_doc(document_id="doc-bad", status="FAILED", error="OCR timeout")],
    )

    with pinned_display_console.capture() as capture:
        display.show_final_summary(status_data, _stats(total=2), elapsed_time=1.0)
    rendered = capture.get()

    assert "Failed Documents:" in rendered
    assert "• doc-bad: OCR timeout" in rendered


@pytest.mark.unit
def test_final_summary_omits_the_failure_list_when_nothing_failed(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_final_summary(
            _status_data(total=1, completed=[_doc()]), _stats(total=1), elapsed_time=1.0
        )

    assert "Failed Documents:" not in capture.get()


@pytest.mark.unit
def test_final_summary_falls_back_for_a_failure_with_no_detail(pinned_display_console):
    with pinned_display_console.capture() as capture:
        display.show_final_summary(
            _status_data(total=1, failed=[{}]), _stats(total=1), elapsed_time=1.0
        )

    assert "• unknown: Unknown error" in capture.get()


# ---------------------------------------------------------------------------
# show_batch_submission_summary / monitoring headers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_batch_submission_summary_reports_each_non_zero_count(pinned_display_console):
    results = {"uploaded": 3, "queued": 3, "failed": 1, "batch_id": "batch-abc"}

    with pinned_display_console.capture() as capture:
        display.show_batch_submission_summary(results)
    rendered = capture.get()

    assert "✓ Uploaded 3 documents to InputBucket" in rendered
    assert "✓ Sent 3 messages to processing queue" in rendered
    assert "✗ Failed to process 1 documents" in rendered
    assert "Batch ID: batch-abc" in rendered


@pytest.mark.unit
def test_batch_submission_summary_says_only_the_batch_id_when_nothing_happened(
    pinned_display_console,
):
    """
    Every count is conditional, so a no-op submission prints no claims at all.

    A summary that said "Uploaded 0 documents" and "Failed to process 0
    documents" would report a failure that did not happen.
    """
    results = {"uploaded": 0, "queued": 0, "failed": 0, "batch_id": "batch-empty"}

    with pinned_display_console.capture() as capture:
        display.show_batch_submission_summary(results)
    rendered = capture.get()

    assert "Uploaded" not in rendered
    assert "Sent" not in rendered
    assert "Failed" not in rendered
    assert "Batch ID: batch-empty" in rendered


@pytest.mark.unit
def test_monitoring_instructions_print_commands_that_can_be_pasted(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_monitoring_instructions("my-stack", "batch-9")
    rendered = capture.get()

    assert "idp-cli status --stack-name my-stack --batch-id batch-9" in rendered
    assert "idp-cli status --stack-name my-stack --batch-id batch-9 --wait" in rendered
    assert "--region" not in rendered


@pytest.mark.unit
def test_every_hint_names_the_region_the_command_was_given(pinned_display_console):
    """Without it a pasted hint reads the stack in the default Region."""
    with pinned_display_console.capture() as capture:
        display.show_monitoring_instructions("my-stack", "batch-9", "us-west-2")
        display.show_document_monitoring_instructions(
            "my-stack", ["b/a.pdf"], "us-west-2"
        )
        display.show_test_result_instructions("my-stack", "run-1", "us-west-2")
    rendered = capture.get()

    stack = "--stack-name my-stack --region us-west-2"
    assert f"idp-cli status {stack} --batch-id batch-9\n" in rendered
    assert f"idp-cli status {stack} --batch-id batch-9 --wait" in rendered
    assert f"idp-cli status {stack} --document-id b/a.pdf" in rendered
    assert f"idp-cli test-result {stack} --test-run-id run-1 --wait" in rendered


@pytest.mark.unit
def test_the_test_result_hint_names_the_run_by_its_test_run_id(
    pinned_display_console,
):
    """``test-result`` takes ``--test-run-id``; it has no ``--batch-id``."""
    with pinned_display_console.capture() as capture:
        display.show_test_result_instructions("my-stack", "fake-w2-20261225-010203")
    rendered = capture.get()

    assert (
        "idp-cli test-result --stack-name my-stack "
        "--test-run-id fake-w2-20261225-010203 --wait"
    ) in rendered
    assert "--batch-id" not in rendered
    assert "--region" not in rendered


@pytest.mark.unit
def test_document_monitoring_instructions_name_each_document(pinned_display_console):
    """Documents watched without a batch are checked with ``--document-id``:
    ``--batch-id <document id>`` answers "Batch not found" (#3008)."""
    with pinned_display_console.capture() as capture:
        display.show_document_monitoring_instructions("my-stack", ["b/a.pdf"])
    rendered = capture.get()

    assert "idp-cli status --stack-name my-stack --document-id b/a.pdf" in rendered
    assert "--batch-id" not in rendered


@pytest.mark.unit
def test_a_long_document_hint_stays_on_one_line(pinned_display_console):
    """A wrapped command pastes as two; document ids are routinely long."""
    long_id = "a-batch-with-a-long-name/" + "x" * 250 + ".pdf"
    with pinned_display_console.capture() as capture:
        display.show_document_monitoring_instructions("my-stack", [long_id])

    assert f"--document-id {long_id}" in capture.get()


@pytest.mark.unit
def test_document_monitoring_instructions_are_bounded(pinned_display_console):
    ids = [f"b/{n}.pdf" for n in range(display.MAX_DOCUMENT_HINTS + 3)]
    with pinned_display_console.capture() as capture:
        display.show_document_monitoring_instructions("my-stack", ids)
    rendered = capture.get()

    assert rendered.count("--document-id") == display.MAX_DOCUMENT_HINTS
    assert "... and 3 more" in rendered


@pytest.mark.unit
def test_monitoring_header_names_documents_when_there_is_no_batch(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_monitoring_header("2 documents", kind="Documents")

    assert "Monitoring Documents: 2 documents" in capture.get()


@pytest.mark.unit
def test_monitoring_header_names_the_batch_and_how_to_stop(pinned_display_console):
    with pinned_display_console.capture() as capture:
        display.show_monitoring_header("batch-9")
    rendered = capture.get()

    assert "Monitoring Batch: batch-9" in rendered
    assert "Press Ctrl+C to stop monitoring" in rendered


# ---------------------------------------------------------------------------
# create_live_display
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_live_display_stacks_every_panel_of_the_monitoring_view():
    status_data = _status_data(
        total=10,
        completed=[_doc(document_id="doc-ok")] * 3,
        failed=[_doc(document_id="doc-bad", status="FAILED", error="OCR timeout")] * 2,
        running=[_doc()] * 5,
    )
    stats = _stats(
        total=10, completed=3, failed=2, running=5, completion_percentage=50.0
    )

    rendered = _render(display.create_live_display("batch-9", status_data, stats, 12.4))

    assert "Monitoring Batch: batch-9" in rendered
    assert "Overall Progress: 5/10 (50.0%) • Elapsed: 12s" in rendered
    assert "Status Summary" in rendered
    assert "Recent Completions" in rendered
    assert "doc-ok" in rendered
    assert "Failed Documents" in rendered
    assert "doc-bad" in rendered
    assert "Press Ctrl+C to stop monitoring" in rendered


@pytest.mark.unit
def test_live_display_drops_the_ctrl_c_footer_once_everything_is_complete():
    """
    The footer is advice to a user who can still wait, so it goes when nothing can
    change. `all_complete` is the only thing that decides it.
    """
    status_data = _status_data(total=2, completed=[_doc()] * 2)
    stats = _stats(total=2, completed=2, completion_percentage=100.0, all_complete=True)

    rendered = _render(display.create_live_display("batch-9", status_data, stats, 5.0))

    assert "Overall Progress: 2/2 (100.0%)" in rendered
    assert "Press Ctrl+C" not in rendered


@pytest.mark.unit
def test_live_display_counts_against_stats_total_while_the_table_divides_by_status_total():
    """
    The two totals in the live view come from two different dictionaries.

    The progress line uses `stats["total"]`; the status table's percentages divide
    by `status_data["total"]`. `_batch_status_to_display_dicts` sets both from the
    same source so they agree in production, and this pins that the rendering does
    not reconcile them -- a future caller that computes the two separately would
    get a view that contradicts itself rather than an error.
    """
    status_data = _status_data(total=4, completed=[_doc()] * 2)
    stats = _stats(total=10, completed=2, completion_percentage=20.0)

    rendered = _render(display.create_live_display("batch-9", status_data, stats, 1.0))

    assert "Overall Progress: 2/10 (20.0%)" in rendered
    assert "50.0%" in rendered  # 2 of status_data's 4, not of stats' 10


# ---------------------------------------------------------------------------
# format_status_json -- single document
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_json_single_completed_document_exits_zero_and_carries_its_section_count():
    doc = _doc(status="COMPLETED", num_sections=3)
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    )

    assert payload == {
        "document_id": "batch-1/invoice.pdf",
        "status": "COMPLETED",
        "duration": 12.5,
        "start_time": "2025-01-10T10:00:00Z",
        "end_time": "2025-01-10T10:05:00Z",
        # None for a document never routed to a review queue.
        "review_status": None,
        "num_sections": 3,
        "exit_code": 0,
    }


@pytest.mark.unit
def test_json_single_completed_document_defaults_its_section_count_to_zero():
    """Both defaults are this module's; neither is reachable through the CLI.

    `_batch_status_to_display_dicts` copies `doc.num_sections` and
    `doc.duration_seconds or 0` unconditionally, so both keys are always present
    in the dict `idp-cli status` hands over, and `num_sections` is `null` in it
    for every status including `COMPLETED` -- the batched document query the CLI
    uses never asks for a section count. So what is pinned here is the behaviour
    for a second caller that omits the keys, which is a real guarantee about this
    function and not a statement about the CLI's output. The sibling test for a
    redacted document asserts the null instead, because there the subject is what
    a caller sees.
    """
    doc = _doc(status="COMPLETED")
    doc.pop("duration")
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    )

    assert payload["num_sections"] == 0
    assert payload["duration"] == 0


@pytest.mark.unit
@pytest.mark.parametrize("status", ["FAILED", "ABORTED"])
def test_json_a_terminal_failure_exits_one_and_carries_the_error(status):
    """
    Exit 1 is the whole point of `--format json` for a CI caller.

    ABORTED is included because it is terminal: a caller that retried on anything
    other than 1 would loop forever on a document a human already stopped.
    """
    doc = _doc(status=status, error="Textract throttled", failed_step="OCR")
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, failed=[doc]), _stats(total=1, failed=1)
        )
    )

    assert payload["status"] == status
    assert payload["error"] == "Textract throttled"
    assert payload["failed_step"] == "OCR"
    assert payload["exit_code"] == 1
    assert "num_sections" not in payload
    assert "current_step" not in payload


@pytest.mark.unit
def test_json_a_failure_with_no_recorded_detail_still_names_a_step():
    """`failed_step` is always this default; `"Unknown error"` never is.

    `DocumentStatus` has no `failed_step` field, so the key never reaches this
    function from the CLI and the default below is what a caller always sees.
    `error` is the opposite case: the mapper writes `doc.error or ""`, so an
    absent error arrives as an empty string and `"Unknown error"` is reachable
    only for a caller that omits the key, as this test does.
    """
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, failed=[_doc(status="FAILED")]),
            _stats(total=1, failed=1),
        )
    )

    assert payload["error"] == "Unknown error"
    assert payload["failed_step"] == "Unknown"
    assert payload["exit_code"] == 1


@pytest.mark.unit
@pytest.mark.parametrize("status", IN_PROGRESS_STATUSES)
def test_json_an_in_progress_status_exits_two_and_reports_the_current_step(status):
    """The key is passed through when a caller supplies it.

    `DocumentStatus` has no `current_step` field, so it never arrives from
    `idp-cli status` and what that caller sees is the fallback below, an echo of
    the document's own status. A caller that does supply one gets it.
    """
    doc = _doc(status=status, current_step="Extraction")
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, running=[doc]), _stats(total=1, running=1)
        )
    )

    assert payload["current_step"] == "Extraction"
    assert payload["exit_code"] == 2
    assert "error" not in payload
    assert "num_sections" not in payload


@pytest.mark.unit
def test_json_an_in_progress_document_with_no_step_repeats_its_status():
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, running=[_doc(status="SUMMARIZING")]),
            _stats(total=1, running=1),
        )
    )

    assert payload["current_step"] == "SUMMARIZING"


@pytest.mark.unit
@pytest.mark.parametrize("status", ["QUEUED", "NOT_FOUND", "REDACTED_SUPERSEDED"])
def test_json_a_document_the_producer_queued_exits_two_with_no_extra_field(status):
    """
    A queued document's outcome is not established, whatever its status says.

    QUEUED is the ordinary case. The other two are the interesting ones: a
    `NOT_FOUND` inside its grace window and a `REDACTED_SUPERSEDED` are both
    terminal-looking strings, and what decides the answer here is that the
    producer put the document in `queued` -- not a list of status literals this
    module keeps. Each of these three in each of the other three buckets is
    covered by `test_both_exit_code_paths_agree_on_every_document_state`.
    """
    doc = _doc(status=status)
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, queued=[doc]), _stats(total=1, queued=1)
        )
    )

    assert payload["status"] == status
    assert payload["exit_code"] == 2
    assert "num_sections" not in payload
    assert "error" not in payload
    assert "current_step" not in payload


@pytest.mark.unit
def test_json_bucket_precedence_is_completed_failed_awaiting_running_queued():
    """
    Only one bucket is read, so which one is checked first decides the answer.

    A document appears in exactly one bucket in production; this asserts the order
    directly rather than inferring it, because it is the order the exit code is
    derived in and all three single-document paths share it -- `format_status_json`
    read completed, *running*, failed, queued, so a document in two buckets was
    described by one path and scored by the other.
    """
    everywhere = _status_data(
        total=1,
        completed=[_doc(document_id="from-completed", status="COMPLETED")],
        running=[_doc(document_id="from-running", status="RUNNING")],
        failed=[_doc(document_id="from-failed", status="FAILED")],
        queued=[_doc(document_id="from-queued", status="QUEUED")],
        awaiting_review=[_doc(document_id="from-awaiting", status="HITL_IN_PROGRESS")],
    )
    stats = _stats(total=1)

    def picked(status_data):
        return json.loads(display.format_status_json(status_data, stats))["document_id"]

    assert picked(everywhere) == "from-completed"
    everywhere["completed"] = []
    assert picked(everywhere) == "from-failed"
    everywhere["failed"] = []
    assert picked(everywhere) == "from-awaiting"
    everywhere["awaiting_review"] = []
    assert picked(everywhere) == "from-running"
    everywhere["running"] = []
    assert picked(everywhere) == "from-queued"


@pytest.mark.unit
def test_json_a_single_document_with_no_bucket_entry_reports_an_unknown_outcome():
    """
    The guarantee (#1230): `total == 1` with four empty buckets no longer falls
    through to the batch summary and answers 0.

    `format_status_json` takes its single-document branch only if one of the four
    buckets holds something. With `stats["total"] == 1`, `all_complete` true and no
    failures -- the shape a batch record whose document lookup returned nothing
    produces -- the caller used to be handed `exit_code: 0` and a payload with no
    `document_id` in it, so a CI job reading the exit code concluded the document
    succeeded. It now answers 2, which is this module's code for an outcome that was
    not established, and names the document as `None` rather than omitting it.

    The batch keys are asserted *absent*: the point is that the batch summary is not
    what comes back, and a payload carrying `total` would mean the fall-through is
    still there with a patched code.
    """
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1), _stats(total=1, all_complete=True)
        )
    )

    assert payload["exit_code"] == 2
    assert payload["document_id"] is None
    assert payload["status"] == "UNKNOWN"
    assert "total" not in payload
    assert "all_complete" not in payload


# ---------------------------------------------------------------------------
# format_status_json -- batch
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_json_batch_that_finished_cleanly_exits_zero():
    stats = _stats(
        total=4,
        completed=4,
        completion_percentage=100.0,
        success_rate=100.0,
        avg_duration_seconds=11.0,
        all_complete=True,
    )
    payload = json.loads(
        display.format_status_json(_status_data(total=4, completed=[_doc()] * 4), stats)
    )

    assert payload == {
        "total": 4,
        "completed": 4,
        "failed": 0,
        "running": 0,
        "queued": 0,
        "awaiting_review": 0,
        "completion_percentage": 100.0,
        "success_rate": 100.0,
        "avg_duration_seconds": 11.0,
        "all_complete": True,
        "exit_code": 0,
    }


@pytest.mark.unit
def test_json_batch_that_finished_with_any_failure_exits_one():
    stats = _stats(total=4, completed=3, failed=1, success_rate=75.0, all_complete=True)
    payload = json.loads(display.format_status_json(_status_data(total=4), stats))

    assert payload["exit_code"] == 1


@pytest.mark.unit
def test_json_batch_still_running_exits_two_even_with_a_failure_already_recorded():
    """
    2 must win over 1 while work remains, or a caller stops polling too early and
    reports a partial result as the final one.
    """
    stats = _stats(total=4, completed=1, failed=1, running=2, all_complete=False)
    payload = json.loads(display.format_status_json(_status_data(total=4), stats))

    assert payload["exit_code"] == 2


@pytest.mark.unit
def test_json_is_pretty_printed_so_a_human_can_read_the_piped_output():
    out = display.format_status_json(
        _status_data(total=2), _stats(total=2, all_complete=True)
    )

    assert out.startswith("{\n  ")
    assert json.loads(out)["exit_code"] == 0


# ---------------------------------------------------------------------------
# show_final_status_summary
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_summary_single_completed_document_returns_zero(pinned_display_console):
    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(
            _status_data(total=1, completed=[_doc(duration=7.25)]),
            _stats(total=1, completed=1, all_complete=True),
        )

    rendered = capture.get()
    assert code == 0
    assert "FINAL STATUS: COMPLETED | Duration: 7.2s | Exit Code: 0" in rendered
    # Exactly one verdict line. The single-document arm returns in the middle of
    # the function and the batch arm below it prints a line of its own from the
    # same `exit_code`, so falling through prints a second, contradictory summary
    # ("ALL COMPLETED | Total: 1") under the right code -- which every assertion
    # phrased as a substring would still pass.
    assert rendered.count("FINAL STATUS") == 1, rendered


@pytest.mark.unit
def test_summary_single_failed_document_returns_one(pinned_display_console):
    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(
            _status_data(total=1, failed=[_doc(status="FAILED", duration=3.0)]),
            _stats(total=1, failed=1, all_complete=True),
        )

    assert code == 1
    assert "FINAL STATUS: FAILED | Duration: 3.0s | Exit Code: 1" in capture.get()


@pytest.mark.unit
@pytest.mark.parametrize("bucket", ["running", "queued"])
def test_summary_an_unfinished_document_returns_two_and_prints_its_own_status(
    bucket, pinned_display_console
):
    status_data = _status_data(total=1)
    status_data[bucket] = [_doc(status="EXTRACTING", duration=0)]

    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(status_data, _stats(total=1))

    assert code == 2
    assert "FINAL STATUS: EXTRACTING" in capture.get()


@pytest.mark.unit
def test_summary_labels_by_bucket_and_not_by_the_documents_own_status(
    pinned_display_console,
):
    """
    The completed and failed branches hardcode their label, ignoring `status`.

    A document in the `completed` bucket is reported as COMPLETED whatever its
    `status` field says -- here REDACTED_SUPERSEDED, which `idp_sdk`'s progress
    monitor does place in that bucket. `format_status_json` reads the field
    instead, which is why the two functions can differ; see the agreement tests
    below.
    """
    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(
            _status_data(total=1, completed=[_doc(status="REDACTED_SUPERSEDED")]),
            _stats(total=1, completed=1, all_complete=True),
        )

    assert code == 0
    assert "FINAL STATUS: COMPLETED" in capture.get()


@pytest.mark.unit
def test_summary_with_no_bucket_entry_reports_unknown_and_returns_two(
    pinned_display_console,
):
    """
    `total == 1` and four empty buckets is the one place `doc` can be None, and
    each of the three uses of it is guarded -- so this prints rather than raising
    AttributeError, which is the failure mode the guards exist for.
    """
    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(
            _status_data(total=1), _stats(total=1, all_complete=True)
        )

    assert code == 2
    assert "FINAL STATUS: UNKNOWN | Duration: 0.0s | Exit Code: 2" in capture.get()


@pytest.mark.unit
def test_summary_batch_that_finished_cleanly_returns_zero(pinned_display_console):
    stats = _stats(total=5, completed=5, success_rate=100.0, all_complete=True)

    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(_status_data(total=5), stats)
    rendered = capture.get()

    assert code == 0
    assert "FINAL STATUS: ALL COMPLETED | Total: 5" in rendered
    assert "Success Rate: 100.0% | Exit Code: 0" in rendered


@pytest.mark.unit
def test_summary_batch_with_failures_returns_one_and_counts_them(
    pinned_display_console,
):
    stats = _stats(total=5, completed=3, failed=2, success_rate=60.0, all_complete=True)

    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(_status_data(total=5), stats)

    assert code == 1
    assert "COMPLETED WITH FAILURES (2 failed)" in capture.get()


@pytest.mark.unit
def test_summary_batch_still_running_returns_two_and_counts_what_finished(
    pinned_display_console,
):
    stats = _stats(total=5, completed=2, failed=1, running=2, success_rate=66.7)

    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(_status_data(total=5), stats)

    assert code == 2
    assert "IN PROGRESS (3/5 finished)" in capture.get()


# ---------------------------------------------------------------------------
# Do the two exit-code paths agree?
# ---------------------------------------------------------------------------
#
# `idp-cli status` calls `format_status_json` for `--format json` and
# `show_final_status_summary` for the default table output, and exits with
# whichever code it got. The same document must therefore produce the same code
# from both, in every bucket and for every status. There are no pinned exceptions
# left; the three tests that recorded one each assert the agreement instead, and
# each keeps the input that used to diverge.


def _both_codes(status_data, stats) -> tuple[int, int]:
    """The exit code each of the two paths returns for one input."""
    from_json = json.loads(display.format_status_json(status_data, stats))["exit_code"]
    from_summary = display.show_final_status_summary(status_data, stats)
    return from_json, from_summary


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bucket", "status", "expected"),
    [
        ("completed", "COMPLETED", 0),
        ("failed", "FAILED", 1),
        ("running", "RUNNING", 2),
        ("awaiting_review", "HITL_IN_PROGRESS", 2),
        ("queued", "QUEUED", 2),
    ],
)
def test_both_exit_code_paths_agree_on_the_ordinary_single_document_states(
    bucket, status, expected
):
    """
    These five are the bucket/status pairs `_batch_status_to_display_dicts`
    produces for a document in an ordinary state, so `--format json` and the
    default output must exit alike on all of them.
    """
    status_data = _status_data(total=1)
    status_data[bucket] = [_doc(status=status)]
    stats = _stats(
        total=1, all_complete=bucket in ("completed", "failed", "awaiting_review")
    )

    from_json, from_summary = _both_codes(status_data, stats)

    assert from_json == from_summary == expected


@pytest.mark.unit
def test_an_aborted_document_in_the_queued_bucket_agrees_across_both_paths():
    """
    The bucket decides, so a document the producer put in `queued` scores 2 in
    both output formats whatever its status string says.

    This input used to be the clearest instance of #1344: `format_status_json`
    read the `status` field, saw ABORTED in its own failure list and answered 1,
    while `show_final_status_summary` read the bucket and answered 2. A script
    looping on the default output until the code stopped being 2 never stopped,
    and one reading the JSON reported the document as failed.

    The bucket shown here is the one `_batch_status_to_display_dicts` produced for
    ABORTED when this divergence was found. It no longer does -- it classifies
    through `idp_sdk`, which buckets ABORTED as `failed` -- and the test is kept
    on the original input anyway, because the guarantee is that the two paths
    agree about *whatever* bucket the producer chose, not that one particular
    producer chooses well. The ABORTED-as-failed case is covered by the
    enum-wide test below.
    """
    status_data = _status_data(
        total=1,
        queued=[_doc(status="ABORTED", error="Aborted by user", failed_step="N/A")],
    )
    stats = _stats(total=1, queued=1, all_complete=False)

    from_json, from_summary = _both_codes(status_data, stats)

    assert from_json == from_summary == 2


@pytest.mark.unit
def test_a_single_document_lookup_that_found_nothing_agrees_across_both_paths():
    """
    The guarantee (#1230): with `total == 1` and no bucket entry, both output paths
    answer 2.

    The JSON path took its single-document branch only when a bucket was non-empty,
    so it fell through to the batch summary and derived the code from `all_complete`,
    answering 0 — nothing was measured and the caller was told the document
    succeeded. The table path has no such fall-through and has always answered
    UNKNOWN / 2. Asserted as equality *and* as the value, since two paths that agree
    on the wrong answer would satisfy equality alone.
    """
    from_json, from_summary = _both_codes(
        _status_data(total=1), _stats(total=1, all_complete=True)
    )

    assert from_json == from_summary == 2


@pytest.mark.unit
def test_the_two_paths_read_the_same_bucket_first_when_a_document_is_in_two():
    """
    Not reachable through `cli.py` today, and pinned because it used to diverge.

    `format_status_json` checked completed, *running*, failed, queued while
    `show_final_status_summary` checked completed, failed, running, queued, so a
    document listed in both `running` and `failed` exited 2 from the JSON path and
    1 from the table path. `_batch_status_to_display_dicts` puts each document in
    exactly one bucket, so this cannot arise there -- it is pinned so that a second
    caller building `status_data` by hand finds one answer rather than two.
    """
    status_data = _status_data(
        total=1,
        running=[_doc(status="RUNNING")],
        failed=[_doc(status="FAILED", error="boom")],
    )

    from_json, from_summary = _both_codes(status_data, _stats(total=1))

    assert from_json == from_summary == 1
    payload = json.loads(display.format_status_json(status_data, _stats(total=1)))
    assert payload["error"] == "boom", (
        "the payload must describe the document the code was derived from"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("completed", "failed", "all_complete", "expected"),
    [
        (4, 0, True, 0),
        (3, 1, True, 1),
        (1, 0, False, 2),
    ],
)
def test_both_exit_code_paths_agree_on_every_batch_shape(
    completed, failed, all_complete, expected
):
    """Multi-document batches are decided by `stats` alone in both functions."""
    stats = _stats(
        total=4,
        completed=completed,
        failed=failed,
        running=4 - completed - failed,
        all_complete=all_complete,
    )

    from_json, from_summary = _both_codes(_status_data(total=4), stats)

    assert from_json == from_summary == expected


@pytest.mark.unit
def test_derive_exit_code_equals_show_final_status_summary_over_the_whole_input_space():
    """The two must never drift, and a sampled comparison would not say that.

    `derive_exit_code` was extracted from `show_final_status_summary` so that
    `_monitor_progress` can have the code without the printed "FINAL STATUS" line —
    two of its three callers discard the value, and printing "Exit Code: 1" there
    would state a code contradicting `$?` for `process --monitor`. The extraction is
    only safe while the two agree, and the whole reason the extraction was worth doing
    rather than re-deriving the rule from `stats` is that two implementations of one
    rule is how the polled and waited forms of `status` came to disagree (#1230).

    So this is exhaustive over the space the rule reads rather than a sample: every
    combination of the five buckets being empty or not, crossed with `total` in
    {0, 1, 2}, `all_complete` in {True, False} and `failed` in {0, 1}. The
    awaiting-review count in `stats` follows its bucket, which is the input the
    batch arm's review-pending branch reads. A table of hand-picked cases is what
    let the original divergence sit unnoticed.
    """
    import itertools

    checked = 0
    for pattern in itertools.product([0, 1], repeat=5):
        for total in (0, 1, 2):
            for all_complete in (True, False):
                for failed_count in (0, 1):
                    status_data = {
                        "total": total,
                        "completed": [_doc(status="COMPLETED")] * pattern[0],
                        "running": [_doc(status="RUNNING")] * pattern[1],
                        "failed": [_doc(status="FAILED")] * pattern[2],
                        "queued": [_doc(status="QUEUED")] * pattern[3],
                        "awaiting_review": [_doc(status="HITL_IN_PROGRESS")]
                        * pattern[4],
                    }
                    stats = _stats(
                        total=total,
                        completed=pattern[0],
                        failed=failed_count,
                        running=pattern[1],
                        queued=pattern[3],
                        awaiting_review=pattern[4],
                        all_complete=all_complete,
                    )
                    checked += 1
                    assert display.derive_exit_code(
                        status_data, stats
                    ) == display.show_final_status_summary(status_data, stats), (
                        f"drift at buckets={pattern} total={total} "
                        f"all_complete={all_complete} failed={failed_count}"
                    )

    # The loop has to have run; a generator that produced nothing would pass.
    assert checked == 384


# ---------------------------------------------------------------------------
# #1344: no status literal can make the two paths disagree
#
# The three tests above compare the two paths on inputs chosen by hand, which is
# how the ABORTED and settled-NOT_FOUND divergences survived being looked at: a
# table of cases only covers the statuses whoever wrote it thought of, and the
# defect was in a list of status literals that was missing some. So the property
# asserted here is a capability -- *no* status the enum admits, in *any* bucket,
# can make the two output formats disagree -- and the status universe is read off
# `idp_sdk.models.DocumentState`, which is the authority `cli.py` validates
# against and the one that grows when the pipeline gains a stage.
# ---------------------------------------------------------------------------


def _document_states() -> list[str]:
    """Every document status the SDK admits, as the strings `cli.py` passes on.

    From the enum rather than from a list here: a list would be this suite's
    belief about the pipeline's states, and the three that were missing from the
    equivalent list inside `display.py` are exactly the defect (#1344).
    """
    from idp_sdk.models import DocumentState

    return [state.value for state in DocumentState]


def _bucket_names() -> list[str]:
    from idp_sdk.models import DocumentBucket

    return [bucket.value for bucket in DocumentBucket]


@pytest.mark.unit
def test_the_status_and_bucket_universes_are_not_empty():
    """A derived list that came back empty would collect as a skip, not a failure.

    `parametrize` over an empty sequence is reported as skipped, so the two
    exhaustive tests below would silently stop asserting anything if the import
    moved or the enums were renamed.
    """
    assert len(_document_states()) >= 20, _document_states()
    assert len(_bucket_names()) == 5, _bucket_names()
    # The statuses whose bucket is not a function of the string, named so that a
    # rename of any of them fails here rather than quietly leaving the sweep
    # below covering a smaller universe than it claims.
    for interesting in ("NOT_FOUND", "ABORTED", "REDACTED_SUPERSEDED", "COMPLETED"):
        assert interesting in _document_states()


@pytest.mark.unit
def test_the_display_bucket_order_names_exactly_the_sdk_buckets():
    """`display.py` spells the bucket keys; a typo would skip a bucket.

    `_single_document` walks `_BUCKETS_IN_PRECEDENCE_ORDER` and reads
    `status_data.get(name)`, so a misspelled entry is not an error -- it makes
    that bucket invisible and the document's outcome "not established". The names
    are not imported, because this module depends on nothing outside `rich`, so
    the agreement is asserted instead.
    """
    assert set(display._BUCKETS_IN_PRECEDENCE_ORDER) == set(_bucket_names())
    assert len(display._BUCKETS_IN_PRECEDENCE_ORDER) == 5
    # Precedence, not just membership: a completed document outranks a failed one,
    # and an outcome outranks a document still waiting for a reviewer.
    assert display._BUCKETS_IN_PRECEDENCE_ORDER[:3] == (
        "completed",
        "failed",
        "awaiting_review",
    )


@pytest.mark.unit
@pytest.mark.parametrize("status", _document_states())
@pytest.mark.parametrize("bucket", _bucket_names())
def test_both_exit_code_paths_agree_on_every_document_state(bucket, status):
    """Every (bucket, status) pair the SDK can produce, not a chosen sample.

    `idp-cli status` exits with `format_status_json`'s code for `--format json`
    and `show_final_status_summary`'s for the default output, and a caller gating
    on one of them must not be told something different by the other. Both are
    additionally compared against `derive_exit_code`, which is the rule's single
    statement.
    """
    status_data = _status_data(total=1)
    status_data[bucket] = [_doc(status=status)]
    stats = _stats(total=1, all_complete=bucket in ("completed", "failed"))
    stats[bucket] = 1

    from_json, from_summary = _both_codes(status_data, stats)
    derived = display.derive_exit_code(status_data, stats)

    assert from_json == from_summary == derived, (
        f"{status} in the {bucket!r} bucket: json={from_json} "
        f"table={from_summary} derive_exit_code={derived}"
    )
    # And the answer is the bucket's, so agreement on a wrong value cannot pass.
    assert derived == {"completed": 0, "failed": 1}.get(bucket, 2)


@pytest.mark.unit
@pytest.mark.parametrize("status", _document_states())
def test_a_failed_document_carries_its_error_whatever_its_status_string_is(status):
    """The other half of #1344: the explanation was dropped, not just the code.

    A settled `NOT_FOUND` is in the `failed` bucket and its error says the
    document has no tracking row -- which is the only thing that explains the
    verdict to whoever reads the JSON. That key was emitted only for the two
    literals `FAILED` and `ABORTED`, so for every other status the payload
    reported a failure with no reason in it.

    What this function decides is whether the key is emitted, not what is in it.
    The value is the producer's: `_batch_status_to_display_dicts` writes
    `doc.error or ""`, so a status the SDK recorded no error for arrives as an
    empty string and the `"Unknown error"` default below is unreachable through
    that caller. `failed_step` has no field on `DocumentStatus` at all, so it is
    always this function's default -- asserted as such rather than as information.
    """
    doc = _doc(status=status, error="Document not found in tracking table")
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, failed=[doc]), _stats(total=1, failed=1)
        )
    )

    assert payload["exit_code"] == 1
    assert payload["error"] == "Document not found in tracking table"
    assert payload["failed_step"] == "Unknown"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("status_data", "expected"),
    [
        ({"total": 1, "completed": [{"document_id": "d", "status": "COMPLETED"}]}, 0),
        ({"total": 1, "failed": [{"document_id": "d", "status": "FAILED"}]}, 1),
        ({"total": 1, "running": [{"document_id": "d", "status": "RUNNING"}]}, 2),
        ({"total": 1}, 2),
    ],
)
def test_a_status_data_dict_missing_some_bucket_keys_still_gets_one_answer(
    status_data, expected
):
    """All three paths read the buckets through one resolver, which uses `.get`.

    `cli.py` always supplies all four keys, so this is about a second caller
    building `status_data` by hand -- and what it buys is that an absent key reads
    as an empty bucket rather than raising `KeyError` from inside whichever of the
    three paths happened to be called. Each of the three used to index the dict
    directly, so the same partial input raised from `--format json` and from the
    table output and was handled by neither.

    It is also the only input that distinguishes the resolver from three correct
    hand-written bucket walks, so without it the consolidation is unobservable and
    a later edit can quietly put one of them back.
    """
    stats = _stats(total=1, all_complete=expected in (0, 1))

    assert display.derive_exit_code(status_data, stats) == expected
    from_json, from_summary = _both_codes(status_data, stats)
    assert from_json == from_summary == expected


@pytest.mark.unit
def test_a_settled_not_found_document_reports_a_failure_the_caller_can_read():
    """The case the report measured, end to end through the JSON payload.

    Past `NOT_FOUND_GRACE_SECONDS` the SDK buckets a document with no tracking
    row as `failed`, because QueueSender writes that row and one that never got
    it will never process. `--format json` answered `exit_code: 2` -- this CLI's
    code for "still processing, keep waiting" -- and omitted the error, so an
    automation polled forever on a document that will never acquire a row while
    the table output correctly reported it failed.
    """
    payload = json.loads(
        display.format_status_json(
            _status_data(
                total=1,
                failed=[
                    _doc(
                        status="NOT_FOUND",
                        error="Document not found in tracking table",
                    )
                ],
            ),
            _stats(total=1, failed=1, all_complete=True),
        )
    )

    assert payload["exit_code"] == 1
    assert payload["status"] == "NOT_FOUND"
    assert payload["error"] == "Document not found in tracking table"


@pytest.mark.unit
def test_a_redacted_superseded_document_is_reported_as_the_success_it_is():
    """The second row the report measured: terminal, successful, exited 2.

    A preprocessing hook replaced the original with a redacted copy, which is the
    requested outcome -- `idp_sdk` buckets it as `completed` for that reason. The
    JSON path answered 2 because the string is not `COMPLETED`.

    `num_sections` is asserted as **null**, which is what the producer chain
    actually yields: `_batch_status_to_display_dicts` copies `doc.num_sections`
    unconditionally, and on the path every ordinary `idp-cli status` takes --
    `idp_sdk`'s batched document query -- nothing sets it for any status, so the
    key arrives present and `None` and `display.py`'s `0` default is never
    reached. (The monitor's per-document fallback, used after a batched call
    fails, sets it for a literal `COMPLETED` and for nothing else.) Asserting `0`
    here passes -- the `_doc` fixture omits the key -- and what it pins is the
    fixture's omission rather than anything a caller can observe.
    """
    payload = json.loads(
        display.format_status_json(
            _status_data(
                total=1,
                completed=[_doc(status="REDACTED_SUPERSEDED", num_sections=None)],
            ),
            _stats(total=1, completed=1, all_complete=True),
        )
    )

    assert payload["exit_code"] == 0
    assert payload["status"] == "REDACTED_SUPERSEDED"
    assert "num_sections" in payload
    assert payload["num_sections"] is None


# --- REJECTED (IDP-0002 D1): terminal, not success, reported by name ---------


@pytest.mark.unit
def test_json_a_rejected_document_exits_one_and_keeps_its_status():
    """A reviewer rejected it: exit 1 like a failure, but never shown as FAILED."""
    doc = _doc(status="REJECTED", error="Rejected by reviewer")
    payload = json.loads(
        display.format_status_json(
            _status_data(total=1, failed=[doc]), _stats(total=1, failed=1)
        )
    )

    assert payload["status"] == "REJECTED"
    assert payload["exit_code"] == 1


@pytest.mark.unit
def test_summary_single_rejected_document_is_labelled_rejected(pinned_display_console):
    with pinned_display_console.capture() as capture:
        code = display.show_final_status_summary(
            _status_data(total=1, failed=[_doc(status="REJECTED", duration=3.0)]),
            _stats(total=1, failed=1, all_complete=True),
        )

    assert code == 1
    assert "FINAL STATUS: REJECTED | Duration: 3.0s | Exit Code: 1" in capture.get()


@pytest.mark.unit
def test_failures_table_title_names_rejections():
    table = display.create_failures_table(
        _status_data(total=1, failed=[_doc(document_id="d", status="REJECTED")])
    )

    assert "Rejected / Failed Documents" in _render(table)


# ---------------------------------------------------------------------------
# Documents awaiting human review (#2022)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("failed", "awaiting", "expected"),
    [
        (0, 0, 0),
        (0, 2, 2),
        (1, 2, 1),
        (1, 0, 1),
    ],
)
def test_a_settled_batch_with_documents_in_review_does_not_exit_zero(
    failed, awaiting, expected
):
    """0 means every document completed, which a document in review has not.

    A failure is an established outcome whatever the reviewers decide, so it
    still answers 1; otherwise review pending answers 2, "not established".
    """
    total = 4
    stats = _stats(
        total=total,
        completed=total - failed - awaiting,
        failed=failed,
        awaiting_review=awaiting,
        all_complete=True,
    )
    status_data = _status_data(total=total)

    assert display.derive_exit_code(status_data, stats) == expected
    assert _both_codes(status_data, stats) == (expected, expected)


@pytest.mark.unit
def test_the_final_status_line_names_documents_awaiting_review(
    pinned_display_console,
):
    stats = _stats(total=3, completed=1, awaiting_review=2, all_complete=True)

    with pinned_display_console.capture() as capture:
        display.show_final_status_summary(_status_data(total=3), stats)

    assert "AWAITING REVIEW (2 awaiting review)" in capture.get()


@pytest.mark.unit
def test_the_batch_json_reports_the_awaiting_review_count():
    stats = _stats(total=3, completed=1, awaiting_review=2, all_complete=True)

    payload = json.loads(display.format_status_json(_status_data(total=3), stats))

    assert payload["awaiting_review"] == 2
    assert payload["exit_code"] == 2


@pytest.mark.unit
def test_the_status_table_lists_documents_awaiting_review_and_where_to_work_them(
    pinned_display_console,
):
    status_data = _status_data(
        total=2,
        completed=[_doc(document_id="a.pdf")],
        awaiting_review=[_doc(document_id="held.pdf", status="HITL_IN_PROGRESS")],
    )

    with pinned_display_console.capture() as capture:
        display.display_status_table(status_data)
    out = capture.get()

    assert "◐ Awaiting Review" in out
    assert "1 document(s) awaiting human review" in out
    assert "held.pdf" in out
    assert "review queues" in out


@pytest.mark.unit
def test_json_for_a_single_held_document_keeps_current_step():
    """A held document read as running before its bucket existed, and carried
    `current_step`; a script reading that key must not start raising KeyError."""
    status_data = _status_data(
        total=1,
        awaiting_review=[_doc(document_id="held.pdf", status="HITL_IN_PROGRESS")],
    )

    payload = json.loads(display.format_status_json(status_data, _stats(total=1)))

    assert payload["current_step"] == "HITL_IN_PROGRESS"
    assert payload["exit_code"] == 2


# --- user-supplied text is printed as written, never read as markup (#3014) ---------
#
# Rich reads `[red]`, `[bold]` and the like as style tags wherever markup is on, which
# includes a plain string handed to a table cell. An id, a stack name, an error or a
# queue name holding such a word lost it from the output, so the command a user
# copied from a hint was not the one that would work.

BRACKETED_BATCH = "run[red]1"
BRACKETED_DOC = "run[red]1/a[bold].pdf"


@pytest.mark.unit
def test_monitoring_instructions_print_a_bracketed_batch_and_stack_as_written(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_monitoring_instructions("st[blue]ack", BRACKETED_BATCH)
    rendered = capture.get()

    command = f"idp-cli status --stack-name st[blue]ack --batch-id {BRACKETED_BATCH}"
    assert command in rendered
    assert f"{command} --wait" in rendered


@pytest.mark.unit
def test_document_monitoring_instructions_print_a_bracketed_stack_as_written(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_document_monitoring_instructions("st[blue]ack", [BRACKETED_DOC])

    assert (
        f"idp-cli status --stack-name st[blue]ack --document-id {BRACKETED_DOC}"
        in capture.get()
    )


@pytest.mark.unit
def test_test_result_instructions_print_a_bracketed_run_and_stack_as_written(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_test_result_instructions("st[blue]ack", BRACKETED_BATCH)

    assert (
        f"idp-cli test-result --stack-name st[blue]ack --test-run-id {BRACKETED_BATCH}"
        in capture.get()
    )


@pytest.mark.unit
def test_batch_submission_summary_prints_a_bracketed_batch_id_as_written(
    pinned_display_console,
):
    with pinned_display_console.capture() as capture:
        display.show_batch_submission_summary(
            {"uploaded": 1, "queued": 1, "failed": 0, "batch_id": BRACKETED_BATCH}
        )

    assert f"Batch ID: {BRACKETED_BATCH}" in capture.get()


@pytest.mark.unit
def test_the_tables_print_bracketed_ids_errors_and_queues_as_written():
    done = _doc(
        document_id=BRACKETED_DOC, review_status="in_review", review_queue="q[green]1"
    )
    failed = _doc(document_id=BRACKETED_DOC, error="bad [italic] input")
    status_data = _status_data(total=2, completed=[done], failed=[failed])

    completions = _render(display.create_recent_completions_table(status_data))
    failures = _render(display.create_failures_table(status_data))

    assert BRACKETED_DOC in completions and "q[green]1" in completions
    assert BRACKETED_DOC in failures and "bad [italic] input" in failures


@pytest.mark.unit
def test_the_final_summary_prints_bracketed_ids_and_errors_as_written(
    pinned_display_console,
):
    failed = _doc(document_id=BRACKETED_DOC, error="bad [italic] input")
    waiting = _doc(document_id="run[red]1/w.pdf")
    status_data = _status_data(total=2, failed=[failed], awaiting_review=[waiting])

    with pinned_display_console.capture() as capture:
        display.show_final_summary(
            status_data, _stats(total=2, failed=1, awaiting_review=1), 1.0
        )
    rendered = capture.get()

    assert f"{BRACKETED_DOC}: bad [italic] input" in rendered
    assert "run[red]1/w.pdf" in rendered


@pytest.mark.unit
def test_the_final_summary_of_one_document_prints_a_bracketed_queue_as_written(
    pinned_display_console,
):
    doc = _doc(
        review_status="in_review", review_queue="q[green]1", routed_by="rule '[b]'"
    )

    with pinned_display_console.capture() as capture:
        display.show_final_status_summary(
            _status_data(total=1, completed=[doc]), _stats(total=1, completed=1)
        )
    rendered = capture.get()

    assert "Review queue: q[green]1" in rendered
    assert "Routed by: rule '[b]'" in rendered
