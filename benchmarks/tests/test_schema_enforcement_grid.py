# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""EX-14's pieces: the "list every row" transform, and a grid table that leaves out
the rows and columns a dataset never ran."""

from __future__ import annotations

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
