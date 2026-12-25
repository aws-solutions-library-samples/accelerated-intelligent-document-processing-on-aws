# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the enhanced status command with search functionality.
"""

from unittest.mock import Mock, patch

import pytest
from click.testing import CliRunner

from idp_cli.cli import cli


@pytest.fixture
def runner():
    """Create a Click CLI test runner."""
    return CliRunner()


@pytest.fixture
def mock_batch_processor():
    """Mock IDPClient (replaces BatchProcessor — cli.py now uses IDPClient)."""
    with patch("idp_sdk.IDPClient") as mock:
        mock_instance = Mock()
        mock_instance.resources = {
            "DocumentsTable": "test-table",
            "InputBucket": "test-input-bucket",
        }
        # batch.get_status() must return a BatchStatus-like object so that
        # _batch_status_to_display_dicts() in cli.py doesn't blow up.
        mock_batch_status = Mock()
        mock_batch_status.documents = []
        mock_batch_status.total = 0
        mock_batch_status.completed = 0
        mock_batch_status.failed = 0
        mock_batch_status.in_progress = 0
        mock_batch_status.queued = 0
        mock_batch_status.success_rate = 0.0
        mock_batch_status.all_complete = True
        mock_instance.batch.get_status.return_value = mock_batch_status
        mock_instance.batch.get_documents_status.return_value = mock_batch_status
        mock.return_value = mock_instance
        yield mock_instance


@pytest.fixture
def mock_tracking_searcher():
    """Mock TrackingTableSearcher."""
    with patch("idp_cli.search_tracking_table.TrackingTableSearcher") as mock:
        mock_instance = Mock()
        mock.return_value = mock_instance
        yield mock_instance


@pytest.fixture
def mock_progress_monitor():
    """Dummy fixture — ProgressMonitor is no longer used directly in cli.py status command.
    IDPClient.batch.get_status() is used instead. Kept so test signatures don't need changing."""
    yield Mock()


class TestStatusCommandBasic:
    """Test basic status command functionality (backward compatibility)."""

    def test_status_requires_identifier(self, runner):
        """Test that status command requires either batch-id or document-id."""
        result = runner.invoke(cli, ["status", "--stack-name", "test-stack"])

        assert result.exit_code != 0
        assert "Must specify either --batch-id or --document-id" in result.output

    def test_status_rejects_both_identifiers(self, runner):
        """Test that status command rejects both batch-id and document-id."""
        result = runner.invoke(
            cli,
            [
                "status",
                "--stack-name",
                "test-stack",
                "--batch-id",
                "batch-123",
                "--document-id",
                "doc.pdf",
            ],
        )

        assert result.exit_code != 0
        assert "Cannot specify both --batch-id and --document-id" in result.output


class TestStatusCommandSearch:
    """Test status command with search functionality."""

    def test_status_with_batch_id_searches_tracking_table(
        self,
        runner,
        mock_batch_processor,
        mock_tracking_searcher,
        mock_progress_monitor,
    ):
        """Test that batch-id triggers tracking table search."""
        # Mock search results
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 2,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "batch-123/doc2.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                },
            ],
        }

        # Mock progress monitor
        mock_progress_monitor.get_batch_status.return_value = []
        mock_progress_monitor.calculate_statistics.return_value = {}

        with patch("idp_cli.cli.display") as mock_display:
            mock_display.show_final_status_summary.return_value = 0

            runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--batch-id",
                    "batch-123",
                    "--object-status",
                    "COMPLETED",
                ],
            )

            # Verify search was called
            mock_tracking_searcher.search_by_pk_and_status.assert_called_once_with(
                pk="batch-123", object_status="COMPLETED"
            )

    def test_status_with_batch_id_no_status_searches_all(
        self,
        runner,
        mock_batch_processor,
        mock_tracking_searcher,
        mock_progress_monitor,
    ):
        """Test that batch-id without status searches all statuses."""
        # Mock search results for each status
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 1,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                }
            ],
        }

        # Mock progress monitor
        mock_progress_monitor.get_batch_status.return_value = []
        mock_progress_monitor.calculate_statistics.return_value = {}

        with patch("idp_cli.cli.display") as mock_display:
            mock_display.show_final_status_summary.return_value = 0

            runner.invoke(
                cli,
                ["status", "--stack-name", "test-stack", "--batch-id", "batch-123"],
            )

            # One search over every status (#2195): a per-status list missed every
            # step status, so a document mid-pipeline was not found.
            mock_tracking_searcher.search_by_pk_and_status.assert_called_once_with(
                pk="batch-123", object_status=None
            )

    def test_status_with_batch_id_no_results(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        """Test status command when search returns no results."""
        # Mock empty search results
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 0,
            "items": [],
        }

        result = runner.invoke(
            cli,
            [
                "status",
                "--stack-name",
                "test-stack",
                "--batch-id",
                "nonexistent",
                "--object-status",
                "COMPLETED",
            ],
        )

        assert result.exit_code != 0
        assert "No documents found" in result.output

    def test_a_known_batch_with_no_document_rows_yet_is_reported(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        """#2912: a test run has no document rows until its files are copied.

        The search finds nothing, but the SDK knows the id (as a test run here), so
        its status is reported through ``batch.get_status`` instead of "No documents
        found".
        """
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 0,
            "items": [],
        }
        mock_batch_processor.batch.get_document_ids.return_value = []

        with patch("idp_cli.cli.display") as mock_display:
            mock_display.show_final_status_summary.return_value = 0
            result = runner.invoke(
                cli,
                ["status", "--stack-name", "test-stack", "--batch-id", "run-1"],
            )

        # The guard's own outcome: it asked the SDK and went on to report the
        # batch. The exit code would come from the patched display, so it is not
        # what this test asserts.
        assert "No documents found" not in result.output
        mock_batch_processor.batch.get_document_ids.assert_called_once_with("run-1")
        mock_batch_processor.batch.get_status.assert_called_once_with("run-1")

    def test_an_unknown_batch_with_no_document_rows_is_still_refused(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        from idp_sdk.exceptions import IDPResourceNotFoundError

        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 0,
            "items": [],
        }
        mock_batch_processor.batch.get_document_ids.side_effect = (
            IDPResourceNotFoundError("Batch not found: nonexistent")
        )

        result = runner.invoke(
            cli,
            ["status", "--stack-name", "test-stack", "--batch-id", "nonexistent"],
        )

        assert result.exit_code == 1
        assert "No documents found" in result.output
        mock_batch_processor.batch.get_status.assert_not_called()

    def test_a_batch_that_cannot_be_checked_is_refused_and_says_why(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 0,
            "items": [],
        }
        mock_batch_processor.batch.get_document_ids.side_effect = RuntimeError(
            "AccessDeniedException on GetItem"
        )

        result = runner.invoke(
            cli,
            ["status", "--stack-name", "test-stack", "--batch-id", "run-1"],
        )

        assert result.exit_code == 1
        assert "AccessDeniedException on GetItem" in result.output
        assert "No documents found" in result.output
        mock_batch_processor.batch.get_status.assert_not_called()

    def test_status_with_batch_id_search_error(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        """Test status command when search fails."""
        # Mock search error
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": False,
            "error": "DynamoDB error",
        }

        result = runner.invoke(
            cli,
            [
                "status",
                "--stack-name",
                "test-stack",
                "--batch-id",
                "batch-123",
                "--object-status",
                "COMPLETED",
            ],
        )

        assert result.exit_code != 0
        assert "Search failed" in result.output


class TestStatusCommandTiming:
    """Test status command with timing statistics."""

    def test_status_with_get_time_flag(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        """Test status command with --get-time flag."""
        # Mock search results
        search_results = {
            "success": True,
            "count": 1,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                }
            ],
        }
        mock_tracking_searcher.search_by_pk_and_status.return_value = search_results

        # Mock timing statistics
        mock_tracking_searcher.calculate_timing_statistics.return_value = {
            "success": True,
            "valid_count": 1,
            "processing_time": {
                "average": 45.5,
                "median": 45.5,
                "min": 45.5,
                "max": 45.5,
            },
        }

        runner.invoke(
            cli,
            [
                "status",
                "--stack-name",
                "test-stack",
                "--batch-id",
                "batch-123",
                "--object-status",
                "COMPLETED",
                "--get-time",
            ],
        )

        # Verify timing calculation was called
        mock_tracking_searcher.calculate_timing_statistics.assert_called_once_with(
            search_results, include_metering=False
        )

        # Verify display was called
        mock_tracking_searcher.display_timing_statistics.assert_called_once()

    def test_status_with_get_time_and_metering(
        self, runner, mock_batch_processor, mock_tracking_searcher
    ):
        """Test status command with --get-time and --include-metering flags."""
        # Mock search results
        search_results = {
            "success": True,
            "count": 1,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                }
            ],
        }
        mock_tracking_searcher.search_by_pk_and_status.return_value = search_results

        # Mock timing statistics with metering
        mock_tracking_searcher.calculate_timing_statistics.return_value = {
            "success": True,
            "valid_count": 1,
            "metering_count": 1,
            "metering": {
                "Assessment": {"average": 1.5, "total": 1.5},
                "OCR": {"average": 2.5, "total": 2.5},
            },
        }

        runner.invoke(
            cli,
            [
                "status",
                "--stack-name",
                "test-stack",
                "--batch-id",
                "batch-123",
                "--object-status",
                "COMPLETED",
                "--get-time",
                "--include-metering",
            ],
        )

        # Verify timing calculation was called with metering enabled
        mock_tracking_searcher.calculate_timing_statistics.assert_called_once_with(
            search_results, include_metering=True
        )


class TestStatusCommandDetails:
    """Test status command with detailed display."""

    def test_status_with_show_details_flag(
        self,
        runner,
        mock_batch_processor,
        mock_tracking_searcher,
        mock_progress_monitor,
    ):
        """Test status command with --show-details flag."""
        # Mock search results
        search_results = {
            "success": True,
            "count": 2,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                    "PK": {"S": "doc#batch-123/doc1.pdf"},
                },
                {
                    "ObjectKey": {"S": "batch-123/doc2.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                    "PK": {"S": "doc#batch-123/doc2.pdf"},
                },
            ],
        }
        mock_tracking_searcher.search_by_pk_and_status.return_value = search_results

        # Mock progress monitor
        mock_progress_monitor.get_batch_status.return_value = []
        mock_progress_monitor.calculate_statistics.return_value = {}

        with patch("idp_cli.cli.display") as mock_display:
            mock_display.show_final_status_summary.return_value = 0

            runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--batch-id",
                    "batch-123",
                    "--object-status",
                    "COMPLETED",
                    "--show-details",
                ],
            )

            # Verify display_results was called with show_details=True
            mock_tracking_searcher.display_results.assert_called_once_with(
                search_results, show_details=True
            )


class TestStatusCommandDocumentId:
    """Test status command with document-id (backward compatibility)."""

    def test_status_with_document_id(
        self, runner, mock_batch_processor, mock_progress_monitor
    ):
        """A document id is read with ``batch.get_documents_status``, never as a
        batch id: ``batch.get_status`` answers "Batch not found" for it (#2961)."""
        with patch("idp_cli.cli.display") as mock_display:
            mock_display.show_final_status_summary.return_value = 0

            runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--document-id",
                    "batch-123/doc1.pdf",
                ],
            )

            mock_batch_processor.batch.get_documents_status.assert_called_once_with(
                ["batch-123/doc1.pdf"]
            )
            mock_batch_processor.batch.get_status.assert_not_called()

    def test_waiting_on_a_document_watches_the_document(self, runner):
        """``--wait`` hands the document id to the monitor, which reads it the same
        way as the single read above
        (``test_monitor_and_display_mapping``)."""
        with (
            patch("idp_sdk.IDPClient"),
            patch("idp_cli.cli._monitor_progress", return_value=0) as monitor,
        ):
            runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--document-id",
                    "batch-123/doc1.pdf",
                    "--wait",
                ],
            )

        assert monitor.call_args.kwargs["document_id"] == "batch-123/doc1.pdf"
        # No batch id: the monitor's hints would otherwise name
        # `--batch-id batch-123/doc1.pdf`, which is not found (#3008).
        assert monitor.call_args.kwargs["batch_id"] is None

    def test_waiting_hands_the_region_to_the_monitors_hints(self, runner):
        """The hints printed if the wait stops read the stack in the same Region."""
        with (
            patch("idp_sdk.IDPClient"),
            patch("idp_cli.cli._monitor_progress", return_value=0) as monitor,
        ):
            runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--region",
                    "us-west-2",
                    "--document-id",
                    "batch-123/doc1.pdf",
                    "--wait",
                ],
            )

        assert monitor.call_args.kwargs["region"] == "us-west-2"


class TestStatusCommandOptions:
    """Test various option combinations."""

    def test_status_help_shows_new_options(self, runner):
        """Test that help text includes new options."""
        result = runner.invoke(cli, ["status", "--help"])

        assert result.exit_code == 0
        assert "--object-status" in result.output
        assert "--show-details" in result.output
        assert "--get-time" in result.output
        assert "--include-metering" in result.output

    def test_status_json_format_with_search(
        self,
        runner,
        mock_batch_processor,
        mock_tracking_searcher,
        mock_progress_monitor,
    ):
        """Test status command with JSON format and search."""
        # Mock search results
        mock_tracking_searcher.search_by_pk_and_status.return_value = {
            "success": True,
            "count": 1,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                }
            ],
        }

        # Mock progress monitor
        mock_progress_monitor.get_batch_status.return_value = [
            {
                "document_id": "batch-123/doc1.pdf",
                "status": "COMPLETED",
            }
        ]
        mock_progress_monitor.calculate_statistics.return_value = {}

        with patch("idp_cli.cli.display") as mock_display:
            mock_display.format_status_json.return_value = '{"status": "COMPLETED"}'

            runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--batch-id",
                    "batch-123",
                    "--object-status",
                    "COMPLETED",
                    "--format",
                    "json",
                ],
            )

            # Verify JSON formatting was used
            mock_display.format_status_json.assert_called_once()


class TestStatusCommandIntegration:
    """Integration-style tests for complete workflows."""

    def test_complete_search_workflow(
        self,
        runner,
        mock_batch_processor,
        mock_tracking_searcher,
        mock_progress_monitor,
    ):
        """Test complete workflow: search → display → timing."""
        # Mock search results
        search_results = {
            "success": True,
            "count": 2,
            "items": [
                {
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "batch-123/doc2.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                },
            ],
        }
        mock_tracking_searcher.search_by_pk_and_status.return_value = search_results

        # Mock timing statistics
        mock_tracking_searcher.calculate_timing_statistics.return_value = {
            "success": True,
            "valid_count": 2,
        }

        runner.invoke(
            cli,
            [
                "status",
                "--stack-name",
                "test-stack",
                "--batch-id",
                "batch-123",
                "--object-status",
                "COMPLETED",
                "--get-time",
                "--include-metering",
            ],
        )

        # Verify search and timing steps were called
        mock_tracking_searcher.search_by_pk_and_status.assert_called_once()
        mock_tracking_searcher.calculate_timing_statistics.assert_called_once()
        mock_tracking_searcher.display_timing_statistics.assert_called_once()


class TestStatusJsonStdoutIsPureJson:
    """`status --batch-id ... --format json` puts nothing but the payload on stdout.

    The searcher is real here and only its DynamoDB client is stubbed, because
    the lines that broke `| jq` were printed by the searcher itself; a test that
    mocks the searcher cannot see them (#2199).
    """

    def test_the_searchers_progress_lines_go_to_stderr(
        self, runner, mock_batch_processor
    ):
        import json

        from idp_cli.search_tracking_table import TrackingTableSearcher

        dynamodb = Mock()
        dynamodb.scan.return_value = {
            "Items": [
                {
                    "PK": {"S": "doc#batch-123/doc1.pdf"},
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                }
            ]
        }

        def offline_init(self, stack_name, region=None):
            self.stack_name = stack_name
            self.region = region
            self.dynamodb = dynamodb
            self.table_name = "test-table"

        with patch.object(TrackingTableSearcher, "__init__", offline_init):
            result = runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--batch-id",
                    "batch-123",
                    "--format",
                    "json",
                ],
            )

        dynamodb.scan.assert_called_once()
        payload = json.loads(result.stdout)
        assert isinstance(payload, dict)
        assert "Searching tracking table" in result.stderr
        assert "Found 1 matching documents" in result.stderr


class TestStatusGetTimeJson:
    """`status --get-time --format json` emits the timing statistics as JSON.

    The searcher is real and only its DynamoDB client is stubbed, so the
    statistics are computed by the code under test rather than handed in.
    """

    @staticmethod
    def _invoke(runner, extra_args):
        from idp_cli.search_tracking_table import TrackingTableSearcher

        dynamodb = Mock()
        dynamodb.scan.return_value = {
            "Items": [
                {
                    "PK": {"S": "doc#batch-123/doc1.pdf"},
                    "ObjectKey": {"S": "batch-123/doc1.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                    "QueuedTime": {"S": "2026-01-01T00:00:00+00:00"},
                    "WorkflowStartTime": {"S": "2026-01-01T00:00:10+00:00"},
                    "CompletionTime": {"S": "2026-01-01T00:01:10+00:00"},
                },
                {
                    "PK": {"S": "doc#batch-123/doc2.pdf"},
                    "ObjectKey": {"S": "batch-123/doc2.pdf"},
                    "ObjectStatus": {"S": "COMPLETED"},
                    "QueuedTime": {"S": "2026-01-01T00:00:00+00:00"},
                    "WorkflowStartTime": {"S": "2026-01-01T00:00:20+00:00"},
                    "CompletionTime": {"S": "2026-01-01T00:02:20+00:00"},
                },
            ]
        }

        def offline_init(self, stack_name, region=None):
            self.stack_name = stack_name
            self.region = region
            self.dynamodb = dynamodb
            self.table_name = "test-table"

        with patch.object(TrackingTableSearcher, "__init__", offline_init):
            return runner.invoke(
                cli,
                [
                    "status",
                    "--stack-name",
                    "test-stack",
                    "--batch-id",
                    "batch-123",
                    "--get-time",
                    *extra_args,
                ],
            )

    def test_json_format_emits_the_timing_statistics(self, runner):
        import json

        result = self._invoke(runner, ["--format", "json"])

        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["success"] is True
        assert payload["valid_count"] == 2
        # 60s and 120s from WorkflowStartTime to CompletionTime.
        assert payload["processing_time"]["average"] == 90.0
        assert payload["processing_time"]["max_key"] == "batch-123/doc2.pdf"
        # 10s and 20s from QueuedTime to WorkflowStartTime.
        assert payload["queue_time"]["average"] == 15.0
        assert payload["total_time"]["total"] == 210.0

    def test_table_format_still_renders_the_tables(self, runner):
        result = self._invoke(runner, [])

        assert result.exit_code == 0, result.output
        assert "Timing Statistics:" in result.stdout
        assert "Processing Time" in result.stdout


class TestStatusOfOneReviewedDocument:
    """A single document's status reads its review from ``document.get_status``,
    which adds the note and the earlier results the batch listing leaves out."""

    def test_the_note_and_earlier_reviews_are_shown(self, runner):
        from idp_sdk.models import BatchStatus, DocumentStatus, ReviewInfo
        from idp_sdk.models.document import ReviewResultEntry

        listed = DocumentStatus(
            document_id="batch-1/claim.pdf",
            status="COMPLETED",
            review=ReviewInfo(status="complete", review_result="accepted"),
            review_status="complete",
            bucket="completed",
        )
        full = ReviewInfo(
            status="complete",
            review_result="accepted",
            review_note="Called the customer",
            review_results=[
                ReviewResultEntry(
                    review_result="rerouted",
                    review_target="Fraud team",
                    review_note="Signature looks altered",
                    reviewed_at="2026-12-01T09:00:00Z",
                )
            ],
        )
        batch = BatchStatus(
            batch_id="batch-1/claim.pdf",
            documents=[listed],
            total=1,
            completed=1,
            failed=0,
            in_progress=0,
            queued=0,
            success_rate=100.0,
            all_complete=True,
        )
        with patch("idp_sdk.IDPClient") as client_class:
            client = client_class.return_value
            client.batch.get_documents_status.return_value = batch
            client.document.get_status.return_value = DocumentStatus(
                document_id="batch-1/claim.pdf", status="COMPLETED", review=full
            )
            result = runner.invoke(
                cli,
                ["status", "--stack-name", "s", "--document-id", "batch-1/claim.pdf"],
            )

        client.document.get_status.assert_called_once_with("batch-1/claim.pdf")
        assert "Review note: Called the customer" in result.output
        assert "Earlier reviews: 1" in result.output
        assert "Signature looks altered" in result.output
