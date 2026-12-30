# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""EX-14's pieces: the "list every row" transform, and a grid table that leaves out
the rows and columns a dataset never ran."""

from __future__ import annotations

import json

import pytest
from harness_import import harness_module

transforms = harness_module("profile_transforms")
rg = harness_module("render_guidance")


def test_list_every_row_extends_each_top_level_list_description():
    cfg = {
        "classes": [
            {
                "properties": {
                    "LineItems": {"type": "array", "description": "Each line item"},
                    "Agency": {"type": "string", "description": "The agency"},
                }
            }
        ]
    }
    transforms.one_entry_per_row(cfg)
    props = cfg["classes"][0]["properties"]
    assert (
        props["LineItems"]["description"]
        == "Each line item." + transforms.ONE_ENTRY_PER_ROW
    )
    assert props["Agency"]["description"] == "The agency"


def test_list_every_row_refuses_a_profile_without_a_list():
    with pytest.raises(SystemExit):
        transforms.one_entry_per_row(
            {"classes": [{"properties": {"Agency": {"type": "string"}}}]}
        )


def test_a_grid_table_leaves_out_what_a_dataset_never_ran():
    ab = {
        "id": "EX-99",
        "datasets": ["a", "b"],
        "metrics": ["weighted_accuracy"],
        "grid": {"rows": ["Prompt", "Tool"], "cols": ["Haiku", "Opus"]},
        "values": ["Prompt · Haiku", "Tool · Haiku", "Prompt · Opus", "Tool · Opus"],
    }
    reg = {
        "metrics": {
            "weighted_accuracy": {"name": "Weighted accuracy", "kinds": ["fields"]}
        },
        "datasets": {
            "a": {"name": "A", "short": "A", "kind": "fields"},
            "b": {"name": "B", "short": "B", "kind": "fields"},
        },
    }
    cell = {"mean": 0.8, "se": 0.01}
    cells = {f"a|{v}|weighted_accuracy": cell for v in ab["values"]}
    cells["b|Prompt · Haiku|weighted_accuracy"] = cell
    text = "\n".join(rg.render_grid(ab, reg, cells, "us-east-1", {}))
    a, b = text.split("**B: weighted accuracy**")
    assert "| | Haiku | Opus |" in a and "| Tool |" in a
    assert "| | Haiku |" in b and "Opus" not in b and "| Tool |" not in b


def test_the_average_list_scores_in_the_notes_match_the_measured_results():
    """The notes average the list score by invoice, for both builds. No renderer
    computes that table, so recompute it here from the committed results."""
    rerun = rg.RESULTS / "reruns" / "0.7.1-develop-495c1df"
    entry = next(a for a in rg.load_registry()["ablations"] if a["id"] == "EX-14")
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in entry["notes"]
        .split("equal weight:")[1]
        .split("\n\n")[1]
        .split("\n")
    ]
    models, checked = rows[0][1:], 0
    for name, *scores in rows[2:]:
        setup = name.removesuffix(", 0.7.1")
        folder = rg.RESULTS if setup == name else rerun
        per_doc = json.loads((folder / "EX-14.json").read_text())["per_doc"]
        for model, score in zip(models, scores, strict=True):
            docs = per_doc.get(f"realkie_all|{setup} · {model}")
            if docs is None:
                assert score == "—", (name, model)
                continue
            listed = [d["list_score"] for d in docs.values() if d.get("list_rows")]
            assert len(listed) == 71
            assert score == f"{sum(listed) / len(listed):.2f}", (name, model)
            checked += 1
    assert checked == 16
