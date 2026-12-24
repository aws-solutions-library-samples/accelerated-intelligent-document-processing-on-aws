# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#3035: a group field's confidence given back as a list is read as the group.

On the ExtractBench Pro ``drilling_report_bundle_01`` class, the ``assemblies``
group (``bha_1`` to ``bha_4``, each with ``vibration_feet``) came back from the
confidence model as a list. ``_finalize_assessment`` replaced it with one default
leaf of 0.5, which counts as scored, so the missing-field retry never re-asked
and the re-score after a correction-pass change failed the same way. The raw
replies were not kept, so the fixtures below are the list shapes a list answer
for that group can take: entries keyed by the group's fields, the whole group
wrapped in a one-element list, and one entry per field in schema order. The last
is read only for a group whose fields differ in shape: for ``assemblies`` every
entry fits every field, so an entry out of order would score the wrong field,
and such a list is left unscored (null), which the retry re-scores.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from idp_common.assessment.batching import (
    _missing_scalar_fields,
    assess_results_batched,
)
from idp_common.assessment.service import AssessmentService

pytestmark = pytest.mark.unit

_BHA = {
    "type": "object",
    "properties": {"vibration_feet": {"type": "integer"}},
}
#: The drilling report class, cut down to the group and one scalar.
DRILLING_CLASS = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "drilling_report_bundle_01",
    "x-aws-idp-document-type": "drilling_report_bundle_01",
    "type": "object",
    "properties": {
        "assemblies": {
            "type": "object",
            "properties": {f"bha_{n}": dict(_BHA) for n in range(1, 5)},
        },
        "total_vibration_feet": {"type": "integer"},
    },
}
_CONFIG = {
    "classes": [DRILLING_CLASS],
    "extraction": {"geometry": {"mode": "off"}},
    "assessment": {
        "model": "us.amazon.nova-lite-v1:0",
        "system_prompt": "You are a document assessment assistant.",
        "task_prompt": (
            "Assess {DOCUMENT_CLASS}: {ATTRIBUTE_NAMES_AND_DESCRIPTIONS} "
            "{EXTRACTION_RESULTS} {DOCUMENT_TEXT}"
        ),
    },
}
EXTRACTION = {
    "assemblies": {
        "bha_1": {"vibration_feet": 120},
        "bha_2": {"vibration_feet": 85},
        "bha_3": {"vibration_feet": 0},
        "bha_4": {"vibration_feet": 240},
    },
    "total_vibration_feet": 445,
}


def _leaf(confidence: float) -> dict[str, Any]:
    return {"confidence": confidence, "confidence_reason": "r"}


def _reply(assemblies: Any, total: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"assemblies": assemblies}
    if total is not None:
        body["total_vibration_feet"] = total
    return {
        "response": {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": json.dumps(body)}]}},
        },
        "metering": {},
    }


KEYED = [{f"bha_{n}": {"vibration_feet": _leaf(0.9 + n / 100)}} for n in range(1, 5)]
WRAPPED = [{f"bha_{n}": {"vibration_feet": _leaf(0.9 + n / 100)} for n in range(1, 5)}]
POSITIONAL = [{"vibration_feet": _leaf(0.9 + n / 100)} for n in range(1, 5)]
#: Three entries for four fields, keyed by nothing the group declares.
UNREADABLE = [{"feet": _leaf(0.9)}, {"feet": _leaf(0.9)}, {"feet": _leaf(0.9)}]


def _assess(*replies: dict[str, Any], extraction: dict[str, Any] | None = None):
    svc = AssessmentService(region="us-west-2", config=_CONFIG)
    with patch("idp_common.bedrock.invoke_model", side_effect=list(replies)):
        return svc.assess_results(
            class_label="drilling_report_bundle_01",
            extraction_results=extraction or EXTRACTION,
            document_text="BHA #1 120 ft ...",
            page_images=[],
        )


@pytest.mark.parametrize("shape", [KEYED, WRAPPED], ids=["keyed", "wrapped"])
def test_a_group_given_as_a_list_is_read_as_the_group(shape):
    result = _assess(_reply(shape, _leaf(0.99)))
    assemblies = result.enhanced_assessment["assemblies"]
    assert set(assemblies) == {"bha_1", "bha_2", "bha_3", "bha_4"}
    for n in range(1, 5):
        leaf = assemblies[f"bha_{n}"]["vibration_feet"]
        assert leaf["confidence"] == pytest.approx(0.9 + n / 100)
        assert "confidence_threshold" in leaf
    assert _missing_scalar_fields(result.enhanced_assessment, EXTRACTION) == []


def test_a_positional_list_is_not_read_when_the_fields_look_alike():
    """``bha_1`` to ``bha_4`` have one shape, so position is all that would say
    which entry is which; a reordered reply would score the wrong assembly."""
    result = _assess(_reply(POSITIONAL, _leaf(0.99)))
    assert result.enhanced_assessment["assemblies"]["confidence"] is None
    assert _missing_scalar_fields(result.enhanced_assessment, EXTRACTION) == [
        "assemblies"
    ]


def test_a_positional_list_is_read_when_each_field_has_its_own_shape():
    from idp_common.assessment.service import normalise_group_assessment

    group = {
        "type": "object",
        "properties": {
            "operator": {"type": "string"},
            "rig": {"type": "object", "properties": {"name": {"type": "string"}}},
            "crew": {"type": "array", "items": {"type": "string"}},
        },
    }
    read = normalise_group_assessment(
        [_leaf(0.91), {"name": _leaf(0.92)}, [_leaf(0.93)]], group, group
    )
    assert read == {
        "operator": _leaf(0.91),
        "rig": {"name": _leaf(0.92)},
        "crew": [_leaf(0.93)],
    }


def test_a_nested_group_given_as_a_list_is_read_too():
    nested = {
        "bha_1": [{"vibration_feet": _leaf(0.91)}],
        "bha_2": {"vibration_feet": _leaf(0.92)},
        "bha_3": {"vibration_feet": _leaf(0.93)},
        "bha_4": {"vibration_feet": _leaf(0.94)},
    }
    result = _assess(_reply(nested, _leaf(0.99)))
    leaf = result.enhanced_assessment["assemblies"]["bha_1"]["vibration_feet"]
    assert leaf["confidence"] == 0.91


def test_an_unreadable_list_is_left_unscored_not_given_a_default():
    result = _assess(_reply(UNREADABLE, _leaf(0.99)))
    leaf = result.enhanced_assessment["assemblies"]
    assert leaf["confidence"] is None
    # Unscored is what the missing-field retry acts on; a 0.5 counted as scored.
    assert _missing_scalar_fields(result.enhanced_assessment, EXTRACTION) == [
        "assemblies"
    ]


def test_the_retry_re_scores_the_group_when_its_reply_is_a_list():
    """The re-score after a correction is this retry, asked about the group only,
    so a list-shaped reply to it must be read rather than dropped."""
    svc = AssessmentService(region="us-west-2", config=_CONFIG)
    replies = [_reply(UNREADABLE, _leaf(0.99)), _reply(KEYED)]
    with patch("idp_common.bedrock.invoke_model", side_effect=replies) as invoke:
        out = assess_results_batched(
            svc,
            class_label="drilling_report_bundle_01",
            extraction_results=EXTRACTION,
            document_text="BHA #1 120 ft ...",
            page_images=[],
            batch_size=25,
            max_retries=2,
            geometry_mode="off",
        )
    assert invoke.call_count == 2
    assemblies = out["assessment"]["assemblies"]
    assert assemblies["bha_4"]["vibration_feet"]["confidence"] == pytest.approx(0.94)
    assert _missing_scalar_fields(out["assessment"], EXTRACTION) == []
    assert out["split_stats"]["fields_recovered_by_retry"] == 1
