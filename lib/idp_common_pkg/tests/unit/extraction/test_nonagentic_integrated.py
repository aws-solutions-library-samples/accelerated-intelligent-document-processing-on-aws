# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Non-agentic (simple) integrated confidence — 1S-TopK.

The simple extraction path, when ``confidence.mode == integrated``, uses the
1S-TopK prompt: the model returns, per field, its top-K guesses with
probabilities (``G1/P1`` … ``GK/PK``) in ONE inference. These lock in:
  - a TopK candidate response is split (``G1`` -> inference_result, ``P1`` ->
    the ``_integrated_field_assessment`` metering marker) so the standalone
    Assessment step is skipped instead of double-billing, with the full
    candidate set stashed in ``_topk_candidates`` for audit;
  - list/array fields resolve per-row/per-column;
  - a flat response (no G1/P1 candidates) passes through untouched so the
    standalone Assessment step runs as the fallback;
  - the shared threshold-enrichment attaches confidence_threshold + alerts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from idp_common.assessment.batching import enrich_assessment_with_thresholds
from idp_common.assessment.service import AssessmentCoreResult
from idp_common.config.models import IDPConfig
from idp_common.extraction.service import ExtractionService


def _svc():
    cfg = IDPConfig(
        **{
            "extraction": {
                "mode": "simple",
                "agentic": {"enabled": False},
                "confidence": {"mode": "integrated"},
            }
        }
    )
    svc = ExtractionService(config=cfg)
    svc._class_schema = {}
    return svc


def test_topk_scalar_split_moves_confidence_to_metering():
    # Each field is a {G1, P1, ...} candidate object. G1 -> value, P1 -> confidence.
    svc = _svc()
    svc._class_schema = {"properties": {"Agency": {}, "Total": {"type": "number"}}}
    metering = {}
    parsed = {
        "Agency": {"G1": "ACME", "P1": 0.9, "G2": "ACMY", "P2": 0.1},
        "Total": {"G1": "100", "P1": 0.7},
    }
    values = svc._split_inline_confidence(parsed, metering)
    assert values == {"Agency": "ACME", "Total": 100.0}  # number coerced
    assert metering["_integrated_field_assessment"]["Agency"]["confidence"] == 0.9
    assert metering["_integrated_field_assessment"]["Total"]["confidence"] == 0.7
    # Raw candidates preserved for audit.
    assert metering["_topk_candidates"]["Agency"]["G2"] == "ACMY"


def test_topk_list_split_resolves_per_row():
    # Direct-array TopK: each row's sub-attributes are {G1, P1, ...} candidates.
    svc = _svc()
    svc._class_schema = {
        "properties": {
            "Items": {"type": "array", "items": {"properties": {"rate": {}}}}
        }
    }
    metering = {}
    parsed = {
        "Items": [
            {"rate": {"G1": "5", "P1": 0.8}},
            {"rate": {"G1": "6", "P1": 0.6}},
        ]
    }
    values = svc._split_inline_confidence(parsed, metering)
    assert values == {"Items": [{"rate": "5"}, {"rate": "6"}]}
    assess = metering["_integrated_field_assessment"]["Items"]
    assert assess[0]["rate"]["confidence"] == 0.8
    assert assess[1]["rate"]["confidence"] == 0.6


def test_topk_confidence_leaves_have_no_threshold():
    # The resolver emits confidence-only leaves; thresholds are attached later by
    # the shared enricher (single source of truth for thresholds).
    svc = _svc()
    svc._class_schema = {"properties": {"Agency": {}}}
    metering = {}
    svc._split_inline_confidence({"Agency": {"G1": "ACME", "P1": 0.9}}, metering)
    leaf = metering["_integrated_field_assessment"]["Agency"]
    assert leaf == {"confidence": 0.9}
    assert "confidence_threshold" not in leaf


def test_flat_response_passes_through_no_marker():
    # No G1/P1 candidates -> not TopK; pass through and let the standalone
    # Assessment step run as the fallback.
    svc = _svc()
    metering = {}
    parsed = {"Agency": "ACME", "Total": "100"}
    values = svc._split_inline_confidence(parsed, metering)
    assert values == parsed
    assert "_integrated_field_assessment" not in metering
    assert "_topk_candidates" not in metering


def test_enrichment_attaches_thresholds_and_alerts():
    schema = {
        "properties": {
            "Agency": {"x-aws-idp-confidence-threshold": "0.8"},
            "Items": {"type": "array"},
        }
    }
    assessment = {
        "Agency": {"confidence": 0.7, "confidence_reason": "faint"},
        "Items": [{"rate": {"confidence": 0.95}}],
    }
    enriched, alerts = enrich_assessment_with_thresholds(assessment, schema, 0.9)
    assert enriched["Agency"]["confidence_threshold"] == 0.8
    assert enriched["Items"][0]["rate"]["confidence_threshold"] == 0.9
    # Agency 0.7 < 0.8 -> alert; Items rate 0.95 >= 0.9 -> no alert
    assert any(a["attribute_name"] == "Agency" for a in alerts)
    assert not any(a["attribute_name"].startswith("Items") for a in alerts)


class _TruncateOverN:
    """Fake AssessmentService for the integrated missing-row retry: truncates any
    call carrying more than ``max_rows`` rows (mimicking Nova Lite overflowing its
    output cap on an llm-geometry batch), scores cleanly otherwise."""

    def __init__(self, *, region=None, config=None, max_rows=2):
        self.max_rows = max_rows
        self.calls: list[int] = []

    def _resolve_confidence_escalation_model(self, class_label):
        # No escalation model configured for this fake — the ladder stays at
        # token-aware shrink + same-model retry (what this test exercises).
        return None

    def assess_results(
        self,
        *,
        class_label,
        extraction_results,
        document_text,
        page_images,
        ocr_text_confidence="",
        model_id_override=None,
    ):
        (field,) = [k for k, v in extraction_results.items() if isinstance(v, list)]
        rows = extraction_results[field]
        self.calls.append(len(rows))
        if len(rows) > self.max_rows:
            return AssessmentCoreResult(
                enhanced_assessment={field: {"confidence": 0.5}},
                parsing_succeeded=False,
                truncated=True,
                duration_seconds=1.0,
            )
        return AssessmentCoreResult(
            enhanced_assessment={field: [{"rate": {"confidence": 0.9}} for _ in rows]},
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=1.0,
        )


def test_integrated_retry_splits_on_truncation():
    """Simple + integrated: rows the inline pass left unscored are re-assessed,
    and a retry chunk the confidence model TRUNCATES is recursively split until it
    fits — so integrated mode gets the same recovery as the separate path."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    section_info = SimpleNamespace(class_label="invoice")

    # 5 rows extracted; the inline pass scored none (all null placeholders).
    extracted = {"Items": [{"rate": str(i)} for i in range(5)]}
    merged = {
        "Items": [{"rate": {"confidence": None}} for _ in range(5)],
    }

    fake = _TruncateOverN(max_rows=2)
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        out, alerts, split_stats = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )

    # Every row recovered a real confidence via adaptive splitting.
    assert all(row["rate"]["confidence"] == 0.9 for row in out["Items"])
    assert split_stats is not None
    assert split_stats["truncated_calls"] >= 1
    assert split_stats["splits"] >= 1
    assert split_stats["unrecoverable_rows"] == 0
    # A too-large retry chunk was shrunk to <= max_rows.
    assert any(c <= 2 for c in fake.calls)


class _ScoresWhateverItIsAsked:
    """Confidence stand-in that answers about every field handed to it.

    Unlike ``_TruncateOverN`` it does not assume the call carries a list field,
    because the scalar rung asks about non-list fields only.
    """

    def __init__(self):
        self.calls: list[list[str]] = []

    def assess_results(self, *, class_label, extraction_results, **kw):
        self.calls.append(list(extraction_results.keys()))
        assessment = {}
        for key, value in extraction_results.items():
            if isinstance(value, list):
                assessment[key] = [{"rate": {"confidence": 0.9}} for _ in value]
            else:
                assessment[key] = {"confidence": 0.93, "confidence_reason": "legible"}
        return AssessmentCoreResult(
            enhanced_assessment=assessment,
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=0.1,
        )

    def _resolve_confidence_escalation_model(self, class_label: str):
        return None


class _ScoresWithEscalation(_ScoresWhateverItIsAsked):
    def _resolve_confidence_escalation_model(self, class_label: str):
        return "us.amazon.nova-pro-v1:0"


def test_integrated_retry_reserves_the_fields_that_ride_every_call():
    """Every integrated retry call carries the rest of the section unsliced
    (``_retry_missing_rows`` slices only the target field), so both the primary
    and the escalation batch must be sized with that rest reserved as the fixed
    part of the call's output — the same rule the separate path follows."""
    from idp_common.assessment import batching

    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    # Bounding-box geometry, so a call sized without it is distinguishable.
    svc.config.extraction.geometry.mode = "llm_grounded"
    svc.config.extraction.confidence.model = "us.amazon.nova-lite-v1:0"
    section_info = SimpleNamespace(class_label="invoice")
    extracted = {
        "Items": [{"rate": str(i)} for i in range(5)],
        "InvoiceNumber": "INV-1",
        "Fees": [{"rate": "1"}],
    }
    merged = {
        "Items": [{"rate": {"confidence": None}} for _ in range(5)],
        "InvoiceNumber": {"confidence": 0.9},
        "Fees": [{"rate": {"confidence": 0.9}}],
    }
    real = batching.compute_token_aware_batch_size
    with (
        patch(
            "idp_common.assessment.service.AssessmentService",
            return_value=_ScoresWithEscalation(),
        ),
        patch.object(batching, "compute_token_aware_batch_size", wraps=real) as sizer,
    ):
        svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )
    expected = {"InvoiceNumber": "INV-1", "Fees": [{"rate": "1"}]}
    fixed_seen = [c.kwargs.get("fixed_results") for c in sizer.call_args_list]
    # One primary and one escalation sizing for the one field with missing rows,
    # each for its own model and both under the configured geometry.
    assert fixed_seen == [expected, expected]
    assert [c.args[0] for c in sizer.call_args_list] == [
        "us.amazon.nova-lite-v1:0",
        "us.amazon.nova-pro-v1:0",
    ]
    assert [c.args[2] for c in sizer.call_args_list] == ["llm_grounded"] * 2


def test_integrated_retry_sends_the_rows_alone_when_the_rest_does_not_fit():
    """#2805 on the integrated path. When the rest of the section leaves no room
    for one row under the confidence model's cap, a retry call carrying it would
    truncate every time. The rung keeps only the target field's rows, so it sends
    those rows on their own, and every missing row is scored by exactly one call."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    svc.config.extraction.geometry.mode = "ocr_only"
    svc.config.extraction.confidence.model = "us.amazon.nova-lite-v1:0"
    section_info = SimpleNamespace(class_label="invoice")
    # 250 scalars x 40 = 10,000 estimated tokens: the cap of Nova Lite on its own.
    scalars = {f"F{i}": f"v{i}" for i in range(250)}
    extracted = {"Items": [{"rate": str(i)} for i in range(5)], **scalars}
    merged = {
        "Items": [{"rate": {"confidence": None}} for _ in range(5)],
        **{k: {"confidence": 0.9} for k in scalars},
    }
    fake = _ScoresWhateverItIsAsked()
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        out, _alerts, _stats = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )
    assert fake.calls == [["Items"]]
    assert all(r["rate"]["confidence"] == 0.9 for r in out["Items"])


class _EscalatesToHaiku(_ScoresWhateverItIsAsked):
    def _resolve_confidence_escalation_model(self, class_label: str):
        return "us.anthropic.claude-3-haiku-20240307-v1:0"


def test_integrated_retry_keeps_the_one_row_floor_for_a_smaller_escalation_cap():
    """Nova Pro fits 170 scalars beside a row; the 8,192-token escalation model
    does not. Its batch must stay at one row rather than become 0, which the
    ladder reads as "use the primary model's batch size"."""
    from idp_common.assessment import batching

    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    svc.config.extraction.geometry.mode = "ocr_only"
    svc.config.extraction.confidence.model = "us.amazon.nova-pro-v1:0"
    section_info = SimpleNamespace(class_label="invoice")
    scalars = {f"F{i}": f"v{i}" for i in range(170)}
    extracted: dict[str, Any] = {
        "Items": [{"a": "1", "b": "2", "c": str(i)} for i in range(20)]
    }
    extracted.update(scalars)
    merged = {
        "Items": [{"a": {"confidence": None}} for _ in range(20)],
        **{k: {"confidence": 0.9} for k in scalars},
    }
    real = batching._retry_missing_rows
    with (
        patch(
            "idp_common.assessment.service.AssessmentService",
            return_value=_EscalatesToHaiku(),
        ),
        patch.object(batching, "_retry_missing_rows", wraps=real) as ladder,
    ):
        svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )
    assert ladder.call_args.kwargs["batch_size"] == 14
    assert ladder.call_args.kwargs["escalation_batch_size"] == 1


def test_integrated_recovers_a_scalar_only_class():
    """#1474 on the integrated path. The early return here was taken whenever no
    LIST field had missing rows, and its own comment named the consequence —
    "scalar-only classes always land here" — so a populated scalar the inline
    pass omitted reached no recovery rung at all. Integrated mode is the likelier
    place to meet one: a single-shot call crams values and confidence together
    and drops whatever does not fit."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    section_info = SimpleNamespace(class_label="form")

    extracted = {"FormId": "1046835", "Department": "Chicago Police Department"}
    merged = {"FormId": {"confidence": 0.98}}

    fake = _ScoresWhateverItIsAsked()
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        out, _alerts, split_stats = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )

    assert fake.calls == [["Department"]], "the rung must ask about only the gap"
    assert out["Department"]["confidence"] == 0.93
    assert out["FormId"]["confidence"] == 0.98
    assert split_stats is not None
    assert split_stats["fields_recovered_by_retry"] == 1
    assert split_stats["unrecoverable_fields"] == 0


def test_integrated_makes_no_call_for_an_unpopulated_scalar():
    """An absent value needs no confidence; demanding one would put a model call
    on every sparsely-populated form."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    section_info = SimpleNamespace(class_label="form")

    extracted = {"FormId": "1046835", "SubmitterId": None, "Notes": ""}
    merged = {"FormId": {"confidence": 0.98}}

    fake = _ScoresWhateverItIsAsked()
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        _out, _alerts, split_stats = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )

    assert fake.calls == []
    assert split_stats is None


def test_integrated_retry_noop_when_nothing_missing():
    """No unscored rows -> no assessment calls, no split_stats."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    section_info = SimpleNamespace(class_label="invoice")

    extracted = {"Items": [{"rate": "1"}]}
    merged = {"Items": [{"rate": {"confidence": 0.95}}]}

    fake = _TruncateOverN()
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        out, alerts, split_stats = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )

    assert fake.calls == []
    assert split_stats is None
    assert out["Items"][0]["rate"]["confidence"] == 0.95


# --------------------------------------------------------------------------
# Ordering: the confidence split must run BEFORE coercion + validation
#
# Found in review of #694. Coercion and validation were invoked one block too
# early, so on the simple + `confidence.mode: integrated` combination they saw
# the raw 1S-TopK dict -- {field: {"G1": ..., "P1": ...}} -- instead of resolved
# values. Consequences on the SHIPPED defaults (validation on, fail_action=warn):
# coercion refused every field as a type-family mismatch (a silent no-op that
# also filled metadata.coercion with junk), and validation reported 100% of
# fields as failing, burying the real violations it exists to surface. Under
# `reject` every section failed; under `escalate` every field of every section
# was re-extracted with the stronger model.
#
# These tests exercise the real ordering through _invoke_extraction_model rather
# than asserting on the two helpers in isolation, because the bug WAS the order.
# --------------------------------------------------------------------------

TOPK_SCHEMA = {
    "type": "object",
    "properties": {
        "vendor": {"type": "string"},
        "amount": {"type": "number"},
        "due_date": {"type": "string", "format": "date"},
    },
}


def _integrated_svc(**validation):
    cfg = IDPConfig(
        **{
            "extraction": {
                "mode": "simple",
                "agentic": {"enabled": False},
                "confidence": {"mode": "integrated"},
                "validation": validation or {},
            }
        }
    )
    svc = ExtractionService(config=cfg)
    svc._class_schema = TOPK_SCHEMA
    svc._class_label = "invoice"
    return svc


def _bedrock_response(payload: str):
    return {
        "response": {
            "output": {"message": {"content": [{"text": payload}]}},
            "stopReason": "end_turn",
        },
        "metering": {"x/bedrock/m": {"inputTokens": 1, "outputTokens": 1}},
    }


def _section_info():
    from idp_common.extraction.service import SectionInfo

    return SectionInfo(
        class_label="invoice",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="b",
        output_key="k",
        output_uri="s3://b/k",
        start_page=1,
        end_page=1,
    )


# A realistic 1S-TopK response: every field is a candidate object, and the top
# guesses carry exactly the formatting problems coercion exists to repair.
TOPK_PAYLOAD = (
    '{"vendor": {"G1": "ACME", "P1": 0.95, "G2": "ACNE", "P2": 0.05},'
    ' "amount": {"G1": "$1,234.00", "P1": 0.9},'
    ' "due_date": {"G1": "March 15, 2024", "P1": 0.8}}'
)


def test_coercion_repairs_the_resolved_values_not_the_candidate_objects():
    svc = _integrated_svc(enabled=True)
    with patch(
        "idp_common.bedrock.invoke_model", return_value=_bedrock_response(TOPK_PAYLOAD)
    ):
        result = svc._invoke_extraction_model([{"text": "p"}], "sys", _section_info())

    # The split resolved G1 -> value, then coercion repaired the values.
    assert result.extracted_fields == {
        "vendor": "ACME",
        "amount": 1234.0,
        "due_date": "2024-03-15",
    }
    coercion = svc._pending_coercion_metadata
    assert coercion is not None, "coercion must actually run in integrated mode"
    # And it repaired rather than refused: a type_family_mismatch on every field
    # was the signature of running before the split.
    assert not coercion.get("refusals"), coercion


def test_validation_is_clean_in_integrated_mode():
    """Before the fix this reported every field as failing on every section."""
    svc = _integrated_svc(enabled=True)
    with patch(
        "idp_common.bedrock.invoke_model", return_value=_bedrock_response(TOPK_PAYLOAD)
    ):
        svc._invoke_extraction_model([{"text": "p"}], "sys", _section_info())

    validation = svc._pending_validation_metadata
    assert validation is not None
    assert validation["valid"] is True, validation


def test_reject_does_not_fail_every_integrated_section():
    """`reject` on the pre-split dict failed 100% of sections, every document."""
    svc = _integrated_svc(enabled=True, fail_action="reject")
    with patch(
        "idp_common.bedrock.invoke_model", return_value=_bedrock_response(TOPK_PAYLOAD)
    ):
        result = svc._invoke_extraction_model([{"text": "p"}], "sys", _section_info())
    assert result.parsing_succeeded is True


def test_escalate_spends_nothing_when_the_resolved_values_are_valid():
    """The costly one: every field of every section was being re-extracted."""
    svc = _integrated_svc(
        enabled=True, fail_action="escalate", escalation_model="us.big-model"
    )
    with patch(
        "idp_common.bedrock.invoke_model", return_value=_bedrock_response(TOPK_PAYLOAD)
    ) as spy:
        svc._invoke_extraction_model([{"text": "p"}], "sys", _section_info())
        # Exactly one call: the extraction itself. No escalation.
        assert spy.call_count == 1, [
            c.kwargs.get("model_id") for c in spy.call_args_list
        ]
    assert svc._pending_validation_metadata is not None
    assert svc._pending_validation_metadata["escalated"] is False


def test_confidence_still_reaches_metering_after_the_reorder():
    """Moving the split earlier must not lose what it was there to produce."""
    svc = _integrated_svc(enabled=True)
    with patch(
        "idp_common.bedrock.invoke_model", return_value=_bedrock_response(TOPK_PAYLOAD)
    ):
        result = svc._invoke_extraction_model([{"text": "p"}], "sys", _section_info())
    assessed = result.metering["_integrated_field_assessment"]
    assert assessed["vendor"]["confidence"] == 0.95
    assert assessed["amount"]["confidence"] == 0.9
    # The unresolved candidates are still stashed for audit.
    assert result.metering["_topk_candidates"]["vendor"]["G2"] == "ACNE"


def test_escalation_answering_in_candidate_shape_is_discarded():
    """The escalation prompt asks for plain values, but the model may not comply.

    The original content carries the top-K task prompt, so a candidate-shaped
    answer is a realistic failure. Merging it would write an object over an
    already-resolved value with the split long past, so the field would reach
    storage as {"G1": ...} and nothing downstream would unwrap it.
    """
    svc = _integrated_svc(
        enabled=True, fail_action="escalate", escalation_model="us.big-model"
    )
    # An unparseable date survives coercion, so validation fails and escalates.
    bad = (
        '{"vendor": {"G1": "ACME", "P1": 0.9},'
        ' "amount": {"G1": "10", "P1": 0.9},'
        ' "due_date": {"G1": "whenever", "P1": 0.5}}'
    )
    responses = [
        _bedrock_response(bad),
        # The escalation answers in the candidate shape instead of a plain value.
        _bedrock_response('{"due_date": {"G1": "2024-03-15", "P1": 0.99}}'),
    ]
    with patch("idp_common.bedrock.invoke_model", side_effect=responses):
        result = svc._invoke_extraction_model([{"text": "p"}], "sys", _section_info())

    # Original kept: a wrong-but-flat value beats a shape nothing can read.
    assert result.extracted_fields["due_date"] == "whenever"
    assert not isinstance(result.extracted_fields["due_date"], dict)


def test_integrated_retry_returns_the_regenerated_global_surface():
    """The alerts the retry returns are rebuilt from the FINAL spliced
    assessment (globally-indexed paths over the full merged list), not the
    slice-relative alerts accumulated while retrying the missing subset
    (upstream #813). Row 3 is the low-confidence one in the final list; a
    surface derived from the retried-subset enumeration could not name it 3."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    svc._class_schema = {
        "properties": {
            "Items": {
                "type": "array",
                "items": {"type": "object", "properties": {"rate": {}}},
            }
        }
    }
    section_info = SimpleNamespace(class_label="invoice")

    # Rows 0-2 already scored confidently inline; rows 3-4 are unscored
    # placeholders, so ONLY they are retried (a subset whose local indexes
    # are 0 and 1). The retry scores row 3 low.
    extracted = {"Items": [{"rate": str(i)} for i in range(5)]}
    merged = {
        "Items": [
            {"rate": {"confidence": 0.95}},
            {"rate": {"confidence": 0.95}},
            {"rate": {"confidence": 0.95}},
            {"rate": {"confidence": None}},
            {"rate": {"confidence": None}},
        ],
    }

    class _ScoresRow3Low(_TruncateOverN):
        def assess_results(self, **kw):
            result = super().assess_results(**kw)
            rows = kw["extraction_results"].get("Items", [])
            for i, row in enumerate(rows):
                if row.get("rate") == "3":
                    result.enhanced_assessment["Items"][i]["confidence"] = 0.4
            return result

    fake = _ScoresRow3Low()
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        out, alerts, _split = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )

    assert out["Items"][3]["rate"]["confidence"] == 0.4
    paths = [a["attribute_name"] for a in alerts]
    assert paths == ["Items[3].rate"], (
        f"expected the final-list index, got {paths} — Items[0]/Items[1] "
        "would mean the surface came from the retried subset's local "
        "enumeration instead of the final spliced assessment"
    )


def test_integrated_retry_expects_the_row_columns_the_schema_declares():
    """The integrated retry's recovery slices reconcile against the class schema,
    as the authoritative reconcile does. Each row also holds an off-schema
    ``memo`` that the placeholders mirror and no confidence answer scores; without
    the schema the slices expected ``memo`` too, so no answer could ever recover
    a row."""
    svc = _svc()
    svc._document_text = "doc"
    svc._page_images = []
    svc._class_schema = {
        "type": "object",
        "properties": {
            "Items": {
                "type": "array",
                "items": {"type": "object", "properties": {"rate": {"type": "string"}}},
            }
        },
    }
    section_info = SimpleNamespace(class_label="invoice")
    extracted = {"Items": [{"rate": str(i), "memo": "note"} for i in range(4)]}
    merged = {
        "Items": [
            {"rate": {"confidence": None}, "memo": {"confidence": None}}
            for _ in range(4)
        ]
    }
    fake = _ScoresWhateverItIsAsked()
    with patch("idp_common.assessment.service.AssessmentService", return_value=fake):
        out, _alerts, split_stats = svc._retry_missing_integrated_rows(
            merged_assessment=merged,
            extracted_fields=extracted,
            section_info=section_info,
        )
    assert all(row["rate"]["confidence"] == 0.9 for row in out["Items"])
    assert all("memo" not in row for row in out["Items"])
    assert split_stats is not None
    assert split_stats["unrecoverable_rows"] == 0
