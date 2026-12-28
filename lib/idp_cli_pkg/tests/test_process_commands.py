# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Tests for the four document-submitting commands and the two bodies behind them.

`process` and its deprecated alias `run-inference` are thin wrappers over
`_process_impl`, which accepts four mutually exclusive input sources — `--manifest`,
`--dir`, `--s3-uri`, `--test-set` — and hands three of them to `IDPClient.batch.process`
with a *different* keyword set each. Which source was given therefore decides which
arguments the SDK receives, and the wrong keyword set does not fail: `file_pattern` sent
down the manifest path would be accepted and ignored, and a dropped `config_version`
would process the batch under whatever configuration the profile currently holds while
the caller believes they pinned one. So most of what follows asserts the exact keyword
dictionary for each branch rather than spot-checking one argument.

`reprocess` and its deprecated alias `rerun-inference` both route to
`_rerun_inference_impl`, which re-runs documents that already exist and deletes
intermediate results as it goes. Two things are the contract there: which documents get
selected (an explicit `--document-ids` list, or every document in a `--batch-id`, and
never both), and whether the user was asked first. The confirmation tests read the
negative case off the client — answering "no" must leave `batch.reprocess` uncalled —
because "printed a cancellation message" and "started nothing" are different claims.

Refusals are asserted with the `api_calls` fixture as well as the patched client, since
input validation happens before `idp_sdk` is even imported: a refusal must make no AWS
call at all, and `api_calls` is the place that is visible.

Both spellings of the reprocess command are exercised through the `cli` group by name,
not by calling the implementation: the wiring between the command and the body is
itself something that has been wrong here, and a test that calls the body cannot see
it.

`--config` is the one option here that is refused rather than honoured: no layer below
the CLI applies a configuration file to a batch, so submitting one under a file the
caller supplied would run at full cost under the stack's existing configuration. Those
tests assert what was *not* submitted, not only what was printed.
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from idp_cli.cli import cli
from idp_sdk.models import BatchProcessResult, BatchReprocessResult

PROCESS_COMMANDS = ("process", "run-inference")
REPROCESS_COMMANDS = ("reprocess", "rerun-inference")


@pytest.fixture
def runner():
    return CliRunner()


def process_result(
    batch_id: str = "cli-batch-20250102-030405",
    queued: int = 3,
    uploaded: int = 0,
    failed: int = 0,
) -> BatchProcessResult:
    """The real SDK model, so a field the command reads by the wrong name raises."""
    return BatchProcessResult(
        batch_id=batch_id,
        document_ids=[f"{batch_id}/doc{i}.pdf" for i in range(queued)],
        queued=queued,
        uploaded=uploaded,
        failed=failed,
        source="./docs",
        output_prefix="cli-batch",
        timestamp=datetime(2025, 1, 2, 3, 4, 5),
    )


def reprocess_result(
    queued: int = 2, failed: int = 0, failed_documents=None, results=None
) -> BatchReprocessResult:
    """A reprocess answer. ``results`` maps document id to whether it was queued;
    the SDK always fills the list, and the monitor watches its queued entries."""
    from idp_sdk.models import DocumentReprocessResult

    return BatchReprocessResult(
        documents_queued=queued,
        documents_failed=failed,
        failed_documents=failed_documents or [],
        step="extraction",
        results=[
            DocumentReprocessResult(
                document_id=document_id,
                step="extraction",
                queued=was_queued,
                status="QUEUED" if was_queued else "REFUSED",
            )
            for document_id, was_queued in (results or {}).items()
        ],
    )


def patched_client(result=None):
    """Patch `idp_sdk.IDPClient` and pre-load `batch.process` with `result`.

    `_process_impl` does `from idp_sdk import IDPClient` inside the function body, so
    the module attribute is the seam. Returns the patcher; use it as a context manager
    and read `mock_cls.return_value` for the client.
    """
    patcher = patch("idp_sdk.IDPClient")
    mock_cls = patcher.start()
    client = MagicMock()
    client.batch.process.return_value = result or process_result()
    mock_cls.return_value = client
    return patcher, mock_cls, client


class TestInputSourceValidation:
    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_no_input_source_is_refused_before_anything_is_submitted(
        self, runner, command, api_calls
    ):
        """Exit 1, a message naming all four options, and no AWS call whatsoever.

        The validation runs ahead of `from idp_sdk import IDPClient`, so this also
        pins that a mistyped invocation costs nothing: no client is constructed, no
        stack is described, nothing is uploaded.
        """
        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(cli, [command, "--stack-name", "my-stack"])

        assert result.exit_code == 1
        assert (
            "Error: Must specify one of: --manifest, --dir, --s3-uri, or --test-set"
            in result.output
        )
        assert mock_cls.called is False
        assert api_calls.operations() == []

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    @pytest.mark.parametrize(
        "extra",
        [
            ["--manifest", "MANIFEST", "--dir", "DIR"],
            ["--manifest", "MANIFEST", "--s3-uri", "s3://bucket/prefix/"],
            ["--manifest", "MANIFEST", "--test-set", "fcc-example"],
            ["--dir", "DIR", "--s3-uri", "s3://bucket/prefix/"],
            ["--dir", "DIR", "--test-set", "fcc-example"],
            ["--s3-uri", "s3://bucket/prefix/", "--test-set", "fcc-example"],
        ],
        ids=[
            "manifest+dir",
            "manifest+s3",
            "manifest+testset",
            "dir+s3",
            "dir+testset",
            "s3+testset",
        ],
    )
    def test_two_input_sources_are_refused(
        self, runner, tmp_path, command, extra, api_calls
    ):
        """Every pair, because the check counts sources rather than testing pairs.

        `--manifest` and `--dir` are `click.Path(exists=True)`, so the placeholders
        are substituted for a real file and a real directory — otherwise click would
        reject the path first and this would pass without the command's own check
        running.
        """
        manifest = tmp_path / "docs.csv"
        manifest.write_text("path\n", encoding="utf-8")
        directory = tmp_path / "documents"
        directory.mkdir()
        args = [
            str(manifest) if a == "MANIFEST" else str(directory) if a == "DIR" else a
            for a in extra
        ]

        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(cli, [command, "--stack-name", "my-stack", *args])

        assert result.exit_code == 1
        assert "Error: Cannot specify multiple input sources" in result.output
        assert mock_cls.called is False
        assert api_calls.operations() == []

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_all_four_sources_at_once_is_refused(self, runner, tmp_path, command):
        manifest = tmp_path / "docs.csv"
        manifest.write_text("path\n", encoding="utf-8")
        directory = tmp_path / "documents"
        directory.mkdir()

        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(
                cli,
                [
                    command,
                    "--stack-name",
                    "my-stack",
                    "--manifest",
                    str(manifest),
                    "--dir",
                    str(directory),
                    "--s3-uri",
                    "s3://bucket/prefix/",
                    "--test-set",
                    "fcc-example",
                ],
            )

        assert result.exit_code == 1
        assert "Cannot specify multiple input sources" in result.output
        assert mock_cls.called is False

    def test_a_missing_manifest_path_is_refused_by_click_itself(self, runner):
        """`--manifest` is `click.Path(exists=True)`, so this is exit 2, not exit 1.

        Worth distinguishing: exit 2 is click's usage error and comes with the usage
        block, whereas the command's own refusals above are exit 1. A script that
        keys on the exit code sees two different failures here.
        """
        result = runner.invoke(
            cli, ["process", "--stack-name", "my-stack", "--manifest", "no-such.csv"]
        )

        assert result.exit_code == 2
        assert "no-such.csv" in result.output


class TestInputSourceDispatch:
    def test_the_manifest_path_sends_the_manifest_and_no_scan_options(
        self, runner, tmp_path
    ):
        """Exact keyword set: `file_pattern` and `recursive` are not part of it.

        A manifest lists its documents, so passing scan options down this branch
        would be meaningless — and silently accepted. Asserting the whole dictionary
        is what makes that visible.
        """
        manifest = tmp_path / "docs.csv"
        manifest.write_text("path\n", encoding="utf-8")
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--manifest",
                    str(manifest),
                    "--batch-id",
                    "my-experiment-v1",
                    "--number-of-files",
                    "5",
                    "--config-profile",
                    "lending",
                    "--config-revision",
                    "7",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        call = client.batch.process.call_args
        assert call.args == ()
        assert call.kwargs == {
            "manifest": str(manifest),
            "batch_prefix": "cli-batch",
            "batch_id": "my-experiment-v1",
            "number_of_files": 5,
            "config_version": "lending",
            "config_revision": 7,
        }

    def test_the_directory_path_sends_the_scan_options(self, runner, tmp_path):
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--dir",
                    str(directory),
                    "--file-pattern",
                    "invoice*.pdf",
                    "--no-recursive",
                    "--batch-prefix",
                    "nightly",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert client.batch.process.call_args.kwargs == {
            "directory": str(directory),
            "file_pattern": "invoice*.pdf",
            "recursive": False,
            "batch_prefix": "nightly",
            "batch_id": None,
            "number_of_files": None,
            "config_version": None,
            "config_revision": None,
        }

    def test_the_directory_path_defaults_to_recursive_pdf_scanning(
        self, runner, tmp_path
    ):
        """The two scan defaults are documented in `--help` and are easy to invert."""
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        kwargs = client.batch.process.call_args.kwargs
        assert kwargs["file_pattern"] == "*.pdf"
        assert kwargs["recursive"] is True

    def test_the_s3_path_sends_the_uri_and_the_scan_options(self, runner):
        """No `exists=True` on `--s3-uri`, so the URI is passed through verbatim."""
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--s3-uri",
                    "s3://data-lake/archive/2024/",
                    "--file-pattern",
                    "*.tif",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert client.batch.process.call_args.kwargs == {
            "s3_uri": "s3://data-lake/archive/2024/",
            "file_pattern": "*.tif",
            "recursive": True,
            "batch_prefix": "cli-batch",
            "batch_id": None,
            "number_of_files": None,
            "config_version": None,
            "config_revision": None,
        }

    def test_the_stack_name_and_region_reach_the_client_constructor(
        self, runner, tmp_path
    ):
        """`--region` must reach `IDPClient`, not be left to ambient resolution.

        The conftest removes `AWS_PROFILE` and points the config file at
        `os.devnull`, so nothing else could supply a region here — an assertion that
        passes for the wrong reason is the thing being avoided.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--dir",
                    str(directory),
                    "--region",
                    "eu-west-2",
                ],
            )
        finally:
            patcher.stop()

        mock_cls.assert_called_once_with(stack_name="my-stack", region="eu-west-2")

    def test_no_region_option_leaves_the_region_unset(self, runner, tmp_path):
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        mock_cls.assert_called_once_with(stack_name="my-stack", region=None)

    def test_run_inference_is_the_same_body_as_process(self, runner, tmp_path):
        """The deprecated alias must not drift: same keywords, same client call."""
        directory = tmp_path / "documents"
        directory.mkdir()
        seen = []
        for command in PROCESS_COMMANDS:
            patcher, mock_cls, client = patched_client()
            try:
                result = runner.invoke(
                    cli,
                    [
                        command,
                        "--stack-name",
                        "my-stack",
                        "--dir",
                        str(directory),
                        "--number-of-files",
                        "2",
                    ],
                )
            finally:
                patcher.stop()
            assert result.exit_code == 0, result.output
            seen.append(client.batch.process.call_args.kwargs)

        assert seen[0] == seen[1]

    def test_run_inference_help_says_it_is_deprecated(self, runner):
        result = runner.invoke(cli, ["run-inference", "--help"])

        assert result.exit_code == 0
        assert "DEPRECATED" in result.output
        assert "idp-cli process" in result.output

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_the_config_option_is_refused_rather_than_silently_dropped(
        self, runner, tmp_path, command
    ):
        """`--config` cannot be applied to a batch, so the batch is not submitted.

        Nothing in the submission path applies a configuration file. `batch.process`
        takes a `config_path` and hands it to `BatchProcessor`, which assigns
        `self.config_path` and never reads it — so forwarding the value would leave
        the run under the stack's existing configuration exactly as before while
        looking wired. The refusal is asserted on the client as well as on the
        message: "printed an error" and "submitted nothing" are different claims, and
        the second is the one that matters when the alternative was a paid run under
        the wrong configuration.

        The `api_calls` fixture is deliberately *not* used, although the other
        refusals in this module do use it. `IDPClient` is patched here and the `--dir`
        path builds no boto3 client of its own, so no mutation of the guard can put an
        entry in that log: an `api_calls.operations() == []` assertion would hold
        whether the guard existed or not, and apparent coverage is worse than none.
        `mock_cls.called is False` is the assertion that carries the claim.

        Both spellings are covered because the option is declared separately on each
        command and both route to the same body.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        config = tmp_path / "config.yaml"
        config.write_text("classes: []\n", encoding="utf-8")
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    command,
                    "--stack-name",
                    "my-stack",
                    "--dir",
                    str(directory),
                    "--config",
                    str(config),
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1, result.output
        assert "--config is not applied to a batch submission" in result.output
        # The remedy has to be actionable, so both halves of it are named.
        assert "idp-cli config-upload" in result.output
        assert "--config-profile" in result.output
        # Nothing was submitted and nothing was built, so nothing was paid for.
        assert client.batch.process.called is False
        assert mock_cls.called is False
        # No --region given, so the remedy names none.
        assert "--region" not in result.output

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_the_config_remedy_names_the_commands_region(
        self, runner, tmp_path, command
    ):
        """Pasted as printed, the remedy uploads to and processes on the same stack."""
        directory = tmp_path / "documents"
        directory.mkdir()
        config = tmp_path / "config.yaml"
        config.write_text("classes: []\n", encoding="utf-8")
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    command,
                    "--stack-name",
                    "my-stack",
                    "--region",
                    "us-west-2",
                    "--dir",
                    str(directory),
                    "--config",
                    str(config),
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1, result.output
        assert (
            "idp-cli config-upload --stack-name my-stack --region us-west-2 "
            "--config-file"
        ) in result.output
        assert (
            "idp-cli process --stack-name my-stack --region us-west-2 ... "
            "--config-profile <name>"
        ) in result.output

    def test_the_config_refusal_is_about_the_option_not_the_file(
        self, runner, tmp_path
    ):
        """The file is never opened, so its contents cannot be what triggers the exit.

        This is the discriminator against passing for the wrong reason. The refusal
        runs ahead of `from idp_sdk import IDPClient`, so a YAML parse error from the
        SDK's own loader is not a possible explanation for the non-zero exit — and to
        make that unmistakable the file written here is *not valid YAML*, while the
        message is the option refusal rather than anything about parsing. A future
        change that started honouring `--config` by opening the file would fail here
        on one of these fragments, which is the signal wanted.

        The fragments are chosen so that none of them can occur in a filesystem path:
        an earlier version looked for `"yaml"` and stripped `"config.yaml"` from the
        output first, which Rich can fold across a line break for a long enough
        `tmp_path`, leaving `"yaml"` in the text and failing on the path rather than
        on a parse error.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        config = tmp_path / "config.yaml"
        config.write_text("this: is: not: yaml: [", encoding="utf-8")
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--dir",
                    str(directory),
                    "--config",
                    str(config),
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1, result.output
        assert "--config is not applied to a batch submission" in result.output
        for parser_noise in (
            "mapping values",
            "ScannerError",
            "ParserError",
            "while scanning",
            "while parsing",
            "expected ',' or",
        ):
            assert parser_noise not in result.output

    def test_a_config_path_that_does_not_exist_reaches_the_refusal(
        self, runner, tmp_path
    ):
        """The option is untyped, so a mistyped path is one round trip, not two.

        With `type=click.Path(exists=True)` click would exit 2 on the path before the
        refusal was reached, and the user would fix the typo only to be told the
        option is not applied at all. Nothing opens the file, so its existence is
        irrelevant to the answer.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--dir",
                    str(directory),
                    "--config",
                    str(tmp_path / "typo.yaml"),
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1, result.output
        assert "--config is not applied to a batch submission" in result.output
        assert "does not exist" not in result.output
        assert mock_cls.called is False

    def test_a_batch_without_the_config_option_still_submits(self, runner, tmp_path):
        """The refusal is conditional: the ordinary submission is untouched.

        Without this, a refusal written unconditionally — or one whose guard is
        inverted — would pass every assertion in the test above.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli,
                ["process", "--stack-name", "my-stack", "--dir", str(directory)],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "Batch ID:" in result.output
        assert client.batch.process.called is True
        assert "--config is not applied" not in result.output


class TestSubmissionOutput:
    def test_the_batch_id_and_queued_count_are_always_reported(self, runner, tmp_path):
        """The batch id is the only handle a caller has for every later command."""
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client(
            process_result(batch_id="cli-batch-xyz", queued=3)
        )
        try:
            result = runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "Batch ID: cli-batch-xyz" in result.output
        assert "Documents queued: 3" in result.output

    def test_upload_and_failure_lines_appear_only_when_non_zero(self, runner, tmp_path):
        directory = tmp_path / "documents"
        directory.mkdir()

        patcher, mock_cls, client = patched_client(
            process_result(queued=4, uploaded=4, failed=2)
        )
        try:
            noisy = runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        patcher, mock_cls, client = patched_client(
            process_result(queued=4, uploaded=0, failed=0)
        )
        try:
            quiet = runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        assert "Files uploaded: 4" in noisy.output
        assert "Files failed: 2" in noisy.output
        assert "Files uploaded" not in quiet.output
        assert "Files failed" not in quiet.output
        # A partial failure is still exit 0: the batch was submitted.
        assert noisy.exit_code == 0

    def test_an_sdk_failure_is_reported_and_exits_one(self, runner, tmp_path):
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.process.side_effect = RuntimeError("InputBucket does not exist")
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1
        assert "Error: InputBucket does not exist" in result.output


class TestMonitorFlag:
    def test_monitor_hands_the_client_and_batch_id_to_the_monitor(
        self, runner, tmp_path
    ):
        """The monitor is given the already-built client, not a stack name.

        `_monitor_progress` treats a non-client first argument as a legacy stack
        name and builds its own client from it, so passing the wrong thing here does
        not fail — it silently doubles the stack lookups and watches the right batch
        anyway. Hence an assertion on the keywords.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client(
            process_result(batch_id="cli-batch-xyz", queued=2)
        )
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                result = runner.invoke(
                    cli,
                    [
                        "process",
                        "--stack-name",
                        "my-stack",
                        "--dir",
                        str(directory),
                        "--monitor",
                        "--refresh-interval",
                        "11",
                    ],
                )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        monitor.assert_called_once_with(
            client=client,
            batch_id="cli-batch-xyz",
            refresh_interval=11,
            region=None,
        )

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_the_monitor_is_told_the_region_its_hints_must_name(
        self, runner, tmp_path, command
    ):
        """A hint printed when the watch stops names the stack in the command's
        Region; without it the stack is looked up in the default Region."""
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                result = runner.invoke(
                    cli,
                    [
                        command,
                        "--stack-name",
                        "my-stack",
                        "--region",
                        "us-west-2",
                        "--dir",
                        str(directory),
                        "--monitor",
                    ],
                )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert monitor.call_args.kwargs["region"] == "us-west-2"

    def test_without_monitor_nothing_is_watched(self, runner, tmp_path):
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                runner.invoke(
                    cli,
                    ["process", "--stack-name", "my-stack", "--dir", str(directory)],
                )
        finally:
            patcher.stop()

        assert monitor.called is False

    def test_monitor_is_skipped_when_nothing_was_queued(self, runner, tmp_path):
        """Nothing queued means nothing to watch, and the loop would wait 60s for it.

        `_monitor_progress` treats an empty batch as `all_complete` immediately but
        holds for its 60-second grace period before believing it, so monitoring a
        zero-document submission would hang for a minute and then print an empty
        summary.
        """
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client(process_result(queued=0))
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                result = runner.invoke(
                    cli,
                    [
                        "process",
                        "--stack-name",
                        "my-stack",
                        "--dir",
                        str(directory),
                        "--monitor",
                    ],
                )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "Documents queued: 0" in result.output
        assert monitor.called is False

    def test_the_default_refresh_interval_is_five_seconds(self, runner, tmp_path):
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                runner.invoke(
                    cli,
                    [
                        "process",
                        "--stack-name",
                        "my-stack",
                        "--dir",
                        str(directory),
                        "--monitor",
                    ],
                )
        finally:
            patcher.stop()

        assert monitor.call_args.kwargs["refresh_interval"] == 5


class TestTestSetPath:
    """`--test-set` is a different code path: a Lambda-driven test run, not an upload.

    The command starts it with `client.batch.process_test_set`; the output that run
    prints, through the real SDK, is pinned in `test_test_set_start_output.py`.
    """

    def test_the_test_set_path_calls_the_sdk_and_not_batch_process(self, runner):
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.return_value = process_result(
            batch_id="test-run-42", queued=6
        )
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--test-set",
                    "fcc-example-test",
                    "--context",
                    "Experiment v2.1",
                    "--number-of-files",
                    "6",
                    "--config-profile",
                    "v2",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert client.batch.process.called is False
        client.batch.process_test_set.assert_called_once()
        call = client.batch.process_test_set.call_args
        assert call.args == ("fcc-example-test",)
        progress = call.kwargs.pop("progress")
        assert callable(progress)
        assert call.kwargs == {
            "context": "Experiment v2.1",
            "number_of_files": 6,
            "config_version": "v2",
            "config_revision": None,
            "test_set_version": None,
        }
        assert "Batch ID: test-run-42" in result.output
        assert "Documents queued: 6" in result.output

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    @pytest.mark.parametrize("monitor_flag", [False, True])
    def test_a_test_run_names_test_result_with_its_run_id(
        self, runner, command, monitor_flag
    ):
        """The run's scores are read with ``test-result --test-run-id``, which
        ``status`` does not show, so the command says how, with the same stack and
        Region it ran against, whether or not it watched the run."""
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.return_value = process_result(
            batch_id="test-run-42", queued=1
        )
        args = [
            command,
            "--stack-name",
            "my-stack",
            "--region",
            "us-west-2",
            "--test-set",
            "fcc-example-test",
        ] + (["--monitor"] if monitor_flag else [])
        try:
            with patch("idp_cli.cli._monitor_progress", return_value=0) as monitor:
                result = runner.invoke(cli, args)
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert monitor.called is monitor_flag
        assert (
            "idp-cli test-result --stack-name my-stack --region us-west-2 "
            "--test-run-id test-run-42 --wait"
        ) in result.output

    def test_a_test_run_hint_without_a_region_names_none(self, runner):
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.return_value = process_result(
            batch_id="test-run-42", queued=1
        )
        try:
            result = runner.invoke(
                cli,
                ["process", "--stack-name", "my-stack", "--test-set", "fcc"],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert (
            "idp-cli test-result --stack-name my-stack --test-run-id test-run-42 --wait"
        ) in result.output
        assert "--region" not in result.output

    def test_a_batch_that_is_not_a_test_run_names_no_test_result(
        self, runner, tmp_path
    ):
        directory = tmp_path / "documents"
        directory.mkdir()
        patcher, mock_cls, client = patched_client()
        try:
            result = runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--dir", str(directory)]
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "test-result" not in result.output

    def test_a_pinned_config_revision_reaches_the_test_set_path(self, runner):
        """`--config-revision` is honoured on `--test-set`, as it is on the others.

        A dropped revision runs `--test-set --config-profile v2 --config-revision 7`
        under whatever v2 currently holds while the run is recorded, and later
        compared, as r7. The assertion is on the value, because a call site passing a
        literal `None` would satisfy a check for the key.
        """
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.return_value = process_result(queued=1)
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--test-set",
                    "fcc-example-test",
                    "--config-profile",
                    "v2",
                    "--config-revision",
                    "7",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        kwargs = client.batch.process_test_set.call_args.kwargs
        assert kwargs["config_version"] == "v2"
        assert kwargs["config_revision"] == 7

    def test_the_test_set_counts_come_from_the_sdk_result(self, runner):
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.return_value = process_result(
            batch_id="test-run-42", queued=6, uploaded=2, failed=1
        )
        try:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--test-set",
                    "fcc-example-test",
                ],
            )
        finally:
            patcher.stop()

        assert "Documents queued: 6" in result.output
        assert "Files uploaded: 2" in result.output
        assert "Files failed: 1" in result.output

    def test_a_test_set_failure_is_reported_and_exits_one(self, runner):
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.side_effect = RuntimeError("test set not found")
        try:
            result = runner.invoke(
                cli, ["process", "--stack-name", "my-stack", "--test-set", "nope"]
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1
        assert "Error: test set not found" in result.output


class TestReprocessReachesTheSharedImplementation:
    """`reprocess` runs, and runs the same body its deprecated alias runs.

    The defect these pin is that `reprocess` used to end with
    `return rerun_inference(...)`, and `rerun_inference` is not a function — it is
    the `click.Command` the `@cli.command` decorator left behind. Calling a
    `Command` invokes `Command.main()`, which takes at most five arguments, so the
    eight forwarded ones raised `TypeError` before any of the command's own code
    ran and `idp-cli reprocess` had never worked at all. The fix routes it to
    `_rerun_inference_impl`, the plain function `rerun-inference` already called.

    Every test here goes through the `cli` group with the command *named*, rather
    than calling the implementation, because the defect was entirely in that
    wiring: a test that called `_rerun_inference_impl` directly passed throughout.
    """

    def test_reprocess_runs_and_submits_the_documents(self, runner):
        """Exit 0 and a real reprocess call — the shape that was unreachable."""
        patcher, mock_cls, client = patched_client()
        client.batch.reprocess.return_value = reprocess_result(queued=1)
        try:
            result = runner.invoke(
                cli,
                [
                    "reprocess",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "batch-1/doc.pdf",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert result.exception is None, result.exception
        client.batch.reprocess.assert_called_once_with(
            step="extraction",
            document_ids=["batch-1/doc.pdf"],
            batch_id=None,
            skip=[],
            version=None,
            revision=None,
        )
        assert "Queued 1 documents for extraction reprocessing" in result.output

    @pytest.mark.parametrize("command", REPROCESS_COMMANDS)
    def test_both_spellings_make_the_same_sdk_call(self, runner, command):
        """The documented name and the deprecated one are interchangeable.

        This is the property the fix is for: `reprocess` is what `--help` and
        `docs/idp-cli.md` point users at, and it must do what `rerun-inference`
        does rather than being a second, differently-behaving path. Parametrising
        one test over both spellings is what makes a future divergence fail.
        """
        patcher, mock_cls, client = patched_client()
        client.batch.reprocess.return_value = reprocess_result(queued=2)
        try:
            result = runner.invoke(
                cli,
                [
                    command,
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "classification",
                    "--document-ids",
                    "batch-1/a.pdf, batch-1/b.pdf",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert mock_cls.call_args.kwargs == {"stack_name": "my-stack", "region": None}
        client.batch.reprocess.assert_called_once_with(
            step="classification",
            document_ids=["batch-1/a.pdf", "batch-1/b.pdf"],
            batch_id=None,
            skip=[],
            version=None,
            revision=None,
        )

    def test_reprocess_reaches_its_own_input_validation(self, runner, api_calls):
        """The refusal `_rerun_inference_impl` prints is now reachable.

        Through the broken wiring the `TypeError` was raised before the body, so
        neither `--document-ids` nor `--batch-id` produced no message at all. The
        refusal must also cost nothing: no client, no AWS call.
        """
        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(
                cli,
                ["reprocess", "--stack-name", "my-stack", "--step", "classification"],
            )

        assert result.exit_code == 1
        assert not isinstance(result.exception, TypeError), result.exception
        assert (
            "Error: Must specify either --document-ids or --batch-id" in result.output
        )
        assert mock_cls.called is False
        assert api_calls.operations() == []

    def test_its_help_still_works(self, runner):
        """The option surface, unchanged by the rewiring of the body."""
        result = runner.invoke(cli, ["reprocess", "--help"])

        assert result.exit_code == 0
        for option in (
            "--step",
            "--document-ids",
            "--batch-id",
            "--force",
            "--monitor",
        ):
            assert option in result.output


class TestRerunSelection:
    """`rerun-inference` is the spelling that reaches `_rerun_inference_impl` today."""

    def test_neither_document_ids_nor_batch_id_is_refused(self, runner, api_calls):
        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "classification",
                ],
            )

        assert result.exit_code == 1
        assert (
            "Error: Must specify either --document-ids or --batch-id" in result.output
        )
        assert mock_cls.called is False
        assert api_calls.operations() == []

    def test_both_document_ids_and_batch_id_is_refused(self, runner, api_calls):
        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "classification",
                    "--document-ids",
                    "batch-1/doc.pdf",
                    "--batch-id",
                    "batch-1",
                ],
            )

        assert result.exit_code == 1
        assert (
            "Error: Cannot specify both --document-ids and --batch-id" in result.output
        )
        assert mock_cls.called is False
        assert api_calls.operations() == []

    @pytest.mark.parametrize("step", ["nonsense", "apply_review_changes", "OCR"])
    def test_an_unknown_step_is_refused_by_the_choice_type(self, runner, step):
        """The choices are the steps a run can start at; anything else is a usage
        error, before a client is built."""
        result = runner.invoke(
            cli,
            [
                "rerun-inference",
                "--stack-name",
                "my-stack",
                "--step",
                step,
                "--document-ids",
                "batch-1/doc.pdf",
            ],
        )

        assert result.exit_code == 2
        assert step in result.output

    def test_a_document_id_list_is_split_and_stripped(self, runner):
        """Whitespace around a comma is ordinary when the list is pasted from a report.

        The list is passed to the SDK explicitly with `batch_id=None`, which is what
        tells the SDK not to re-resolve the selection itself.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=3)
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    " batch-1/a.pdf , batch-1/b.pdf,batch-1/c.pdf ",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        client.batch.reprocess.assert_called_once_with(
            step="extraction",
            document_ids=["batch-1/a.pdf", "batch-1/b.pdf", "batch-1/c.pdf"],
            batch_id=None,
            skip=[],
            version=None,
            revision=None,
        )
        assert client.batch.get_document_ids.called is False
        assert "Processing 3 specified documents" in result.output

    def test_a_batch_id_is_expanded_into_an_explicit_document_list(self, runner):
        """The batch is resolved here and the resolved list is what the SDK is given.

        `batch_id=None` in the reprocess call is deliberate — passing the batch id
        through would make the SDK fetch the list a second time, and the count the
        user was shown in the confirmation prompt would then not be the count that
        was acted on.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.get_document_ids.return_value = [
            "batch-1/a.pdf",
            "batch-1/b.pdf",
        ]
        client.batch.reprocess.return_value = reprocess_result(queued=2)
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "classification",
                    "--batch-id",
                    "cli-batch-20251015-143000",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        client.batch.get_document_ids.assert_called_once_with(
            "cli-batch-20251015-143000"
        )
        client.batch.reprocess.assert_called_once_with(
            step="classification",
            document_ids=["batch-1/a.pdf", "batch-1/b.pdf"],
            batch_id=None,
            skip=[],
            version=None,
            revision=None,
        )
        assert "Found 2 documents in batch" in result.output

    def test_an_empty_batch_is_still_submitted_with_an_empty_list(self, runner):
        """Pinned as it behaves today: a selection of nothing is not short-circuited.

        A `--batch-id` that resolves to no documents prints "Found 0 documents in
        batch", asks "Reprocess 0 documents from extraction step?", and on
        confirmation calls the SDK with an empty list. Nothing is harmed — the SDK
        queues nothing and the command reports nothing queued — but the user is
        prompted to confirm an operation with no subject, and the exit code is 0,
        which a script cannot distinguish from a reprocess that did work.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.get_document_ids.return_value = []
        client.batch.reprocess.return_value = reprocess_result(queued=0)
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--batch-id",
                    "empty-batch",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "Found 0 documents in batch" in result.output
        client.batch.reprocess.assert_called_once_with(
            step="extraction",
            document_ids=[],
            batch_id=None,
            skip=[],
            version=None,
            revision=None,
        )
        # Nothing queued, so no "Queued N documents" line and no monitoring.
        assert "Queued" not in result.output

    def test_a_batch_lookup_failure_is_reported_and_exits_one(self, runner):
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.get_document_ids.side_effect = RuntimeError("no such batch")
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--batch-id",
                    "typo",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1
        assert "Error: no such batch" in result.output
        assert client.batch.reprocess.called is False


class TestRerunConfirmation:
    def test_answering_no_starts_nothing(self, runner, api_calls):
        """The negative case read off the client, not off the printed message.

        This is the destructive command in the pair — classification reprocessing
        deletes every extraction result the documents have — so "declined" has to
        mean the SDK was never called, and no AWS call was made either.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "classification",
                    "--document-ids",
                    "batch-1/a.pdf,batch-1/b.pdf",
                ],
                input="n\n",
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0
        assert "Rerun cancelled" in result.output
        assert client.batch.reprocess.called is False
        assert api_calls.operations() == []

    def test_the_prompt_names_the_count_and_the_step(self, runner):
        """A confirmation that does not say what it will do is not a confirmation."""
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "a.pdf,b.pdf,c.pdf",
                ],
                input="n\n",
            )
        finally:
            patcher.stop()

        assert "Reprocess 3 documents from extraction step?" in result.output

    def test_pressing_enter_accepts_because_the_default_is_yes(self, runner):
        """Pinned as it behaves today: `click.confirm(..., default=True)`.

        Enter on a prompt that clears extraction results is a destructive default.
        It is the current behaviour and the prompt shows `[Y/n]`, so it is at least
        visible; a test is here so that flipping it is a deliberate change.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=2)
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "a.pdf,b.pdf",
                ],
                input="\n",
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "[Y/n]" in result.output
        assert client.batch.reprocess.called is True

    def test_force_skips_the_prompt_entirely(self, runner):
        """With no stdin at all: a prompt would fail the invocation rather than pass."""
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "a.pdf",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        assert "Reprocess 1 documents" not in result.output
        assert client.batch.reprocess.called is True

    @pytest.mark.parametrize(
        ("step", "cleared", "kept"),
        [
            (
                "classification",
                [
                    "Classification",
                    "Extraction",
                    "Assessment",
                    "Policy Rule Validation",
                    "Summarization",
                    "Evaluation",
                ],
                ["OCR"],
            ),
            (
                "extraction",
                [
                    "Extraction",
                    "Assessment",
                    "Policy Rule Validation",
                    "Summarization",
                    "Evaluation",
                ],
                ["OCR", "Classification"],
            ),
            (
                "summarization",
                ["Summarization", "Evaluation"],
                [
                    "Extraction",
                    "Assessment",
                    "Policy Rule Validation",
                    "Bedrock Data Automation results",
                ],
            ),
        ],
    )
    def test_the_prompt_says_what_each_step_destroys_and_keeps(
        self, runner, step, cleared, kept
    ):
        """This inventory is the only thing a user has to judge the prompt by.

        The steps clear different amounts of state — a run from classification
        throws away the extraction results as well — and the lists are printed
        before the confirmation, so getting them the wrong way round would invite
        the user to approve far more deletion than they intended. The lists come
        from the step list, so each name appears in the section it belongs to.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        mock_cls.return_value = MagicMock()
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    step,
                    "--document-ids",
                    "a.pdf",
                ],
                input="n\n",
            )
        finally:
            patcher.stop()

        assert f"Rerun Step: {step}" in result.output
        pipeline = _inventory(result.output, "Pipeline mode")
        for name in cleared:
            assert f"• {name}" in pipeline["cleared"], (name, pipeline)
        for name in kept:
            if name == "Bedrock Data Automation results":
                assert (
                    f"• {name}" in _inventory(result.output, "Blueprint mode")["kept"]
                )
            else:
                assert f"• {name}" in pipeline["kept"], (name, pipeline)
                assert f"• {name}" not in pipeline["cleared"]

    def test_a_run_from_the_beginning_keeps_nothing(self, runner):
        result = _decline(runner, "beginning")

        pipeline = _inventory(result.output, "Pipeline mode")
        assert "• OCR" in pipeline["cleared"]
        assert "Nothing: the run starts at the beginning" in pipeline["kept"]

    def test_ocr_is_the_beginning(self, runner):
        assert _inventory(
            _decline(runner, "ocr").output, "Pipeline mode"
        ) == _inventory(_decline(runner, "beginning").output, "Pipeline mode")

    def test_a_step_that_one_mode_lacks_says_so(self, runner):
        """Assessment is a Pipeline mode step: a BDA document is refused, and the
        prompt says so before the user confirms."""
        result = _decline(runner, "assessment")

        assert "The step 'assessment' does not exist in Blueprint mode" in result.output
        assert "• Assessment" in _inventory(result.output, "Pipeline mode")["cleared"]

    def test_each_mode_is_shown_once(self, runner):
        """Which mode a document is in is the stack's to say, so the prompt shows
        what the step means in each, once."""
        result = _decline(runner, "evaluation")

        assert result.output.count("Pipeline mode") == 1
        assert result.output.count("Blueprint mode") == 1
        assert result.output.count("What will be cleared and produced again") == 2

    def test_a_skipped_step_is_listed_as_kept(self, runner):
        """Skipping does not clear: the step's existing output stays."""
        result = _decline(runner, "extraction", "--skip", "summarization")

        pipeline = _inventory(result.output, "Pipeline mode")
        assert "• Summarization (skipped)" in pipeline["kept"]
        assert "• Summarization" not in pipeline["cleared"]
        assert "• Evaluation" in pipeline["cleared"]

    def test_the_inventory_is_the_planned_steps_description(self, runner):
        """Each mode's lists are what ``planned.describe_start`` answers for it:
        the prompt derives nothing of its own."""
        from idp_common.run_plan import planned

        asked = []

        def describe_start(start, mode, *, skip=()):
            asked.append((start, mode, tuple(skip)))
            return planned.StartDescription(["Made again"], ["Read"], ["Left"])

        with patch.object(planned, "describe_start", describe_start):
            result = _decline(runner, "extraction", "--skip", "evaluation")

        assert asked == [
            ("extraction", "pipeline", ("evaluation",)),
            ("extraction", "bda", ("evaluation",)),
        ]
        for mode in ("Pipeline mode", "Blueprint mode"):
            inventory = _inventory(result.output, mode)
            assert "• Made again" in inventory["cleared"]
            assert "• Read" in inventory["kept"]
            assert "• Left (skipped)" in inventory["kept"]

    def test_only_the_outputs_a_run_can_start_at_are_listed(self, runner):
        """Review Routing runs between two of them and produces no output of its
        own to clear or keep."""
        result = _decline(runner, "policy_rule_validation")

        assert "Review Routing" not in result.output
        assert "Apply Review Changes" not in result.output
        pipeline = _inventory(result.output, "Pipeline mode")
        assert "• Policy Rule Validation" in pipeline["cleared"]

    def test_resume_says_that_nothing_a_document_has_is_cleared(self, runner):
        result = _decline(runner, "resume", "--skip", "evaluation")

        assert "first step it has no output for" in result.output
        assert "Left out of the run: evaluation" in result.output
        assert "What will be cleared" not in result.output


def _decline(runner, step, *extra):
    """Run `reprocess` to its confirmation prompt and answer no."""
    patcher = patch("idp_sdk.IDPClient")
    mock_cls = patcher.start()
    mock_cls.return_value = MagicMock()
    try:
        result = runner.invoke(
            cli,
            [
                "reprocess",
                "--stack-name",
                "my-stack",
                "--step",
                step,
                "--document-ids",
                "a.pdf",
                *extra,
            ],
            input="n\n",
        )
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    assert mock_cls.return_value.batch.reprocess.called is False
    return result


def _inventory(output: str, mode: str) -> dict:
    """The cleared and kept lists the prompt printed under one mode's heading."""
    text = output[output.index(mode) :]
    for other in ("Pipeline mode", "Blueprint mode"):
        if other != mode and other in text:
            text = text[: text.index(other)]
    cleared, _, kept = text.partition("What will be kept:")
    return {"cleared": cleared, "kept": kept.split("━")[0]}


class TestRerunResults:
    def test_a_queued_count_is_reported(self, runner):
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=4)
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "a.pdf,b.pdf,c.pdf,d.pdf",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert "Queued 4 documents for extraction reprocessing" in result.output

    def test_each_failed_document_is_named_with_its_error(self, runner):
        """A partial failure must say *which* documents, or the user cannot retry them.

        Note the exit code: a reprocess where every document failed to queue still
        exits 0. That is the current contract and it is what a script sees.
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(
            queued=1,
            failed=2,
            failed_documents=[
                {"object_key": "batch-1/b.pdf", "error": "NoSuchKey"},
                {"object_key": "batch-1/c.pdf", "error": "AccessDenied"},
            ],
        )
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "batch-1/a.pdf,batch-1/b.pdf,batch-1/c.pdf",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0
        assert "Failed to queue 2 documents" in result.output
        assert "batch-1/b.pdf: NoSuchKey" in result.output
        assert "batch-1/c.pdf: AccessDenied" in result.output

    def test_a_failure_part_way_through_exits_one(self, runner):
        """The documents already cleared stay cleared; only the exit code is asserted."""
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.side_effect = RuntimeError(
            "throttled after 3 of 10 documents"
        )
        mock_cls.return_value = client
        try:
            result = runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "classification",
                    "--document-ids",
                    "a.pdf,b.pdf",
                    "--force",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 1
        assert "Error: throttled after 3 of 10 documents" in result.output

    def test_monitoring_a_document_id_rerun_watches_those_documents(self, runner):
        """With `--document-ids` there is no batch, so the queued documents are
        watched as documents. The monitor used to be handed the literal batch id
        `"rerun"`, which `batch.get_status` answered with "Batch not found" (#3008).
        """
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(
            queued=2, results={"a.pdf": True, "b.pdf": True}
        )
        mock_cls.return_value = client
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                runner.invoke(
                    cli,
                    [
                        "rerun-inference",
                        "--stack-name",
                        "my-stack",
                        "--step",
                        "extraction",
                        "--document-ids",
                        "a.pdf,b.pdf",
                        "--force",
                        "--monitor",
                    ],
                )
        finally:
            patcher.stop()

        monitor.assert_called_once_with(
            client=client,
            batch_id=None,
            refresh_interval=5,
            document_ids=["a.pdf", "b.pdf"],
            region=None,
        )

    def test_monitoring_a_batch_rerun_watches_the_documents_it_queued(self, runner):
        """A document the server refused keeps its previous run's status, which is
        not this reprocess's outcome, so only the queued ones are watched; the batch
        id stays, for the hints."""
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.get_document_ids.return_value = ["batch-7/a.pdf", "batch-7/b.pdf"]
        client.batch.reprocess.return_value = reprocess_result(
            queued=1,
            failed=1,
            failed_documents=[
                {"object_key": "batch-7/b.pdf", "error": "refused", "reason": "refused"}
            ],
            results={"batch-7/a.pdf": True, "batch-7/b.pdf": False},
        )
        mock_cls.return_value = client
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                runner.invoke(
                    cli,
                    [
                        "rerun-inference",
                        "--stack-name",
                        "my-stack",
                        "--step",
                        "extraction",
                        "--batch-id",
                        "batch-7",
                        "--force",
                        "--monitor",
                        "--refresh-interval",
                        "9",
                        "--region",
                        "us-west-2",
                    ],
                )
        finally:
            patcher.stop()

        monitor.assert_called_once_with(
            client=client,
            batch_id="batch-7",
            refresh_interval=9,
            document_ids=["batch-7/a.pdf"],
            region="us-west-2",
        )

    def test_nothing_queued_means_nothing_monitored(self, runner):
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=0, failed=1)
        mock_cls.return_value = client
        try:
            with patch("idp_cli.cli._monitor_progress") as monitor:
                runner.invoke(
                    cli,
                    [
                        "rerun-inference",
                        "--stack-name",
                        "my-stack",
                        "--step",
                        "extraction",
                        "--batch-id",
                        "batch-7",
                        "--force",
                        "--monitor",
                    ],
                )
        finally:
            patcher.stop()

        assert monitor.called is False

    def test_the_region_reaches_the_client(self, runner):
        patcher = patch("idp_sdk.IDPClient")
        mock_cls = patcher.start()
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)
        mock_cls.return_value = client
        try:
            runner.invoke(
                cli,
                [
                    "rerun-inference",
                    "--stack-name",
                    "my-stack",
                    "--step",
                    "extraction",
                    "--document-ids",
                    "a.pdf",
                    "--force",
                    "--region",
                    "us-west-2",
                ],
            )
        finally:
            patcher.stop()

        mock_cls.assert_called_once_with(stack_name="my-stack", region="us-west-2")


def _reprocess(runner, client, *arguments, command="reprocess"):
    """Run a reprocess command to completion against a stand-in client."""
    patcher = patch("idp_sdk.IDPClient")
    mock_cls = patcher.start()
    mock_cls.return_value = client
    try:
        result = runner.invoke(
            cli,
            [command, "--stack-name", "my-stack", "--force", *arguments],
        )
    finally:
        patcher.stop()
    return result, mock_cls


class TestReprocessStepsAndProfile:
    """The step, the steps to skip and the profile reach the SDK as given."""

    @pytest.mark.parametrize("command", REPROCESS_COMMANDS)
    def test_the_step_choices_are_the_step_list(self, runner, command):
        from idp_common.run_plan import steps

        result = runner.invoke(cli, [command, "--help"])

        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        for value in steps.start_values():
            assert value in flat, value

    @pytest.mark.parametrize(
        "step",
        ["beginning", "ocr", "assessment", "policy_rule_validation", "resume"],
    )
    def test_every_kind_of_start_is_accepted(self, runner, step):
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)

        result, _ = _reprocess(
            runner, client, "--step", step, "--document-ids", "a.pdf"
        )

        assert result.exit_code == 0, result.output
        assert client.batch.reprocess.call_args.kwargs["step"] == step

    @pytest.mark.parametrize("command", REPROCESS_COMMANDS)
    def test_skip_profile_and_revision_are_passed_on(self, runner, command):
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)

        result, mock_cls = _reprocess(
            runner,
            client,
            "--step",
            "extraction",
            "--skip",
            "summarization",
            "--skip",
            "evaluation",
            "--config-profile",
            "claims",
            "--config-revision",
            "4",
            "--document-ids",
            "a.pdf",
            "--region",
            "eu-central-1",
            command=command,
        )

        assert result.exit_code == 0, result.output
        client.batch.reprocess.assert_called_once_with(
            step="extraction",
            document_ids=["a.pdf"],
            batch_id=None,
            skip=["summarization", "evaluation"],
            version="claims",
            revision=4,
        )
        mock_cls.assert_called_once_with(stack_name="my-stack", region="eu-central-1")

    def test_the_configuration_profile_survives_the_entry_point(self, monkeypatch):
        """Through main(), as a user runs it, not only through Click.

        main() reads ``--profile`` anywhere on the command line as the AWS profile
        and removes it before Click parses, so the configuration profile must be
        spelled differently or it never reaches the command.
        """
        import idp_cli.cli as cli_module

        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)
        monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
        monkeypatch.setattr(
            "sys.argv",
            [
                "idp-cli",
                "reprocess",
                "--stack-name",
                "my-stack",
                "--force",
                "--step",
                "extraction",
                "--config-profile",
                "claims",
                "--config-revision",
                "4",
                "--document-ids",
                "a.pdf",
                "--profile",
                "aws-one",
            ],
        )
        with patch("idp_sdk.IDPClient", return_value=client):
            with pytest.raises(SystemExit) as exit_info:
                cli_module.main()

        assert exit_info.value.code in (0, None)
        assert client.batch.reprocess.call_args.kwargs["version"] == "claims"
        assert client.batch.reprocess.call_args.kwargs["revision"] == 4
        assert cli_module.os.environ["AWS_DEFAULT_PROFILE"] == "aws-one"

    def test_revision_zero_is_a_revision(self, runner):
        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)

        _reprocess(
            runner,
            client,
            "--step",
            "extraction",
            "--config-profile",
            "claims",
            "--config-revision",
            "0",
            "--document-ids",
            "a.pdf",
        )

        assert client.batch.reprocess.call_args.kwargs["revision"] == 0

    @pytest.mark.parametrize("revision", ["4", "0"])
    def test_a_revision_needs_its_profile(self, runner, revision):
        """Zero is a revision too: it names one, so it needs the profile."""
        client = MagicMock()

        result, mock_cls = _reprocess(
            runner,
            client,
            "--step",
            "extraction",
            "--config-revision",
            revision,
            "--document-ids",
            "a.pdf",
        )

        assert result.exit_code == 1
        assert "--config-revision needs --config-profile" in result.output
        assert mock_cls.called is False

    @pytest.mark.parametrize("skip", ["extraction", "beginning", "nonsense"])
    def test_a_step_that_cannot_be_skipped_is_a_usage_error(self, runner, skip):
        client = MagicMock()

        result, mock_cls = _reprocess(
            runner,
            client,
            "--step",
            "extraction",
            "--skip",
            skip,
            "--document-ids",
            "a.pdf",
        )

        assert result.exit_code == 2
        assert mock_cls.called is False

    def test_the_skip_choices_are_the_optional_steps(self, runner):
        from idp_common.run_plan import steps

        client = MagicMock()
        client.batch.reprocess.return_value = reprocess_result(queued=1)
        arguments = ["--step", "beginning", "--document-ids", "a.pdf"]
        for step_id in steps.optional_step_ids():
            arguments += ["--skip", step_id]

        result, _ = _reprocess(runner, client, *arguments)

        assert result.exit_code == 0, result.output
        assert client.batch.reprocess.call_args.kwargs["skip"] == list(
            steps.optional_step_ids()
        )


class TestReprocessDocumentResults:
    """Each document's own result is printed, not only the counts."""

    def _result(self):
        from idp_sdk.models import DocumentReprocessResult

        results = [
            DocumentReprocessResult(
                document_id="batch/a.pdf",
                step="resume",
                queued=True,
                status="QUEUED",
                start_step="assessment",
            ),
            DocumentReprocessResult(
                document_id="batch/b.pdf",
                step="resume",
                queued=False,
                status="REFUSED",
                reason="MALWARE_GATE",
                message="The document was quarantined",
            ),
            DocumentReprocessResult(
                document_id="batch/c.pdf",
                step="resume",
                queued=False,
                status="FAILED",
                reason="ClientError",
            ),
        ]
        return BatchReprocessResult(
            documents_queued=1,
            documents_failed=2,
            failed_documents=[
                {
                    "object_key": "batch/b.pdf",
                    "error": "The document was quarantined",
                    "status": "REFUSED",
                    "reason": "MALWARE_GATE",
                },
                {
                    "object_key": "batch/c.pdf",
                    "error": "ClientError",
                    "status": "FAILED",
                    "reason": "ClientError",
                },
            ],
            step="resume",
            results=results,
        )

    def test_a_queued_document_says_where_it_starts(self, runner):
        client = MagicMock()
        client.batch.reprocess.return_value = self._result()

        result, _ = _reprocess(
            runner,
            client,
            "--step",
            "resume",
            "--document-ids",
            "batch/a.pdf,batch/b.pdf,batch/c.pdf",
        )

        assert result.exit_code == 0, result.output
        assert "Queued 1 documents for resume reprocessing" in result.output
        assert "batch/a.pdf: starts at assessment" in result.output

    def test_a_refused_document_says_why_and_carries_the_code(self, runner):
        client = MagicMock()
        client.batch.reprocess.return_value = self._result()

        result, _ = _reprocess(
            runner, client, "--step", "resume", "--document-ids", "batch/b.pdf"
        )

        assert "Failed to queue 2 documents" in result.output
        assert (
            "batch/b.pdf: The document was quarantined (MALWARE_GATE)" in result.output
        )

    def test_a_reason_that_is_also_the_message_is_not_printed_twice(self, runner):
        client = MagicMock()
        client.batch.reprocess.return_value = self._result()

        result, _ = _reprocess(
            runner, client, "--step", "resume", "--document-ids", "batch/c.pdf"
        )

        assert "batch/c.pdf: ClientError" in result.output
        assert "ClientError (ClientError)" not in result.output

    def test_a_document_id_is_not_read_as_markup(self, runner):
        """An id is data. `[red]` in one must come out as it is."""
        from idp_sdk.models import DocumentReprocessResult

        client = MagicMock()
        client.batch.reprocess.return_value = BatchReprocessResult(
            documents_queued=1,
            documents_failed=0,
            step="extraction",
            results=[
                DocumentReprocessResult(
                    document_id="batch/[red]a[/red].pdf",
                    step="extraction",
                    queued=True,
                    status="QUEUED",
                    start_step="extraction",
                )
            ],
        )

        result, _ = _reprocess(
            runner, client, "--step", "extraction", "--document-ids", "x.pdf"
        )

        assert "batch/[red]a[/red].pdf: starts at extraction" in result.output


class TestTestSetVersion:
    """`--test-set-version` pins the labels a `--test-set` run is scored against (#2951).

    Without it a CLI run always scored the set's current labels, while Test Studio
    could pin a published version, so the two could not run the same comparison.
    """

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_the_version_reaches_the_sdk(self, runner, command):
        patcher, mock_cls, client = patched_client()
        client.batch.process_test_set.return_value = process_result(
            batch_id="test-run-9", queued=2
        )
        try:
            result = runner.invoke(
                cli,
                [
                    command,
                    "--stack-name",
                    "my-stack",
                    "--test-set",
                    "fcc-example-test",
                    "--test-set-version",
                    "3",
                ],
            )
        finally:
            patcher.stop()

        assert result.exit_code == 0, result.output
        kwargs = client.batch.process_test_set.call_args.kwargs
        assert kwargs["test_set_version"] == 3
        assert "Scoring against test set version 3" in result.output

    def test_a_version_with_no_stored_labels_is_printed_as_a_warning(self):
        """The SDK reports it as an event; the CLI must print it, not drop it."""
        from idp_cli.cli import _print_test_set_progress
        from idp_sdk.operations.batch import TEST_SET_PROGRESS_EVENTS

        assert set(TEST_SET_PROGRESS_EVENTS["no_stored_labels"]) == {
            "test_set",
            "test_set_version",
            "message",
        }
        with patch("idp_cli.cli.console") as console:
            _print_test_set_progress(
                "no_stored_labels",
                {
                    "test_set": "s",
                    "test_set_version": 3,
                    "message": "Test set 's' version 3 has no stored labels",
                },
            )
        printed = " ".join(str(c.args[0]) for c in console.print.call_args_list)
        assert "version 3 has no stored labels" in printed

    @pytest.mark.parametrize("command", PROCESS_COMMANDS)
    def test_the_version_is_refused_without_a_test_set(self, runner, command):
        """Refused, not ignored: a caller who meant to pin must not believe a
        directory batch was scored against a test set version."""
        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(
                cli,
                [
                    command,
                    "--stack-name",
                    "my-stack",
                    "--dir",
                    ".",
                    "--test-set-version",
                    "3",
                ],
            )

        assert result.exit_code == 1
        assert "--test-set-version can only be used with --test-set" in result.output
        assert mock_cls.called is False

    @pytest.mark.parametrize("value", ["0", "-1", "latest"])
    def test_a_version_that_cannot_exist_is_refused_by_the_option(self, runner, value):
        with patch("idp_sdk.IDPClient") as mock_cls:
            result = runner.invoke(
                cli,
                [
                    "process",
                    "--stack-name",
                    "my-stack",
                    "--test-set",
                    "fcc-example-test",
                    "--test-set-version",
                    value,
                ],
            )

        assert result.exit_code == 2, result.output
        # The option's own validation, not click's "No such option".
        assert "Invalid value for '--test-set-version'" in result.output
        assert mock_cls.called is False
