# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The two copies of the crawler stop keep the same bounds and tolerated answers.

``idp_sdk/_core/glue_crawlers.py`` (``idp-cli delete``, #2774) and
``scripts/sdlc/teardown_sweeps.py`` (the integration harness, #2742) each stop a
stack's running Glue crawlers before its delete, and the harness does not import
the SDK, so the logic is copied. Each says to fix both together; this holds
their bounds, their tolerated StopCrawler answers and their reading of a
crawler reported with no state equal.
"""

from __future__ import annotations

import importlib.util
import sys

import gate_premises
import pytest

pytestmark = pytest.mark.unit

REPO = gate_premises.REPO_ROOT


def _load(relative: str, name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_two_crawler_stops_agree():
    sdk = _load("lib/idp_sdk/idp_sdk/_core/glue_crawlers.py", "_sdk_glue_crawlers")
    harness = _load("scripts/sdlc/teardown_sweeps.py", "_harness_teardown_sweeps")
    assert sdk.DEFAULT_WAIT_SECONDS == harness.DEFAULT_CRAWLER_WAIT_SECONDS
    assert sdk.POLL_SECONDS == harness.CRAWLER_POLL_SECONDS
    assert set(sdk._NOTHING_TO_STOP) == set(harness.CRAWLER_NOTHING_TO_STOP_CODES)

    class NoState:
        def get_crawler(self, Name):  # noqa: N803 - boto3 shape
            return {"Crawler": {"Name": Name}}

    assert sdk._state(NoState(), "c") == harness._crawler_state(NoState(), "c")
