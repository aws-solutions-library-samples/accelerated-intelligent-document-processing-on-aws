# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An object put in the input bucket starts one workflow, which the document records."""

import time

from harness.scenario import SETTLE_SECONDS


def started_for(scenario, key, expected):
    """The workflows started for ``key``, once the listing has the expected one."""
    deadline = time.monotonic() + SETTLE_SECONDS
    while True:
        started = scenario.executions(key)
        if expected in started or time.monotonic() > deadline:
            return started
        time.sleep(0.5)


def test_upload_starts_one_workflow(scenario):
    profile = scenario.install_profile()
    key = scenario.upload("letter", profile)

    scenario.wait(key)
    # The end of the workflow is recorded after the document has its last status.
    scenario.deployment.worker.wait_until_idle()
    row = scenario.tracking_row(key)

    execution = row["WorkflowExecutionArn"]
    assert started_for(scenario, key, execution) == [execution]
    assert row["ConfigVersion"] == profile
    assert row["QueuedTime"] <= row["WorkflowStartTime"] <= row["CompletionTime"]
