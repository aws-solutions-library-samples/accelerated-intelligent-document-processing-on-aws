# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A BDA cell must run BDA, and a run that did not must never be reported as one.

The matrix's ``ocr: bda`` axis value sets ``use_bda: true`` and nothing else. The
product runs a ``use_bda: true`` profile with no BDA project linked through the
pipeline, completes it, and records nothing on the run that says so, so every
``core-bda-*`` row the suite has committed is a pipeline-mode measurement published
under a BDA cell name. Two halves, and these tests pin both:

1. ``run_matrix`` links a BDA project to every BDA-mode version before launching
   (the product's own ``idp-cli config-sync-bda``), reads the link back from the
   profile row, and skips the cell — loudly, and with a non-zero exit — when it
   cannot. A sync that exits 0 and links nothing is a failure, not a success.
2. The scorer reads the branch each run actually took (the execution input's
   ``document.use_bda``, falling back to the metering phases), and
   ``aggregate.cell_stats`` excludes from a BDA cell's statistics every run that did
   not take the BDA branch, counting them in ``n_path_mismatch``.

The second half is checked against the committed grids as well as against
fixtures: every BDA-labelled row in the v0.6.18 ``corefast`` summary metered the
pipeline's phases, and the current aggregation must publish no figure for them.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from harness_import import harness_module

lib = harness_module("lib")
analyze = harness_module("analyze")
aggregate = harness_module("aggregate")
run_matrix = harness_module("run_matrix")

BENCH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BDA_METERING = {
    "BDAProject/bda/documents-custom": {"pages": 2},
    "Summarization/bedrock/us.amazon.nova-lite-v1:0": {"inputTokens": 10},
}
PIPELINE_METERING = {
    "OCR/textract/analyze_document-Tables": {"pages": 2},
    "Classification/bedrock/us.amazon.nova-lite-v1:0": {"inputTokens": 10},
    "Extraction/bedrock/us.anthropic.claude-sonnet-4-6": {"inputTokens": 10},
}


def _reading(state, value=None, why=""):
    if state == "present":
        return lib.Reading.present(value)
    if state == "absent":
        return lib.Reading.absent(why)
    return lib.Reading.failed(why)


# --------------------------------------------------------------------------
# Which branch a run took
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestProcessingPathOfMetering:
    def test_bda_phases_are_bda(self):
        assert lib.processing_path_of_metering(BDA_METERING) == lib.PATH_BDA

    def test_textract_insights_phases_are_blueprint_mode(self):
        metering = {"TextractInsights/textract-insights/documents-custom": {"pages": 3}}
        assert lib.processing_path_of_metering(metering) == lib.PATH_BDA

    def test_pipeline_phases_are_pipeline(self):
        assert lib.processing_path_of_metering(PIPELINE_METERING) == lib.PATH_PIPELINE

    @pytest.mark.parametrize(
        "metering",
        [
            {},
            None,
            {"Summarization/bedrock/x": {"inputTokens": 1}},
            {**BDA_METERING, **PIPELINE_METERING},
        ],
        ids=["empty", "unread", "shared-tail-only", "both"],
    )
    def test_anything_else_is_unknown(self, metering):
        assert lib.processing_path_of_metering(metering) is None

    def test_phase_names_alone_classify_a_committed_row(self):
        # A committed summary row carries `cost_by_phase` keys, not meter keys.
        assert lib.processing_path_of_metering({"BDAProject": 0.1}) == lib.PATH_BDA
        assert (
            lib.processing_path_of_metering({"OCR": 0.1, "Extraction": 0.2})
            == lib.PATH_PIPELINE
        )


@pytest.mark.unit
class TestProcessingPathOfExecutionInput:
    @pytest.mark.parametrize(
        ("use_bda", "path"), [(True, lib.PATH_BDA), (False, lib.PATH_PIPELINE)]
    )
    def test_the_routing_flag_is_the_branch(self, use_bda, path):
        payload = json.dumps({"document": {"id": "d", "use_bda": use_bda}})
        assert lib.processing_path_of_execution_input(payload) == path

    @pytest.mark.parametrize(
        "payload",
        ["not json", json.dumps({"document": {"id": "d"}}), json.dumps([]), "{}"],
    )
    def test_an_input_without_the_flag_names_no_branch(self, payload):
        assert lib.processing_path_of_execution_input(payload) is None


@pytest.mark.unit
class TestProcessingPathKeys:
    def test_the_execution_wins_over_the_metering(self):
        keys = analyze.processing_path_keys(
            "arn:exec",
            PIPELINE_METERING,
            read_execution=lambda arn: _reading("present", lib.PATH_BDA),
        )
        assert (keys["processing_path"], keys["processing_path_source"]) == (
            lib.PATH_BDA,
            "execution",
        )

    def test_an_expired_execution_falls_back_to_the_metering(self):
        keys = analyze.processing_path_keys(
            "arn:exec",
            PIPELINE_METERING,
            read_execution=lambda arn: _reading("failed", why="ExecutionDoesNotExist"),
        )
        assert (keys["processing_path"], keys["processing_path_source"]) == (
            lib.PATH_PIPELINE,
            "metering",
        )

    def test_neither_reading_is_unknown_with_both_reasons(self):
        keys = analyze.processing_path_keys(
            None, {}, read_execution=lambda arn: _reading("absent", why="no ARN")
        )
        assert keys["processing_path"] is None
        assert "no ARN" in keys["processing_path_unread"]
        assert "metering" in keys["processing_path_unread"]

    def test_score_doc_records_the_path(self, monkeypatch):
        """Through the real scorer: the tracking row's execution ARN is what is
        described, and the answer lands on the row."""
        asked = []
        monkeypatch.setattr(
            lib,
            "doc_row",
            lambda *a, **k: {
                "ObjectStatus": "COMPLETED",
                "WorkflowExecutionArn": "arn:exec:1",
            },
        )
        monkeypatch.setattr(
            lib, "read_metering", lambda *a: lib.Reading.present(PIPELINE_METERING)
        )
        monkeypatch.setattr(
            lib,
            "read_execution_path",
            lambda arn: asked.append(arn) or _reading("present", lib.PATH_PIPELINE),
        )
        monkeypatch.setattr(analyze, "score_reference", lambda *a: {})

        row = analyze.score_doc("bucket", "tracking", "run", "doc.pdf", None)

        assert asked == ["arn:exec:1"]
        assert row["processing_path"] == lib.PATH_PIPELINE

    def test_the_tracking_row_read_asks_for_the_execution_arn(self, monkeypatch):
        seen = {}

        class _Ddb:
            def get_item(self, **kw):
                seen.update(kw)
                return {"Item": {}}

        monkeypatch.setattr(lib, "ddb", lambda: _Ddb())
        lib.doc_row("tracking", "run", "doc.pdf")
        assert "WorkflowExecutionArn" in seen["ProjectionExpression"].split(",")

    def test_the_path_reaches_the_csv(self):
        assert "processing_path" in aggregate.CSV_COLS
        assert "path_mismatch" in aggregate.CSV_COLS


# --------------------------------------------------------------------------
# A BDA cell's figures come only from runs that took the BDA branch
# --------------------------------------------------------------------------


def _row(cell, resolved, path, cost, success=True):
    return {
        "cell": cell,
        "doc": "small.pdf",
        "repeat": 0,
        "resolved": resolved,
        "success": success,
        "status": "COMPLETED" if success else "FAILED",
        "processing_path": path,
        "cost": cost,
        "scalar_accuracy": 1.0,
    }


@pytest.mark.unit
class TestRequestedPath:
    def test_the_bda_axis_value_requests_bda(self):
        # From the real matrix: the axis value, not the cell id, decides it.
        assert aggregate.requested_path({"ocr": "bda"}) == lib.PATH_BDA

    @pytest.mark.parametrize(
        "resolved",
        [{"ocr": "textract_tables"}, {"ocr": "bedrock_llm"}, {}, None],
    )
    def test_everything_else_requests_the_pipeline(self, resolved):
        assert aggregate.requested_path(resolved) == lib.PATH_PIPELINE

    def test_the_real_matrix_has_a_bda_axis_value(self):
        """Non-vacuity: if no axis value set use_bda the exclusion below could
        never fire on a real grid."""
        axes = aggregate._matrix_axes()
        assert any(
            isinstance(spec, dict)
            and spec.get("use_aws_blueprints", spec.get("use_bda")) is True
            for values in axes.values()
            if isinstance(values, dict)
            for spec in values.values()
        )


@pytest.mark.unit
class TestCellStatsExcludesRunsOnTheWrongBranch:
    def test_a_bda_cell_that_ran_the_pipeline_publishes_no_figure(self):
        rows = [
            _row("core-bda-simple-sep", {"ocr": "bda"}, lib.PATH_PIPELINE, 1.13),
            _row("core-bda-simple-sep", {"ocr": "bda"}, lib.PATH_PIPELINE, 1.14),
        ]
        stats = aggregate.cell_stats(rows)["core-bda-simple-sep"]
        assert stats["n_success"] == 2
        assert stats["n_path_mismatch"] == 2
        assert stats["requested_path"] == lib.PATH_BDA
        assert stats["cost"]["n"] == 0
        assert stats["cost"]["mean"] is None

    def test_only_the_bda_runs_count(self):
        rows = [
            _row("core-bda-adv-sep", {"ocr": "bda"}, lib.PATH_BDA, 0.30),
            _row("core-bda-adv-sep", {"ocr": "bda"}, lib.PATH_PIPELINE, 0.90),
            _row("core-bda-adv-sep", {"ocr": "bda"}, None, 0.90),
        ]
        stats = aggregate.cell_stats(rows)["core-bda-adv-sep"]
        assert stats["n_path_mismatch"] == 2
        assert stats["cost"]["n"] == 1
        assert stats["cost"]["mean"] == pytest.approx(0.30)

    def test_a_pipeline_cell_is_untouched(self):
        rows = [
            _row("core-tt-simple-sep", {"ocr": "textract_tables"}, None, 0.5),
            _row(
                "core-tt-simple-sep", {"ocr": "textract_tables"}, lib.PATH_PIPELINE, 0.7
            ),
        ]
        stats = aggregate.cell_stats(rows)["core-tt-simple-sep"]
        assert stats["n_path_mismatch"] == 0
        assert stats["cost"]["n"] == 2

    def test_a_failed_run_is_not_a_mismatch(self):
        row = _row("core-bda-simple-sep", {"ocr": "bda"}, None, None, success=False)
        assert aggregate.path_mismatch(row) is None

    def test_a_stored_block_that_averaged_them_in_is_recomputed(self):
        rows = [_row("core-bda-simple-sep", {"ocr": "bda"}, lib.PATH_PIPELINE, 1.1)]
        stale = {"core-bda-simple-sep": {"cost": {"n": 1, "mean": 1.1}}}
        cells = aggregate._cells({"rows": rows, "cell_stats": stale})
        assert cells["core-bda-simple-sep"]["cost"]["n"] == 0


def _committed(path):
    full = os.path.join(BENCH, "results", path)
    with open(full) as f:
        return json.load(f)


@pytest.mark.unit
class TestTheCommittedGridsAreRecognised:
    """The published BDA rows are pipeline runs, read off the committed artifact."""

    def test_every_committed_bda_row_of_v0618_ran_the_pipeline(self):
        rows = _committed("v0.6.18/corefast/summary.json")["rows"]
        bda_rows = [
            r
            for r in rows
            if r.get("success") and (r.get("resolved") or {}).get("ocr") == "bda"
        ]
        # Non-vacuity: the grid carries BDA-labelled rows to recognise.
        assert bda_rows
        assert all(
            aggregate.row_processing_path(r) == lib.PATH_PIPELINE for r in bda_rows
        )
        assert all(aggregate.path_mismatch(r) for r in bda_rows)

    def test_their_cells_publish_no_figure_under_current_aggregation(self):
        summary = _committed("v0.6.18/corefast/summary.json")
        cells = aggregate._cells(summary)
        for cell in ("core-bda-simple-sep", "core-bda-adv-sep"):
            assert cells[cell]["n_path_mismatch"] == cells[cell]["n_success"] > 0
            assert cells[cell]["cost"]["mean"] is None
        # ...and a pipeline cell of the same grid keeps its figures.
        assert cells["core-tt-simple-sep"]["n_path_mismatch"] == 0
        assert cells["core-tt-simple-sep"]["cost"]["mean"] is not None


# --------------------------------------------------------------------------
# run_matrix links a BDA project before launching a BDA cell
# --------------------------------------------------------------------------


def _cell(tmp_path, cell, version, use_bda):
    path = tmp_path / f"{version}.yaml"
    path.write_text(f"use_bda: {'true' if use_bda else 'false'}\n")
    return {"cell": cell, "version": version, "path": str(path), "resolved": {}}


@pytest.mark.unit
class TestLinkBdaProjects:
    def test_only_bda_versions_are_linked(self, tmp_path):
        asked = []

        def link(stack, version, res):
            asked.append(version)
            return f"arn:project/{version}", None

        cells = [
            _cell(tmp_path, "core-bda-simple-sep", "bench-bda", True),
            _cell(tmp_path, "core-tt-simple-sep", "bench-tt", False),
            _cell(tmp_path, "core-bda-simple-sep", "bench-bda", True),
        ]
        linked, failed = run_matrix.link_all_bda_projects("stk", cells, {}, link=link)
        assert asked == ["bench-bda"]
        assert linked == {"bench-bda": "arn:project/bench-bda"}
        assert failed == {}

    def test_a_version_whose_upload_failed_is_not_synced(self, tmp_path):
        cells = [_cell(tmp_path, "core-bda-simple-sep", "bench-bda", True)]
        linked, failed = run_matrix.link_all_bda_projects(
            "stk",
            cells,
            {},
            skip_versions={"bench-bda"},
            link=lambda *a: pytest.fail("synced a version that never uploaded"),
        )
        assert (linked, failed) == ({}, {})

    def test_a_failed_link_skips_the_cell_and_fails_the_grid(self, tmp_path):
        cells = [
            _cell(tmp_path, "core-bda-simple-sep", "bench-bda", True),
            _cell(tmp_path, "core-tt-simple-sep", "bench-tt", False),
        ]
        linked, failed = run_matrix.link_all_bda_projects(
            "stk", cells, {}, link=lambda *a: (None, "no project")
        )
        assert failed == {"bench-bda": "no project"}
        pairs = [(c, "small", 0) for c in cells]
        kept, _, skipped = run_matrix.plan_after_upload_failures(
            pairs, [], cells, set(failed), what="BDA project link"
        )
        assert [p[0]["version"] for p in kept] == ["bench-tt"]
        assert skipped == ["core-bda-simple-sep"]
        with pytest.raises(SystemExit) as exc:
            run_matrix.exit_status_for_grid(
                [], [], [{"run_id": "r1"}], bda_failed=failed, bda_skipped=skipped
            )
        assert "BDA project" in str(exc.value)

    def test_a_sync_that_links_nothing_is_a_failure(self, monkeypatch):
        monkeypatch.setattr(
            run_matrix,
            "sh",
            lambda cmd: SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        monkeypatch.setattr(run_matrix, "linked_bda_project", lambda res, v: None)
        arn, reason = run_matrix.link_bda_project("stk", "bench-bda", {})
        assert arn is None
        assert "no BdaProjectArn" in reason

    def test_a_sync_that_exits_non_zero_is_a_failure(self, monkeypatch):
        monkeypatch.setattr(
            run_matrix,
            "sh",
            lambda cmd: SimpleNamespace(returncode=1, stdout="", stderr="denied"),
        )
        monkeypatch.setattr(
            run_matrix,
            "linked_bda_project",
            lambda res, v: pytest.fail("read the link after a failed sync"),
        )
        arn, reason = run_matrix.link_bda_project("stk", "bench-bda", {})
        assert arn is None
        assert "exited 1" in reason and "denied" in reason

    def test_the_sync_is_the_products_own_and_the_link_is_read_back(self, monkeypatch):
        commands = []
        monkeypatch.setattr(
            run_matrix,
            "sh",
            lambda cmd: (
                commands.append(cmd)
                or SimpleNamespace(returncode=0, stdout="", stderr="")
            ),
        )
        monkeypatch.setattr(
            run_matrix, "linked_bda_project", lambda res, v: f"arn:project/{v}"
        )
        arn, reason = run_matrix.link_bda_project("stk", "bench-bda", {})
        assert (arn, reason) == ("arn:project/bench-bda", None)
        (cmd,) = commands
        assert (
            "idp-cli config-sync-blueprints --stack-name stk --config-profile bench-bda"
            in cmd
        )
        assert "--direction idp-to-bda" in cmd

    def test_the_link_is_read_from_the_profile_row(self, monkeypatch):
        seen = {}

        class _Ddb:
            def get_item(self, **kw):
                seen.update(kw)
                return {"Item": {"BdaProjectArn": {"S": "arn:project/p"}}}

        monkeypatch.setattr(lib, "ddb", lambda: _Ddb())
        arn = run_matrix.linked_bda_project({"config_table": "cfg"}, "bench-bda")
        assert arn == "arn:project/p"
        assert seen["Key"] == {"Configuration": {"S": "Config#bench-bda"}}
        assert seen["ConsistentRead"] is True


# --- BDA project ARNs in a committed summary carry no account id ------------------


def test_the_project_arns_in_summary_meta_name_no_account():
    arn = "arn:aws:bedrock:us-west-2:123456789012:data-automation-project/abc123"
    out = aggregate.redact_arn_accounts({"bench-core-bda-simple-sep": arn})
    assert out == {
        "bench-core-bda-simple-sep": (
            "arn:aws:bedrock:us-west-2:<ACCOUNT_ID>:data-automation-project/abc123"
        )
    }


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        [],
        "not an arn 123456789012",
        {"v": "arn:aws:s3:::bucket/123456789012"},
    ],
)
def test_values_without_an_arn_account_field_are_unchanged(value):
    assert aggregate.redact_arn_accounts(value) == value


def test_other_partitions_and_nested_values_are_redacted():
    gov = "arn:aws-us-gov:bedrock:us-gov-west-1:123456789012:data-automation-project/x"
    out = aggregate.redact_arn_accounts({"a": [gov], "b": {"c": gov}})
    assert "123456789012" not in json.dumps(out)
    assert out["a"][0].startswith("arn:aws-us-gov:bedrock:us-gov-west-1:<ACCOUNT_ID>:")
