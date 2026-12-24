# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The release re-measure of the Benchmarks by Problem Set pages (GitHub #2300).

Each Finding carries a pin to the results it was written against (finding_pin.py), the
renderers print it, and `guidance_release.py compare` reports a Finding whose results
moved. None of it fails anything on a moved Finding: that decision stays with the
release validation report. These pin the parts a reader of the page relies on:

* the fingerprint moves when the measured data moves, and not when only text does;
* a Finding shows its pin, and says so when the data moved after it was written;
* every results file the pages show carries a pin, so no Finding is unlabelled;
* the comparison applies the pages' rule, |a - b| > 2 * sqrt(se_a^2 + se_b^2);
* the latency figures the collector adds for TU-06 are the percentiles they say.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path

import pytest
from harness_import import harness_module

pin = harness_module("finding_pin")
release = harness_module("guidance_release")
rg = harness_module("render_guidance")
cgr = harness_module("collect_guidance_results")

RESULTS = Path(__file__).resolve().parents[1] / "results" / "guidance"


def results_file() -> dict:
    data = {
        "release": "0.6.15.dev1",
        "measured": "November 2026",
        "region": "us-east-1",
        "verdict": "A is a good place to start: 0.80 against 0.70.",
        "cells": {
            "realkie|A|weighted_accuracy": {"mean": 0.80, "se": 0.01},
            "realkie|B|weighted_accuracy": {"mean": 0.70, "se": 0.01},
        },
        "sample": {"realkie|A": {"docs": [20, 20, 20], "failed": [0, 0, 0], "runs": 3}},
        "usage": {"realkie|A": [{"bedrock/x|inputTokens": 10.0}]},
    }
    data["finding"] = pin.pin_for(data)
    return data


def test_the_fingerprint_moves_with_the_data_and_not_with_the_text():
    data = results_file()
    before = pin.fingerprint(data)
    reworded = {**data, "verdict": "Rewritten.", "source": "other runs"}
    assert pin.fingerprint(reworded) == before
    moved = copy.deepcopy(data)
    moved["cells"]["realkie|A|weighted_accuracy"]["mean"] = 0.81
    assert pin.fingerprint(moved) != before
    used = copy.deepcopy(data)
    used["usage"]["realkie|A"][0]["bedrock/x|inputTokens"] = 11.0
    assert pin.fingerprint(used) != before


def test_a_finding_shows_its_pin_and_says_when_its_data_moved():
    data = results_file()
    assert pin.heading(data) == (
        f"**Finding** (0.6.15.dev1, November 2026; data `{data['finding']['data']}`):"
    )
    moved = copy.deepcopy(data)
    moved["cells"]["realkie|A|weighted_accuracy"]["mean"] = 0.75
    moved["release"], moved["measured"] = "0.7.1.dev1", "December 2026"
    assert pin.heading(moved) == (
        "**Finding** (written for 0.6.15.dev1, November 2026; not yet re-confirmed "
        "on the results measured on 0.7.1.dev1, December 2026):"
    )
    assert pin.heading(None) == "**Finding:**"
    assert pin.heading({k: v for k, v in data.items() if k != "finding"}) == (
        "**Finding:**"
    )


def test_every_results_file_with_a_finding_is_pinned():
    unpinned = [
        p.name
        for p in sorted(RESULTS.glob("*.json"))
        if "verdict" in (d := json.loads(p.read_text(encoding="utf-8")))
        and not d.get("finding")
    ]
    assert not unpinned, f"results files with an unpinned Finding: {unpinned}"


def test_the_rendered_finding_carries_the_pin():
    reg = rg.load_registry()
    ab = next(a for a in reg["ablations"] if a["id"] == "EX-03")
    data = json.loads((RESULTS / "EX-03.json").read_text(encoding="utf-8"))
    faq = "\n".join(rg.render_entry(ab, reg, data).faq)
    assert pin.heading(data) in faq
    assert data["finding"]["release"] in faq


def test_the_comparison_uses_the_pages_rule():
    a, b = {"mean": 0.80, "se": 0.01}, {"mean": 0.77, "se": 0.01}
    # 0.03 > 2 * sqrt(2) * 0.01 = 0.0283
    assert release.relation(a, b) == ">"
    assert release.relation(b, a) == "<"
    c = {"mean": 0.78, "se": 0.01}
    assert release.relation(a, c) == "="
    old = {"realkie|A": a, "realkie|B": b, "fake_w2|A": a}
    new = {"realkie|A": a, "realkie|B": c, "fake_w2|A": a}
    assert release.flips(old, new) == ["realkie|A > B became ="]
    # Values of different datasets are never compared.
    assert release.flips({"x|A": a, "y|B": b}, {"x|A": b, "y|B": a}) == []


def test_the_report_names_a_moved_finding_and_its_figures():
    ab = {"id": "EX-99", "page": "extraction", "metrics": ["weighted_accuracy"]}
    old = results_file()
    new = copy.deepcopy(old)
    new["cells"]["realkie|B|weighted_accuracy"] = {"mean": 0.79, "se": 0.01}
    lines = "\n".join(release.compare_one(ab, new, old))
    assert "MOVED" in lines
    assert "0.80, 0.70" in lines
    assert "realkie|A > B became =" in lines
    same = "\n".join(release.compare_one(ab, old, None))
    assert "(current)" in same


def test_numbers_in_reads_amounts_shares_and_ratios():
    text = "It cost $23 per 1,000 invoices, 13% against none, at 2.4× and 0.997."
    assert release.numbers_in(text) == ["$23", "1,000", "13%", "2.4×", "0.997"]


def test_the_latency_figures_are_the_percentiles_they_say():
    seconds = {f"d{i}": float(i) for i in range(1, 21)}
    starts = {d: "2026-12-24T10:00:00Z" for d in seconds}
    out = cgr.run_latency(seconds, starts, n_pages=40)
    assert out["p50_seconds"] == 10.5
    assert round(out["p95_seconds"], 2) == 19.05
    # Every document started at once and the slowest took 20 s: 20 docs, 40 pages.
    assert out["docs_per_minute"] == 60.0
    assert out["pages_per_minute"] == 120.0
    staggered = {**starts, "d20": "2026-12-24T10:00:10Z"}
    assert cgr.run_latency(seconds, staggered, 40)["docs_per_minute"] == 40.0
    assert "pages_per_minute" not in cgr.run_latency(seconds, starts, 0)


def test_confirm_repins_the_finding_beside_its_verdict(tmp_path, monkeypatch):
    results_dir = tmp_path / "results"
    manifests = results_dir / "manifests"
    manifests.mkdir(parents=True)
    data = results_file()
    data["cells"]["realkie|A|weighted_accuracy"]["mean"] = 0.9  # moved since pinned
    assert not pin.is_current(data)
    (results_dir / "EX-99.json").write_text(json.dumps(data), encoding="utf-8")
    (manifests / "EX-99.json").write_text(
        json.dumps({"ablation": "EX-99", "verdict": "old", "runs": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(release, "RESULTS", results_dir)
    monkeypatch.setattr(release, "MANIFESTS", manifests)
    monkeypatch.setattr(release, "render", lambda: 0)
    args = release.argparse.Namespace(ids=["EX-99"], verdict="New text.")
    assert release.cmd_confirm(args) == 0
    after = json.loads((results_dir / "EX-99.json").read_text(encoding="utf-8"))
    assert pin.is_current(after)
    assert after["verdict"] == "New text."
    keys = list(after)
    assert keys[keys.index("verdict") + 1] == "finding"
    man = json.loads((manifests / "EX-99.json").read_text(encoding="utf-8"))
    assert man["verdict"] == "New text." and man["finding"] == after["finding"]


def test_textract_insights_pages_are_priced_usage():
    """A Blueprint mode run on Textract Insights bills its pages under
    `textract-insights/`, which the collector must keep as usage, or EX-16's Textract
    Insights cost reads as unmeasured."""
    result = {
        "completedFiles": 2,
        "failedFiles": 0,
        "weightedOverallScores": {"r/a.pdf": 1.0, "r/b.pdf": 1.0},
        "costBreakdown": {
            "TextractInsights": {
                "textract-insights/documents-custom_pages": {
                    "unit": "pages",
                    "value": 8,
                },
                "textract-insights/documents-extraction_pages": {
                    "unit": "pages",
                    "value": 0,
                },
            }
        },
    }
    usage = cgr.run_usage(result)
    assert usage["textract-insights/documents-custom|pages"] == 4.0
    costs, unpriced, _ = rg.price_usage(
        {"realkie|TI": [usage]}, {"realkie|TI": {"mode": "cache-isolated"}}
    )
    assert not unpriced
    assert round(costs["realkie|TI"]["mean"], 6) == 160.0


def test_a_fresh_manifest_keeps_hand_set_keys(tmp_path, monkeypatch):
    """`common_docs` (SC-02, SC-12) changes how the collector pools packet metrics; a
    release re-run that dropped it would measure something else than the run before."""
    results_dir = tmp_path / "results"
    manifests = results_dir / "manifests"
    manifests.mkdir(parents=True)
    data = results_file()
    (results_dir / "SC-99.json").write_text(json.dumps(data), encoding="utf-8")
    (manifests / "SC-99.json").write_text(
        json.dumps(
            {
                "ablation": "SC-99",
                "verdict": "stale manifest text",
                "common_docs": True,
                "max_failed": {"docsplit": 6},
                "release": "0.6.15.dev1",
                "stack": "old-stack",
                "cache_isolated": ["run-1"],
                "runs": {"docsplit": {"A": ["run-1"]}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(release, "RESULTS", results_dir)
    monkeypatch.setattr(release, "MANIFESTS", manifests)
    man = json.loads(release.seed_manifest("SC-99", "0.7.1").read_text("utf-8"))
    assert man["common_docs"] is True
    assert man["max_failed"] == {"docsplit": 6}
    assert man["runs"] == {}
    assert "stack" not in man and "cache_isolated" not in man and "release" not in man
    # The Finding comes from the results file, which is where it is edited.
    assert man["verdict"] == data["verdict"]
    assert man["finding"] == data["finding"]


runner = harness_module("run_guidance_ablation")


def test_a_blueprint_sync_that_does_not_report_success_stops_the_run(monkeypatch):
    args = runner.argparse.Namespace(stack="s", checkout=".", region="us-west-2")
    monkeypatch.setattr(
        runner, "cli", lambda *a, **k: "⚠ Blueprint sync completed with issues"
    )
    with pytest.raises(SystemExit, match="blueprint sync of bench-x failed"):
        runner.sync_blueprints(args, "bench-x")
    calls = []
    monkeypatch.setattr(
        runner,
        "cli",
        lambda *a, **k: (
            calls.append(a[1:]) or "✓ Blueprint sync completed successfully"
        ),
    )
    # A sync that reports success and links nothing is refused before any run.
    monkeypatch.setattr(runner, "linked_project", lambda args, profile: None)
    with pytest.raises(SystemExit, match="has no BdaProjectArn"):
        runner.sync_blueprints(args, "bench-x")
    calls.clear()
    monkeypatch.setattr(runner, "linked_project", lambda args, profile: "arn:p")
    runner.sync_blueprints(args, "bench-x")
    assert calls == [
        (
            "config-sync-blueprints",
            "--stack-name",
            "s",
            "--config-profile",
            "bench-x",
            "--direction",
            "idp-to-bda",
        )
    ]


def page_breakdown(step: str, pages: int, bedrock: bool = False) -> dict:
    out = {step: {"x/documents-custom_pages": {"unit": "pages", "value": pages}}}
    if bedrock:
        out["Extraction"] = {"bedrock/m_inputTokens": {"unit": "inputTokens"}}
    return {"costBreakdown": out}


def test_a_blueprint_value_that_ran_pipeline_mode_is_refused():
    """The product falls back to Pipeline mode when no project is linked, with no
    error; the run's own billing is what shows which path it took."""
    bda = {"use_aws_blueprints": True, "blueprint_service": "bedrock-data-automation"}
    ti = {"use_aws_blueprints": True, "blueprint_service": "textract-insights"}
    assert cgr.blueprint_path_error(page_breakdown("BDAProject", 81), bda) is None
    assert cgr.blueprint_path_error(page_breakdown("TextractInsights", 20), ti) is None
    assert "no textract-insights pages" in cgr.blueprint_path_error(
        page_breakdown("BDAProject", 81), ti
    )
    assert "Bedrock calls in Extraction" in cgr.blueprint_path_error(
        page_breakdown("BDAProject", 81, bedrock=True), bda
    )
    assert "no cost breakdown" in cgr.blueprint_path_error({}, bda)
    # A Pipeline mode value is not checked.
    assert cgr.blueprint_path_error({}, {"use_aws_blueprints": False}) is None


def test_the_committed_blueprint_runs_ran_blueprint_mode():
    """Every EX-16 Blueprint value's committed results bill only its service."""
    data = json.loads((RESULTS / "EX-16.json").read_text(encoding="utf-8"))
    for key, runs in data["usage"].items():
        names = {n for run in runs for n, v in run.items() if v}
        if "Data Automation" in key:
            assert names and all(n.startswith("bda/") for n in names), key
        elif "Textract Insights" in key:
            assert names and all(n.startswith("textract-insights/") for n in names), key
        else:
            assert any(n.startswith("bedrock/") for n in names), key


def test_a_serial_benchmark_runs_alone_after_the_parallel_ones(monkeypatch):
    """TU-06 times documents, so `--parallel` must not overlap it with others."""
    events: list[tuple[str, str]] = []
    lock = threading.Lock()

    def fake_run_one(args, ab, reg):
        with lock:
            events.append(("start", ab["id"]))
        time.sleep(0.05)
        with lock:
            events.append(("end", ab["id"]))
        return ab["id"]

    picked = [
        {"id": "TU-06", "concurrency": 1},
        {"id": "EX-02"},
        {"id": "EX-03"},
        {"id": "DG-01"},
    ]
    monkeypatch.setattr(release, "select", lambda reg, only: picked)
    monkeypatch.setattr(release, "load_registry", lambda: {})
    monkeypatch.setattr(release, "run_one", fake_run_one)
    monkeypatch.setattr(release, "estimate", lambda ab, reg, runs=None: (0.0, []))
    monkeypatch.setattr(release, "render", lambda: 0)
    monkeypatch.setattr(release, "compare_report", lambda *a: "")
    args = release.argparse.Namespace(
        only=None,
        stack="s",
        release="r",
        parallel=4,
        workdir=Path("/nonexistent"),
        confirm_spend=True,
    )
    assert release.cmd_run(args) == 0
    tu = events.index(("start", "TU-06"))
    assert all(events.index(("end", i)) < tu for i in ("EX-02", "EX-03", "DG-01"))
    assert events[-1] == ("end", "TU-06")


def test_an_unknown_blueprint_service_is_refused_not_skipped():
    reason = cgr.blueprint_path_error(
        page_breakdown("BDAProject", 81),
        {"use_aws_blueprints": True, "blueprint_service": "something-else"},
    )
    assert reason and "'something-else' is not one this check knows" in reason


def test_a_blueprint_run_may_still_summarize_with_bedrock():
    """Summarization runs after either branch, so its Bedrock calls are not a sign
    the run took Pipeline mode."""
    result = page_breakdown("BDAProject", 81)
    result["costBreakdown"]["Summarization"] = {
        "bedrock/m_inputTokens": {"unit": "inputTokens", "value": 100}
    }
    cfg = {"use_aws_blueprints": True, "blueprint_service": "bedrock-data-automation"}
    assert cgr.blueprint_path_error(result, cfg) is None


def test_run_prints_the_estimate_and_spends_nothing_without_confirmation(
    monkeypatch, capsys
):
    reg = release.load_registry()
    ab = next(a for a in reg["ablations"] if a["id"] == "EX-03")
    monkeypatch.setattr(release, "select", lambda r, only: [ab])
    monkeypatch.setattr(
        release, "run_one", lambda *a: pytest.fail("ran without --confirm-spend")
    )
    args = release.argparse.Namespace(
        only="EX-03", stack="s", release="r", parallel=1, confirm_spend=False
    )
    assert release.cmd_run(args) == 0
    out = capsys.readouterr().out
    assert "EX-03: about $" in out and "nothing run" in out
    cost, missing = release.estimate(ab, reg)
    assert cost > 0 and not missing


def test_re_collecting_without_a_pinned_manifest_keeps_the_results_pin(tmp_path):
    """Several committed manifests predate the pin; collecting one of them must not
    write a results file that drops the Finding's pin."""
    path = tmp_path / "EX-99.json"
    old = results_file()
    path.write_text(json.dumps(old), encoding="utf-8")
    new = {"release": "0.7.1", "verdict": "v", "cells": {}, "usage": {}}
    kept = cgr.keep_pin(new, path)
    assert kept["finding"] == old["finding"]
    # The published Finding text travels with its pin, not the manifest's older one.
    assert kept["verdict"] == old["verdict"]
    assert list(kept) == ["release", "verdict", "finding", "cells", "usage"]
    # A manifest pin wins, and a file without one adds nothing.
    assert cgr.keep_pin({**new, "finding": {"data": "x"}}, path)["finding"] == {
        "data": "x"
    }
    assert "finding" not in cgr.keep_pin(new, tmp_path / "missing.json")


def test_a_generated_finding_is_never_reported_as_moved():
    ab = {"id": "SC-99", "page": "x", "feature": "Approach comparison"}
    old = results_file()
    new = copy.deepcopy(old)
    new["cells"]["realkie|A|weighted_accuracy"]["mean"] = 0.5
    text = "\n".join(release.compare_one(ab, new, old))
    assert "MOVED" not in text and "nothing to confirm" in text
