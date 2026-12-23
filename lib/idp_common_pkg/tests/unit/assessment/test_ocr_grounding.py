# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for OCR geometry grounding (assessment/ocr_grounding.py).

Covers value->line matching (exact / substring / multi-line span / paragraph-shared /
fuzzy / no-match), repeated-value spatial disambiguation, 0-1 coordinate correctness,
graceful fallback when geometry is absent, and the full tree-walking enrichment.
"""

import json
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import pytest

from idp_common.assessment import ocr_grounding as g
from idp_common.assessment.service import AssessmentService
from idp_common.models import Document, Page, Section, Status

pytestmark = pytest.mark.unit


def _line(text, left, top, width=0.1, height=0.02, conf=99.0, source="line"):
    return {
        "text": text,
        "confidence": conf,
        "geometrySource": source,
        "geometry": {
            "boundingBox": {
                "left": left,
                "top": top,
                "width": width,
                "height": height,
            }
        },
    }


def _page(lines, geometry_available=True):
    return {
        "schemaVersion": 1,
        "geometryAvailable": geometry_available,
        "confidenceAvailable": True,
        "lines": lines,
    }


class TestMatchValueToGeometry:
    def test_exact_match_returns_ocr_box(self):
        pd = {1: _page([_line("Account: 12345", 0.1, 0.05)])}
        geom, source, conf = g.match_value_to_geometry("Account: 12345", pd)
        assert source == "ocr"
        assert geom["page"] == 1
        assert geom["boundingBox"]["top"] == 0.05
        # OCR confidence normalized 0-100 -> 0-1.
        assert conf == pytest.approx(0.99)

    def test_substring_match(self):
        # Value is a substring of the OCR line.
        pd = {1: _page([_line("Total Amount Due: $1,234.00", 0.1, 0.2)])}
        geom, source, _ = g.match_value_to_geometry("$1,234.00", pd)
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == 0.2

    def test_no_match_returns_none(self):
        pd = {1: _page([_line("Something else", 0.1, 0.05)])}
        assert g.match_value_to_geometry("Nonexistent value", pd) is None

    def test_geometry_unavailable_returns_none(self):
        pd = {1: _page([_line("Account: 12345", 0.1, 0.05)], geometry_available=False)}
        assert g.match_value_to_geometry("Account: 12345", pd) is None

    def test_empty_page_data_returns_none(self):
        assert g.match_value_to_geometry("anything", {}) is None

    def test_multiline_span_unions_boxes(self):
        lines = [
            _line("123 Main Street", 0.1, 0.10, width=0.2, height=0.02),
            _line("Suite 400", 0.1, 0.13, width=0.15, height=0.02),
        ]
        pd = {1: _page(lines)}
        geom, source, _ = g.match_value_to_geometry("123 Main Street Suite 400", pd)
        assert source == "ocr"
        bb = geom["boundingBox"]
        # Union: top of first line, bottom of second.
        assert bb["top"] == pytest.approx(0.10)
        assert bb["height"] == pytest.approx(0.05)  # 0.13 + 0.02 - 0.10
        assert bb["left"] == pytest.approx(0.1)

    def test_paragraph_shared_geometry_tagged(self):
        # Mistral-style: lines share a paragraph box, flagged geometrySource=paragraph.
        line = _line("Paragraph text here", 0.1, 0.3, source="paragraph")
        pd = {1: _page([line])}
        _, source, _ = g.match_value_to_geometry("Paragraph text here", pd)
        assert source == "ocr-paragraph"

    def test_fuzzy_below_threshold_no_match(self):
        # "John Public" tokens {john, public} vs {john, q, public, jr} = 2/4 = 0.5,
        # below the 0.6 threshold -> no match. (Also not a substring: "john public"
        # is not contained in "john q public jr".)
        pd = {1: _page([_line("John Q Public Jr", 0.1, 0.4)])}
        assert g.match_value_to_geometry("John Public", pd) is None

    def test_fuzzy_above_threshold(self):
        pd = {1: _page([_line("Acme Corporation Inc", 0.1, 0.4)])}
        # tokens {acme, corporation, inc} both sides if value close
        geom, source, _ = g.match_value_to_geometry("Acme Corporation Inc Ltd", pd)
        # 3/4 = 0.75 >= 0.6
        assert source == "ocr"


class TestRepeatedValueDisambiguation:
    """The same value on multiple rows must not all collapse onto the first line."""

    def _three_rows(self):
        return {
            1: _page(
                [
                    _line("50.00", 0.8, 0.10),
                    _line("50.00", 0.8, 0.30),
                    _line("50.00", 0.8, 0.50),
                ]
            )
        }

    def test_disambiguates_by_llm_box_proximity(self):
        pd = self._three_rows()
        # LLM placed this field's box near the middle row (top ~0.30).
        llm_geom = {
            "boundingBox": {"left": 0.78, "top": 0.31, "width": 0.12, "height": 0.02},
            "page": 1,
        }
        geom, source, _ = g.match_value_to_geometry("50.00", pd, llm_geom)
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == pytest.approx(0.30)

    def test_disambiguates_to_bottom_row(self):
        pd = self._three_rows()
        llm_geom = {
            "boundingBox": {"left": 0.78, "top": 0.49, "width": 0.12, "height": 0.02},
            "page": 1,
        }
        geom, _, _ = g.match_value_to_geometry("50.00", pd, llm_geom)
        assert geom["boundingBox"]["top"] == pytest.approx(0.50)

    def test_ambiguous_without_reference_grounds_first_occurrence(self):
        # ocr_only scalar whose value repeats with NO LLM reference and NO
        # occurrence_index: ground to the FIRST occurrence in reading order
        # (a scalar's value is the same wherever printed) rather than dropping
        # geometry.
        pd = self._three_rows()
        geom, source, _ = g.match_value_to_geometry("50.00", pd, None)
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == pytest.approx(0.10)

    def test_llm_ref_off_page_still_resolves_by_proximity(self):
        # Legacy mode: an LLM ref on a different page than all candidates falls
        # back to nearest-by-center across the full pool (unchanged behavior).
        pd = self._three_rows()
        off_page_ref = {
            "boundingBox": {"left": 0.8, "top": 0.48, "width": 0.1, "height": 0.02},
            "page": 99,
        }
        geom, source, _ = g.match_value_to_geometry("50.00", pd, off_page_ref)
        assert source == "ocr"
        # nearest center to top~0.49 is the 0.50 row.
        assert geom["boundingBox"]["top"] == pytest.approx(0.50)

    def test_unique_value_grounds_without_reference(self):
        pd = self._three_rows()
        pd[1]["lines"].append(_line("Unique Vendor Co", 0.1, 0.05))
        geom, source, _ = g.match_value_to_geometry("Unique Vendor Co", pd, None)
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == pytest.approx(0.05)


class TestRowOrderDisambiguation:
    """ocr_only mode: repeated values disambiguated by row index (occurrence_index)
    in reading order — no LLM box needed."""

    def _three_rows(self):
        return {
            1: _page(
                [
                    _line("50.00", 0.8, 0.10),
                    _line("50.00", 0.8, 0.30),
                    _line("50.00", 0.8, 0.50),
                ]
            )
        }

    def test_occurrence_index_picks_nth_row(self):
        pd = self._three_rows()
        for idx, expected_top in [(0, 0.10), (1, 0.30), (2, 0.50)]:
            geom, source, _ = g.match_value_to_geometry(
                "50.00", pd, None, occurrence_index=idx
            )
            assert source == "ocr"
            assert geom["boundingBox"]["top"] == pytest.approx(expected_top), idx

    def test_occurrence_index_out_of_range_clamps_to_last(self):
        pd = self._three_rows()
        geom, _, _ = g.match_value_to_geometry("50.00", pd, None, occurrence_index=99)
        assert geom["boundingBox"]["top"] == pytest.approx(0.50)

    def test_reading_order_sorts_across_pages_then_top(self):
        # Out-of-order line insertion still resolves by (page, top).
        pd = {
            1: _page([_line("X", 0.5, 0.40), _line("X", 0.5, 0.10)]),
            2: _page([_line("X", 0.5, 0.05)]),
        }
        # index 0 -> page1 top0.10, index1 -> page1 top0.40, index2 -> page2 top0.05
        g0 = g.match_value_to_geometry("X", pd, None, occurrence_index=0)[0]
        g1 = g.match_value_to_geometry("X", pd, None, occurrence_index=1)[0]
        g2 = g.match_value_to_geometry("X", pd, None, occurrence_index=2)[0]
        assert (g0["page"], g0["boundingBox"]["top"]) == (1, pytest.approx(0.10))
        assert (g1["page"], g1["boundingBox"]["top"]) == (1, pytest.approx(0.40))
        assert (g2["page"], g2["boundingBox"]["top"]) == (2, pytest.approx(0.05))


class TestOcrOnlyGroundingMode:
    """ground_assessment_geometry(geometry_mode='ocr_only') ignores LLM boxes,
    derives geometry from OCR, and uses row order for repeated list values."""

    def test_ocr_only_replaces_llm_box_and_drops_when_unmatched(self):
        page_data = {1: _page([_line("ACME Corp", 0.1, 0.07)])}
        assessment = {
            "vendor": {
                "confidence": 0.9,
                # a hallucinated LLM box that ocr_only must ignore/replace
                "geometry": [
                    {
                        "boundingBox": {"left": 0, "top": 0, "width": 1, "height": 1},
                        "page": 1,
                    }
                ],
            },
            "missing_field": {
                "confidence": 0.5,
                "geometry": [
                    {
                        "boundingBox": {
                            "left": 0.2,
                            "top": 0.2,
                            "width": 0.1,
                            "height": 0.02,
                        },
                        "page": 1,
                    }
                ],
            },
        }
        extraction = {"vendor": "ACME Corp", "missing_field": "not in document"}
        out = g.ground_assessment_geometry(
            assessment, extraction, page_data, "ocr_only"
        )
        # matched field -> real OCR box
        assert out["vendor"]["geometry_source"] == "ocr"
        assert out["vendor"]["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.07)
        # unmatched field -> LLM box DROPPED (no hallucinated coords in ocr_only)
        assert "geometry" not in out["missing_field"]
        assert "geometry_source" not in out["missing_field"]

    def test_ocr_only_list_uses_row_order(self):
        page_data = {
            1: _page(
                [
                    _line("9.99", 0.8, 0.10),
                    _line("9.99", 0.8, 0.30),
                    _line("9.99", 0.8, 0.50),
                ]
            )
        }
        assessment = {
            "txns": [
                {"amount": {"confidence": 0.9}},
                {"amount": {"confidence": 0.9}},
                {"amount": {"confidence": 0.9}},
            ]
        }
        extraction = {
            "txns": [{"amount": "9.99"}, {"amount": "9.99"}, {"amount": "9.99"}]
        }
        out = g.ground_assessment_geometry(
            assessment, extraction, page_data, "ocr_only"
        )
        tops = [
            row["amount"]["geometry"][0]["boundingBox"]["top"] for row in out["txns"]
        ]
        assert tops == [pytest.approx(0.10), pytest.approx(0.30), pytest.approx(0.50)]


class TestExactIndexFastPath:
    """The index-first fast path (perf: ~30× on large tables) must be behaviorally
    identical to the full per-page scan."""

    def test_exact_index_hit_returns_line_box(self):
        pd = {1: _page([_line("AAPL", 0.1, 0.2, width=0.05, height=0.02)])}
        geom, source, _ = g.match_value_to_geometry("AAPL", pd)
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == pytest.approx(0.2)
        assert geom["page"] == 1

    def test_exact_hit_skips_fuzzy_noise_on_other_lines(self):
        # A near-miss fuzzy line must NOT displace the exact hit (fast path returns
        # the exact tier and never runs the fuzzy sweep).
        pd = {
            1: _page(
                [
                    _line("AAPL", 0.1, 0.2),
                    _line("AAPLE", 0.1, 0.5),  # fuzzy near-miss, lower on page
                ]
            )
        }
        geom, source, _ = g.match_value_to_geometry("AAPL", pd)
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == pytest.approx(0.2)  # the exact line

    def test_index_first_matches_full_scan_across_pages(self):
        # A value present on page 2 only: fast path (index) and the full scan must
        # yield the same box. (Differential guard for the cross-page fast path.)
        pd = {
            1: _page([_line("Something else", 0.1, 0.1)]),
            2: _page([_line("TARGET VALUE", 0.3, 0.4, width=0.2, height=0.02)]),
        }
        geom, source, _ = g.match_value_to_geometry("TARGET VALUE", pd)
        assert source == "ocr"
        assert geom["page"] == 2
        assert geom["boundingBox"]["left"] == pytest.approx(0.3)

    def test_page_indexes_cached_once(self):
        page = _page([_line("x", 0.1, 0.1)])
        pd = {1: page}
        g.match_value_to_geometry("x", pd)
        # Private caches were populated on the page_data dict.
        assert "__norm_lines_cache__" in page
        assert "__exact_index_cache__" in page
        assert page["__exact_index_cache__"].get("x")  # normalized key indexed


class TestPageResolution:
    def test_multi_page_resolves_to_preferred_page(self):
        pd = {
            1: _page([_line("Balance 100", 0.5, 0.2)]),
            2: _page([_line("Balance 100", 0.5, 0.7)]),
        }
        # LLM box on page 2.
        llm_geom = {
            "boundingBox": {"left": 0.5, "top": 0.7, "width": 0.1, "height": 0.02},
            "page": 2,
        }
        geom, _, _ = g.match_value_to_geometry("Balance 100", pd, llm_geom)
        assert geom["page"] == 2

    def test_falls_back_to_other_page_when_unique(self):
        pd = {
            1: _page([_line("Only on page one", 0.1, 0.2)]),
            2: _page([_line("Something else", 0.1, 0.2)]),
        }
        geom, _, _ = g.match_value_to_geometry("Only on page one", pd, None)
        assert geom["page"] == 1


class TestCoordinateCorrectness:
    def test_grounded_box_is_0_1_not_rescaled(self):
        # pageData geometry is already 0-1; must NOT be divided by 1000.
        pd = {1: _page([_line("X", 0.123, 0.456, width=0.05, height=0.01)])}
        geom, _, _ = g.match_value_to_geometry("X", pd)
        bb = geom["boundingBox"]
        assert bb["left"] == 0.123
        assert bb["top"] == 0.456
        assert bb["width"] == 0.05


class TestGroundAssessmentGeometry:
    def test_replaces_llm_box_and_tags_source(self):
        assessment = {
            "AccountNumber": {
                "confidence": 0.9,
                "confidence_reason": "clear",
                "confidence_threshold": 0.8,
                "geometry": [
                    {
                        "boundingBox": {
                            "left": 0.4,
                            "top": 0.04,
                            "width": 0.2,
                            "height": 0.03,
                        },
                        "page": 1,
                    }
                ],
            }
        }
        extraction = {"AccountNumber": "12345"}
        pd = {1: _page([_line("12345", 0.41, 0.05)])}
        out = g.ground_assessment_geometry(assessment, extraction, pd)
        field = out["AccountNumber"]
        assert field["geometry_source"] == "ocr"
        assert field["geometry"][0]["boundingBox"]["top"] == 0.05
        # LLM confidence untouched.
        assert field["confidence"] == 0.9
        assert field["confidence_reason"] == "clear"
        assert field["ocr_confidence"] == pytest.approx(0.99)

    def test_no_match_keeps_llm_box_tags_llm(self):
        llm_box = {
            "boundingBox": {"left": 0.4, "top": 0.04, "width": 0.2, "height": 0.03},
            "page": 1,
        }
        assessment = {
            "Field": {"confidence": 0.9, "geometry": [dict(llm_box)]},
        }
        extraction = {"Field": "value not in ocr"}
        pd = {1: _page([_line("totally different", 0.1, 0.5)])}
        out = g.ground_assessment_geometry(assessment, extraction, pd)
        field = out["Field"]
        assert field["geometry_source"] == "llm"
        # Box unchanged.
        assert field["geometry"][0]["boundingBox"]["top"] == 0.04

    def test_empty_page_data_is_noop_except_llm_tag(self):
        assessment = {
            "Field": {
                "confidence": 0.9,
                "geometry": [
                    {
                        "boundingBox": {
                            "left": 0.4,
                            "top": 0.04,
                            "width": 0.2,
                            "height": 0.03,
                        },
                        "page": 1,
                    }
                ],
            }
        }
        out = g.ground_assessment_geometry(assessment, {"Field": "x"}, {})
        # No page data -> box unchanged; geometry_source tagged llm.
        assert out["Field"]["geometry"][0]["boundingBox"]["top"] == 0.04

    def test_nested_group_attributes(self):
        assessment = {
            "CompanyAddress": {
                "State": {"confidence": 0.9},
                "ZipCode": {"confidence": 0.9},
            }
        }
        extraction = {"CompanyAddress": {"State": "CA", "ZipCode": "90210"}}
        pd = {
            1: _page(
                [
                    _line("CA", 0.2, 0.10),
                    _line("90210", 0.3, 0.10),
                ]
            )
        }
        out = g.ground_assessment_geometry(assessment, extraction, pd)
        assert out["CompanyAddress"]["State"]["geometry_source"] == "ocr"
        assert out["CompanyAddress"]["ZipCode"]["geometry"][0]["boundingBox"][
            "left"
        ] == pytest.approx(0.3)

    def test_list_items_grounded_per_row(self):
        assessment = {
            "Transactions": [
                {
                    "Amount": {
                        "confidence": 0.9,
                        "geometry": [
                            {
                                "boundingBox": {
                                    "left": 0.8,
                                    "top": 0.11,
                                    "width": 0.1,
                                    "height": 0.02,
                                },
                                "page": 1,
                            }
                        ],
                    }
                },
                {
                    "Amount": {
                        "confidence": 0.9,
                        "geometry": [
                            {
                                "boundingBox": {
                                    "left": 0.8,
                                    "top": 0.31,
                                    "width": 0.1,
                                    "height": 0.02,
                                },
                                "page": 1,
                            }
                        ],
                    }
                },
            ]
        }
        extraction = {
            "Transactions": [{"Amount": "50.00"}, {"Amount": "50.00"}],
        }
        pd = {
            1: _page(
                [
                    _line("50.00", 0.8, 0.10),
                    _line("50.00", 0.8, 0.30),
                ]
            )
        }
        out = g.ground_assessment_geometry(assessment, extraction, pd)
        # Each row grounds to its own line via proximity, not both to the first.
        assert out["Transactions"][0]["Amount"]["geometry"][0]["boundingBox"][
            "top"
        ] == pytest.approx(0.10)
        assert out["Transactions"][1]["Amount"]["geometry"][0]["boundingBox"][
            "top"
        ] == pytest.approx(0.30)

    def test_decomposed_string_value_grounds_by_subkey(self):
        # The assessment LLM split a plain-string field ("Insurance Company") into
        # sub-keyed assessments whose KEYS are fragments of the extracted value. The
        # extraction value is a flat string, so each sub-key name is the text to ground.
        assessment = {
            "Insurance Company": {
                "Fake Insurance Co": {
                    "confidence": 0.99,
                    "geometry": [
                        {
                            "boundingBox": {
                                "left": 0.6,
                                "top": 0.089,
                                "width": 0.1,
                                "height": 0.014,
                            },
                            "page": 1,
                        }
                    ],
                    "geometry_source": "llm",
                },
                "650 Davis Street": {"confidence": 1.0},
                "confidence_threshold": 0.8,
            }
        }
        extraction = {"Insurance Company": "Fake Insurance Co 650 Davis Street"}
        pd = {
            6: _page(
                [
                    _line("Fake Insurance Co", 0.6, 0.50),
                    _line("650 Davis Street", 0.6, 0.55),
                ]
            )
        }
        out = g.ground_assessment_geometry(assessment, extraction, pd)
        ic = out["Insurance Company"]
        assert ic["Fake Insurance Co"]["geometry_source"] == "ocr"
        assert ic["Fake Insurance Co"]["geometry"][0]["page"] == 6
        assert ic["Fake Insurance Co"]["geometry"][0]["boundingBox"][
            "top"
        ] == pytest.approx(0.50)
        # A sub-key with no prior geometry still grounds (adds a box).
        assert ic["650 Davis Street"]["geometry_source"] == "ocr"
        assert ic["650 Davis Street"]["geometry"][0]["boundingBox"][
            "top"
        ] == pytest.approx(0.55)

    def test_true_group_with_missing_extraction_does_not_match_label(self):
        # A genuine group whose extraction value is absent must NOT ground its child
        # keys against OCR text (the key is a label, not a value fragment).
        assessment = {
            "CompanyAddress": {
                "State": {"confidence": 0.9},
            }
        }
        extraction = {}  # no extraction value for the group
        pd = {1: _page([_line("State", 0.2, 0.10)])}
        out = g.ground_assessment_geometry(assessment, extraction, pd)
        # No grounding: child had no box and no value -> not tagged ocr.
        assert out["CompanyAddress"]["State"].get("geometry_source") != "ocr"

    def test_grounding_never_raises(self):
        # Malformed assessment shouldn't blow up; returns input.
        assessment = {"Field": {"confidence": 0.9, "geometry": "not a list"}}
        out = g.ground_assessment_geometry(assessment, {"Field": "x"}, {})
        assert out is assessment

    def test_skip_grounded_leaves_already_grounded_untouched(self):
        # A leaf already grounded per-shard (has geometry_source) must NOT be
        # re-grounded by a post-merge skip_grounded pass — its box is preserved
        # even though the merge-step OCR would match a DIFFERENT line.
        assessment = {
            "Amount": {
                "confidence": 0.9,
                "geometry_source": "ocr",
                "geometry": [
                    {
                        "boundingBox": {
                            "left": 0.1,
                            "top": 0.10,
                            "width": 0.1,
                            "height": 0.02,
                        },
                        "page": 1,
                    }
                ],
            }
        }
        extraction = {"Amount": "50.00"}
        # OCR would ground "50.00" to top=0.90; skip_grounded must keep top=0.10.
        pd = {1: _page([_line("50.00", 0.1, 0.90)])}
        out = g.ground_assessment_geometry(
            assessment, extraction, pd, "ocr_only", skip_grounded=True
        )
        assert out["Amount"]["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.10)

    def test_skip_grounded_still_grounds_ungrounded_leaves(self):
        # A residual leaf with NO geometry_source (e.g. a reconcile-padded
        # placeholder row) IS grounded by the skip_grounded pass — so the merge
        # step still fills in rows the shards left ungrounded.
        assessment = {
            "GroundedRow": {
                "confidence": 0.9,
                "geometry_source": "ocr",
                "geometry": [],
            },
            "PaddedRow": {"confidence": None},  # no geometry_source
        }
        extraction = {"GroundedRow": "AAA", "PaddedRow": "BBB"}
        pd = {1: _page([_line("BBB", 0.2, 0.40)])}
        out = g.ground_assessment_geometry(
            assessment, extraction, pd, "ocr_only", skip_grounded=True
        )
        # The padded leaf got a real OCR box...
        assert out["PaddedRow"].get("geometry_source") == "ocr"
        assert out["PaddedRow"]["geometry"][0]["boundingBox"]["top"] == pytest.approx(
            0.40
        )
        # ...and the already-grounded leaf was left as-is (empty geometry preserved).
        assert out["GroundedRow"]["geometry"] == []

    def test_skip_grounded_false_regrounds_everything(self):
        # Default (skip_grounded=False) re-grounds even already-grounded leaves —
        # the single-agent (non-sharded) path relies on this.
        assessment = {
            "Amount": {
                "confidence": 0.9,
                "geometry_source": "ocr",
                "geometry": [
                    {
                        "boundingBox": {
                            "left": 0.1,
                            "top": 0.10,
                            "width": 0.1,
                            "height": 0.02,
                        },
                        "page": 1,
                    }
                ],
            }
        }
        extraction = {"Amount": "50.00"}
        pd = {1: _page([_line("50.00", 0.1, 0.90)])}
        out = g.ground_assessment_geometry(assessment, extraction, pd, "ocr_only")
        # Re-grounded to the OCR line's actual position.
        assert out["Amount"]["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.90)


class TestLoadPageOcrData:
    def test_skips_pages_without_uri(self):
        class FakePage:
            ocr_page_data_uri = None

        pages = {"1": FakePage()}
        assert g.load_page_ocr_data(pages, ["1"]) == {}

    def test_keys_by_section_relative_page_number(self):
        # A section that starts at DOC page 2 must key its first page as SECTION
        # page 1 (not 2), so the UI (sectionPageIds[page-1]) navigates correctly.
        class FakePage:
            def __init__(self, pid):
                self.page_id = pid
                self.ocr_page_data_uri = f"s3://bucket/pages/{pid}/pageData.json"

        pages = {str(i): FakePage(str(i)) for i in range(2, 6)}  # doc pages 2-5
        with patch.object(
            g.s3,
            "get_json_content",
            return_value={"lines": [], "geometryAvailable": False},
        ):
            result = g.load_page_ocr_data(pages, ["2", "3", "4", "5"])
        # Section-relative: doc pages 2,3,4,5 -> section pages 1,2,3,4.
        assert sorted(result.keys()) == [1, 2, 3, 4]

    def test_page_offset_for_shard_slice(self):
        # A shard covering section pages 6-8 (slice of the section) must still
        # number relative to the WHOLE section via page_offset.
        class FakePage:
            def __init__(self, pid):
                self.ocr_page_data_uri = f"s3://bucket/pages/{pid}/pageData.json"

        pages = {str(i): FakePage(str(i)) for i in range(2, 20)}
        shard_ids = ["7", "8", "9"]  # doc pages; section-relative these are 6,7,8
        with patch.object(
            g.s3,
            "get_json_content",
            return_value={"lines": [], "geometryAvailable": False},
        ):
            result = g.load_page_ocr_data(pages, shard_ids, page_offset=5)
        assert sorted(result.keys()) == [6, 7, 8]

    def test_missing_page_does_not_shift_numbering(self):
        # If a middle page has no OCR data, the surviving pages keep their
        # section-relative numbers (derived from position, not load order).
        class FakePage:
            def __init__(self, uri):
                self.ocr_page_data_uri = uri

        pages = {
            "2": FakePage("s3://b/2/pageData.json"),
            "3": FakePage(None),  # no OCR data
            "4": FakePage("s3://b/4/pageData.json"),
        }
        with patch.object(
            g.s3,
            "get_json_content",
            return_value={"lines": [], "geometryAvailable": False},
        ):
            result = g.load_page_ocr_data(pages, ["2", "3", "4"])
        # page 3 dropped, but 2->1 and 4->3 keep their section-relative positions.
        assert sorted(result.keys()) == [1, 3]

    def test_unreadable_page_is_skipped(self):
        class FakePage:
            ocr_page_data_uri = "s3://bucket/pages/1/pageData.json"

        pages = {"1": FakePage()}
        with patch.object(g.s3, "get_json_content", side_effect=Exception("boom")):
            result = g.load_page_ocr_data(pages, ["1"])
        assert result == {}


class TestSectionRelativePageNumbers:
    """geometry.page must be SECTION-RELATIVE (1 = section's first page) so the UI
    (sectionPageIds[page-1]) navigates to the correct page — regardless of where the
    section starts in the document."""

    def test_grounded_page_is_section_relative(self):
        # page_data keyed section-relative (as load_page_ocr_data now produces):
        # section page 1 = doc page 2, section page 2 = doc page 3, etc.
        pd = {
            1: _page([_line("Alpha", 0.1, 0.10)]),
            2: _page([_line("Bravo", 0.1, 0.10)]),
            3: _page([_line("Charlie", 0.1, 0.10)]),
        }
        assessment = {
            "f1": {"confidence": 0.9},
            "f2": {"confidence": 0.9},
            "f3": {"confidence": 0.9},
        }
        extraction = {"f1": "Alpha", "f2": "Bravo", "f3": "Charlie"}
        out = g.ground_assessment_geometry(assessment, extraction, pd, "ocr_only")
        # A value on the section's 3rd page grounds to page 3 (NOT a doc-absolute
        # number), and the section's 1st-page value to page 1.
        assert out["f1"]["geometry"][0]["page"] == 1
        assert out["f2"]["geometry"][0]["page"] == 2
        assert out["f3"]["geometry"][0]["page"] == 3

    def test_load_then_ground_end_to_end_offset_section(self):
        # Simulate a section starting at doc page 2: load_page_ocr_data keys it
        # section-relative, and grounding stamps those section-relative pages.
        class FakePage:
            def __init__(self, uri):
                self.ocr_page_data_uri = uri

        # Two doc pages (2,3) whose pageData we mock via get_json_content per-uri.
        page_payloads = {
            "s3://b/2/pageData.json": _page([_line("FirstPageVal", 0.2, 0.3)]),
            "s3://b/3/pageData.json": _page([_line("SecondPageVal", 0.2, 0.3)]),
        }
        pages = {
            "2": FakePage("s3://b/2/pageData.json"),
            "3": FakePage("s3://b/3/pageData.json"),
        }
        with patch.object(
            g.s3, "get_json_content", side_effect=lambda uri: page_payloads[uri]
        ):
            pd = g.load_page_ocr_data(pages, ["2", "3"])
        assert sorted(pd.keys()) == [1, 2]
        assessment = {"a": {"confidence": 0.9}, "b": {"confidence": 0.9}}
        extraction = {"a": "FirstPageVal", "b": "SecondPageVal"}
        out = g.ground_assessment_geometry(assessment, extraction, pd, "ocr_only")
        assert out["a"]["geometry"][0]["page"] == 1  # section's first page
        assert out["b"]["geometry"][0]["page"] == 2  # section's second page


class TestServiceIntegration:
    """End-to-end wiring through AssessmentService.process_document_section."""

    def _config(self, ground: bool, geometry_mode: str = "llm_with_ocr_grounding"):
        return {
            "classes": [
                {
                    "x-aws-idp-document-type": "invoice",
                    "type": "object",
                    "properties": {
                        "invoice_number": {
                            "type": "string",
                            "description": "Invoice number",
                        }
                    },
                }
            ],
            "assessment": {
                "model": "anthropic.claude-3-sonnet-20240229-v1:0",
                "temperature": 0.0,
                "top_k": 5,
                "default_confidence_threshold": 0.8,
                "ground_geometry_in_ocr": ground,
                "geometry_mode": geometry_mode,
                "system_prompt": "assess",
                "task_prompt": dedent(
                    """
                    {DOCUMENT_CLASS} {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
                    {EXTRACTION_RESULTS} {DOCUMENT_TEXT} {OCR_TEXT_CONFIDENCE}
                    """
                ),
            },
        }

    def _document(self, with_page_data: bool):
        doc = Document(
            id="test-doc",
            input_key="d.pdf",
            input_bucket="in",
            output_bucket="out",
            status=Status.ASSESSING,
        )
        doc.pages["1"] = Page(
            page_id="1",
            image_uri="s3://in/d.pdf/pages/1/image.jpg",
            parsed_text_uri="s3://in/d.pdf/pages/1/parsed.txt",
            ocr_page_data_uri=(
                "s3://out/d.pdf/pages/1/pageData.json" if with_page_data else None
            ),
        )
        section = Section(section_id="1", classification="invoice", page_ids=["1"])
        section.extraction_result_uri = "s3://out/d.pdf/sections/1/result.json"
        doc.sections.append(section)
        return doc

    def _run(
        self,
        ground,
        with_page_data,
        llm_bbox_top=0.05,
        geometry_mode="llm_with_ocr_grounding",
    ):
        service = AssessmentService(
            region="us-west-2", config=self._config(ground, geometry_mode)
        )
        extraction = {
            "document_class": {"type": "invoice"},
            "inference_result": {"invoice_number": "INV-123"},
            "metadata": {},
        }
        page_data = _page([_line("INV-123", 0.4, 0.40)])
        # LLM returns a box far from the real OCR line (top 0.40 vs 0.05).
        import json as _json

        top1000 = int(llm_bbox_top * 1000)
        llm_text = _json.dumps(
            {
                "invoice_number": {
                    "confidence": 0.98,
                    "confidence_reason": "clear",
                    "bbox": [400, top1000, 500, top1000 + 20],
                    "page": 1,
                }
            }
        )
        llm_response = {
            "response": {"output": {"message": {"content": [{"text": llm_text}]}}},
            "metering": {"tokens": 1},
        }

        json_side = [extraction]
        if ground and with_page_data:
            json_side.append(page_data)

        written = {}

        def _capture(content, *a, **k):
            written.update(content)

        with (
            patch("idp_common.s3.get_json_content", side_effect=json_side),
            patch("idp_common.s3.get_text_content", return_value="INV-123"),
            patch("idp_common.image.prepare_image", return_value=b"img"),
            patch("idp_common.bedrock.invoke_model", return_value=llm_response),
            patch("idp_common.s3.write_content", side_effect=_capture),
            patch("idp_common.utils.parse_s3_uri", return_value=("out", "k")),
            patch("idp_common.metrics.put_metric"),
        ):
            service.process_document_section(self._document(with_page_data), "1")
        return written["explainability_info"][0]["invoice_number"]

    def test_grounding_on_replaces_box_with_ocr(self):
        field = self._run(ground=True, with_page_data=True)
        assert field["geometry_source"] == "ocr"
        # Box came from the OCR line (top 0.40), not the LLM estimate (top 0.05).
        assert field["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.40)
        assert field["ocr_confidence"] == pytest.approx(0.99)

    def test_grounding_off_keeps_llm_box(self):
        field = self._run(ground=False, with_page_data=True)
        # LLM box preserved (top 0.05), no grounding keys.
        assert field["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.05)
        assert "geometry_source" not in field

    def test_grounding_on_but_no_page_data_keeps_llm_box(self):
        # Flag on, but page has no ocr_page_data_uri -> load returns {} -> LLM box kept.
        field = self._run(ground=True, with_page_data=False)
        assert field["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.05)
        assert "geometry_source" not in field

    def test_ocr_only_grounds_from_ocr_ignoring_llm_box(self):
        # Default mode: the model's bbox is ignored; geometry comes from OCR.
        field = self._run(ground=True, with_page_data=True, geometry_mode="ocr_only")
        assert field["geometry_source"] == "ocr"
        assert field["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.40)

    def test_ocr_only_no_page_data_yields_no_geometry(self):
        # ocr_only + no OCR data -> no box at all (the LLM box is NOT kept, so no
        # hallucinated coordinates leak through).
        field = self._run(ground=True, with_page_data=False, geometry_mode="ocr_only")
        assert "geometry" not in field
        assert "geometry_source" not in field


class TestFormatAwareMatching:
    """Format/type-aware matching: schema-canonicalized values (dates, currency,
    phone) match OCR text rendered in a different surface format."""

    def test_date_reformat_type_equal(self):
        # value 2022-04-04 vs OCR "04/04/2022" — text match fails, type-equal wins.
        pd = {1: _page([_line("Statement End Date: 04/04/2022", 0.1, 0.2)])}
        geom, source, _ = g.match_value_to_geometry(
            "2022-04-04", pd, schema_hint={"type": "string", "format": "date"}
        )
        assert geom is not None
        assert source == g._SOURCE_NORMALIZED
        assert geom["boundingBox"]["top"] == pytest.approx(0.2)

    def test_date_reformat_heuristic_no_schema(self):
        # Same, but no schema hint -> inferred from value.
        pd = {1: _page([_line("04/04/2022", 0.1, 0.3)])}
        geom, source, _ = g.match_value_to_geometry("2022-04-04", pd)
        assert geom is not None and source == g._SOURCE_NORMALIZED

    def test_currency_variant_match(self):
        # value "1234.00" vs OCR "$1,234.00".
        pd = {1: _page([_line("Total Due $1,234.00", 0.1, 0.4)])}
        geom, source, _ = g.match_value_to_geometry(
            "1234.00", pd, schema_hint={"type": "number"}
        )
        assert geom is not None and source == g._SOURCE_NORMALIZED

    def test_phone_digits_match(self):
        pd = {1: _page([_line("Call (555) 123-4567 today", 0.1, 0.5)])}
        geom, source, _ = g.match_value_to_geometry("+15551234567", pd)
        assert geom is not None and source == g._SOURCE_NORMALIZED

    def test_levenshtein_near_miss(self):
        # OCR noise: "Acme Corporation" vs "Acrne Corporation" (rn->m).
        pd = {1: _page([_line("Acrne Corporation", 0.1, 0.6)])}
        geom, source, _ = g.match_value_to_geometry("Acme Corporation", pd)
        assert geom is not None
        assert source == g._SOURCE_FUZZY

    def test_exact_still_beats_normalized(self):
        # A direct exact OCR hit keeps "ocr" provenance, not "ocr-normalized".
        pd = {1: _page([_line("2022-04-04", 0.1, 0.7)])}
        geom, source, _ = g.match_value_to_geometry(
            "2022-04-04", pd, schema_hint={"format": "date"}
        )
        assert source == "ocr"

    def test_unrelated_number_does_not_match(self):
        # A different amount must NOT type-match (precision preserved).
        pd = {1: _page([_line("Total $9,999.99", 0.1, 0.8)])}
        assert (
            g.match_value_to_geometry("1234.00", pd, schema_hint={"type": "number"})
            is None
        )

    def test_typed_list_rows_disambiguate_by_row_order(self):
        # Two date rows in different formats; ocr_only row-order still applies.
        pd = {1: _page([_line("01/02/2022", 0.8, 0.2), _line("03/04/2022", 0.8, 0.5)])}
        assessment = {"rows": [{"d": {"confidence": 0.9}}, {"d": {"confidence": 0.9}}]}
        extraction = {"rows": [{"d": "2022-01-02"}, {"d": "2022-03-04"}]}
        schema = {
            "properties": {
                "rows": {
                    "type": "array",
                    "items": {"properties": {"d": {"format": "date"}}},
                }
            }
        }
        out = g.ground_assessment_geometry(
            assessment, extraction, pd, "ocr_only", schema
        )
        tops = [r["d"]["geometry"][0]["boundingBox"]["top"] for r in out["rows"]]
        assert tops == [pytest.approx(0.2), pytest.approx(0.5)]
        assert all(
            r["d"]["geometry_source"] == g._SOURCE_NORMALIZED for r in out["rows"]
        )


class TestWeakPartialDemotion:
    """A sub-half-coverage substring match is ranked last, not rejected (#1519).

    ``_TIER_PARTIAL`` had no coverage floor, which caused two failures: a fragment
    was accepted as the value's location, and because any candidate
    short-circuits the fuzzy and Levenshtein sweeps, a fragment also suppressed
    the match that was right.

    Rejecting fragments fixes both and costs more than it saves — measured over
    265 fields, 48 of the 62 sub-floor matches point at a value that genuinely is
    on the page across several lines, against 14 coincidences, and no absolute-size
    rule beats break-even. So a fragment is demoted below the whole-string tiers
    instead: it loses to a better match, and still supplies the only box where
    there is none. Measured over 50 sections through the full grounding path, no
    box is lost and 10 move to a better line.
    """

    def test_a_header_fragment_does_not_beat_the_line_it_fragments(self):
        """The headline case. OCR read "via" as "vla", so EXACT misses by one
        character. The page also carries an ``IDENTIFIED`` column header, which is
        a substring of the value at 29% coverage. The box must land on the
        sentence, not the header."""
        pd = {
            1: _page(
                [
                    _line("IDENTIFIED", 0.40, 0.13, width=0.07),
                    _line(
                        "Above identified vla arrest report.", 0.07, 0.37, width=0.23
                    ),
                ]
            )
        }
        geom, _source, _conf = g.match_value_to_geometry(
            "Above identified via arrest report.", pd
        )
        assert geom["boundingBox"]["top"] == 0.37, "matched the header, not the value"
        assert geom["boundingBox"]["width"] == 0.23

    def test_a_single_letter_loses_to_a_whole_string_match(self):
        """``"D."`` normalizes to the single letter ``d``, a substring of most
        English values, and was measured as a live candidate for a 34-character
        sentence. It must not win against a line resembling the whole value."""
        pd = {
            1: _page(
                [
                    _line("D.", 0.62, 0.24, width=0.014),
                    _line(
                        "Above identified vla arrest report.", 0.07, 0.37, width=0.23
                    ),
                ]
            )
        }
        geom, _s, _c = g.match_value_to_geometry(
            "Above identified via arrest report.", pd
        )
        assert geom["boundingBox"]["top"] == 0.37

    def test_a_fragment_is_still_used_when_nothing_better_exists(self):
        """Why fragments are demoted rather than rejected. Measured over 265
        fields, 48 of the 62 sub-floor matches point at a value that really is on
        the page across several lines, against 14 coincidences — so dropping them
        all loses more than it saves.

        The fixture is chosen so that **only** the weak tier can produce this box:
        17.4% coverage puts it under the floor, token overlap of 0.22 is below the
        fuzzy threshold, and the length ratio means the Levenshtein ceiling skips
        it. If sub-floor fragments were rejected there would be no box at all, so
        this test reds under that change rather than passing either way.
        """
        value = (
            "Carbon fibre maincase (gearbox); Carbon plate floor; Kevlar side panels"
        )
        pd = {1: _page([_line("Carbon plate", 0.1, 0.3)])}

        # Assert the mechanism, not just the outcome: the only candidate is the
        # demoted tier.
        nv = g._normalize(value)
        candidates = g._collect_candidates_in_page(nv, g._tokens(nv), pd[1], 1)
        assert [tier for tier, *_ in candidates] == [g._TIER_WEAK_PARTIAL]

        geom, _s, _c = g.match_value_to_geometry(value, pd)
        assert geom is not None
        assert geom["boundingBox"]["top"] == 0.3

    def test_a_fragment_is_ranked_below_every_whole_string_tier(self):
        assert g._TIER_WEAK_PARTIAL > g._TIER_LEVENSHTEIN > g._TIER_FUZZY
        assert g._TIER_WEAK_PARTIAL > g._TIER_PARTIAL

    def test_a_correct_prefix_of_a_two_line_value_still_matches(self):
        """Measured: an address whose first line covers 65% of the value."""
        pd = {1: _page([_line("PO Box 307, Shortland Street", 0.2, 0.44)])}
        geom, source, _ = g.match_value_to_geometry(
            "PO Box 307, Shortland Street, Auckland 1140", pd
        )
        assert source == "ocr"
        assert geom["boundingBox"]["top"] == 0.44

    def test_a_correct_suffix_still_matches(self):
        """Measured: an author line whose email suffix covers 52.6% of the value."""
        pd = {1: _page([_line("menamul@kfupm.edu.sa", 0.3, 0.6)])}
        geom, _source, _ = g.match_value_to_geometry(
            "M. Enamul Hossain, menamul@kfupm.edu.sa", pd
        )
        assert geom["boundingBox"]["top"] == 0.6

    def test_the_floor_decides_the_tier_not_whether_there_is_a_box(self):
        """Both sides of the floor still yield a box when they are the only
        candidate — the floor only decides which tier they compete at. Measured
        against the NORMALIZED value, since that is what matching compares."""
        assert g._PARTIAL_MIN_COVERAGE == 0.5
        value = "abcdefgh"  # 8 chars normalized
        at_floor = {1: _page([_line("abcd", 0.1, 0.2)])}  # 4/8 == 0.5 -> PARTIAL
        below = {1: _page([_line("abc", 0.1, 0.3)])}  # 3/8 < 0.5 -> WEAK_PARTIAL
        assert g.match_value_to_geometry(value, at_floor) is not None
        assert g.match_value_to_geometry(value, below) is not None
        # But a sub-floor fragment never beats a near-whole-string match.
        both = {1: _page([_line("abc", 0.1, 0.3), _line("abcdefgX", 0.5, 0.6)])}
        geom, _s, _c = g.match_value_to_geometry(value, both)
        assert geom["boundingBox"]["top"] == 0.6


class TestLevenshteinCanReach:
    """The O(1) ceiling in front of the Levenshtein DP is exact, not heuristic.

    It exists because the ``_PARTIAL_MIN_COVERAGE`` floor (#1519) stopped
    fragments short-circuiting the sweep, so the DP started running against every
    line on the page for every long model-composed value. Measured over 50 real
    sections, grounding went 4.6s -> 25.4s with 98% of it inside ``fuzz_score``;
    with this guard it is 0.52s and the grounding results are byte-identical.
    """

    def test_it_never_skips_a_pair_that_would_have_matched(self):
        """The property that makes skipping safe: if the guard says a pair cannot
        reach the threshold, the real scorer must agree. Checked over pairs built
        to straddle the bound rather than a hand-picked table."""
        thr = g._LEVENSHTEIN_MATCH_THRESHOLD
        base = "above identified via arrest report"
        pairs = [(base, base[:n]) for n in range(1, len(base) + 1)]
        pairs += [(base, base + "x" * n) for n in range(1, 30)]
        pairs += [
            (base, "identified"),
            (base, "d"),
            (base, "above identified vla arrest report"),
            ("unknown", "un"),
            ("1,234.00", "1234.00"),
            ("", "abc"),
            ("abc", ""),
        ]
        skipped_but_matching = [
            (a, b)
            for a, b in pairs
            if not g._levenshtein_can_reach(a, b, thr)
            and g._levenshtein_sim(a, b) >= thr
        ]
        assert skipped_but_matching == []

    def test_the_known_recovery_case_is_not_skipped(self):
        """The one-character OCR slip #1519 turns on must survive the guard, or
        the fix it enables is silently undone."""
        thr = g._LEVENSHTEIN_MATCH_THRESHOLD
        value, ocr = (
            "above identified via arrest report",
            "above identified vla arrest report",
        )
        assert g._levenshtein_can_reach(value, ocr, thr)
        assert g._levenshtein_sim(value, ocr) >= thr

    def test_a_wildly_different_length_is_skipped(self):
        """The case that was costing the time: a long composed value against the
        short lines of a page."""
        thr = g._LEVENSHTEIN_MATCH_THRESHOLD
        value = "This handwritten document is a laboratory data sheet recording results"
        assert not g._levenshtein_can_reach(value, "UN 173", thr)

    def test_an_unavailable_scorer_does_not_narrow_the_tier(self):
        """If the evaluation module cannot be imported the guard must allow the
        pair through, so the tier degrades to inert (score 0.0) exactly as before
        rather than quietly rejecting candidates."""
        with patch.dict("sys.modules", {"idp_common.evaluation.text_matching": None}):
            assert g._levenshtein_can_reach("abc", "abcdefghijklmnop", 0.8) is True


class TestWeakBoxProvenance:
    """A fragment-based box is tagged ``ocr-weak`` so it is auditable (#1519).

    Without a distinct tag it is recorded as plain ``"ocr"``, identical to a
    verbatim match, and neither a reviewer nor a later measurement can tell how
    much of the value a box rests on. Counting this tag over a corpus is how to
    answer "how many boxes stand on a fragment" from stored artifacts alone.
    """

    def test_a_fragment_box_is_tagged_weak(self):
        value = (
            "Carbon fibre maincase (gearbox); Carbon plate floor; Kevlar side panels"
        )
        pd = {1: _page([_line("Carbon plate", 0.1, 0.3)])}
        _geom, source, _conf = g.match_value_to_geometry(value, pd)
        assert source == g._SOURCE_WEAK == "ocr-weak"

    def test_a_strong_match_keeps_plain_ocr_provenance(self):
        pd = {1: _page([_line("Account: 12345", 0.1, 0.05)])}
        _geom, source, _conf = g.match_value_to_geometry("Account: 12345", pd)
        assert source == "ocr"

    def test_an_at_floor_partial_is_not_tagged_weak(self):
        """Only the sub-floor tier is weak; a half-or-more prefix is an ordinary
        match and must not be labelled as resting on a fragment."""
        pd = {1: _page([_line("PO Box 307, Shortland Street", 0.2, 0.44)])}
        _geom, source, _conf = g.match_value_to_geometry(
            "PO Box 307, Shortland Street, Auckland 1140", pd
        )
        assert source == "ocr"


# A line holding the coincidence ("75" inside an invoice id) placed FIRST in reading
# order and right where the LLM estimated the box, so every tie-break that existed
# before #1565 — reading order, row order, proximity — picks it.
_INVOICE_ID = _line("Invoice No. 08337510", 0.1, 0.1)
_NEAR_INVOICE_ID = {
    "page": 1,
    "boundingBox": {"left": 0.1, "top": 0.1, "width": 0.1, "height": 0.02},
}


class TestNumberInsideALongerNumber:
    """A number found only inside a longer digit run ranks below a whole token (#1565).

    A NUMBER value is searched in several surface forms (``75.0`` as ``"75"``,
    ``"75.00"``, ``"$75"``...), and a short one is contained by coincidence in
    any longer number. Ranked as an ordinary substring hit, it tied with the line
    that prints the value, and the tie-break — not evidence — chose the box.

    It is demoted one place rather than rejected, because a digit run containing
    the value is sometimes the right line: a value whose cents were dropped, or a
    long number with one digit misread. Those keep their box wherever nothing
    printing the value as a whole token exists — see ``TestKeepsTheBoxWhen...``.
    """

    @pytest.mark.parametrize(
        "kwargs",
        [
            {},  # ocr_only scalar: first in reading order
            {"occurrence_index": 0},  # ocr_only list row
            {"preferred_geometry": _NEAR_INVOICE_ID},  # llm_grounded proximity
        ],
        ids=["reading-order", "row-order", "proximity"],
    )
    @pytest.mark.parametrize(
        "value, genuine",
        [
            (75.0, "Rate $75.00 NM"),  # the variant "75" is inside 08337510
            (6.0, "Fee $6.00 each"),  # the primary "6.0" is inside 126.00
        ],
    )
    def test_the_whole_token_wins_over_the_embedded_one(self, value, genuine, kwargs):
        pd = {
            1: _page(
                [
                    _INVOICE_ID,
                    _line("126.00 total", 0.1, 0.2),
                    _line(genuine, 0.1, 0.6),
                ]
            )
        }
        geom, _source, _conf = g.match_value_to_geometry(
            value, pd, schema_hint={"type": "number"}, **kwargs
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.6)

    def test_a_later_row_maps_to_the_later_whole_token(self):
        """Row order counts whole-token occurrences only. Before, the embedded id
        between the two rows took the second slot, so row 1 landed on it."""
        pd = {
            1: _page(
                [
                    _line("Line 1 $75.00", 0.1, 0.1),
                    _line("Invoice No. 08337510", 0.1, 0.3),
                    _line("Line 2 $75.00", 0.1, 0.5),
                ]
            )
        }
        geom, _source, _conf = g.match_value_to_geometry(
            75.0, pd, schema_hint={"type": "number"}, occurrence_index=1
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)

    def test_the_tie_existed_on_the_substring_tier(self):
        """Pins the mechanism: the embedded line is a candidate at its own tier,
        not dropped, and the genuine line is an ordinary substring hit."""
        page = _page([_INVOICE_ID, _line("Rate $75.00 NM", 0.1, 0.6)])
        variants = g._value_variants(75.0, g.HINT_NUMBER)
        candidates = g._collect_candidates_in_page(
            g._normalize(75.0),
            g._tokens(g._normalize(75.0)),
            page,
            1,
            norm_variants=variants,
            raw_value=75.0,
            hint=g.HINT_NUMBER,
        )
        by_top = {round(c[1]["boundingBox"]["top"], 3): c[0] for c in candidates}
        assert by_top == {
            0.1: g._TIER_SUBSTRING_EMBEDDED,
            0.6: g._TIER_SUBSTRING,
        }

    def test_the_tier_sits_between_substring_and_span(self):
        assert g._TIER_SUBSTRING < g._TIER_SUBSTRING_EMBEDDED < g._TIER_SPAN

    @pytest.mark.parametrize(
        "value, coincidence, genuine",
        [
            (75, "Ref 0833751", "Total: 75%"),
            (75, "Ref 0833751", "Weight 75 kg"),
            (75, "Ref 0833751", "Weight 75kg"),
            (75, "Ref 0833751", "Qty 75, 80"),
            (75, "Ref 0833751", "Paid in full at 75."),
            (75, "Ref 0833751", "USD75.00"),
            (-75.0, "Ref 2-75001", "Credit (75.00)"),
            (-75.0, "Ref 2-75001", "Credit -75.00"),
            (1234.5, "Acct 11234.50", "Total $1,234.50"),
            (275.0, "Subtotal 1,275.00", "Discount $275.00"),
            (34, "Balance 272243.34", "Qty 34"),
            # Padded with zeros the substring is embedded, but the whole line is
            # the value numerically, so it is not demoted.
            (75, "Ref 0833751", "075.00"),
            # ... and so is the number around it, inside a longer line.
            (75, "Ref 0833751", "Amount 075.00"),
            (75, "Ref 0833751", "Rate 75.000 per hour"),
            # A sign given only by accounting parentheses.
            (-75.0, "Ref 2-75001", "(075.00)"),
            # A negative value printed unsigned inside a longer line, as the
            # unsigned variant already matches it when it stands alone.
            (-75.0, "Ref 2-75001", "Credit 075.00 CR"),
        ],
    )
    def test_symbols_units_and_separators_are_token_boundaries(
        self, value, coincidence, genuine
    ):
        pd = {1: _page([_line(coincidence, 0.1, 0.1), _line(genuine, 0.1, 0.6)])}
        geom, _source, _conf = g.match_value_to_geometry(
            value, pd, schema_hint={"type": "number"}
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.6)


class TestAZeroPaddedIntegerIsTheValue:
    """``001`` for 1 is a whole token, so the LLM box still chooses between it and
    another whole ``1`` exactly as before, instead of the tier overriding it."""

    def test_proximity_still_decides(self):
        pd = {
            1: _page(
                [_line("Item 001 Widget", 0.1, 0.1), _line("Page 1 of 3", 0.1, 0.6)]
            )
        }
        near_item = {
            "page": 1,
            "boundingBox": {"left": 0.1, "top": 0.1, "width": 0.1, "height": 0.02},
        }
        geom, _source, _conf = g.match_value_to_geometry(
            1, pd, schema_hint={"type": "integer"}, preferred_geometry=near_item
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.1)


class TestARatioIsNotADate:
    """Only a date's slash joins digits. A ratio, score, dose or "page n/m" prints
    numbers that are values in their own right, so they keep competing as whole
    tokens and the LLM box still chooses between them and any other line."""

    @pytest.mark.parametrize(
        "value, ratio, other",
        [
            (120, "BP 120/80 mmHg", "Heart rate 120 bpm"),
            (75, "Score: 75/100", "Page 75"),
            (325, "Hydrocodone 10/325 mg", "Ref 325"),
            (3, "Page 3/12", "Qty 3"),
        ],
    )
    def test_proximity_still_decides(self, value, ratio, other):
        pd = {1: _page([_line(ratio, 0.1, 0.1), _line(other, 0.1, 0.6)])}
        near = {
            "page": 1,
            "boundingBox": {"left": 0.1, "top": 0.1, "width": 0.1, "height": 0.02},
        }
        geom, _source, _conf = g.match_value_to_geometry(
            value, pd, schema_hint={"type": "number"}, preferred_geometry=near
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.1)


class TestEuropeanDecimalCommaIsNotDemoted:
    """A decimal comma ends the integer part, so ``1250`` in ``1250,00`` is whole.

    No surface form of a number renders a decimal comma, so for a European amount
    the integer part is the only form that matches at all. Read as embedded, it
    lost the box to any other line printing that integer — a page number, a
    quantity — even with the LLM's box on the amount."""

    @pytest.mark.parametrize(
        "value, amount, decoy, kwargs",
        [
            (1250.0, "Summe 1250,00 €", "Seite 1250", {"preferred_geometry": True}),
            (75, "Gesamtbetrag 75,00 EUR", "Menge 75 Stk", {}),
            (75, "Gesamtbetrag 75,00 EUR", "Menge 75 Stk", {"occurrence_index": 0}),
            (75, "Gesamtbetrag 75,5 EUR", "Menge 75 Stk", {}),
        ],
    )
    def test_the_amount_keeps_its_box(self, value, amount, decoy, kwargs):
        pd = {1: _page([_line(amount, 0.1, 0.1), _line(decoy, 0.1, 0.6)])}
        if kwargs.get("preferred_geometry"):
            kwargs = {
                "preferred_geometry": {
                    "page": 1,
                    "boundingBox": {
                        "left": 0.1,
                        "top": 0.1,
                        "width": 0.1,
                        "height": 0.02,
                    },
                }
            }
        geom, _source, _conf = g.match_value_to_geometry(
            value, pd, schema_hint={"type": "number"}, **kwargs
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.1)


class TestProvenanceIsUnchangedForAWholeNumber:
    """A value whose own form sits inside the printed one keeps ``"ocr"``.

    ``75.0`` is inside ``75.00``; the number around it is the value, so the primary
    form counts as whole and the hit is not reported as a format-normalized one."""

    @pytest.mark.parametrize(
        "value, text, schema_type",
        [
            (75.0, "Total: $75.00 due", "number"),
            (75, "Total: $75.00 due", "number"),
            ("75", "Total: $75.00 due", "number"),
            (-75, "Refund (75.00) issued", "number"),
            (3, "Worked 3.0 hrs", "integer"),
            (1654.8, "Net 1654.80 USD", "number"),
        ],
    )
    def test_tag(self, value, text, schema_type):
        pd = {1: _page([_line(text, 0.1, 0.4)])}
        _geom, source, _conf = g.match_value_to_geometry(
            value, pd, schema_hint={"type": schema_type}
        )
        assert source == "ocr"


class TestKeepsTheBoxWhenOnlyAnEmbeddedHitExists:
    """Demotion, not rejection: with nothing better, the embedded line still wins.

    These are the shapes a token-boundary *gate* would lose: a value whose
    precision the model dropped, and a long number with a digit misread. The box
    is on the right line in both, and it is the box that lets a reviewer see the
    value is wrong.
    """

    @pytest.mark.parametrize(
        "value, line",
        [
            ("272243", "Wages 272243.34"),  # cents dropped
            ("26667", "Local income tax 26667.02"),  # cents dropped
            ("919133317", "⑆604632435⑆ 9191333178 ⑈3218⑈"),  # MICR
        ],
    )
    def test_the_only_candidate_is_kept(self, value, line):
        pd = {1: _page([_line("Header", 0.1, 0.05), _line(line, 0.1, 0.5)])}
        geom, source, _conf = g.match_value_to_geometry(
            value, pd, schema_hint={"type": "number"}
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert source == "ocr"

    def test_a_date_component_does_not_take_the_box(self):
        """A dropped-decimals value must not find a 'whole' token inside a date.

        Measured on the repository's sample PDFs: with the slash read as a
        boundary, ``17`` for ``$17.49`` landed on ``12/17/2024`` instead."""
        pd = {
            1: _page(
                [_line("Price as of 12/17/2024", 0.1, 0.1), _line("$17.49", 0.6, 0.5)]
            )
        }
        near_price = {
            "page": 1,
            "boundingBox": {"left": 0.6, "top": 0.5, "width": 0.1, "height": 0.02},
        }
        geom, _source, _conf = g.match_value_to_geometry(
            "17", pd, schema_hint={"type": "number"}, preferred_geometry=near_price
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)

    def test_it_still_outranks_a_character_level_near_miss(self):
        """Placed above SPAN, the embedded hit keeps short-circuiting the fuzzy
        sweeps as a substring hit did. Ranked any lower, the near-miss "272248"
        (similarity 0.83) would take the box from the line that holds the value."""
        pd = {1: _page([_line("272248", 0.1, 0.1), _line("Wages 272243.34", 0.1, 0.5)])}
        geom, _source, _conf = g.match_value_to_geometry(
            "272243", pd, schema_hint={"type": "number"}
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)


class TestAStringInsideALongerWordIsDemoted:
    """A string value found only inside a longer word ranks one place below a
    line printing it as a whole word, as a number inside a longer digit run does
    (#1565, #2456). The measurement behind it is in the assessment README."""

    def test_a_whole_word_line_beats_an_earlier_embedded_one(self):
        pd = {
            1: _page(
                [_line("Suite 750", 0.1, 0.1), _line("Suite 75, Floor 2", 0.1, 0.5)]
            )
        }
        geom, source, _conf = g.match_value_to_geometry(
            "Suite 75", pd, schema_hint={"type": "string"}
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert source == "ocr"

    def test_with_nothing_better_a_long_value_keeps_its_embedded_box(self):
        # Five characters is above _SHORT_VALUE_MAX_LEN: OCR that ran two words
        # together still points at the right line, so the box is kept.
        pd = {1: _page([_line("Header", 0.1, 0.05), _line("JohnSmith", 0.1, 0.5)])}
        geom, source, _conf = g.match_value_to_geometry("Smith", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert source == "ocr"


class TestOnlyInsideLongerNumber:
    @pytest.mark.parametrize(
        "variant, text, embedded",
        [
            ("75", "08337510", True),
            ("75", "175", True),  # the joining digit is the first character
            ("17", "12/17/2024", True),  # a date component
            ("12", "exp 12/2024", True),  # month and four-digit year
            ("2024", "2024/12/17", True),
            ("78", "bp 128/78.", False),  # a ratio, not a date
            ("120", "bp 120/80 mmhg", False),
            ("75", "score: 75/100", False),
            ("3", "page 3/12", False),
            ("65", "tire 205/65r15", False),
            ("7", "7/7/7/7/7/7/7", False),  # too long to be a date
            ("75", "75/hr", False),  # a slash before a unit is a boundary
            ("6.0", "126.00 total", True),
            ("75", "75.34", True),  # decimal tail
            ("34", "272243.34", True),  # decimal head
            ("275", "1,275", True),  # thousands comma
            ("75", "1,750", True),
            ("75", "$75", False),
            ("75", "75%", False),
            ("75", "75 kg", False),
            ("75", "75kg", False),
            ("75", "(75)", False),
            ("75", "-75", False),
            ("75", "75.", False),  # sentence-final full stop
            ("75", "75, 80", False),  # list comma followed by a space
            ("75", "0751 then 75 again", False),  # one whole occurrence suffices
            ("-75", "2-750", True),  # the sign is the variant's own, only right checked
            ("-75", "2-75 x", False),  # ... so a digit before the sign is not a join
            ("75", "no number here", False),  # absent: not "embedded"
            ("", "08337510", False),  # an empty variant is never embedded
            ("75", "/75 x9", False),  # a leading slash must not wrap to the end
            ("75", "no.75", False),  # a full stop after a letter is no join
            ("1250", "1250,00", False),  # decimal comma
            ("75", "75,5 kg", False),  # decimal comma, one digit
            ("75", "75,000", True),  # thousands group
            ("75", "75,0001", True),  # not a two-digit decimal tail
            ("50", "75,50", True),  # the fraction of a decimal-comma amount
            ("75", "75²", False),  # a superscript is not an ASCII digit
            ("18", "9:18", False),  # a colon is a boundary (measured; see README)
            ("75", "10-75", False),  # a hyphen is a boundary
            # Known cost of the rule: a list written without spaces reads as one
            # number, so its later items are embedded.
            ("20", "10,20,30", True),
        ],
    )
    def test_boundaries(self, variant, text, embedded):
        assert g._only_inside_longer_number(variant, text) is embedded

    @pytest.mark.parametrize(
        "variant, text, value, embedded",
        [
            ("75.00", "amount 075.00", 75.0, False),
            ("75", "rate 75.000 per hour", 75.0, False),
            ("6.0", "126.00 total", 6.0, True),
            ("17", "12/17/2024", 17.0, True),  # a slash join is never re-read
            ("17.5", "3/17.5", 17.5, False),  # a ratio's slash is a boundary
            ("10 10", "110 10 10", 1010.0, False),  # a spaced variant is not skipped
            ("272243", "wages 272243.34", 272243.0, True),
            # A zero-padded integer is the value too: an item or line number.
            ("75", "qty 0075 units", 75.0, False),
            ("1", "item 001 widget", 1.0, False),
            ("75", "075,000", 75.0, True),  # 75,000: the comma is part of it
        ],
    )
    def test_the_number_around_it(self, variant, text, value, embedded):
        assert g._only_inside_longer_number(variant, text, value) is embedded

    def test_a_long_digit_run_is_read_once(self):
        """Every occurrence inside one longer number shares it, so it is read once.

        Read per occurrence, a line of 20,000 zeros took about 37 seconds for the
        value 0 — a quadratic scan in the Lambda's wall-clock budget."""
        with patch.object(g, "_containing_number", wraps=g._containing_number) as spy:
            assert g._only_inside_longer_number("0", "1" + "0" * 5000, 0.0)
        assert spy.call_count == 1


class TestTheDateShapeOfASlash:
    """Pins which slash-joined runs read as dates, input by input.

    Each case is one where a plausible variant of ``_slash_in_date`` decides
    differently, so each assertion records today's outcome rather than an ideal.
    ``fy 2024/25`` reading as a date is an accepted residual: a ratio written in a
    date's shape is treated as one (see the module README)."""

    @pytest.mark.parametrize(
        "variant, text, embedded",
        [
            # Eleven characters: longer than any date, so not one.
            ("12", "123/12/2024", False),
            # A trailing slash makes the whole run something other than a date.
            ("12", "1/12/2024/", False),
            # One slash beside a leading four-digit year is a date shape.
            ("25", "fy 2024/25", True),
            ("12", "2024/12", True),
            # The run is read across every slash on both sides of this one.
            ("3", "3/12/2024", True),
            ("1", "1/1/2024", True),
            ("24", "12/17/24", True),
        ],
    )
    def test_outcome(self, variant, text, embedded):
        assert g._only_inside_longer_number(variant, text) is embedded


class TestSeparatorAtALineBreak:
    """A value written across OCR lines carries a separator the page does not (#1520).

    The document reads ``"510 W. 24th Street, #2"`` then ``"Sioux Falls, SD 57105"``;
    extraction returns the two joined by ``", "``. The span tier joins consecutive
    lines with a single space and demands exact equality, so that one extra comma
    defeated it and the field fell back to a fragment — the real measured box for
    this address was the OCR line ``"1"``.
    """

    def test_an_address_split_at_a_comma_spans_both_lines(self):
        pd = {
            1: _page(
                [
                    _line("510 W. 24th Street, #2", 0.2, 0.30, width=0.3, height=0.02),
                    _line("Sioux Falls, SD 57105", 0.2, 0.33, width=0.3, height=0.02),
                ]
            )
        }
        geom, source, _conf = g.match_value_to_geometry(
            "510 W. 24th Street, #2, Sioux Falls, SD 57105", pd
        )
        assert source == "ocr"
        bb = geom["boundingBox"]
        # The union covers BOTH lines, not just one of them.
        assert bb["top"] == pytest.approx(0.30)
        assert bb["height"] == pytest.approx(0.05)

    def test_the_fragment_box_is_what_this_replaces(self):
        """Without the span, the only candidate is a one-character fragment.

        Keyed on the measured failure rather than on the fix: with the second
        address line absent there is no span to find, so the ladder still falls to
        the fragment and tags it ``ocr-weak``. That the fix did not simply widen
        every match is the property under test.
        """
        pd = {1: _page([_line("1", 0.5, 0.28, width=0.002, height=0.005)])}
        _geom, source, _conf = g.match_value_to_geometry(
            "510 W. 24th Street, #2, Sioux Falls, SD 57105", pd
        )
        assert source == g._SOURCE_WEAK

    def test_a_comma_joined_list_matches_a_comma_free_line(self):
        """The reported shape: the page renders the items without separators."""
        pd = {
            1: _page(
                [
                    _line("Keywords Particulate matter Air pollution", 0.1, 0.70),
                    _line("Cardiovascular Respiratory Public policy", 0.5, 0.76),
                ]
            )
        }
        geom, _source, _conf = g.match_value_to_geometry(
            "Particulate matter, Air pollution, Cardiovascular, "
            "Respiratory, Public policy",
            pd,
        )
        assert geom is not None
        assert geom["boundingBox"]["top"] == pytest.approx(0.76)

    def test_semicolons_are_separators_too(self):
        pd = {1: _page([_line("Chronic pain disc pain cell therapy", 0.1, 0.2)])}
        geom, _source, _conf = g.match_value_to_geometry(
            "Chronic pain; disc pain; cell therapy", pd
        )
        assert geom is not None

    def test_a_slash_survives_normalization(self):
        """``/`` is excluded from the separator set, and that is load-bearing.

        It is the separator ``_value_variants`` builds its ``%m/%d/%Y`` forms from,
        so collapsing it would let a reformatted variant outrank the line carrying
        the value verbatim — measured as five date boxes moving to a different
        rendering of the same date, two of them onto another page. Asserted on
        ``_normalize`` directly because that is where the exclusion lives; what it
        protects is covered by ``TestVerbatimBeatsFormatBridged``.
        """
        assert g._normalize("Request/Approval") == "request/approval"
        assert g._normalize("04/11/2013") == "04/11/2013"
        # The two that ARE collapsed, for contrast.
        assert g._normalize("Yes, No") == "yes no"
        assert g._normalize("disc pain; cell therapy") == "disc pain cell therapy"

    def test_a_pipe_is_not_a_separator_this_collapses(self):
        """``|`` is outside the rule, for a reason of its own.

        It is not a list separator a model inserted at a join — it delimits
        Markdown table cells in OCR text, where collapsing it would merge adjacent
        cells into one string. Stated separately so the two exclusions are not read
        as one reason.
        """
        assert g._normalize("Total | 1234") == "total | 1234"

    def test_a_separator_inside_a_token_survives(self):
        """Only a separator followed by whitespace is a join the model inserted.

        One *inside* a token is digit grouping or OCR noise. Collapsing those costs
        60 boxes on a deliberately-garbled OCR corpus, and the mechanism is that
        substituting a space **adds a character that was never there**:
        ``_levenshtein_sim`` compares punctuation-stripped strings, so a comma is
        already invisible to it while a space is not.
        """
        assert g._normalize("2,6,6914") == "2,6,6914"
        assert g._normalize("1,234.00") == "1,234.00"

    def test_a_garbled_amount_still_matches_by_character_similarity(self):
        """``"2,6,6914"`` is a mangled ``"2,669.14"`` and the box was correct.

        The end-to-end form of the test above: the Levenshtein tier reaches this
        value, and a separator rule that touched the token would take the tier out
        rather than merely change what it ranks.
        """
        pd = {1: _page([_line("2,6,6914", 0.40, 0.36, width=0.03, height=0.013)])}
        geom, source, _conf = g.match_value_to_geometry(2669.14, pd)
        assert geom is not None
        # The Levenshtein rung specifically — asserting only that a box came back
        # would pass on a substring hit and so could not tell the named path from
        # any other.
        assert source == g._SOURCE_FUZZY == "ocr-fuzzy"


class TestVerbatimBeatsFormatBridged:
    """A line carrying the value as extracted outranks a reformatted rendering.

    Grounding answers "where did this value come from", so the line holding the
    value verbatim is better evidence than a different rendering of the same logical
    value elsewhere on the page. Both halves are measured regressions that the
    separator change would otherwise have introduced (#1520).
    """

    def test_a_variant_exact_beats_a_primary_substring_at_a_worse_tier(self):
        """⚠️ The preference is same-tier only, and this is why.

        "Verbatim" is meaningful for a string and arbitrary for a number:
        ``str(6.0)`` is ``"6.0"``, which is a substring of ``"126.00"``. Preferring a
        primary hit across tiers would therefore rank a SUBSTRING inside an unrelated
        amount above a variant that matched the right amount EXACTly, and the box
        would land on the wrong figure. A number's realistic renderings are its
        variants, not whichever form ``str`` happens to produce.

        What this pins is the **combination**, measured rather than assumed: the
        wrong box needs a cross-tier preference *and* an exact-index fast path that
        falls through when only a variant hit, since otherwise the primary substring
        candidate is never collected. Re-introducing either alone leaves this green;
        re-introducing both turns it red.
        """
        pd = {
            1: _page(
                [
                    _line("$126.00", 0.20, 0.10),
                    _line("$6.00", 0.20, 0.30),
                ]
            )
        }
        geom, _source, _conf = g.match_value_to_geometry(6.0, pd)
        # The $6.00 line, not the $126.00 line that merely contains "6.0".
        assert geom["boundingBox"]["top"] == pytest.approx(0.30)

    def test_a_verbatim_exact_on_a_later_page_beats_a_variant_on_an_earlier_one(self):
        """The tie-break is positional, so page order would otherwise decide it.

        The separator collapse is what creates this tie: page 1's ``Apr 15, 2011``
        variant now normalizes equal to its OCR line, so both pages produce
        EXACT-tier hits and reading order reaches page 1 first. Without the collapse
        the variant's comma survives normalization, so page 2's verbatim hit is the
        only candidate and there is nothing to disambiguate.
        """
        pd = {
            1: _page([_line("APR 15 2011", 0.79, 0.13)]),
            2: _page([_line("4-15-11", 0.75, 0.18)]),
        }
        geom, source, _conf = g.match_value_to_geometry("4-15-11", pd)
        assert source == "ocr"
        assert geom["page"] == 2

    def test_a_variant_still_wins_when_the_value_is_not_on_the_page_verbatim(self):
        """The preference must not disable format bridging, only rank below it."""
        pd = {1: _page([_line("April 11, 2013", 0.3, 0.2)])}
        geom, source, _conf = g.match_value_to_geometry("2013-04-11", pd)
        assert geom is not None
        assert source == g._SOURCE_NORMALIZED

    def test_a_fragment_does_not_beat_a_variant_that_matched_in_full(self):
        """The preference is bounded to whole-string tiers.

        A ``_TIER_WEAK_PARTIAL`` fragment of the value is weaker evidence than a
        variant that matched the whole of it, which is the ordering #1519
        established; extending the verbatim preference below SPAN would invert it.
        """
        pd = {
            1: _page(
                [
                    _line("April 11, 2013", 0.3, 0.2),
                    _line("4", 0.9, 0.9, width=0.002),
                ]
            )
        }
        _geom, source, _conf = g.match_value_to_geometry("2013-04-11", pd)
        assert source == g._SOURCE_NORMALIZED


class TestRowOrderWithVariantOnlyMatches:
    """Repeated list values that ground only through a format variant (#1520).

    This is the shape ``geometry.mode: ocr_only`` plus ``occurrence_index`` exists
    for — an Amount column the model emitted as ``1234.00`` against OCR
    ``$1,234.00``, the same value on several rows — and it is the shape a duplicate
    candidate corrupts invisibly: the row-order path indexes into the sorted list,
    so one duplicate per line shifts every row's box down by one and clamps the
    last rows onto the final entry. The box is on the right text and the wrong row,
    which no assertion about the source or the tier would catch.

    The invariant that keeps it correct is that the exact-index fast path either
    short-circuits or leaves ``candidates`` empty for the full scan, so a line is
    never collected twice. These tests hold that from the outside.
    """

    def test_each_row_gets_its_own_line_when_only_a_variant_matches(self):
        pd = {
            1: _page(
                [
                    _line("$1,234.00", 0.2, 0.10),
                    _line("$1,234.00", 0.2, 0.15),
                    _line("$1,234.00", 0.2, 0.20),
                ]
            )
        }
        tops = []
        for occ in range(3):
            geom, source, _conf = g.match_value_to_geometry(
                1234.00, pd, None, occ, {"type": "number"}
            )
            assert source == g._SOURCE_NORMALIZED, "should ground via a variant"
            tops.append(round(geom["boundingBox"]["top"], 2))
        assert tops == [0.10, 0.15, 0.20]

    def test_iso_dates_against_slash_rendered_lines_map_row_for_row(self):
        pd = {
            1: _page(
                [
                    _line("06/30/2014", 0.2, 0.10),
                    _line("06/30/2014", 0.2, 0.15),
                ]
            )
        }
        tops = [
            round(
                g.match_value_to_geometry(
                    "2014-06-30", pd, None, occ, {"type": "string", "format": "date"}
                )[0]["boundingBox"]["top"],
                2,
            )
            for occ in range(2)
        ]
        assert tops == [0.10, 0.15]

    def test_a_verbatim_repeated_value_still_maps_row_for_row(self):
        """The fast-path side of the same invariant."""
        pd = {1: _page([_line("ACME", 0.2, 0.10), _line("ACME", 0.2, 0.15)])}
        tops = [
            round(
                g.match_value_to_geometry("ACME", pd, None, occ)[0]["boundingBox"][
                    "top"
                ],
                2,
            )
            for occ in range(2)
        ]
        assert tops == [0.10, 0.15]


class TestTheVerbatimPreferenceComposesWithTheNumericDemotion:
    """The preference and the embedded-number demotion decide different things.

    The demotion settles whether a coincidental numeric hit is a candidate at all —
    ``"75"`` inside the id ``"08337510"`` ranks below a whole numeric token. The
    preference then settles a tie between a verbatim hit and a format-bridged one at
    the same tier. Neither subsumes the other, and the combination is what puts the
    box on the amount rather than on the id (#1565 for the demotion, #1520 here).

    These tests are the join: they assert the outcome is independent of reading
    order, which is what distinguishes evidence from position.
    """

    def test_the_amount_wins_over_an_invoice_id_in_either_order(self):
        for first, second in (("08337510", "$75.00 NM"), ("$75.00 NM", "08337510")):
            pd = {1: _page([_line(first, 0.1, 0.10), _line(second, 0.1, 0.20)])}
            geom, _source, _conf = g.match_value_to_geometry(
                75.0, pd, None, None, {"type": "number"}
            )
            expected = 0.10 if first == "$75.00 NM" else 0.20
            assert geom["boundingBox"]["top"] == pytest.approx(expected)

    def test_the_amount_wins_over_a_larger_amount_in_either_order(self):
        for first, second in (
            ("126.00 total", "Fee $6 each"),
            ("Fee $6 each", "126.00 total"),
        ):
            pd = {1: _page([_line(first, 0.1, 0.10), _line(second, 0.1, 0.20)])}
            geom, _source, _conf = g.match_value_to_geometry(
                6.0, pd, None, None, {"type": "number"}
            )
            expected = 0.10 if first == "Fee $6 each" else 0.20
            assert geom["boundingBox"]["top"] == pytest.approx(expected)

    def test_a_truncated_account_number_keeps_its_box(self):
        """Demotion rather than rejection is why this still grounds.

        The model transcribed this nine of ten digits. The box is on the right field
        and the highlight is what lets a reviewer catch the error, so the hit is
        ranked low rather than discarded.
        """
        pd = {
            1: _page(
                [_line("\u2446604632435\u2446 9191333178 \u24483218\u2448", 0.1, 0.10)]
            )
        }
        geom, _source, _conf = g.match_value_to_geometry(
            919133317, pd, None, None, {"type": "number"}
        )
        assert geom is not None

    def test_a_value_whose_cents_the_model_dropped_keeps_its_box(self):
        pd = {1: _page([_line("272243.34", 0.1, 0.10)])}
        geom, _source, _conf = g.match_value_to_geometry(
            272243, pd, None, None, {"type": "number"}
        )
        assert geom is not None

    def test_a_date_still_prefers_its_own_line_across_pages(self):
        """What the preference itself is for, unchanged by the demotion."""
        pd = {
            1: _page([_line("APR 15 2011", 0.79, 0.13)]),
            2: _page([_line("4-15-11", 0.75, 0.18)]),
        }
        geom, source, _conf = g.match_value_to_geometry("4-15-11", pd)
        assert source == "ocr"
        assert geom["page"] == 2


class TestRowOrderSurvivesMixedRendering:
    """⚠️ The verbatim preference must never run while a row mapping is in play.

    With ``occurrence_index`` set, row *i* is the *i*-th candidate in reading order,
    so position in that list **is** the row correspondence. Filtering by provenance
    destroys it: a column where one occurrence is rendered verbatim and the others
    only match through a variant narrows to the single verbatim candidate, the
    ``len(best) == 1`` return fires, and every row is handed the same box.

    The all-verbatim and all-variant cases both pass either way, which is why this
    needs its own fixture — and why the failure is invisible to a measurement that
    reads moved boxes one at a time: three rows pointing at the same plausible line
    each look right in isolation.
    """

    MIXED = [("06/30/14", 0.10), ("06/30/2014", 0.20), ("06/30/2014", 0.30)]

    def _tops(self, lines, value, rows, hint=None):
        pd = {1: _page([_line(t, 0.1, top) for t, top in lines])}
        return [
            round(
                g.match_value_to_geometry(value, pd, None, i, hint)[0]["boundingBox"][
                    "top"
                ],
                2,
            )
            for i in range(rows)
        ]

    def test_one_verbatim_and_two_variant_rows_get_three_distinct_boxes(self):
        tops = self._tops(
            self.MIXED, "06/30/14", 3, {"type": "string", "format": "date"}
        )
        assert tops == [0.10, 0.20, 0.30], (
            "each row must map to its own occurrence in reading order"
        )
        assert len(set(tops)) == 3

    def test_two_verbatim_and_one_variant_row_also_map_one_to_one(self):
        lines = [("06/30/14", 0.10), ("06/30/14", 0.20), ("06/30/2014", 0.30)]
        tops = self._tops(lines, "06/30/14", 3, {"type": "string", "format": "date"})
        assert tops == [0.10, 0.20, 0.30]

    def test_a_scalar_still_gets_the_preference(self):
        """The preference exists for the no-index case and must survive there."""
        pd = {
            1: _page([_line("APR 15 2011", 0.79, 0.13)]),
            2: _page([_line("4-15-11", 0.75, 0.18)]),
        }
        geom, source, _conf = g.match_value_to_geometry("4-15-11", pd)
        assert source == "ocr"
        assert geom["page"] == 2


class TestTheSpatialSignalOutranksTheVerbatimPreference:
    """Under ``llm_grounded`` the model's own box is the disambiguator.

    ``preferred_geometry`` is why that mode exists: the model says roughly where the
    value is, and the nearest candidate wins. Filtering by provenance first could
    discard a separator-bridged candidate sitting exactly where the model pointed,
    in favour of a verbatim one elsewhere on the page — the opposite of what the
    spatial signal is for. The preference therefore runs only when neither
    disambiguator is present.
    """

    def test_the_candidate_nearest_the_model_box_wins_over_a_verbatim_one(self):
        pd = {
            1: _page(
                [
                    _line("Apr 15, 2011", 0.20, 0.80),
                    _line("4-15-11", 0.20, 0.10),
                ]
            )
        }
        # The model put the value near the BOTTOM of the page, where the variant is.
        preferred = {
            "boundingBox": {"left": 0.20, "top": 0.80, "width": 0.1, "height": 0.02},
            "page": 1,
        }
        geom, source, _conf = g.match_value_to_geometry("4-15-11", pd, preferred)
        assert geom["boundingBox"]["top"] == pytest.approx(0.80), (
            "the spatial signal must decide, not provenance"
        )
        assert source == g._SOURCE_NORMALIZED

    def test_without_a_model_box_the_verbatim_line_wins(self):
        """ocr_only: no spatial signal, so the preference applies as designed."""
        pd = {
            1: _page(
                [
                    _line("Apr 15, 2011", 0.20, 0.80),
                    _line("4-15-11", 0.20, 0.10),
                ]
            )
        }
        geom, source, _conf = g.match_value_to_geometry("4-15-11", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.10)
        assert source == "ocr"


def _word(text, left, top=0.30, width=0.05, height=0.02):
    return {
        "text": text,
        "confidence": 99.0,
        "geometry": {
            "boundingBox": {"left": left, "top": top, "width": width, "height": height}
        },
    }


def _worded_line(words, top=0.30):
    """A LINE whose text is its words in the given (engine) order, with WORD boxes."""
    left = min(w["geometry"]["boundingBox"]["left"] for w in words)
    right = max(
        w["geometry"]["boundingBox"]["left"] + w["geometry"]["boundingBox"]["width"]
        for w in words
    )
    line = _line(" ".join(w["text"] for w in words), left, top, width=right - left)
    line["words"] = words
    return line


class TestWordSpanNarrowing:
    """A value inside a longer line is boxed to its own words, not the line."""

    def test_value_after_a_label_gets_only_its_words(self):
        line = _worded_line(
            [
                _word("Issue", 0.10),
                _word("Date", 0.16),
                _word("14.05.2024", 0.30, width=0.12),
            ]
        )
        geom, source, _ = g.match_value_to_geometry("14.05.2024", {1: _page([line])})
        assert source == "ocr"
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.30, "top": 0.30, "width": 0.12, "height": 0.02}
        )
        # The internal order box never leaks into the public geometry.
        assert set(geom) == {"boundingBox", "page"}

    def test_multi_word_value_unions_its_words(self):
        line = _worded_line(
            [
                _word("To:", 0.10),
                _word("Omar", 0.16),
                _word("Faisal", 0.22),
                _word("Haddad", 0.28),
            ]
        )
        geom, _, _ = g.match_value_to_geometry("Omar Faisal Haddad", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.16, "top": 0.30, "width": 0.17, "height": 0.02}
        )

    def test_arabic_value_after_an_arabic_label_gets_only_its_words(self):
        # Words listed in the line's text order (here reading order), boxes RTL.
        line = _worded_line(
            [_word("الاسم", 0.30), _word("سارة", 0.20), _word("أحمد", 0.10)]
        )
        geom, _, _ = g.match_value_to_geometry("سارة أحمد", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.10, "top": 0.30, "width": 0.15, "height": 0.02}
        )

    def test_value_not_in_word_order_keeps_the_line_box(self):
        # The value matches the line text, but the words spell it in another order
        # (text and word lists disagree): narrowing is not certain, so no change.
        line = _line("Sara Ahmed Abdullah", 0.10, 0.30, width=0.3)
        line["words"] = [
            _word("Abdullah", 0.30),
            _word("Ahmed", 0.20),
            _word("Sara", 0.10),
        ]
        geom, _, _ = g.match_value_to_geometry("Sara Ahmed", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))

    def test_mixed_row_value_in_latin_words_beside_arabic(self):
        line = _worded_line(
            [
                _word("Serial", 0.10),
                _word("No.", 0.16),
                _word("UTA", 0.22),
                _word("7712", 0.28),
                _word("0045", 0.34),
            ]
        )
        geom, _, _ = g.match_value_to_geometry("UTA 7712 0045", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.22, "top": 0.30, "width": 0.17, "height": 0.02}
        )

    def test_word_without_a_box_outside_the_value_is_fine(self):
        line = _worded_line(
            [
                _word("Issue", 0.10),
                _word("Date", 0.16),
                _word("14.05.2024", 0.30, width=0.12),
            ]
        )
        line["words"][0] = {"text": "Issue"}  # no geometry
        geom, _, _ = g.match_value_to_geometry("14.05.2024", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.30, "top": 0.30, "width": 0.12, "height": 0.02}
        )

    def test_value_covering_a_word_without_a_box_keeps_the_line_box(self):
        line = _worded_line(
            [_word("To:", 0.10), _word("Omar", 0.16), _word("Haddad", 0.22)]
        )
        line["words"][1] = {"text": "Omar"}  # no geometry
        geom, _, _ = g.match_value_to_geometry("Omar Haddad", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))

    def test_punctuation_inside_the_value_matches_like_the_line(self):
        # "Mr." keeps its period inside the value, as it does in the line text.
        line = _worded_line(
            [
                _word("To:", 0.10),
                _word("Mr.", 0.15),
                _word("Omar", 0.20),
                _word("Haddad", 0.26),
            ]
        )
        geom, _, _ = g.match_value_to_geometry("Mr. Omar Haddad", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.15, "top": 0.30, "width": 0.16, "height": 0.02}
        )

    def test_separator_collapsed_like_the_line(self):
        # The line normalizes "Haddad, Omar" to "haddad omar"; the words must too.
        line = _worded_line(
            [_word("Name", 0.10), _word("Haddad,", 0.20), _word("Omar", 0.28)]
        )
        geom, _, _ = g.match_value_to_geometry("Haddad Omar", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.20, "top": 0.30, "width": 0.13, "height": 0.02}
        )

    def test_value_repeated_within_the_line_keeps_the_line_box(self):
        line = _worded_line(
            [_word("A", 0.10), _word("12", 0.16), _word("B", 0.22), _word("12", 0.28)]
        )
        geom, _, _ = g.match_value_to_geometry("12", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))

    def test_line_without_word_boxes_keeps_the_line_box(self):
        line = _line("Issue Date 14.05.2024", 0.10, 0.30, width=0.32)
        line["words"] = [{"text": "Issue"}, {"text": "Date"}, {"text": "14.05.2024"}]
        geom, _, _ = g.match_value_to_geometry("14.05.2024", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))

    def test_exact_line_match_is_not_narrowed(self):
        line = _worded_line([_word("Sara", 0.10), _word("Ahmed", 0.16)])
        geom, _, _ = g.match_value_to_geometry("Sara Ahmed", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))

    def test_reformatted_value_narrows_to_the_printed_form(self):
        # A date extracted as ISO is found through its dd/mm/yyyy variant, and the
        # box is narrowed to the word printing that variant.
        line = _worded_line(
            [
                _word("Date", 0.10),
                _word("04/04/2022", 0.20, width=0.12),
                _word("ok", 0.40),
            ]
        )
        geom, source, _ = g.match_value_to_geometry("2022-04-04", {1: _page([line])})
        assert source == "ocr-normalized"
        assert geom["boundingBox"]["left"] == pytest.approx(0.20)
        assert geom["boundingBox"]["width"] == pytest.approx(0.12)

    def test_textract_blocks_through_build_page_data(self):
        # Contract with the real page-data builder: Textract LINE/WORD blocks become
        # line["words"] with geometry, and grounding narrows on them.
        from idp_common.ocr.service import OcrService

        def bb(left, width):
            return {
                "BoundingBox": {
                    "Left": left,
                    "Top": 0.3,
                    "Width": width,
                    "Height": 0.02,
                }
            }

        words = [
            ("Licence", 0.10, 0.08),
            ("No.", 0.19, 0.04),
            ("DL-2024-0048213", 0.30, 0.15),
        ]
        blocks = [
            {
                "BlockType": "LINE",
                "Id": "L1",
                "Text": "Licence No. DL-2024-0048213",
                "Confidence": 99.5,
                "Geometry": bb(0.10, 0.35),
                "Relationships": [{"Type": "CHILD", "Ids": ["W1", "W2", "W3"]}],
            }
        ] + [
            {
                "BlockType": "WORD",
                "Id": f"W{i}",
                "Text": t,
                "Confidence": 99.0,
                "Geometry": bb(left, width),
            }
            for i, (t, left, width) in enumerate(words, 1)
        ]
        svc = OcrService.__new__(OcrService)
        page_data = svc._build_page_data(
            {"Blocks": blocks}, "Licence No. DL-2024-0048213", "textract"
        )
        geom, _, _ = g.match_value_to_geometry("DL-2024-0048213", {1: page_data})
        assert geom["boundingBox"]["left"] == pytest.approx(0.30)
        assert geom["boundingBox"]["width"] == pytest.approx(0.15)


class TestNarrowedBoxesFeedTheTieBreaks:
    """Narrowing happens while each candidate is built, so the spatial and the
    row-order tie-breaks compare the narrowed boxes, not the line boxes."""

    def test_llm_grounded_picks_the_line_whose_value_words_are_nearest(self):
        # Line A is long and prints the value at its far right; line B is short.
        # The model box sits on A's value. Compared by line boxes B's centre is
        # nearer and would win; compared by the value's own words A wins.
        line_a = _worded_line(
            [
                _word("Amount", 0.10, top=0.30),
                _word("due", 0.20, top=0.30),
                _word("100.00", 0.80, top=0.30, width=0.10),
            ],
            top=0.30,
        )
        line_b = _worded_line(
            [_word("Paid", 0.60, top=0.34), _word("100.00", 0.66, top=0.34)],
            top=0.34,
        )
        preferred = {
            "boundingBox": {"left": 0.80, "top": 0.30, "width": 0.10, "height": 0.02},
            "page": 1,
        }
        geom, _, _ = g.match_value_to_geometry(
            "100.00", {1: _page([line_a, line_b])}, preferred
        )
        assert geom["boundingBox"] == pytest.approx(
            {"left": 0.80, "top": 0.30, "width": 0.10, "height": 0.02}
        )
        assert set(geom) == {"boundingBox", "page"}

    def test_ocr_only_rows_keep_their_row_order(self):
        # The same amount on three rows; row i must still map to occurrence i now
        # that each candidate's top comes from the value's word, not its line.
        rows = [
            _worded_line(
                [
                    _word(f"Item {i}", 0.10, top=top),
                    _word("12.00", 0.70, top=top + 0.003),
                ],
                top=top,
            )
            for i, top in enumerate((0.20, 0.30, 0.40), 1)
        ]
        pd = {1: _page(rows)}
        for index, top in enumerate((0.203, 0.303, 0.403)):
            geom, _, _ = g.match_value_to_geometry("12.00", pd, occurrence_index=index)
            assert geom["boundingBox"]["left"] == pytest.approx(0.70)
            assert geom["boundingBox"]["top"] == pytest.approx(top), index

    def test_two_columns_on_one_row_keep_their_left_to_right_order(self):
        # A unit-price and a total column print the same amount as two OCR lines
        # on one visual row. The total's value word happens to sit a fraction
        # higher than the unit price's. Row mapping must still follow the lines
        # (unit price first), not the sub-line position of the value words.
        unit = _worded_line(
            [_word("Unit", 0.10, top=0.30), _word("12.00", 0.30, top=0.303)],
            top=0.30,
        )
        total = _worded_line(
            [_word("Total", 0.60, top=0.30), _word("12.00", 0.70, top=0.300)],
            top=0.30,
        )
        pd = {1: _page([unit, total])}
        first, _, _ = g.match_value_to_geometry("12.00", pd, occurrence_index=0)
        second, _, _ = g.match_value_to_geometry("12.00", pd, occurrence_index=1)
        assert first["boundingBox"]["left"] == pytest.approx(0.30)
        assert second["boundingBox"]["left"] == pytest.approx(0.70)
        # The returned geometry carries only the public keys.
        assert set(first) == {"boundingBox", "page"}
        assert set(second) == {"boundingBox", "page"}


class TestWordSpanNormalizationMatchesTheLine:
    """``_word_span_box`` re-applies ``_normalize``'s rules character by character.

    If the two ever diverged, ``joined.find`` would miss and the line box would be
    kept (benign), but silently. This pins them together: the joined words,
    normalized per character, equal ``_normalize`` of the joined text, apart from
    the leading/trailing punctuation strip, which a substring search does not need.
    """

    @pytest.mark.parametrize(
        "texts",
        [
            ["Issue", "Date", "14.05.2024"],
            ["To:", "Mr.", "Omar", "Haddad"],
            ["Name", "Haddad,", "Omar"],
            ["A;", "B", "C,,", "D"],
            ["STRASSE", "Groß"],
            # A separator NOT followed by whitespace is digit grouping and is kept.
            ["Total", "$1,234.00", "USD"],
            # A separator run at the very end of the text (nothing after it).
            ["A", "B,"],
        ],
    )
    def test_the_per_character_rules_match_normalize(self, texts):
        joined, owners = g._normalized_words(texts)
        assert len(owners) == len(joined)
        assert g._normalize(joined) == g._normalize(" ".join(texts))
        assert joined.strip(" \t\n\r.,;:!?\"'()[]{}<>|$%*#-_=") == g._normalize(
            " ".join(texts)
        )


class TestWordSpanEdges:
    def test_an_amount_with_digit_grouping_narrows_to_its_word(self):
        line = _worded_line(
            [
                _word("Total", 0.10),
                _word("$1,234.00", 0.30, width=0.12),
                _word("USD", 0.50),
            ]
        )
        geom, _, _ = g.match_value_to_geometry("$1,234.00", {1: _page([line])})
        assert geom["boundingBox"]["left"] == pytest.approx(0.30)
        assert geom["boundingBox"]["width"] == pytest.approx(0.12)

    def test_a_number_inside_a_longer_number_narrows_to_that_word(self):
        # _TIER_SUBSTRING_EMBEDDED: "75" is found only inside "08337510". The box
        # is the word holding the longer number - deliberately not the bare value,
        # and still tighter than the whole line.
        line = _worded_line(
            [
                _word("Invoice", 0.10),
                _word("08337510", 0.30, width=0.12),
                _word("due", 0.50),
            ]
        )
        geom, _, _ = g.match_value_to_geometry(
            75, {1: _page([line])}, schema_hint={"type": "number"}
        )
        assert geom["boundingBox"]["left"] == pytest.approx(0.30)
        assert geom["boundingBox"]["width"] == pytest.approx(0.12)

    def test_the_normalized_words_are_computed_once_per_line(self):
        rows = [
            _worded_line(
                [_word(f"Item {i}", 0.10, top=top), _word("USD", 0.70, top=top)],
                top=top,
            )
            for i, top in enumerate((0.20, 0.30, 0.40))
        ]
        pd = {1: _page(rows)}
        with patch.object(g, "_normalized_words", wraps=g._normalized_words) as spy:
            for index in range(3):
                g.match_value_to_geometry("USD", pd, occurrence_index=index)
            g.match_value_to_geometry("USD", pd, occurrence_index=0)
        assert spy.call_count == 3  # once per line, not once per value x line

    def test_a_line_whose_words_have_no_box_skips_the_normalization(self):
        # A blocks-based backend whose WORD children carry no Geometry.
        line = _line("Issue Date 14.05.2024", 0.10, 0.30, width=0.32)
        line["words"] = [{"text": "Issue"}, {"text": "Date"}, {"text": "14.05.2024"}]
        with patch.object(g, "_normalized_words") as spy:
            geom, _, _ = g.match_value_to_geometry("14.05.2024", {1: _page([line])})
        spy.assert_not_called()
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))


def _textract_page(rows):
    """pageData built by the real builder from Textract LINE/WORD blocks.

    ``rows`` is ``[(top, [(word, left, width), ...]), ...]``; each row becomes one
    LINE whose text is its words joined by spaces, with a WORD child per word.
    """
    from idp_common.ocr.service import OcrService

    def geometry(left, top, width):
        return {
            "BoundingBox": {"Left": left, "Top": top, "Width": width, "Height": 0.02}
        }

    blocks = []
    for li, (top, words) in enumerate(rows):
        ids = []
        for wi, (text, left, width) in enumerate(words):
            ids.append(f"W{li}-{wi}")
            blocks.append(
                {
                    "BlockType": "WORD",
                    "Id": ids[-1],
                    "Text": text,
                    "Confidence": 99.0,
                    "Geometry": geometry(left, top, width),
                }
            )
        left = words[0][1]
        right = words[-1][1] + words[-1][2]
        blocks.append(
            {
                "BlockType": "LINE",
                "Id": f"L{li}",
                "Text": " ".join(text for text, _, _ in words),
                "Confidence": 98.0,
                "Geometry": geometry(left, top, right - left),
                "Relationships": [{"Type": "CHILD", "Ids": ids}],
            }
        )
    svc = OcrService.__new__(OcrService)
    return svc._build_page_data({"Blocks": blocks}, "", "textract")


def _box(geom):
    bb = geom["boundingBox"]
    return (geom["page"], bb["left"], bb["top"])


class TestShortValuesMatchOnWordBoundaries:
    """A value of at most ``_SHORT_VALUE_MAX_LEN`` characters counts as found in a
    line only as a whole word (#2456). Inside a longer word ("PA" in "Patient",
    "M" in "Medical") it is no evidence of where the value is, so such a line is
    not a candidate, and the field takes the no-match path rather than receiving
    a box that reads as a verbatim OCR match."""

    def _state_pages(self):
        return {
            1: _textract_page(
                [(0.10, [("Patient", 0.10, 0.10), ("Information", 0.22, 0.15)])]
            ),
            2: _textract_page(
                [
                    (
                        0.47,
                        [
                            ("Philadelphia,", 0.50, 0.15),
                            ("PA", 0.66, 0.03),
                            ("19104", 0.70, 0.06),
                        ],
                    )
                ]
            ),
        }

    def test_a_state_code_grounds_to_the_word_not_the_earlier_page(self):
        geom, source, _ = g.match_value_to_geometry("PA", self._state_pages())
        assert _box(geom) == (2, pytest.approx(0.66), pytest.approx(0.47))
        assert geom["boundingBox"]["width"] == pytest.approx(0.03)
        assert source == "ocr"

    @pytest.mark.parametrize("value", ["pa", "Pa", "PA.", "(PA)", " PA "])
    def test_case_and_surrounding_punctuation_of_the_value(self, value):
        geom, _, _ = g.match_value_to_geometry(value, self._state_pages())
        assert _box(geom)[0] == 2

    @pytest.mark.parametrize(
        "printed",
        ["PA.", "(PA)", "PA,", "PA-19104", "PA/NJ", "PA's", "pa"],
    )
    def test_punctuation_around_the_printed_word_is_a_boundary(self, printed):
        pd = {
            1: _textract_page([(0.10, [("Patient", 0.10, 0.10)])]),
            2: _textract_page(
                [(0.40, [("State:", 0.10, 0.08), (printed, 0.20, 0.08)])]
            ),
        }
        geom, _, _ = g.match_value_to_geometry("PA", pd)
        assert _box(geom) == (2, pytest.approx(0.20), pytest.approx(0.40))

    def test_a_single_letter_inside_words_only_gets_no_box(self):
        # "M" occurs in "Medical" and in "Male", never as a word of its own.
        pd = {
            1: _textract_page(
                [
                    (0.10, [("Medical", 0.10, 0.10), ("Record", 0.22, 0.10)]),
                    (0.20, [("Sex:", 0.10, 0.05), ("Male", 0.16, 0.05)]),
                ]
            )
        }
        assert g.match_value_to_geometry("M", pd) is None

    def test_a_single_letter_printed_as_a_word_is_found_below_the_others(self):
        pd = {
            1: _textract_page(
                [
                    (0.10, [("Medical", 0.10, 0.10), ("Record", 0.22, 0.10)]),
                    (0.20, [("Sex:", 0.10, 0.05), ("M", 0.16, 0.02)]),
                ]
            )
        }
        geom, source, _ = g.match_value_to_geometry("M", pd)
        assert _box(geom) == (1, pytest.approx(0.16), pytest.approx(0.20))
        assert source == "ocr"

    @pytest.mark.parametrize(
        "value, printed",
        [
            ("PA", "PA19104"),  # a state code against its ZIP
            ("kg", "10kg"),  # a unit against its quantity
            ("USD", "USD1,250.00"),  # a currency code against its amount
        ],
    )
    def test_a_letter_beside_a_digit_is_a_boundary(self, value, printed):
        pd = {
            1: _textract_page([(0.10, [("Patient", 0.10, 0.1), ("kgs", 0.3, 0.05)])]),
            2: _textract_page([(0.40, [("Ref", 0.10, 0.04), (printed, 0.20, 0.1)])]),
        }
        geom, source, _ = g.match_value_to_geometry(value, pd)
        assert _box(geom) == (2, pytest.approx(0.20), pytest.approx(0.40))
        assert source == "ocr"

    def test_a_unit_column_keeps_row_order(self):
        rows = [(0.2, "10kg"), (0.3, "5kg"), (0.4, "1kg")]
        pd = {
            1: _textract_page(
                [(top, [("Item", 0.1, 0.05), (q, 0.3, 0.05)]) for top, q in rows]
            )
        }
        assessment = {"Lines": [{"Unit": {"confidence": 0.9}} for _ in rows]}
        extraction = {"Lines": [{"Unit": "kg"} for _ in rows]}
        out = g.ground_assessment_geometry(
            assessment, extraction, pd, geometry_mode="ocr_only"
        )
        tops = [r["Unit"]["geometry"][0]["boundingBox"]["top"] for r in out["Lines"]]
        assert tops == [pytest.approx(t) for t, _ in rows]

    @pytest.mark.parametrize(
        "value, printed",
        [("3a", "13a"), ("٣a", "١٣a"), ("３a", "１３a")],
    )
    def test_a_digit_edge_inside_a_longer_digit_run_is_not_whole(self, value, printed):
        # Any script's decimal digits continue a digit run. Each value has a
        # letter so it is a string, not a number the #1565 rule would decide.
        pd = {1: _textract_page([(0.10, [("No.", 0.10, 0.04), (printed, 0.2, 0.05)])])}
        assert (
            g.match_value_to_geometry(value, pd, schema_hint={"type": "string"}) is None
        )

    def test_the_word_is_found_on_a_line_that_also_holds_it_embedded(self):
        # "pa" occurs twice in the joined words, once as a word: the box narrows
        # to that word instead of staying on the whole line.
        pd = {
            1: _textract_page(
                [
                    (
                        0.30,
                        [
                            ("Patient", 0.10, 0.10),
                            ("lives", 0.22, 0.06),
                            ("PA", 0.30, 0.03),
                        ],
                    )
                ]
            )
        }
        geom, _, _ = g.match_value_to_geometry("PA", pd)
        assert geom["boundingBox"]["left"] == pytest.approx(0.30)
        assert geom["boundingBox"]["width"] == pytest.approx(0.03)

    def test_a_value_printed_across_two_lines_still_unions_them(self):
        pd = {
            1: _textract_page(
                [
                    (0.10, [("Apartment", 0.10, 0.10)]),
                    (0.30, [("4", 0.10, 0.02)]),
                    (0.33, [("B", 0.10, 0.02)]),
                ]
            )
        }
        geom, source, _ = g.match_value_to_geometry("4 B", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.30)
        assert geom["boundingBox"]["height"] == pytest.approx(0.05)
        assert source == "ocr"

    def test_a_line_that_is_a_piece_of_a_short_value_cut_mid_word_is_no_match(self):
        # The other direction of the same rule: the line "A" is inside "PA" only
        # as half a word.
        pd = {1: _textract_page([(0.10, [("A", 0.10, 0.02)])])}
        assert g.match_value_to_geometry("PA", pd) is None

    def test_a_line_glued_to_the_rest_of_a_short_value_is_still_a_fragment(self):
        # The line "4" is the digit part of "4B": glued, not cut, so it stays a
        # fragment candidate as it was.
        pd = {1: _textract_page([(0.10, [("4", 0.10, 0.02)])])}
        geom, _, _ = g.match_value_to_geometry("4B", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.10)

    def test_a_line_that_is_a_whole_word_of_a_short_value_is_still_a_fragment(self):
        pd = {1: _textract_page([(0.10, [("A", 0.10, 0.02)])])}
        geom, source, _ = g.match_value_to_geometry("A 1", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.10)
        assert source == "ocr-weak"  # a third of the value: #1519's weak tier

    def test_four_characters_is_short_and_five_is_not(self):
        assert g._SHORT_VALUE_MAX_LEN == 4
        pd = {1: _textract_page([(0.10, [("Johnsons", 0.10, 0.10)])])}
        assert g.match_value_to_geometry("John", pd) is None
        geom, _, _ = g.match_value_to_geometry("Johns", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.10)

    @pytest.mark.parametrize(
        "threshold, expected", [(0.8, 4), (0.75, 3), (0.5, 1), (0.85, 6), (0.9, 9)]
    )
    def test_short_is_derived_from_the_levenshtein_threshold(self, threshold, expected):
        # The longest n for which one differing character, (n - 1) / n, falls
        # below the threshold.
        assert g._short_value_max_len(threshold) == expected

    def test_the_length_is_measured_after_normalization(self):
        # "M." normalizes to "m", which is short.
        pd = {1: _textract_page([(0.10, [("Medical", 0.10, 0.10)])])}
        assert g.match_value_to_geometry("M.", pd) is None

    def test_a_number_keeps_its_own_rule(self):
        # The digit-run rule (#1565) keeps an embedded number's box.
        pd = {
            1: _textract_page(
                [(0.10, [("Invoice", 0.10, 0.08), ("08337510", 0.2, 0.1)])]
            )
        }
        geom, source, _ = g.match_value_to_geometry(
            75, pd, schema_hint={"type": "number"}
        )
        assert geom is not None and source == "ocr"


class TestDatesAndPhonesUseTheSameBoundary:
    """The boundary rule covers every value but a NUMBER, which has its own
    digit-run rule (#1565). Over the date- and phone-shaped values of the same
    sample PDFs it changed no box; it exists for the shape below."""

    def test_a_rendering_inside_a_different_date_loses_to_the_date(self):
        # "4/4/2022", a rendering of the value, occurs inside "14/4/2022" too.
        pd = {
            1: _textract_page([(0.10, [("Due", 0.10, 0.04), ("14/4/2022", 0.2, 0.1)])]),
            2: _textract_page([(0.50, [("Paid", 0.10, 0.04), ("4/4/2022", 0.2, 0.1)])]),
        }
        geom, source, _ = g.match_value_to_geometry(
            "2022-04-04", pd, schema_hint={"type": "string", "format": "date"}
        )
        assert _box(geom) == (2, pytest.approx(0.2), pytest.approx(0.50))
        assert source == "ocr-normalized"

    def test_with_nothing_better_the_embedded_rendering_keeps_its_box(self):
        pd = {
            1: _textract_page([(0.10, [("Due", 0.10, 0.04), ("14/4/2022", 0.2, 0.1)])])
        }
        geom, _, _ = g.match_value_to_geometry(
            "2022-04-04", pd, schema_hint={"type": "string", "format": "date"}
        )
        assert geom is not None


class TestShortValuesUnderEachGeometryMode:
    """What the no-match path means for a short value with no whole-word line."""

    def _pages(self):
        return {
            1: _textract_page(
                [
                    (0.10, [("Medical", 0.10, 0.10), ("Record", 0.22, 0.10)]),
                    (0.20, [("Sex:", 0.10, 0.05), ("Male", 0.16, 0.05)]),
                ]
            )
        }

    def _assessment(self):
        return {
            "Gender": {
                "confidence": 0.9,
                "geometry": [
                    {
                        "boundingBox": {
                            "left": 0.16,
                            "top": 0.20,
                            "width": 0.05,
                            "height": 0.02,
                        },
                        "page": 1,
                    }
                ],
            }
        }

    def test_ocr_only_emits_no_box(self):
        out = g.ground_assessment_geometry(
            self._assessment(), {"Gender": "M"}, self._pages(), geometry_mode="ocr_only"
        )
        assert "geometry" not in out["Gender"]
        assert "geometry_source" not in out["Gender"]

    def test_llm_grounded_keeps_the_model_box(self):
        out = g.ground_assessment_geometry(
            self._assessment(),
            {"Gender": "M"},
            self._pages(),
            geometry_mode="llm_grounded",
        )
        assert out["Gender"]["geometry_source"] == "llm"
        assert out["Gender"]["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.20)


class TestShortValuesInATableColumn:
    """Row order is the i-th candidate in reading order, so an embedded hit in the
    candidate pool shifts every row below it onto the wrong line."""

    def test_each_row_gets_its_own_line(self):
        pd = {
            1: _textract_page(
                [
                    (0.05, [("Member", 0.10, 0.10), ("Form", 0.22, 0.06)]),
                    (0.20, [("Ann", 0.10, 0.05), ("M", 0.40, 0.02)]),
                    (0.30, [("Bea", 0.10, 0.05), ("F", 0.40, 0.02)]),
                    (0.40, [("Cal", 0.10, 0.05), ("M", 0.40, 0.02)]),
                ]
            )
        }
        assessment = {
            "Members": [
                {"Sex": {"confidence": 0.9}},
                {"Sex": {"confidence": 0.9}},
                {"Sex": {"confidence": 0.9}},
            ]
        }
        extraction = {"Members": [{"Sex": "M"}, {"Sex": "F"}, {"Sex": "M"}]}
        out = g.ground_assessment_geometry(
            assessment, extraction, pd, geometry_mode="ocr_only"
        )
        tops = [
            row["Sex"]["geometry"][0]["boundingBox"]["top"] for row in out["Members"]
        ]
        assert tops == [pytest.approx(0.20), pytest.approx(0.30), pytest.approx(0.40)]


class TestWordBoundariesAcrossScripts:
    """The boundary is read only in scripts that separate words with spaces and
    attach no clitics; elsewhere matching is exactly as it was."""

    @pytest.mark.parametrize(
        "value, embedded, whole",
        [
            ("caf", "caf\u00e9", "caf"),  # precomposed letter continues the word
            # Decomposed: the combining accent continues the word it is part of,
            # so "cafe" is not a whole word in "cafe\u0301".
            ("cafe", "cafe\u0301", "cafe"),
            # An enclosing mark (category Me) continues the letter it encloses.
            ("cafe", "cafe\u20dd", "cafe"),
            ("ΑΘ", "ΑΘΗΝΑ", "ΑΘ"),  # Greek
            ("МО", "МОСКВА", "МО"),  # Cyrillic
            ("ss", "straße", "ss"),  # casefolds to "strasse"
        ],
    )
    def test_space_delimited_scripts(self, value, embedded, whole):
        pd = {
            1: _textract_page([(0.10, [(embedded, 0.10, 0.10)])]),
            2: _textract_page([(0.40, [("Code:", 0.10, 0.05), (whole, 0.20, 0.05)])]),
        }
        geom, _, _ = g.match_value_to_geometry(value, pd)
        assert geom["page"] == 2

    @pytest.mark.parametrize(
        "value, line",
        [
            ("北京", "北京市朝阳区"),  # no spaces between words
            ("東京", "東京都"),
            ("الرياض", "والرياض"),  # attached conjunction
            ("서울", "서울에서"),  # attached particle
            ("ไทย", "ประเทศไทย"),
        ],
    )
    def test_other_scripts_keep_substring_matching(self, value, line):
        pd = {1: _textract_page([(0.10, [(line, 0.10, 0.10)])])}
        geom, source, _ = g.match_value_to_geometry(value, pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.10)
        assert source == "ocr"

    def test_a_latin_value_beside_a_han_character_is_a_whole_word(self):
        pd = {1: _textract_page([(0.10, [("ABC公司", 0.10, 0.10)])])}
        geom, _, _ = g.match_value_to_geometry("ABC", pd)
        assert geom is not None

    @pytest.mark.parametrize(
        "needle, hay, expected",
        [
            ("pa", "philadelphia pa 19104", [13]),
            ("pa", "patient", []),
            ("pa", "pa19104", []),  # glued to a number: see the next test
            ("75", "x750", []),
            ("a", "1a2", []),
            ("+a", "b+a", [1]),  # a punctuation left edge never cuts
            ("+a", "+ab", []),
            ("pa", "spa", []),
            ("pa", "pa pa", [0, 3]),
            ("pa", "pa_x", [0]),  # underscore is a boundary, as in _tokens
            ("a+", "a+b", [0]),  # a punctuation edge is not checked
            ("@@", "@@@", [0, 1]),  # overlapping occurrences are all found
            ("", "anything", []),
        ],
    )
    def test_word_starts(self, needle, hay, expected):
        assert g._word_starts(needle, hay) == expected

    @pytest.mark.parametrize(
        "needle, hay, expected",
        [
            ("pa", "pa19104", [0]),
            ("a", "1a2", [1]),
            ("kg", "10kg", [2]),
            ("pa", "patient", []),  # a cut is never allowed
            ("3a", "13a", []),
        ],
    )
    def test_word_starts_allowing_glue(self, needle, hay, expected):
        assert g._word_starts(needle, hay, allow_glued=True) == expected


class TestWholeWordNarrowingKeepsTheLineBoxWhenUnsure:
    """Narrowing on whole words is as cautious as narrowing on substrings: it
    needs exactly one occurrence in the line's words, or the line box stays."""

    def _row(self, words):
        return _textract_page([(0.30, words)])

    def test_a_word_printed_twice_keeps_the_line_box(self):
        pd = {
            1: self._row([("PA", 0.10, 0.03), ("to", 0.20, 0.03), ("PA", 0.30, 0.03)])
        }
        geom, _, _ = g.match_value_to_geometry("PA", pd)
        assert geom["boundingBox"]["left"] == pytest.approx(0.10)
        assert geom["boundingBox"]["width"] == pytest.approx(0.23)

    def test_a_number_printed_twice_keeps_the_line_box(self):
        pd = {1: self._row([("75", 0.10, 0.03), ("x", 0.20, 0.03), ("75", 0.30, 0.03)])}
        geom, _, _ = g.match_value_to_geometry(75, pd, schema_hint={"type": "number"})
        assert geom["boundingBox"]["width"] == pytest.approx(0.23)

    def test_words_that_do_not_spell_the_value_keep_the_line_box(self):
        # The line text holds "PA" as a word, its words only inside "PAX".
        line = _worded_line([_word("Ref", 0.10), _word("PAX", 0.20)])
        line["text"] = "Ref PA"
        geom, _, _ = g.match_value_to_geometry("PA", {1: _page([line])})
        assert geom["boundingBox"] == pytest.approx(g._line_box(line))


class TestAValueGluedToANumberRanksBelowAWholeWord:
    """A letter written against a digit is usually the word (a unit, a currency
    or state code) and sometimes a letter of a code, so it keeps a candidate at
    any length but ranks one place below a line printing the value on its own."""

    @pytest.mark.parametrize(
        "value, glued, whole",
        [
            ("M", "Room M1 ward", "Sex: M"),
            ("A", "Ref A1B2C3", "Grade: A"),
            ("B", "Apt 4B", "Type: B"),
            ("O", "Code 1O5", "Blood type O"),  # OCR read a 0 as O
            ("a", "Opens 8:00a.m.", "Plan a"),
            ("x", "Qty 2x", "Mark x"),
            ("Smith", "Ref 2Smith", "Dr. Smith"),
        ],
    )
    def test_the_whole_word_line_wins_although_it_comes_second(
        self, value, glued, whole
    ):
        pd = {1: _page([_line(glued, 0.1, 0.1), _line(whole, 0.1, 0.5)])}
        geom, source, _ = g.match_value_to_geometry(value, pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert source == "ocr"

    def test_with_nothing_better_the_glued_line_keeps_its_box(self):
        pd = {1: _page([_line("Header", 0.1, 0.1), _line("Room M1 ward", 0.1, 0.5)])}
        geom, source, _ = g.match_value_to_geometry("M", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert source == "ocr"


class TestAWholeNumberNarrowsToItsWord:
    """A number matched as a whole token is boxed to that token, by the digit-run
    rule that ranked the line (#1565), as a whole word is for any other value. A
    plain substring count saw ``"75"`` twice on ``"Total 75 and 750"`` and kept
    the whole line's box."""

    def _row(self, *words):
        left = 0.10
        placed = []
        for w in words:
            placed.append((w, left, 0.06))
            left += 0.10
        return {1: _textract_page([(0.30, placed)])}

    @pytest.mark.parametrize(
        "words, value, left",
        [
            (("Total", "75", "and", "750"), 75, 0.20),
            (("Total", "750", "and", "75"), 75, 0.40),
            (("Total", "1,275", "and", "75"), 75, 0.40),
            (("Paid", "17", "on", "12/17/2024"), 17, 0.20),
            (("Item", "0075", "of", "750"), 75, 0.20),  # the value with more zeros
            (("Rate", "6.0", "x", "126.00"), 6.0, 0.20),
        ],
    )
    def test_the_box_is_the_whole_number(self, words, value, left):
        geom, source, _ = g.match_value_to_geometry(
            value, self._row(*words), schema_hint={"type": "number"}
        )
        assert geom["boundingBox"]["left"] == pytest.approx(left)
        assert geom["boundingBox"]["width"] == pytest.approx(0.06)
        assert source == "ocr"

    def test_a_number_only_inside_longer_numbers_still_narrows_to_that_word(self):
        # Embedded tier: one plain occurrence, so the box is that word, as before.
        geom, _, _ = g.match_value_to_geometry(
            75, self._row("Invoice", "08337510"), schema_hint={"type": "number"}
        )
        assert geom["boundingBox"]["left"] == pytest.approx(0.20)

    @pytest.mark.parametrize(
        "variant, text, value, expected",
        [
            ("75", "total 75 and 750", None, [6]),
            ("75", "750 75 1,275 75.5 175", None, [4]),
            ("75", "0075 and 75", 75.0, [2, 9]),
            ("0", "0.000", 0.0, [0]),  # one start for the longer number
            ("17", "12/17/2024 17", None, [11]),
            ("75", "7575", None, []),
        ],
    )
    def test_whole_number_starts(self, variant, text, value, expected):
        assert list(g._whole_number_starts(variant, text, value)) == expected


class TestAValueSpelledWithPunctuationIsOneToken:
    """A value printed with internal punctuation (``"P.A."``, ``"A-1"``) is a
    token whose parts that mark joins, so the same mark followed by a letter or
    digit continues it: ``"P.A."`` is a prefix of ``"P.A.C.E."``, not a word in
    it. A mark the value does not contain is still a boundary."""

    @pytest.mark.parametrize(
        "value, inside, whole",
        [
            ("P.A.", "P.A.C.E. program", "Smith P.A."),
            ("U.S.", "18 U.S.C. 1544", "U.S. law"),
            ("S.A.", "Made in U.S.A.", "Acme S.A."),  # the left edge
            ("A-1", "Form A-1-B", "Grade A-1"),
            ("A-1", "Form B-A-1", "Grade A-1"),
            ("a.b.c", "a.b.c.d schema", "use a.b.c here"),  # longer than short
        ],
    )
    def test_the_whole_token_wins_although_it_comes_second(self, value, inside, whole):
        pd = {1: _page([_line(inside, 0.1, 0.1), _line(whole, 0.1, 0.5)])}
        geom, source, _ = g.match_value_to_geometry(value, pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert source == "ocr"

    @pytest.mark.parametrize(
        "value, inside", [("P.A.", "P.A.C.E. program"), ("U.S.", "U.S.C. 1621")]
    )
    def test_a_short_value_only_inside_a_longer_token_gets_no_box(self, value, inside):
        pd = {1: _page([_line(inside, 0.1, 0.1)])}
        assert g.match_value_to_geometry(value, pd) is None

    @pytest.mark.parametrize(
        "printed", ["Smith, P.A., Esq.", "(P.A.)", "P.A.", "P.A. 2024"]
    )
    def test_the_mark_before_a_space_or_the_end_is_a_boundary(self, printed):
        pd = {1: _page([_line("Header", 0.1, 0.1), _line(printed, 0.1, 0.5)])}
        geom, _, _ = g.match_value_to_geometry("P.A.", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)

    def test_a_mark_then_a_character_of_the_other_class_is_glued(self):
        # "A-1" then "-B": the mark continues the token, and the letter after it
        # meets the value's digit, so the occurrence is glued, not cut, and a
        # short value keeps its box.
        pd = {1: _page([_line("Header", 0.1, 0.1), _line("Form A-1-B", 0.1, 0.5)])}
        geom, _, _ = g.match_value_to_geometry("A-1", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)
        assert g._word_starts("a-1", "a-1-b", allow_glued=True) == [0]

    @pytest.mark.parametrize(
        "needle, hay, expected",
        [
            ("p.a", "p.a.c.e", []),
            ("p.a", "smith p.a.", [6]),
            ("s.a", "u.s.a", []),
            ("a-1", "a-1-b", []),
            ("a-1", "a-1.b", [0]),  # "." is not a mark of "a-1"
            ("co", "co-op", [0]),  # no mark inside "co": "-" stays a boundary
            ("neil", "o'neil", [2]),
            ("st. louis", "st. louis.mo", []),
            ("o'neil", "o'neil's", [0]),  # a possessive ends the name
            ("d'or", "d'or’s", [0]),
            ("o'neil", "o'neill", []),
            ("o'neil", "o'neil'd", []),  # only "'s" is a possessive
            ("o’neil", "o’neil’s", [0]),  # the curly apostrophe too
            ("s'a", "x's'a", []),  # the left edge is not a possessive
        ],
    )
    def test_word_starts(self, needle, hay, expected):
        assert g._word_starts(needle, hay) == expected


class TestALongValueAgainstANumberRanksAboveOneInsideAWord:
    """For a value longer than ``_SHORT_VALUE_MAX_LEN``, a line holding it written
    against a number ranks above one holding it inside a longer word, the order
    the short-value rule gives the same two shapes (which rejects the second)."""

    @pytest.mark.parametrize(
        "value, inside, glued",
        [
            ("Smith", "Dr. Smithson", "Ref 2Smith"),
            ("Smith", "Blacksmith shop", "Smith2 Ltd"),
            ("Suite 75", "Suite 750", "Suite 75B"),
        ],
    )
    @pytest.mark.parametrize("glued_first", [False, True])
    def test_the_glued_line_wins_in_either_order(
        self, value, inside, glued, glued_first
    ):
        lines = [(inside, 0.1), (glued, 0.5)]
        if glued_first:
            lines = [(glued, 0.1), (inside, 0.5)]
        pd = {1: _page([_line(t, 0.1, top) for t, top in lines])}
        geom, source, _ = g.match_value_to_geometry(value, pd)
        want = 0.1 if glued_first else 0.5
        assert geom["boundingBox"]["top"] == pytest.approx(want)
        assert source == "ocr"

    def test_with_nothing_better_the_inside_word_line_keeps_its_box(self):
        pd = {1: _page([_line("Header", 0.1, 0.1), _line("Dr. Smithson", 0.1, 0.5)])}
        geom, _, _ = g.match_value_to_geometry("Smith", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.5)

    def test_the_tier_sits_between_the_embedded_tier_and_span(self):
        assert (
            g._TIER_SUBSTRING
            < g._TIER_SUBSTRING_EMBEDDED
            < g._TIER_SUBSTRING_INSIDE_WORD
            < g._TIER_SPAN
        )

    def test_an_inside_word_line_still_outranks_a_span(self):
        # As before the split: a single line holding the value inside a longer
        # word beats the value reconstructed across two lines.
        pd = {
            1: _page(
                [
                    _line("Main", 0.1, 0.10),
                    _line("Street", 0.1, 0.13),
                    _line("Old Main Streetcar", 0.1, 0.6),
                ]
            )
        }
        geom, _, _ = g.match_value_to_geometry("Main Street", pd)
        assert geom["boundingBox"]["top"] == pytest.approx(0.6)

    def test_an_inside_word_match_narrows_to_its_word(self):
        pd = {1: _textract_page([(0.3, [("Dr.", 0.1, 0.04), ("Smithson", 0.2, 0.1)])])}
        geom, _, _ = g.match_value_to_geometry("Smith", pd)
        assert geom["boundingBox"]["left"] == pytest.approx(0.2)
        assert geom["boundingBox"]["width"] == pytest.approx(0.1)


class TestADecomposedStringSubKeyIsAPieceOnWordBoundaries:
    """A sub-key of a decomposed string is grounded as a fragment of it only when
    it is a piece of that string on the matcher's own boundaries. A plain
    substring test took ``"PA"`` as a piece of ``"Patient Services Inc"`` and
    grounded it to an unrelated ``"PA"`` elsewhere on the page."""

    def _ground(self, parent, key, mode="ocr_only"):
        assessment = {"Provider": {key: {"confidence": 0.9}}}
        extraction = {"Provider": parent}
        pd = {
            1: _page(
                [
                    _line("Patient Services Inc", 0.1, 0.10),
                    _line("State: PA", 0.1, 0.40),
                    _line("Flour 10kg", 0.1, 0.60),
                ]
            )
        }
        return g.ground_assessment_geometry(
            assessment, extraction, pd, geometry_mode=mode
        )["Provider"][key]

    def test_a_key_inside_a_word_of_the_string_is_not_grounded(self):
        leaf = self._ground("Patient Services Inc", "PA")
        assert "geometry" not in leaf
        assert "geometry_source" not in leaf

    def test_a_key_that_is_a_word_of_the_string_is_grounded(self):
        leaf = self._ground("Patient Services Inc, PA", "PA")
        assert leaf["geometry_source"] == "ocr"
        assert leaf["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.40)

    def test_a_key_written_against_a_number_in_the_string_is_grounded(self):
        leaf = self._ground("Flour 10kg", "kg")
        assert leaf["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.60)

    @pytest.mark.parametrize(
        "fragment, parent, expected",
        [
            ("PA", "patient services inc", False),
            ("PA", "philadelphia pa 19104", True),
            ("kg", "flour 10kg", True),
            ("Main", "maintenance dept", False),
            ("Smith", "smithson & co", True),  # long: the matcher keeps it, demoted
            ("P.A.", "p.a.c.e. program", False),
            ("75", "suite 750", True),  # a number: the matcher keeps it, demoted
            ("Davis Street", "650 davis street", True),
            ("650 Davis Street", "650 davis street", True),
            ("Elm", "650 davis street", False),
        ],
    )
    def test_is_piece_of(self, fragment, parent, expected):
        assert g._is_piece_of(fragment, parent) is expected


class TestAUnitHeaderDoesNotCaptureTheUnitColumn:
    """A column header that prints the unit on its own (``"Weight (kg)"``) is the
    only line holding ``"kg"`` as a whole word, so it outranked every row and row
    order handed its box to every row. A row's line also carries the row's other
    values and the header carries none of them; the matcher is given those values
    and prefers a line that carries them when its pick carries none."""

    ROWS = [("Flour", "10", 0.2), ("Sugar", "5", 0.3), ("Salt", "1", 0.4)]

    def _tops(self, lines, mode="ocr_only", item=lambda n, q: n):
        assessment = {
            "Lines": [
                {
                    "Item": {"confidence": 0.9},
                    "Qty": {"confidence": 0.9},
                    "Unit": {
                        "confidence": 0.9,
                        "geometry": [
                            {
                                "page": 1,
                                "boundingBox": {
                                    "left": 0.3,
                                    "top": t,
                                    "width": 0.05,
                                    "height": 0.02,
                                },
                            }
                        ],
                    },
                }
                for _, _, t in self.ROWS
            ]
        }
        extraction = {
            "Lines": [
                {"Item": item(n, q), "Qty": q, "Unit": "kg"} for n, q, _ in self.ROWS
            ]
        }
        out = g.ground_assessment_geometry(
            assessment, extraction, {1: _page(lines)}, geometry_mode=mode
        )
        return [
            r["Unit"]["geometry"][0]["boundingBox"]["top"]
            if "geometry" in r["Unit"]
            # A missing box reads as None rather than failing the comprehension.
            else None
            for r in out["Lines"]
        ]

    def _want(self):
        return [pytest.approx(t) for _, _, t in self.ROWS]

    @pytest.mark.parametrize("mode", ["ocr_only", "llm_grounded"])
    @pytest.mark.parametrize("header", ["Item Weight (kg) Price", "(kg)", "Unit: kg"])
    def test_each_row_gets_its_own_line(self, header, mode):
        lines = [_line(header, 0.1, 0.1)] + [
            _line(f"{n} {q}kg 4.00", 0.1, t) for n, q, t in self.ROWS
        ]
        assert self._tops(lines, mode) == self._want()

    def test_the_page_need_not_list_its_lines_top_to_bottom(self):
        # pageData lists lines in the engine's order, which is not always top to
        # bottom; the visual row is found by position, not by list order.
        lines = [_line("(kg)", 0.5, 0.1)]
        for n, q, t in self.ROWS:
            lines += [_line(f"{n} {q}", 0.1, t), _line("kg", 0.5, t)]
        lines = lines[::-1]
        assert self._tops(lines) == self._want()

    def test_a_row_split_into_one_line_per_cell_is_read_as_one_row(self):
        lines = [_line("Weight (kg)", 0.5, 0.1)]
        for n, q, t in self.ROWS:
            lines += [_line(n, 0.1, t), _line(f"{q}kg", 0.5, t)]
        assert self._tops(lines) == self._want()

    def test_cells_of_one_row_need_not_share_a_top(self):
        # OCR rarely puts a row's cells at exactly the same top; a cell whose
        # centre falls inside the other's line is on the same visual row.
        # The unit has a cell of its own, so only the other cell carries the row.
        lines = [_line("(kg)", 0.5, 0.1)]
        for n, q, t in self.ROWS:
            lines += [_line(f"{n} {q}", 0.1, t + 0.006), _line("kg", 0.5, t)]
        assert self._tops(lines) == self._want()

    def test_without_the_row_values_on_the_page_the_header_still_wins(self):
        # The residual: nothing on the page tells the rows from the header.
        lines = [_line("Weight (kg)", 0.1, 0.1)] + [
            _line(f"Row {q}9kg", 0.1, t) for _, q, t in self.ROWS
        ]
        assert self._tops(lines, item=lambda n, q: n + "zz") == [pytest.approx(0.1)] * 3

    def test_a_pick_whose_row_carries_a_row_value_is_kept(self):
        # Row 1's value "kg" is printed whole on row 0's line and on its own; row
        # order picks its own line, which carries "Sugar", and nothing changes.
        pd = {
            1: _page(
                [_line(f"{n} {q} kg", 0.1, t) for n, q, t in self.ROWS],
            )
        }
        geom, _, _ = g.match_value_to_geometry(
            "kg", pd, occurrence_index=1, row_values=["Sugar", "5"]
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.3)

    def test_one_shared_value_on_several_rows_is_too_weak_to_choose_by(self):
        # Only the quantity "1" is printed, and on two rows: the pick is kept.
        lines = [
            _line("Unit kg", 0.1, 0.1),
            _line("Zed 1kg", 0.1, 0.2),
            _line("Yon 1kg", 0.1, 0.3),
        ]
        pd = {1: _page(lines)}
        kwargs = {"occurrence_index": 0}
        plain = g.match_value_to_geometry("kg", pd, **kwargs)
        with_row = g.match_value_to_geometry(
            "kg", pd, row_values=["Qux", "1"], **kwargs
        )
        assert with_row == plain
        assert plain[0]["boundingBox"]["top"] == pytest.approx(0.1)

    def test_two_identical_rows_are_told_apart_by_row_order(self):
        lines = [_line("Weight (kg)", 0.1, 0.1)] + [
            _line("Flour 10kg", 0.1, t) for t in (0.2, 0.3)
        ]
        pd = {1: _page(lines)}
        tops = [
            g.match_value_to_geometry(
                "kg", pd, occurrence_index=i, row_values=["Flour", "10"]
            )[0]["boundingBox"]["top"]
            for i in (0, 1)
        ]
        assert tops == [pytest.approx(0.2), pytest.approx(0.3)]

    def test_identical_rows_anywhere_in_the_column_keep_row_order(self):
        rows = [
            ("Flour", 0.2),
            ("Sugar", 0.3),
            ("Flour", 0.4),
            ("Salt", 0.5),
            ("Flour", 0.6),
        ]
        lines = [_line("Weight (kg)", 0.1, 0.1)] + [
            _line(f"{n} 10kg", 0.1, t) for n, t in rows
        ]
        pd = {1: _page(lines)}
        tops = [
            g.match_value_to_geometry(
                "kg", pd, occurrence_index=i, row_values=[n, "10"]
            )[0]["boundingBox"]["top"]
            for i, (n, _t) in enumerate(rows)
        ]
        assert tops == [pytest.approx(t) for _n, t in rows]

    def test_identical_rows_on_a_page_after_a_reprinted_header(self):
        names = ["A", "B", "C", "D", "E", "F", "G", "H", "G", "J"]
        lines = {
            1: [_line("Weight (kg)", 0.1, 0.05)],
            2: [_line("Weight (kg)", 0.1, 0.05)],
        }
        rows = []
        for i, n in enumerate(names):
            page, top = (1, 0.1 + i * 0.05) if i < 5 else (2, 0.1 + (i - 5) * 0.05)
            lines[page].append(_line(f"{n}x 10kg", 0.1, top))
            rows.append((n, page, top))
        pd = {p: _page(ls) for p, ls in lines.items()}
        got = [
            (geom["page"], geom["boundingBox"]["top"])
            for geom, _s, _c in (
                g.match_value_to_geometry(
                    "kg", pd, occurrence_index=i, row_values=[f"{n}x", "10"]
                )
                for i, (n, _p, _t) in enumerate(rows)
            )
        ]
        assert got == [(p, pytest.approx(t)) for _n, p, t in rows]

    @staticmethod
    def _column(header, names, pages, unit):
        """Rows ``"<name>x 10<unit>"`` split over ``pages``, each under ``header``."""
        per = -(-len(names) // pages)
        lines, rows = {}, []
        for i, n in enumerate(names):
            page, top = i // per + 1, 0.1 + (i % per) * 0.05
            lines.setdefault(page, [_line(header, 0.1, 0.05)]).append(
                _line(f"{n}x 10{unit}", 0.1, top)
            )
            rows.append((page, pytest.approx(top)))
        pd = {p: _page(ls) for p, ls in lines.items()}
        got = []
        for i, n in enumerate(names):
            geom, _s, _c = g.match_value_to_geometry(
                "kg", pd, occurrence_index=i, row_values=[f"{n}x", "10"]
            )
            got.append((geom["page"], geom["boundingBox"]["top"]))
        return got, rows

    def test_a_header_at_the_rows_tier_does_not_shift_rows_sharing_a_value(self):
        # "Unit: kg" prints "kg" whole, as every "Ax 10 kg" row does, so row order
        # counts the header as row 0 and each pick is the previous row's line,
        # which shares the quantity "10" but not the name.
        got, rows = self._column("Unit: kg", ["A", "B", "C", "D"], 1, " kg")
        assert got == rows

    def test_identical_rows_over_pages_with_a_header_at_the_rows_tier(self):
        got, rows = self._column("Unit: kg", ["B", "C", "A", "C"], 3, " kg")
        assert got == rows

    def test_identical_rows_over_pages_each_under_a_header_on_its_own_line(self):
        # The headers rank above the "10kg" rows and carry no row value, so none
        # of them is counted as a row when telling identical rows apart.
        names = ["C", "F", "C", "G", "F", "G", "F"]
        got, rows = self._column("(kg)", names, 3, "kg")
        assert got == rows

    def test_a_pick_is_moved_only_onto_a_line_carrying_more_of_the_row(self):
        # The pick carries two of three values (the third is printed nowhere);
        # its identical twin carries the same two, so the pick stays.
        lines = [_line("A 10 kg", 0.1, 0.2), _line("A 10 kg", 0.1, 0.3)]
        geom, _, _ = g.match_value_to_geometry(
            "kg", {1: _page(lines)}, occurrence_index=0, row_values=["A", "10", "Zq"]
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.2)

    def test_rows_carrying_equal_evidence_keep_row_order(self):
        # Every row prints two of its three values and not its misread name, and
        # the page lists its lines bottom to top: each pick is already its row's.
        tops = [0.10, 0.15, 0.20, 0.25]
        pd = {1: _page([_line("Item 10 kg 5.00", 0.1, t) for t in reversed(tops)])}
        got = [
            g.match_value_to_geometry(
                "kg", pd, occurrence_index=i, row_values=[f"Zq{i}", "10", "5.00"]
            )[0]["boundingBox"]["top"]
            for i in range(len(tops))
        ]
        assert got == [pytest.approx(t) for t in tops]

    def test_the_distance_to_a_model_box_on_another_page_is_infinite(self):
        candidate = (
            2,
            {
                "page": 2,
                "boundingBox": {"left": 0.1, "top": 0.1, "width": 0.1, "height": 0.02},
            },
            "ocr",
            None,
        )
        assert g._ref_distance(candidate, (1, 0.15, 0.11)) == float("inf")
        assert g._ref_distance(candidate, (2, 0.15, 0.11)) == pytest.approx(0.0)

    def test_one_shared_value_does_not_move_a_pick_whose_row_shows_none(self):
        # Row 0's cell wrapped onto a second visual line: its "kg" line carries
        # neither "Organic flour" nor "10". Row 1 carries "10", one of two values.
        lines = [
            _line("Organic", 0.1, 0.10),
            _line("10", 0.4, 0.10),
            _line("flour kg", 0.1, 0.12),
            _line("Rye 10 kg", 0.1, 0.20),
        ]
        pd = {1: _page(lines)}
        kwargs = {"occurrence_index": 0}
        plain = g.match_value_to_geometry("kg", pd, **kwargs)
        with_row = g.match_value_to_geometry(
            "kg", pd, row_values=["Organic flour", "10"], **kwargs
        )
        assert with_row == plain
        assert plain[0]["boundingBox"]["top"] == pytest.approx(0.12)

    def test_evidence_never_moves_a_pick_onto_a_line_inside_a_longer_word(self):
        pd = {
            1: _page([_line("Smith Jon", 0.1, 0.1), _line("Smithson John", 0.1, 0.2)])
        }
        geom, _, _ = g.match_value_to_geometry(
            "Smith", pd, occurrence_index=0, row_values=["John"]
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.1)

    def test_under_llm_grounded_the_model_box_on_the_pick_is_kept(self):
        lines = [
            _line("Organic", 0.1, 0.10),
            _line("10", 0.4, 0.10),
            _line("flour kg", 0.1, 0.12),
            _line("Rye 10 kg", 0.1, 0.20),
            _line("Oat 10 kg", 0.1, 0.30),
        ]
        model = {
            "page": 1,
            "boundingBox": {"left": 0.1, "top": 0.12, "width": 0.1, "height": 0.02},
        }
        geom, _, _ = g.match_value_to_geometry(
            "kg", {1: _page(lines)}, model, row_values=["Rye", "10"]
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.12)

    def test_a_short_row_line_inside_a_tall_unit_line_is_on_its_row(self):
        # Only the row line's centre lies inside the unit line.
        lines = [_line("(kg)", 0.5, 0.05)]
        for n, q, t in self.ROWS:
            lines += [
                _line("kg", 0.5, t, height=0.04),
                _line(f"{n} {q}", 0.1, t + 0.025, height=0.01),
            ]
        assert self._tops(lines) == self._want()

    def test_a_tall_row_line_holding_the_unit_line_is_on_its_row(self):
        # Only the unit line's centre lies inside the row line, which starts
        # above it, so the search window must reach back by the tallest line.
        lines = [_line("(kg)", 0.5, 0.05)]
        for n, q, t in self.ROWS:
            lines += [
                _line("kg", 0.5, t, height=0.01),
                _line(f"{n} {q}", 0.1, t - 0.03, height=0.05),
            ]
        assert self._tops(lines) == self._want()

    def test_among_equal_evidence_the_better_tier_wins(self):
        lines = [
            _line("(kg)", 0.5, 0.1),
            _line("Flour 10kg", 0.1, 0.2),
            _line("Flour 10 kg", 0.6, 0.2),
        ]
        geom, _, _ = g.match_value_to_geometry(
            "kg", {1: _page(lines)}, occurrence_index=0, row_values=["Flour", "10"]
        )
        assert geom["boundingBox"]["left"] == pytest.approx(0.6)

    def test_a_row_value_written_against_a_number_is_evidence(self):
        lines = [
            _line("(kg)", 0.5, 0.1),
            _line("X1 kg", 0.1, 0.2),
            _line("Y1 kg", 0.1, 0.3),
        ]
        geom, _, _ = g.match_value_to_geometry(
            "kg", {1: _page(lines)}, occurrence_index=0, row_values=["X"]
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.2)

    def test_a_row_number_inside_a_longer_number_is_not_evidence(self):
        # "1" is not on the "10 kg" row, so only the "1 kg" row carries both values.
        lines = [
            _line("(kg)", 0.5, 0.1),
            _line("Flour 10 kg", 0.1, 0.2),
            _line("Flour 1 kg", 0.1, 0.3),
        ]
        geom, _, _ = g.match_value_to_geometry(
            "kg", {1: _page(lines)}, occurrence_index=0, row_values=["Flour", "1"]
        )
        assert geom["boundingBox"]["top"] == pytest.approx(0.3)

    def test_the_row_values_that_say_nothing_are_dropped(self):
        needles = g._row_needles(
            ["kg", "", None, True, {"a": 1}, ["x"], "Flour", 10], "kg"
        )
        assert [forms[0] for forms, _hint, _n in needles] == ["flour", "10"]


class TestTheSweepsVisitOnlyLinesThatCanMatch:
    """A value with no substring candidate runs the token-overlap and
    character-similarity sweeps. They visit only lines that share a token with the
    value, and lines whose stripped length can reach the similarity threshold,
    through indexes built once per page. Neither changes a result."""

    @staticmethod
    def _big_page(n=1800):
        import random

        rnd = random.Random(2456)
        words = ["Amount", "Payment", "Medical", "Patient", "Main", "Market", "Ref"]
        return _page(
            [
                _line(
                    f"{rnd.randint(1, 28):02d}/11/2026 "
                    + " ".join(rnd.choice(words) for _ in range(5))
                    + f" {rnd.randint(1, 9999)}.{rnd.randint(0, 99):02d}",
                    0.1,
                    i / n,
                )
                for i in range(n)
            ]
        )

    @pytest.mark.parametrize("value", ["M", "PA", "Zq", "Merchant X"])
    def test_a_value_with_no_match_visits_no_line_of_a_large_page(self, value):
        pd = {1: self._big_page()}
        with (
            patch.object(g, "_jaccard", wraps=g._jaccard) as jaccard,
            patch.object(g, "_levenshtein_sim", wraps=g._levenshtein_sim) as sim,
        ):
            assert g.match_value_to_geometry(value, pd, occurrence_index=0) is None
        # No line shares a token with these values, and none is short enough.
        assert jaccard.call_count == 0
        assert sim.call_count == 0

    def test_the_sweeps_still_find_what_they_found(self):
        import unicodedata

        # A short value has no substring candidate in either line, and each sweep
        # still supplies a box: token overlap on a decomposed accent, character
        # similarity one insertion away.
        nfd = unicodedata.normalize("NFD", "pá")
        pd = {1: _page([_line("patient", 0.1, 0.1), _line(nfd, 0.1, 0.5)])}
        geom, source, _ = g.match_value_to_geometry("pa", pd)
        assert (geom["boundingBox"]["top"], source) == (pytest.approx(0.5), "ocr")
        pd = {1: _page([_line("maintenance", 0.1, 0.1), _line("mains", 0.1, 0.5)])}
        geom, source, _ = g.match_value_to_geometry("main", pd)
        assert (geom["boundingBox"]["top"], source) == (
            pytest.approx(0.5),
            "ocr-fuzzy",
        )

    def test_the_indexed_sweeps_equal_visiting_every_line(self):
        import random

        rnd = random.Random(31)
        alphabet = "ab cd.-1" + "é"
        lines = ["".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 9)))]
        lines += [
            "".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 9)))
            for _ in range(300)
        ]
        values = [
            "".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 7)))
            for _ in range(300)
        ]

        def everything(page_data, norm_lines, line_tokens):
            every = [k for k, (nt, _ln) in enumerate(norm_lines) if nt]
            return ({t: every for toks in line_tokens for t in toks}, None)

        def run():
            page = _page([_line(t, 0.1, i / 400) for i, t in enumerate(lines)])
            return [
                g._collect_candidates_in_page(
                    g._normalize(v), g._tokens(g._normalize(v)), page, 1
                )
                for v in values
            ]

        indexed = run()
        with patch.object(g, "_sweep_indexes", everything):
            full = run()
        assert indexed == full
        assert sum(len(c) for c in indexed) > 0


class TestTheOccurrenceReadIsOnePass:
    """``_best_occurrence`` answers in one pass what the two ``_word_starts``
    calls answered, so the tier read from it cannot move."""

    def test_it_agrees_with_word_starts(self):
        import random

        rnd = random.Random(2456)
        alphabet = "pa.-1 " + "é́" + "東"
        cases = 0
        for _ in range(12000):
            needle = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 4)))
            hay = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 12)))
            if needle not in hay:
                continue
            cases += 1
            if g._word_starts(needle, hay):
                want = "clear"
            elif g._word_starts(needle, hay, allow_glued=True):
                want = "glued"
            else:
                want = "cut"
            assert g._best_occurrence(needle, hay) == want, (needle, hay)
        assert cases > 1000
        assert g._best_occurrence("x", "abc") is None


def _ground_list(rows, lines_by_page, fields=None):
    """Ground ``rows`` (a list of records) in ``ocr_only`` and return each leaf's
    box as ``(page, left, top)``, or None, keyed ``[row][field]``."""
    fields = fields or list(rows[0])
    assessment = {"T": [{f: {"confidence": 0.9} for f in fields} for _ in rows]}
    pd = {p: _page(ls) for p, ls in lines_by_page.items()}
    out = g.ground_assessment_geometry(
        assessment, {"T": rows}, pd, geometry_mode="ocr_only"
    )
    return [
        {
            f: _box(leaf[f]["geometry"][0]) if "geometry" in leaf[f] else None
            for f in fields
        }
        for leaf in out["T"]
    ]


class TestARepeatedValueMapsByItsRankAmongTheRowsCarryingIt:
    """Row order hands the i-th line printing a value to the i-th list item
    carrying it. The index used to be the item's position in the list, which is
    that rank only when every row carries the value: in rows ``X, A, A`` the
    second row is the first ``A`` but position 1, so it took the third row's box
    and the third clamped onto the same one."""

    def _column(self, values):
        lines = [_line(v, 0.5, 0.1 + 0.1 * i) for i, v in enumerate(values)]
        boxes = _ground_list([{"Sex": v} for v in values], {1: lines})
        return [b["Sex"][2] for b in boxes]

    @pytest.mark.parametrize(
        "values",
        [
            ["F", "M", "M"],
            ["M", "F", "M", "M"],
            ["F", "F", "M", "F", "M", "M"],
        ],
    )
    def test_each_row_gets_its_own_line(self, values):
        assert self._column(values) == [
            pytest.approx(0.1 + 0.1 * i) for i in range(len(values))
        ]

    def test_a_value_in_another_field_counts_as_carried(self):
        # A debit above a credit of the same amount: the credit is the second line
        # holding 100.00, whichever column the first one sat in. Every row also
        # prints 0.00, so the row's other value cannot tell its lines apart.
        rows = [
            {"Debit": "0.00", "Credit": "7.00"},
            {"Debit": "100.00", "Credit": "0.00"},
            {"Debit": "0.00", "Credit": "100.00"},
            {"Debit": "100.00", "Credit": "0.00"},
        ]
        lines = []
        for i, r in enumerate(rows):
            lines += [
                _line(r["Debit"], 0.5, 0.1 + 0.1 * i),
                _line(r["Credit"], 0.7, 0.1 + 0.1 * i),
            ]
        boxes = _ground_list(rows, {1: lines})
        assert boxes[2]["Credit"] == (1, 0.7, pytest.approx(0.3))
        assert boxes[3]["Debit"] == (1, 0.5, pytest.approx(0.4))

    def test_numbers_are_one_value_however_they_are_written(self):
        # "100" and "100.00" find the same lines, so the row extracted as "100"
        # carries the value the later "100.00" row is ranked against.
        rows = [{"Amount": "5.00"}, {"Amount": "100"}, {"Amount": "100.00"}]
        lines = [
            _line("5.00", 0.5, 0.1),
            _line("100.00", 0.5, 0.2),
            _line("100.00", 0.5, 0.3),
        ]
        boxes = _ground_list(rows, {1: lines})
        assert [b["Amount"][2] for b in boxes] == [
            pytest.approx(0.1),
            pytest.approx(0.2),
            pytest.approx(0.3),
        ]

    def test_ranks_cross_pages(self):
        rows = [{"S": "Open"}, {"S": "Hold"}, {"S": "Open"}, {"S": "Open"}]
        pages = {
            1: [_line("Open", 0.5, 0.1), _line("Hold", 0.5, 0.2)],
            2: [_line("Open", 0.5, 0.1), _line("Open", 0.5, 0.2)],
        }
        boxes = _ground_list(rows, pages)
        assert [(b["S"][0], round(b["S"][2], 2)) for b in boxes] == [
            (1, 0.1),
            (1, 0.2),
            (2, 0.1),
            (2, 0.2),
        ]

    def test_a_value_on_fewer_lines_than_rows_clamps_to_the_last(self):
        # The second row's "A" was not printed: the third row is ranked past the
        # last line and is given it, as an out-of-range index always was.
        rows = [{"V": "A"}, {"V": "A"}, {"V": "A"}]
        boxes = _ground_list(rows, {1: [_line("A", 0.5, 0.1), _line("A", 0.5, 0.3)]})
        assert [b["V"][2] for b in boxes] == [
            pytest.approx(0.1),
            pytest.approx(0.3),
            pytest.approx(0.3),
        ]

    def test_a_shorter_extraction_list_does_not_stop_the_walk(self):
        # Three assessed rows against two extracted ones, then a scalar: the third
        # row has no value to rank, and the scalar after the list is still grounded.
        assessment = {
            "T": [{"V": {"confidence": 0.9}} for _ in range(3)],
            "Vendor": {"confidence": 0.9},
        }
        extraction = {"T": [{"V": "A"}, {"V": "A"}], "Vendor": "ACME"}
        pd = {
            1: _page(
                [_line("A", 0.5, 0.1), _line("A", 0.5, 0.2), _line("ACME", 0.1, 0.5)]
            )
        }
        out = g.ground_assessment_geometry(assessment, extraction, pd, "ocr_only")
        assert out["Vendor"]["geometry"][0]["boundingBox"]["top"] == pytest.approx(0.5)
        assert "geometry" not in out["T"][2]["V"]


class TestAValueTwiceInOneRow:
    """A row holding the value in two fields (a unit price equal to its total) is
    one line printing it when OCR reads the row as one line, and two when it reads
    each cell as its own; the earlier rows' share is counted on the page."""

    ROWS = [
        {"Price": "5.00", "Total": "5.00"},
        {"Price": "2.00", "Total": "4.00"},
        {"Price": "5.00", "Total": "5.00"},
        {"Price": "5.00", "Total": "10.00"},
    ]

    def test_cell_per_line(self):
        lines = []
        for i, r in enumerate(self.ROWS):
            top = 0.1 + 0.1 * i
            lines += [_line(r["Price"], 0.5, top), _line(r["Total"], 0.7, top)]
        boxes = _ground_list(self.ROWS, {1: lines})
        for i, r in enumerate(self.ROWS):
            top = pytest.approx(0.1 + 0.1 * i)
            assert boxes[i] == {"Price": (1, 0.5, top), "Total": (1, 0.7, top)}, i

    def test_row_per_line(self):
        lines = [
            _line(f"Item {r['Price']} {r['Total']}", 0.1, 0.1 + 0.1 * i, width=0.6)
            for i, r in enumerate(self.ROWS)
        ]
        boxes = _ground_list(self.ROWS, {1: lines})
        for i in range(len(self.ROWS)):
            for field in ("Price", "Total"):
                assert boxes[i][field][2] == pytest.approx(0.1 + 0.1 * i), (i, field)

    def test_the_last_row_printed_as_one_line(self):
        # The last row holds the value twice and is one line: the walk reaches the
        # end of the lines while looking for its second.
        rows = [{"Price": "5.00", "Total": "6.00"}, {"Price": "5.00", "Total": "5.00"}]
        lines = [
            _line(f"Item {r['Price']} {r['Total']}", 0.1, 0.1 + 0.1 * i, width=0.6)
            for i, r in enumerate(rows)
        ]
        boxes = _ground_list(rows, {1: lines})
        assert [boxes[1][f][2] for f in ("Price", "Total")] == [
            pytest.approx(0.2),
            pytest.approx(0.2),
        ]

    def test_a_row_offering_more_lines_than_fields(self):
        # A third, unextracted cell printing the value at the right of the row: the
        # row still offers a line for each of its two fields, in order.
        rows = [{"Price": "5.00", "Total": "5.00"}]
        lines = [
            _line("5.00", 0.5, 0.1),
            _line("5.00", 0.7, 0.1),
            _line("5.00", 0.9, 0.1),
        ]
        boxes = _ground_list(rows, {1: lines})
        assert boxes[0] == {
            "Price": (1, 0.5, pytest.approx(0.1)),
            "Total": (1, 0.7, pytest.approx(0.1)),
        }


class TestRowOrderOverMixedRenderings:
    """The verbatim preference stays off under a row mapping (#1520), so rows
    whose value is printed in another format keep their own lines."""

    def test_not_when_the_verbatim_lines_are_fewer_than_the_rows(self):
        # One row printed as extracted, two only through a variant, and a header
        # printing a variant too: dropping the variants would leave one line for
        # three rows. Nothing is dropped, so the rows keep three distinct lines.
        rows = [{"D": "06/30/14"}, {"D": "06/30/14"}, {"D": "06/30/14"}]
        lines = [
            _line("06/30/14", 0.5, 0.1),
            _line("06/30/2014", 0.5, 0.2),
            _line("06/30/2014", 0.5, 0.3),
            _line("06/30/2014", 0.5, 0.9),
        ]
        boxes = _ground_list(rows, {1: lines})
        assert [b["D"][2] for b in boxes] == [
            pytest.approx(0.1),
            pytest.approx(0.2),
            pytest.approx(0.3),
        ]


class TestOccurrenceRanks:
    """The bookkeeping :class:`_OccurrenceRanks` does for the walk."""

    def test_groups_count_and_nested_lists_do_not(self):
        items = [
            {"Name": "A", "Addr": {"City": "Rome"}},
            {"Name": "B", "Addr": {"City": "Oslo"}, "Sub": ["Rome"]},
            {"Name": "C", "Addr": {"City": "Rome"}},
        ]
        ranks = g._OccurrenceRanks(items, None)
        rank, occ = ranks.rank(2, ("Addr", "City"), "Rome", None)
        assert rank == 1
        assert occ[:3] == ((1,), 1, 0)
        assert occ.others == (("A",), ("C",))

    def test_a_second_field_holding_the_value_is_the_second_within_the_row(self):
        items = [{"P": "5", "T": "5.00"}, {"P": "5.0", "Q": "x", "T": "5"}]
        ranks = g._OccurrenceRanks(items, None)
        rank, occ = ranks.rank(1, ("T",), "5", None)
        assert (rank, occ[:3]) == (1, ((2,), 2, 1))
        assert occ.others == ((), ("x",))
        assert ranks.rank(1, ("P",), "5.0", None)[1].within == 0

    def test_a_fragment_is_ranked_by_the_strings_holding_it(self):
        items = [{"A": "Acme 1 Main St"}, {"A": "Zed 9 Oak Rd"}, {"A": "Acme 2 Elm"}]
        ranks = g._OccurrenceRanks(items, None)
        assert ranks.rank(2, ("A", "Acme"), "Acme", None) == (1, None)
        assert ranks.rank(1, ("A", "Zed"), "Zed", None) == (0, None)

    def test_a_fragment_equal_to_a_field_is_still_a_fragment(self):
        # Which leaf is being ranked is decided by its path, not by its value.
        items = [{"N": "Acme", "A": "Acme 1 Main"}, {"N": "Acme", "A": "Acme 2 Elm"}]
        ranks = g._OccurrenceRanks(items, None)
        assert ranks.rank(1, ("A", "Acme"), "Acme", None) == (1, None)
        assert ranks.rank(1, ("N",), "Acme", None)[1] is not None

    @pytest.mark.parametrize(
        "a, b, same",
        [
            ("100", "100.00", True),
            ("$1,000", "1000", True),
            ("2024-01-02", "01/02/2024", True),
            ("ACME", "acme", True),
            ("100", "101", False),
            ("Open", "Opened", False),
        ],
    )
    def test_occurrence_key(self, a, b, same):
        assert (g._occurrence_key(a, None) == g._occurrence_key(b, None)) is same

    @pytest.mark.parametrize("value", [None, "", "   ", "$"])
    def test_no_key_for_a_value_that_is_never_grounded(self, value):
        assert g._occurrence_key(value, None) is None


class TestADecomposedFragmentIsRankedAmongTheRowsHoldingIt:
    def test_each_row_gets_its_own_line(self):
        rows = ["Zed 9 Oak Rd", "Acme 1 Main St", "Acme 2 Elm St"]
        assessment = {"T": [{"A": {"Acme": {"confidence": 0.9}}} for _ in rows]}
        assessment["T"][0]["A"] = {"Zed": {"confidence": 0.9}}
        pd = {1: _page([_line(t, 0.1, 0.1 + 0.1 * i) for i, t in enumerate(rows)])}
        out = g.ground_assessment_geometry(
            assessment, {"T": [{"A": r} for r in rows]}, pd, "ocr_only"
        )
        tops = [
            next(iter(r["A"].values()))["geometry"][0]["boundingBox"]["top"]
            for r in out["T"]
        ]
        assert tops == [pytest.approx(0.1), pytest.approx(0.2), pytest.approx(0.3)]


class TestVisualRowNumbers:
    """Which candidates :func:`_align_row_occurrence` reads as one visual row."""

    @staticmethod
    def _cand(page, top, height=0.02):
        box = {"left": 0.1, "top": top, "width": 0.1, "height": height}
        return (g._TIER_EXACT, {"page": page, "boundingBox": box}, "ocr", 99.0)

    def test_the_same_height_on_another_page_is_another_row(self):
        assert g._visual_row_numbers([self._cand(1, 0.5), self._cand(2, 0.5)]) == [
            0,
            1,
        ]

    def test_a_taller_line_holding_the_rows_centre_joins_it(self):
        # The second line's centre (0.53) is outside the first (0.50-0.52), but
        # the first line's centre (0.51) is inside the second (0.50-0.56).
        ordered = [self._cand(1, 0.50), self._cand(1, 0.50, height=0.06)]
        assert g._visual_row_numbers(ordered) == [0, 0]

    def test_a_line_below_is_another_row(self):
        assert g._visual_row_numbers([self._cand(1, 0.5), self._cand(1, 0.6)]) == [
            0,
            1,
        ]


class TestRowOrderCountsOnlyLinesThatAreTheItemsRows:
    """A line printing the value counts towards an item only when its visual row
    also carries the item's other values, so a header, a note or another row
    printing the value in a different column is passed over."""

    def test_a_note_above_the_table_is_passed_over(self):
        rows = [{"N": "Ann", "S": "Open"}, {"N": "Bea", "S": "Open"}]
        lines = [
            _line("Status: Open", 0.1, 0.05, width=0.3),
            _line("Ann Open", 0.1, 0.2, width=0.3),
            _line("Bea Open", 0.1, 0.3, width=0.3),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["S"])
        assert [b["S"][2] for b in boxes] == [pytest.approx(0.2), pytest.approx(0.3)]

    def test_a_line_carrying_all_the_values_beats_one_carrying_some(self):
        rows = [{"N": "Ann", "C": "Rome", "S": "Open"}]
        lines = [
            _line("Ann Open", 0.1, 0.05, width=0.3),
            _line("Ann Rome Open", 0.1, 0.2, width=0.3),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["S"])
        assert boxes[0]["S"][2] == pytest.approx(0.2)

    def test_an_earlier_item_also_waits_for_a_line_carrying_all(self):
        # The note carries the name and status but not the city: the first row must
        # not take it, or the second row is handed the first row's line.
        rows = [{"N": "Ann", "C": "Rome", "S": "Open"}] * 2
        lines = [
            _line("Ann Open", 0.1, 0.05, width=0.3),
            _line("Ann Rome Open", 0.1, 0.2, width=0.3),
            _line("Ann Rome Open", 0.1, 0.3, width=0.3),
        ]
        boxes = _ground_list([dict(r) for r in rows], {1: lines}, fields=["S"])
        assert [b["S"][2] for b in boxes] == [pytest.approx(0.2), pytest.approx(0.3)]

    def test_partial_evidence_is_used_when_no_line_carries_all(self):
        # The city was not printed as extracted: the line carrying the name still
        # beats a header carrying none of the row's values.
        rows = [{"N": "Ann", "C": "Roma", "S": "Open"}]
        lines = [
            _line("Status Open", 0.1, 0.05, width=0.3),
            _line("Ann Rome Open", 0.1, 0.2, width=0.3),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["S"])
        assert boxes[0]["S"][2] == pytest.approx(0.2)

    def test_a_row_printing_the_value_in_another_form_gives_way(self):
        # The first line reads "10kg" as the 10 of 10.00 and carries the row's
        # other values too; the next line printing 10.00 as extracted is the row's.
        rows = [
            {"N": "Ann", "A": "25.00", "W": "kg"},
            {"N": "Ann", "A": "10.00", "W": "kg"},
        ]
        lines = [
            _line("Ann 25.00 10kg", 0.1, 0.1, width=0.5),
            _line("Ann 10.00 2kg", 0.1, 0.2, width=0.5),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["A"])
        assert boxes[1]["A"][2] == pytest.approx(0.2)

    def test_a_bridged_line_is_kept_when_nothing_later_prints_it_as_extracted(self):
        rows = [{"N": "Ann", "A": "10.00"}]
        lines = [
            _line("Total 10", 0.1, 0.05, width=0.5),
            _line("Ann 10", 0.1, 0.1, width=0.5),
            _line("Bea 10", 0.1, 0.2, width=0.5),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["A"])
        assert boxes[0]["A"][2] == pytest.approx(0.1)

    def test_the_first_of_two_bridged_lines_carrying_the_row(self):
        rows = [{"N": "Ann", "A": "10.00"}]
        lines = [
            _line("Ann 10", 0.1, 0.1, width=0.5),
            _line("Ann 10", 0.1, 0.2, width=0.5),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["A"])
        assert boxes[0]["A"][2] == pytest.approx(0.1)

    def test_an_earlier_identical_row_passes_over_the_note_too(self):
        # Without it the first row takes the note and the second row the first's.
        rows = [{"N": "Ann", "S": "Open"}, {"N": "Ann", "S": "Open"}]
        lines = [
            _line("Status: Open", 0.1, 0.05, width=0.3),
            _line("Ann Open", 0.1, 0.2, width=0.3),
            _line("Ann Open", 0.1, 0.3, width=0.3),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["S"])
        assert [b["S"][2] for b in boxes] == [pytest.approx(0.2), pytest.approx(0.3)]

    def test_the_line_printing_the_value_as_extracted_on_the_items_row(self):
        # A bare "31" sorts before the fourth "$ 31.00" on its visual row.
        rows = [{"Amount": "31.00", "N": f"n{i}"} for i in range(4)]
        lines = [_line("$ 31.00", 0.75, 0.1 + 0.1 * i) for i in range(4)]
        lines.append(_line("31", 0.05, 0.4))
        boxes = _ground_list(rows, {1: lines}, fields=["Amount"])
        assert [b["Amount"][1:] for b in boxes] == [
            (0.75, pytest.approx(0.1 + 0.1 * i)) for i in range(4)
        ]


#: The OCR of the W-2 page of ``samples/lending_package.pdf`` (pageData.json as the
#: OCR step writes it, ids and polygons dropped). Box 12 lists four code/amount
#: rows, ``A $500.00`` twice. Each box prints its "Code" label vertically, and OCR
#: reads its letters as one-character lines (``C``, ``a``, ``d``, ``e``) at the
#: left of the code; box 6 prints a ``$500.00`` on the same band as box 12a.
_W2_PAGE = Path(__file__).resolve().parents[2] / (
    "resources/ocr_grounding_w2_box12_page.json"
)


class TestAnItemDoesNotStartOnThePreviousItemsRow:
    """A visual row printing a value twice for one field is one row of the list
    printing it in its own column and once more somewhere else. The earlier item
    takes one of them; the other carries the next item's values only because the
    row does, so the next item starts on a later row carrying them all."""

    def test_the_w2_box_12_rows_each_land_on_their_own_row(self):
        page = json.loads(_W2_PAGE.read_text())
        rows = [
            {"code": "A", "amount": "$500.00"},
            {"code": "C", "amount": "$1500.00"},
            {"code": "A", "amount": "$500.00"},
            {"code": "B", "amount": "$1000.00"},
        ]
        assessment: dict = {
            "codes": [{f: {"confidence": 0.9} for f in r} for r in rows]
        }
        g.ground_assessment_geometry(
            assessment, {"codes": rows}, {1: page}, geometry_mode="ocr_only"
        )
        # The printed rows of box 12a-12d, and the code and amount columns.
        row_tops = [0.2277, 0.2609, 0.2958, 0.3248]
        for i, leaf in enumerate(assessment["codes"]):
            for field, left in (("code", 0.78), ("amount", 0.85)):
                box = leaf[field]["geometry"][0]["boundingBox"]
                assert box["top"] == pytest.approx(row_tops[i], abs=0.004), (i, field)
                assert left <= box["left"] <= left + 0.03, (i, field)

    def test_a_second_line_on_the_previous_items_row_is_passed_over(self):
        rows = [{"N": "Ann", "S": "Open"}, {"N": "Ann", "S": "Open"}]
        lines = [
            _line("Open", 0.1, 0.1),
            _line("Ann", 0.4, 0.1),
            _line("Open", 0.7, 0.1),
            _line("Ann", 0.4, 0.2),
            _line("Open", 0.7, 0.2),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["S"])
        assert boxes[1]["S"][2] == pytest.approx(0.2)

    def test_items_printed_side_by_side_keep_the_row(self):
        # No later row carries the second item's values: it is the row's other
        # line, a list laid out across the page.
        rows = [
            {"N": "Ann", "C": "Rome", "S": "Open"},
            {"N": "Bea", "C": "Oslo", "S": "Open"},
        ]
        lines = [
            _line("Ann Rome Open", 0.1, 0.1, width=0.3),
            _line("Bea Oslo Open", 0.6, 0.1, width=0.3),
            _line("Bea Open", 0.1, 0.3, width=0.3),
        ]
        boxes = _ground_list(rows, {1: lines}, fields=["S"])
        assert [b["S"][1:] for b in boxes] == [
            (0.1, pytest.approx(0.1)),
            (0.6, pytest.approx(0.1)),
        ]

    def test_without_row_values_the_row_is_not_passed_over(self):
        # Nothing says which row is the second item's, so the walk keeps taking
        # lines in reading order.
        rows = [{"S": "Open"}, {"S": "Open"}]
        lines = [
            _line("Open", 0.1, 0.1),
            _line("Open", 0.6, 0.1),
            _line("Open", 0.1, 0.3),
        ]
        boxes = _ground_list(rows, {1: lines})
        assert [b["S"][1:] for b in boxes] == [
            (0.1, pytest.approx(0.1)),
            (0.6, pytest.approx(0.1)),
        ]
