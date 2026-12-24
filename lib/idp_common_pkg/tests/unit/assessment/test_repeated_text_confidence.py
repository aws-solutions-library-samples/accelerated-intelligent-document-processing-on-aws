# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A list-row score read off another line with the same text is reconciled.

The confidence prompt's OCR table carries text and confidence but no positions,
so when a short value is printed more than once with different OCR confidences
the model can copy the wrong line's figure. On a W-2, box 12's vertical "Code"
label is read as single-letter lines, and the code ``C`` (98.9) was scored 0.786,
the label letter's figure, putting it under the review threshold.

The unit tests pin the rule in ``idp_common.assessment.repeated_text_confidence``;
the wiring tests drive each place that grounds a separate-pass assessment — the
standalone Assessment step, the in-shard grounding of the agentic path and its
merge — so dropping the reconciliation, or the alert rebuild, at any one of them
fails here. The model is mocked throughout.
"""

from __future__ import annotations

import copy
import json
from typing import Any
from unittest.mock import patch

import pytest

from idp_common.assessment.repeated_text_confidence import (
    CONFIDENCE_SOURCE_GROUNDED_LINE,
    RECONCILED_REASON,
    apply_reconciled_alerts,
    reconcile_repeated_text_confidence,
)
from idp_common.models import Document, Page, Section, Status

pytestmark = pytest.mark.unit


def _line(text: str, conf: float, left: float, top: float, width: float = 0.012):
    return {
        "text": text,
        "confidence": conf,
        "geometry": {
            "boundingBox": {"left": left, "top": top, "width": width, "height": 0.01}
        },
    }


# Box 12 of the W-2 the defect was seen on, with the confidences Textract gave it:
# the label column's letters at left 0.765, the codes at 0.784-0.794.
LABEL_C_12A = _line("C", 73.0, 0.765, 0.222)
CODE_A_12A = _line("A", 99.7, 0.788, 0.228)
AMOUNT_12A = _line("$500.00", 100.0, 0.861, 0.228, 0.057)
LABEL_C_12B = _line("C", 78.6, 0.765, 0.255)
CODE_C_12B = _line("C", 98.9, 0.784, 0.261)
AMOUNT_12B = _line("$1500.00", 99.9, 0.862, 0.259, 0.066)
LABEL_A_LOWER = _line("a", 45.8, 0.765, 0.2278, 0.004)
CODE_A_12C = _line("A", 99.7, 0.788, 0.296)
AMOUNT_12C = _line("$500.00", 100.0, 0.859, 0.293, 0.057)


def _page_data() -> dict[int, dict[str, Any]]:
    return {
        1: {
            "geometryAvailable": True,
            "lines": [
                LABEL_C_12A,
                LABEL_A_LOWER,
                AMOUNT_12A,
                CODE_A_12A,
                LABEL_C_12B,
                CODE_C_12B,
                AMOUNT_12B,
                CODE_A_12C,
                AMOUNT_12C,
            ],
        }
    }


def _box(line: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"boundingBox": dict(line["geometry"]["boundingBox"]), "page": 1}]


def _leaf(conf: float, line: dict[str, Any] | None, reason: str | None = None):
    leaf: dict[str, Any] = {"confidence": conf, "confidence_threshold": 0.8}
    if reason:
        leaf["confidence_reason"] = reason
    if line is not None:
        leaf["geometry"] = _box(line)
        leaf["geometry_source"] = "ocr"
        leaf["ocr_confidence"] = line["confidence"] / 100
    return leaf


EXTRACTION = {
    "codes": [
        {"code": "A", "amount": "$500.00"},
        {"code": "C", "amount": "$1500.00"},
        {"code": "A", "amount": "$500.00"},
    ]
}


def _assessment(code_1: float = 0.786, line_1: dict | None = CODE_C_12B) -> dict:
    """The assessment as grounding leaves it: every box on the right line."""
    return {
        "codes": [
            {"code": _leaf(0.997, CODE_A_12A), "amount": _leaf(1.0, AMOUNT_12A)},
            {
                "code": _leaf(code_1, line_1, "OCR confidence 78.6% for C"),
                "amount": _leaf(0.999, AMOUNT_12B),
            },
            {"code": _leaf(0.997, CODE_A_12C), "amount": _leaf(1.0, AMOUNT_12C)},
        ]
    }


class TestReconcileRule:
    def test_a_score_copied_from_another_line_takes_the_grounded_lines(self):
        assessment = _assessment()
        changes = reconcile_repeated_text_confidence(
            assessment, EXTRACTION, _page_data()
        )
        leaf = assessment["codes"][1]["code"]
        assert leaf["confidence"] == 0.989
        assert leaf["model_confidence"] == 0.786
        assert leaf["confidence_source"] == CONFIDENCE_SOURCE_GROUNDED_LINE
        assert leaf["confidence_reason"] == RECONCILED_REASON
        assert changes == [
            {
                "attribute_name": "codes[1].code",
                "confidence": 0.989,
                "model_confidence": 0.786,
                "confidence_threshold": 0.8,
            }
        ]

    @pytest.mark.parametrize("copied", [0.786, 0.79, 0.78])
    def test_the_figure_is_recognised_at_two_decimals_too(self, copied):
        # Nova Lite wrote both 0.786 and 0.78 for this field on identical requests.
        assessment = _assessment(code_1=copied)
        reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
        assert assessment["codes"][1]["code"]["confidence"] == 0.989
        assert assessment["codes"][1]["code"]["model_confidence"] == copied

    @pytest.mark.parametrize("own", [0.989, 0.99, 0.98])
    def test_a_spelling_of_the_grounded_lines_figure_is_left_alone(self, own):
        assessment = _assessment(code_1=own)
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
            == []
        )
        assert assessment["codes"][1]["code"]["confidence"] == own

    def test_every_other_leaf_is_unchanged(self):
        before = _assessment()
        after = copy.deepcopy(before)
        reconcile_repeated_text_confidence(after, EXTRACTION, _page_data())
        for i, row in enumerate(before["codes"]):
            for key, leaf in row.items():
                if (i, key) != (1, "code"):
                    assert after["codes"][i][key] == leaf, (i, key)

    def test_it_lowers_a_score_as_readily_as_it_raises_one(self):
        # The model copied the code's 98.9 for the value grounded on the label's
        # 78.6: the grounded line is the evidence, whichever way it moves.
        assessment = _assessment(code_1=0.989, line_1=LABEL_C_12B)
        changes = reconcile_repeated_text_confidence(
            assessment, EXTRACTION, _page_data()
        )
        assert assessment["codes"][1]["code"]["confidence"] == 0.786
        assert [c["confidence"] for c in changes] == [0.786]

    def test_a_score_matching_no_line_is_the_models_own_judgement(self):
        assessment = _assessment(code_1=0.62)
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
            == []
        )
        assert assessment["codes"][1]["code"]["confidence"] == 0.62
        assert "model_confidence" not in assessment["codes"][1]["code"]

    def test_a_score_of_one_is_never_read_as_copied(self):
        page_data = _page_data()
        page_data[1]["lines"].append(_line("C", 100.0, 0.5, 0.9))
        assessment = _assessment(code_1=1.0)
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, page_data) == []
        )
        assert assessment["codes"][1]["code"]["confidence"] == 1.0

    def test_a_line_that_is_not_the_value_verbatim_is_not_evidence(self):
        # Grounding matches case-insensitively, so a value "A" can be boxed on the
        # label letter "a"; that line's 45.8 is not a confidence for "A".
        assessment = _assessment()
        assessment["codes"][2]["code"] = _leaf(0.997, LABEL_A_LOWER)
        reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
        assert assessment["codes"][2]["code"]["confidence"] == 0.997

    def test_a_value_printed_once_is_left_alone(self):
        # The model's 0.786 matches a line, but not one holding the value, so there
        # is no other occurrence it could have confused this one with.
        page_data = _page_data()
        page_data[1]["lines"] = [
            ln for ln in page_data[1]["lines"] if ln["text"] != "C" or ln is CODE_C_12B
        ] + [_line("Code", 78.6, 0.765, 0.255)]
        assessment = _assessment()
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, page_data) == []
        )

    def test_scalars_are_left_alone(self):
        assessment = {"code": _leaf(0.786, CODE_C_12B)}
        assert (
            reconcile_repeated_text_confidence(assessment, {"code": "C"}, _page_data())
            == []
        )
        assert assessment["code"]["confidence"] == 0.786

    def test_an_ungrounded_leaf_is_left_alone(self):
        assessment = _assessment(line_1=None)
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
            == []
        )

    def test_a_leaf_without_a_threshold_is_left_alone(self):
        # Its alert could not be rebuilt, and a score that disagrees with its
        # alert is worse than an uncorrected score.
        assessment = _assessment()
        del assessment["codes"][1]["code"]["confidence_threshold"]
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
            == []
        )

    def test_a_second_pass_changes_nothing(self):
        assessment = _assessment()
        reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
        once = copy.deepcopy(assessment)
        assert (
            reconcile_repeated_text_confidence(assessment, EXTRACTION, _page_data())
            == []
        )
        assert assessment == once

    @pytest.mark.parametrize("page_data", [{}, {1: None}, {1: {"lines": None}}])
    def test_missing_page_data_reconciles_nothing(self, page_data):
        assert (
            reconcile_repeated_text_confidence(_assessment(), EXTRACTION, page_data)
            == []
        )


class TestApplyReconciledAlerts:
    def _change(self, conf: float, threshold: float = 0.8) -> dict:
        return {
            "attribute_name": "codes[1].code",
            "confidence": conf,
            "model_confidence": 0.786,
            "confidence_threshold": threshold,
        }

    def test_a_raised_score_drops_its_alert_and_keeps_the_rest_in_order(self):
        other = {
            "attribute_name": "codes[3].code",
            "confidence": 0.5,
            "confidence_threshold": 0.8,
        }
        stale = {
            "attribute_name": "codes[1].code",
            "confidence": 0.786,
            "confidence_threshold": 0.8,
        }
        scalar = {
            "attribute_name": "employee_name",
            "confidence": 0.4,
            "confidence_threshold": 0.8,
        }
        assert apply_reconciled_alerts(
            [other, stale, scalar], [self._change(0.989)]
        ) == [
            other,
            scalar,
        ]

    def test_a_score_still_under_threshold_is_alerted_at_its_new_value(self):
        stale = {
            "attribute_name": "codes[1].code",
            "confidence": 0.786,
            "confidence_threshold": 0.8,
        }
        assert apply_reconciled_alerts([stale], [self._change(0.7)]) == [
            {
                "attribute_name": "codes[1].code",
                "confidence": 0.7,
                "confidence_threshold": 0.8,
            }
        ]

    def test_a_lowered_score_gains_an_alert(self):
        assert apply_reconciled_alerts(None, [self._change(0.786)]) == [
            {
                "attribute_name": "codes[1].code",
                "confidence": 0.786,
                "confidence_threshold": 0.8,
            }
        ]

    def test_no_changes_returns_the_alerts_unchanged(self):
        alerts = [
            {"attribute_name": "x", "confidence": 0.1, "confidence_threshold": 0.8}
        ]
        assert apply_reconciled_alerts(alerts, []) == alerts


# --------------------------------------------------------------------------- #
# Wiring. Grounding is patched to box every value on its right line, as the
# shipped grounding does on the W-2 page, so these tests pin the reconciliation
# and the alert rebuild at each call site rather than the grounding itself.
# --------------------------------------------------------------------------- #

_LINE_FOR = {
    (0, "code"): CODE_A_12A,
    (0, "amount"): AMOUNT_12A,
    (1, "code"): CODE_C_12B,
    (1, "amount"): AMOUNT_12B,
    (2, "code"): CODE_A_12C,
    (2, "amount"): AMOUNT_12C,
}


def _fake_ground(
    assessment, extraction, page_data, mode, schema, skip_grounded=False, **_bounds
):
    for i, row in enumerate(assessment.get("codes") or []):
        for key, leaf in row.items():
            line = _LINE_FOR[(i, key)]
            leaf["geometry"] = _box(line)
            leaf["geometry_source"] = "ocr"
            leaf["ocr_confidence"] = line["confidence"] / 100
    return assessment


_W2_CLASS = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "W2",
    "x-aws-idp-document-type": "W2",
    "type": "object",
    "properties": {
        "codes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "amount": {"type": "string"},
                },
            },
        }
    },
}


def _model_scores() -> dict[str, Any]:
    return {
        "codes": [
            {"code": {"confidence": 0.997}, "amount": {"confidence": 1.0}},
            {
                "code": {"confidence": 0.786, "confidence_reason": "OCR 78.6% for C"},
                "amount": {"confidence": 0.999},
            },
            {"code": {"confidence": 0.997}, "amount": {"confidence": 1.0}},
        ]
    }


def _names(alerts: list[dict[str, Any]]) -> list[str]:
    return [a["attribute_name"] for a in alerts]


class TestStandaloneAssessmentStep:
    def _run(self, ground=None, deadline_epoch=None):
        from idp_common.assessment.service import AssessmentService

        doc = Document(
            id="d",
            input_key="d.pdf",
            input_bucket="in",
            output_bucket="out",
            status=Status.ASSESSING,
        )
        doc.pages["1"] = Page(
            page_id="1",
            image_uri="s3://in/d.pdf/pages/1/image.jpg",
            parsed_text_uri="s3://in/d.pdf/pages/1/parsed.txt",
        )
        doc.sections.append(
            Section(
                section_id="1",
                classification="W2",
                page_ids=["1"],
                extraction_result_uri="s3://out/d.pdf/sections/1/result.json",
            )
        )
        extraction = {
            "document_class": {"type": "W2"},
            "inference_result": copy.deepcopy(EXTRACTION),
            "metadata": {"parsing_succeeded": True},
        }
        response = {
            "response": {
                "stopReason": "end_turn",
                "output": {
                    "message": {"content": [{"text": json.dumps(_model_scores())}]}
                },
            },
            "metering": {},
        }
        config = {
            "classes": [_W2_CLASS],
            "extraction": {"geometry": {"mode": "ocr_only"}},
            "hitl": {"confidence_threshold": 0.8},
            "assessment": {
                "model": "us.amazon.nova-lite-v1:0",
                "system_prompt": "You assess.",
                "task_prompt": (
                    "Assess {DOCUMENT_CLASS}: {ATTRIBUTE_NAMES_AND_DESCRIPTIONS} "
                    "{EXTRACTION_RESULTS} {DOCUMENT_TEXT}"
                ),
            },
        }
        svc = AssessmentService(region="us-west-2", config=config)
        with (
            patch("idp_common.s3.get_json_content", return_value=extraction),
            patch("idp_common.s3.get_text_content", return_value="Page 1 text"),
            patch("idp_common.image.prepare_image", return_value=b"img"),
            patch("idp_common.bedrock.invoke_model", return_value=response),
            patch("idp_common.s3.write_content") as write,
            patch("idp_common.metrics.put_metric"),
            patch(
                "idp_common.assessment.ocr_grounding.load_page_ocr_data",
                return_value=_page_data(),
            ),
            patch(
                "idp_common.assessment.ocr_grounding.ground_assessment_geometry",
                side_effect=ground or _fake_ground,
            ),
        ):
            result = svc.process_document_section(
                doc, "1", deadline_epoch=deadline_epoch
            )
        return result.sections[0], write.call_args.args[0]

    def test_grounding_works_to_the_deadline_less_the_reserve_and_says_so(self):
        """#2957: the standalone step bounds its grounding too, and a stop is
        reported in place of the generic geometry note."""
        from idp_common.assessment.ocr_grounding import (
            GEOMETRY_DEADLINE_CODE,
            GROUNDING_RESERVE_SECONDS,
        )

        seen = {}

        def stopping_ground(assessment, *args, deadline_epoch=None, outcome=None, **kw):
            seen["deadline"] = deadline_epoch
            outcome.stopped_at_deadline = True
            outcome.leaves_grounded, outcome.leaves_left = 1, 5
            return assessment

        section, written = self._run(ground=stopping_ground, deadline_epoch=10_000.0)
        assert seen["deadline"] == 10_000.0 - GROUNDING_RESERVE_SECONDS
        codes = [i.code for i in section.processing_issues]
        assert GEOMETRY_DEADLINE_CODE in codes
        assert "assessment_geometry_incomplete" not in codes

    def test_the_stored_score_and_alerts_use_the_grounded_line(self):
        section, written = self._run()
        leaf = written["explainability_info"][0]["codes"][1]["code"]
        assert leaf["confidence"] == 0.989
        assert leaf["model_confidence"] == 0.786
        assert "codes[1].code" not in _names(section.confidence_threshold_alerts)


class TestAgenticPaths:
    def _service(self):
        from idp_common.extraction.service import ExtractionService

        svc = ExtractionService(
            region="us-west-2",
            config={
                "extraction": {
                    "model": "us.amazon.nova-pro-v1:0",
                    "geometry": {"mode": "ocr_only"},
                },
                "classes": [_W2_CLASS],
            },
        )
        svc._class_schema = _W2_CLASS
        svc._integrated_assessment_enabled = lambda: False  # type: ignore[method-assign]
        return svc

    def _section_info(self):
        from idp_common.extraction.service import SectionInfo

        return SectionInfo(
            class_label="W2",
            sorted_page_ids=["1"],
            page_indices=[0],
            output_bucket="out",
            output_key="d.pdf/sections/1/result.json",
            output_uri="s3://out/d.pdf/sections/1/result.json",
            start_page=1,
            end_page=1,
        )

    def _enriched(self) -> dict[str, Any]:
        from idp_common.assessment.batching import enrich_assessment_with_thresholds

        enriched, alerts = enrich_assessment_with_thresholds(
            _model_scores(), _W2_CLASS, 0.8
        )
        assert _names(alerts) == ["codes[1].code"]
        return enriched

    def _patches(self):
        return (
            patch(
                "idp_common.assessment.ocr_grounding.load_page_ocr_data",
                return_value=_page_data(),
            ),
            patch(
                "idp_common.assessment.ocr_grounding.ground_assessment_geometry",
                side_effect=_fake_ground,
            ),
        )

    def test_merge_reconciles_and_rebuilds_the_alerts(self):
        svc = self._service()
        section = Section(section_id="1", classification="W2", page_ids=["1"])
        load, ground = self._patches()
        with load, ground:
            svc._attach_explainability(
                output_metadata={},
                merged_assessment=self._enriched(),
                merged_assessment_alerts=[
                    {
                        "attribute_name": "codes[1].code",
                        "confidence": 0.786,
                        "confidence_threshold": 0.8,
                    }
                ],
                extracted_fields=copy.deepcopy(EXTRACTION),
                document=Document(id="d", input_key="d.pdf"),
                section=section,
                section_info=self._section_info(),
            )
        assert svc._grounded_assessment["codes"][1]["code"]["confidence"] == 0.989
        assert section.confidence_threshold_alerts == []

    def test_merge_leaves_shard_local_alerts_alone(self):
        # Shard-local row indexes cannot be matched to a merged path; the shards
        # reconciled their own rows already.
        svc = self._service()
        section = Section(section_id="1", classification="W2", page_ids=["1"])
        alert = {
            "attribute_name": "codes[1].code",
            "confidence": 0.786,
            "confidence_threshold": 0.8,
        }
        load, ground = self._patches()
        with load, ground:
            svc._attach_explainability(
                output_metadata={},
                merged_assessment=self._enriched(),
                merged_assessment_alerts=[alert],
                extracted_fields=copy.deepcopy(EXTRACTION),
                document=Document(id="d", input_key="d.pdf"),
                section=section,
                section_info=self._section_info(),
                alert_rows_shard_local=True,
            )
        assert svc._grounded_assessment["codes"][1]["code"]["confidence"] == 0.786
        assert section.confidence_threshold_alerts == [alert]

    def test_shard_grounding_returns_what_it_reconciled(self):
        svc = self._service()
        assessment = self._enriched()
        load, ground = self._patches()
        with load, ground:
            changes = svc._ground_shard_assessment(
                assessment=assessment,
                extracted_fields=copy.deepcopy(EXTRACTION),
                payload={"page_start": 0, "page_end": 1},
                document=Document(id="d", input_key="d.pdf"),
                section_info=self._section_info(),
                geometry_mode="ocr_only",
            )
        assert assessment["codes"][1]["code"]["confidence"] == 0.989
        assert _names(changes) == ["codes[1].code"]

    def test_the_shard_runner_rebuilds_the_shards_alerts(self):
        import asyncio

        svc = self._service()
        svc._inshard_assessment_enabled = lambda: True  # type: ignore[method-assign]
        enriched = self._enriched()
        stale = {
            "attribute_name": "codes[1].code",
            "confidence": 0.786,
            "confidence_threshold": 0.8,
        }
        svc._assess_results_batched = lambda *a, **k: {  # type: ignore[method-assign]
            "assessment": enriched,
            "alerts": [stale],
            "metering": {},
            "parsing_succeeded": True,
        }
        load, ground = self._patches()
        with load, ground, patch("idp_common.assessment.service.AssessmentService"):
            runner = svc._build_assess_runner(
                self._section_info(), Document(id="d", input_key="d.pdf")
            )
            assert runner is not None
            result = asyncio.run(
                runner(
                    extracted_fields=copy.deepcopy(EXTRACTION),
                    payload={"page_start": 0, "page_end": 1},
                )
            )
        assert result["assessment"]["codes"][1]["code"]["confidence"] == 0.989
        assert result["alerts"] == []
