# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A section too long for one call is extracted in parts, which are merged in order."""


def test_shards_are_extracted_apart_and_merged(scenario):
    profile = scenario.install_profile()
    key = scenario.upload("statement", profile)

    scenario.wait(key)

    assert "ExtractionShardMap" in scenario.states_entered(key)
    assert scenario.results(key) == [
        {
            "holder": "Dana Rivers",
            "transactions": [
                {"details": "Bus fare", "amount": 2.5},
                {"details": "Bookshop", "amount": 18.0},
                {"details": "Pharmacy", "amount": 7.25},
                {"details": "Train ride", "amount": 31.4},
            ],
        }
    ]
