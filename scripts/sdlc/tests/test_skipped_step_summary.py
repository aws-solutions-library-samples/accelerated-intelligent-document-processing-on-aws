# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A skipped integration step is reported as skipped, never as passed (#2743).

A step that declines to run returns ``success=True`` so that it does not fail
the run. The run summary used to render every successful step as passed, so a
reader could not tell which steps actually ran. What is pinned here:

- step_result_row turns a skip into a ``skipped`` row carrying its reason;
- deploy_and_test_stack records that row, and still passes a run of passes and
  skips while failing a run with any failure;
- the consolidated summary renders passed, skipped (with reason) and failed
  rows distinctly, with the verdict PASS for pass+skip and FAIL for
  pass+skip+fail;
- the Bedrock PASS summary lists a skipped step as skipped, not ticked;
- every step that skips returns the explicit skip shape.
"""

import pytest

pytestmark = pytest.mark.unit

SKIP_REASON = "no Amazon Textract Insights endpoint here"


class _Completed:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _stub_suite(cbd, monkeypatch, steps):
    """Run deploy_and_test_stack over fake steps, with no AWS.

    `steps` maps a step label to the result that fake step returns; the first
    half run in the parallel pool and the rest sequentially.
    """
    monkeypatch.setattr(
        cbd, "create_iam_resources", lambda s: ("role-arn", "boundary-arn")
    )

    def fake_run_command(cmd, check=True, timeout=cbd.DEFAULT_COMMAND_TIMEOUT):
        if "describe-stacks" in cmd:
            return _Completed(stdout="CREATE_COMPLETE")
        return _Completed(stdout="")

    monkeypatch.setattr(cbd, "run_command", fake_run_command)
    monkeypatch.setattr(cbd, "_kill_running_commands", lambda: None)

    def mk(result):
        return lambda stack_name: dict(result)

    entries = []
    for label, result in steps.items():
        step, name = label.split(": ", 1)
        entries.append((mk(result), step, name, f"desc of {name}"))
    half = len(entries) // 2
    monkeypatch.setattr(cbd, "PARALLEL_TEST_STEPS", entries[:half])
    monkeypatch.setattr(cbd, "SEQUENTIAL_TEST_STEPS", entries[half:])
    monkeypatch.setattr(cbd, "ALL_TEST_STEPS", entries)


PASSED = {"success": True}
FAILED = {"success": False, "error": "extraction was empty"}


def _skipped():
    return {"success": True, "skipped": True, "reason": SKIP_REASON}


class TestTheRow:
    def test_a_pass_is_a_passed_row(self, cbd):
        assert cbd.step_result_row(PASSED) == {"status": "passed", "error": ""}

    def test_a_skip_is_a_skipped_row_with_its_reason(self, cbd):
        row = cbd.step_result_row(_skipped())
        assert row["status"] == "skipped"
        assert row["skip_reason"] == SKIP_REASON

    def test_a_skip_given_as_detail_keeps_its_reason(self, cbd):
        """The probes' skip shape carries `detail`, not `reason`."""
        row = cbd.step_result_row({"success": True, "skipped": True, "detail": "x"})
        assert row == {"status": "skipped", "error": "", "skip_reason": "x"}

    def test_a_skip_with_no_reason_still_says_skipped(self, cbd):
        row = cbd.step_result_row({"success": True, "skipped": True})
        assert row["status"] == "skipped"
        assert row["skip_reason"] == "no reason given"

    def test_a_failure_is_a_failed_row_even_if_marked_skipped(self, cbd):
        row = cbd.step_result_row({"success": False, "skipped": True, "error": "e"})
        assert row == {"status": "failed", "error": "e"}

    def test_skipped_step_is_the_shape_the_row_reads(self, cbd):
        result = cbd.skipped_step(SKIP_REASON)
        assert result == {"success": True, "skipped": True, "reason": SKIP_REASON}
        assert cbd.step_result_row(result)["status"] == "skipped"


class TestTheSuiteVerdict:
    def test_passes_and_skips_pass_and_the_skip_is_recorded(self, cbd, monkeypatch):
        _stub_suite(
            cbd,
            monkeypatch,
            {
                "Step 3: Default config": PASSED,
                "Step 18: Textract Insights": _skipped(),
                "Step 11: test-compare": PASSED,
                "Step 12: API RBAC": _skipped(),
            },
        )
        result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")
        assert result["success"] is True
        rows = result["step_results"]
        assert rows["Step 3: Default config"]["status"] == "passed"
        assert rows["Step 18: Textract Insights"]["status"] == "skipped"
        assert rows["Step 18: Textract Insights"]["skip_reason"] == SKIP_REASON
        assert rows["Step 12: API RBAC"]["status"] == "skipped"

    def test_a_failure_among_passes_and_skips_fails(self, cbd, monkeypatch):
        _stub_suite(
            cbd,
            monkeypatch,
            {
                "Step 3: Default config": PASSED,
                "Step 18: Textract Insights": _skipped(),
                "Step 11: test-compare": FAILED,
                "Step 12: API RBAC": PASSED,
            },
        )
        result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")
        assert result["success"] is False
        assert result["failure_type"] == "test"
        assert "Step 11: test-compare failed: extraction was empty" in result["error"]
        assert "Step 18" not in result["error"]
        assert result["step_results"]["Step 18: Textract Insights"]["status"] == (
            "skipped"
        )


def _summary(cbd, rows, success):
    primary = {"stack_name": "idp-x", "success": success, "step_results": rows}
    return cbd.build_consolidated_summary("idp-x", primary, [], True, {})


def _line(summary, label):
    return next(line for line in summary.splitlines() if label in line)


ROW_RAN_OK = {"status": "passed", "error": ""}
ROW_DID_NOT_RUN = {"status": "skipped", "error": "", "skip_reason": SKIP_REASON}
ROW_RAN_BADLY = {"status": "failed", "error": "extraction was empty"}


class TestTheConsolidatedSummary:
    def test_each_status_renders_as_itself(self, cbd):
        summary = _summary(
            cbd,
            {
                "Step 3: Default config": ROW_RAN_OK,
                "Step 18: Textract Insights": ROW_DID_NOT_RUN,
                "Step 11: test-compare": ROW_RAN_BADLY,
            },
            success=False,
        )
        passed = _line(summary, "Step 3: Default config")
        skipped = _line(summary, "Step 18: Textract Insights")
        failed = _line(summary, "Step 11: test-compare")
        assert passed.strip().startswith("✅")
        assert skipped.strip().startswith("⏭️")
        assert "✅" not in skipped
        assert SKIP_REASON in skipped
        assert failed.strip().startswith("❌")
        assert "extraction was empty" in failed

    def test_pass_and_skip_is_overall_pass(self, cbd):
        summary = _summary(
            cbd,
            {
                "Step 3: Default config": ROW_RAN_OK,
                "Step 18: Textract Insights": ROW_DID_NOT_RUN,
            },
            success=True,
        )
        assert "OVERALL: PASS" in summary
        assert "OVERALL: FAIL" not in summary

    def test_pass_skip_and_fail_is_overall_fail(self, cbd):
        summary = _summary(
            cbd,
            {
                "Step 3: Default config": ROW_RAN_OK,
                "Step 18: Textract Insights": ROW_DID_NOT_RUN,
                "Step 11: test-compare": ROW_RAN_BADLY,
            },
            success=False,
        )
        assert "OVERALL: FAIL" in summary


class TestTheBedrockPassSummary:
    def _rows_and_steps(self, cbd, monkeypatch):
        _stub_suite(
            cbd,
            monkeypatch,
            {
                "Step 3: Default config": PASSED,
                "Step 18: Textract Insights": _skipped(),
            },
        )
        return {
            "Step 3: Default config": ROW_RAN_OK,
            "Step 18: Textract Insights": ROW_DID_NOT_RUN,
        }

    def test_a_skipped_step_is_listed_as_skipped_not_ticked(self, cbd, monkeypatch):
        rows = self._rows_and_steps(cbd, monkeypatch)
        lines, counts = cbd.pass_summary_test_lines(rows)
        skipped = _line(lines, "Step 18")
        assert "SKIPPED" in skipped
        assert SKIP_REASON in skipped
        assert "✓" not in skipped
        assert _line(lines, "Step 3").endswith("✓")
        assert counts == "1 passed, 1 skipped"

    def test_the_deterministic_pass_summary_shows_the_skip(self, cbd, monkeypatch):
        rows = self._rows_and_steps(cbd, monkeypatch)

        def no_bedrock(prompt):
            raise RuntimeError("bedrock down")

        monkeypatch.setattr(cbd, "_invoke_bedrock", no_bedrock)
        text = cbd.generate_deployment_summary(
            {"success": True, "step_results": rows}, "idp-x", "https://t"
        )
        assert "All Tests Passed" not in text
        assert "1 passed, 1 skipped" in text
        assert SKIP_REASON in _line(text, "Step 18")

    def test_without_rows_every_step_is_listed_as_passed(self, cbd, monkeypatch):
        self._rows_and_steps(cbd, monkeypatch)
        lines, counts = cbd.pass_summary_test_lines(None)
        assert counts == "2 passed"
        assert "SKIPPED" not in lines


class TestEveryStepSkipIsExplicit:
    """The steps that decline to run report a skip, not a bare pass."""

    def _no_test_set_bucket(self, cbd, monkeypatch):
        class _Cfn:
            def describe_stacks(self, StackName):
                return {"Stacks": [{"Outputs": []}]}

        monkeypatch.setattr(cbd.boto3, "client", lambda *a, **k: _Cfn())

    def _empty_test_set_bucket(self, cbd, monkeypatch):
        class _Client:
            def describe_stacks(self, StackName):
                return {
                    "Stacks": [
                        {
                            "Outputs": [
                                {
                                    "OutputKey": "S3TestSetBucketName",
                                    "OutputValue": "bkt",
                                }
                            ]
                        }
                    ]
                }

            def list_objects_v2(self, **kwargs):
                return {"CommonPrefixes": []}

        monkeypatch.setattr(cbd.boto3, "client", lambda *a, **k: _Client())

    def _unreadable_test_set_bucket(self, cbd, monkeypatch):
        self._empty_test_set_bucket(cbd, monkeypatch)
        client = cbd.boto3.client("s3")

        def denied(**kwargs):
            raise RuntimeError("AccessDenied")

        client.list_objects_v2 = denied
        monkeypatch.setattr(cbd.boto3, "client", lambda *a, **k: client)

    @pytest.mark.parametrize(
        "step", ["test_step7_test_studio", "test_step11_test_compare"]
    )
    @pytest.mark.parametrize(
        "setup, reason_part",
        [
            ("_no_test_set_bucket", "S3TestSetBucketName"),
            ("_empty_test_set_bucket", "no test sets"),
            ("_unreadable_test_set_bucket", "AccessDenied"),
        ],
    )
    def test_a_missing_test_set_is_a_skip(
        self, cbd, monkeypatch, step, setup, reason_part
    ):
        getattr(self, setup)(cbd, monkeypatch)
        result = getattr(cbd, step)("idp-x")
        row = cbd.step_result_row(result)
        assert row["status"] == "skipped", result
        assert reason_part in row["skip_reason"]

    def test_step7_without_a_test_run_id_is_a_skip(self, cbd, monkeypatch):
        class _Client:
            def describe_stacks(self, StackName):
                return {
                    "Stacks": [
                        {
                            "Outputs": [
                                {
                                    "OutputKey": "S3TestSetBucketName",
                                    "OutputValue": "bkt",
                                }
                            ]
                        }
                    ]
                }

            def list_objects_v2(self, **kwargs):
                return {"CommonPrefixes": [{"Prefix": "fake-w2/"}]}

        monkeypatch.setattr(cbd.boto3, "client", lambda *a, **k: _Client())
        monkeypatch.setattr(
            cbd, "run_command", lambda cmd, check=True, **k: _Completed(stdout="")
        )
        row = cbd.step_result_row(cbd.test_step7_test_studio("idp-x"))
        assert row["status"] == "skipped"
        assert "test run ID" in row["skip_reason"]

    def test_textract_insights_steps_skip_explicitly(self, cbd, monkeypatch):
        monkeypatch.setattr(cbd, "textract_insights_unavailable", lambda: SKIP_REASON)
        for step in (
            cbd.test_step18_textract_insights_blueprint_mode,
            cbd.test_step19_textract_insights_ocr,
        ):
            row = cbd.step_result_row(step("idp-x"))
            assert row == {"status": "skipped", "error": "", "skip_reason": SKIP_REASON}

    def test_the_malware_gate_step_skips_explicitly(self, cbd, monkeypatch):
        monkeypatch.setenv("IDP_INTEGRATION_MALWARE_MODE", "DISABLED")
        row = cbd.step_result_row(cbd.test_step17_malware_gate("idp-x"))
        assert row["status"] == "skipped"
        assert "MalwareScanning=DISABLED" in row["skip_reason"]
