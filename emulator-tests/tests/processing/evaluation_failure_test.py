# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A failed comparison with the expected values does not fail the document."""

EVALUATION = "patterns/unified/template.yaml#EvaluationFunction"


def test_the_document_keeps_its_results(scenario):
    profile = scenario.install_profile()
    # No document makes this handler raise, so the harness answers for it once.
    scenario.deployment.worker.fail_next(EVALUATION, "the comparison broke")

    key = scenario.upload("letter", profile)

    row = scenario.wait(key)
    assert row["EvaluationStatus"] == "FAILED"
    assert "RecordEvaluationFailureStep" in scenario.states_entered(key)
    assert scenario.results(key) == [
        {"sender": "Northwind Legal", "reference": "NL-2207"}
    ]
