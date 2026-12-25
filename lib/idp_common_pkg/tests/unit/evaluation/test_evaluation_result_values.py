# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Values the evaluation service computes, checked against figures worked out by hand.

Each test here was written against a specific small fault that the rest of the suite
let through (#3182): the false-alarm rate with ``fa - tn`` in its denominator, the
``recall`` key renamed, a confidence list shorter than its values indexed one past its
end, and the Stickler nullability shim not descending into an optional nested model.
The fixtures are chosen so that each fault changes the answer. For the false-alarm
rate that means ``fa`` and ``tn`` both above zero, because ``fa / (fa + tn)`` and
``fa / (fa - tn)`` agree whenever either is zero, which is every fixture the suite had.
"""

from typing import Optional

import pytest

from idp_common.evaluation.service import EvaluationService, _compute_derived_metrics
from idp_common.evaluation.stickler_backend.model_factory import (
    make_model_fields_nullable,
)

pytestmark = pytest.mark.unit


class TestDerivedMetrics:
    # tp=6, fp=3 (fa=1, fd=2), fn=2, tn=3: every rate is a fraction strictly
    # between 0 and 1, so no two formulas can agree by accident.
    COUNTS = dict(tp=6, fp=3, fn=2, tn=3, fa=1, fd=2)

    def test_every_rate_matches_its_formula_on_fractional_counts(self):
        metrics = _compute_derived_metrics(**self.COUNTS)

        assert metrics == pytest.approx(
            {
                "precision": 6 / 9,
                "recall": 6 / 8,
                "f1_score": 2 * (6 / 9) * (6 / 8) / ((6 / 9) + (6 / 8)),
                "accuracy": 9 / 14,
                "false_alarm_rate": 1 / 4,
                "false_discovery_rate": 2 / 8,
            }
        )

    def test_the_false_alarm_rate_divides_by_false_alarms_plus_true_negatives(self):
        # 1 / (1 + 3) = 0.25; with fa - tn in the denominator it would be -0.5.
        assert _compute_derived_metrics(tp=1, fp=1, fn=0, tn=3, fa=1)[
            "false_alarm_rate"
        ] == pytest.approx(0.25)

    def test_the_result_carries_exactly_the_six_named_metrics(self):
        assert set(_compute_derived_metrics(**self.COUNTS)) == {
            "precision",
            "recall",
            "f1_score",
            "accuracy",
            "false_alarm_rate",
            "false_discovery_rate",
        }


class TestRichValuesWithShortConfidenceList:
    def test_items_past_the_end_of_the_confidence_list_keep_their_plain_value(self):
        service = EvaluationService(region="us-west-2", config={"classes": []})
        inference = {"Charges": [{"Amount": "10"}, {"Amount": "20"}, {"Amount": "30"}]}
        # Confidence for the first row only: the other two have none.
        confidence = {"Charges": [{"Amount": {"confidence": 0.9}}]}

        rich = service._convert_to_rich_values(inference, confidence)

        assert rich["Charges"] == [
            {"Amount": {"_value": "10", "_confidence": 0.9}},
            {"Amount": "20"},
            {"Amount": "30"},
        ]


class TestNullableShimDescendsIntoOptionalNestedModels:
    def test_a_model_inside_an_optional_field_is_made_nullable(self):
        from stickler.structured_object_evaluator.models.structured_model import (
            StructuredModel,
        )

        class Address(StructuredModel):
            city: str

        class Applicant(StructuredModel):
            name: str
            address: Optional[Address] = None

        make_model_fields_nullable(Applicant)

        assert Address.model_fields["city"].annotation == Optional[str]
        # The consequence: a nested null no longer fails validation.
        parsed = Applicant.model_validate({"name": "x", "address": {"city": None}})
        assert parsed.address is not None and parsed.address.city is None
