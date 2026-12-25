# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A document put in the input bucket is processed through to its results."""


def test_direct_upload(scenario):
    profile = scenario.install_profile()
    key = scenario.upload("invoice", profile)

    row = scenario.wait(key)

    assert row["PageCount"] == 1
    assert scenario.results(key) == [
        {"supplier": "Harbor Supplies", "invoice_number": "HS-1042", "total_due": 125.5}
    ]
    assert scenario.model.steps() == [
        "Classification",
        "Extraction",
        "Assessment",
        "Summarization",
    ]
