# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A document that cannot be read ends as failed, and asks the model nothing."""


def test_an_unreadable_document_fails(scenario):
    profile = scenario.install_profile()
    key = scenario.upload_bytes("broken.pdf", b"%PDF-1.7 not a document", profile)

    scenario.wait(key, "FAILED")

    assert scenario.states_entered(key)[-1] == "OCRStep"
    assert scenario.model.steps() == []
