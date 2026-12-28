# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The sweeper's ``ReviewQueueDepth`` datum passes CloudWatch's parameter checks.

The datum goes through the real ``idp_common.metrics.put_metric`` to a CloudWatch
client whose responses are stubbed. The stub validates each request against the
service model the way a real call does, so a dimension with an empty value is refused
here exactly as CloudWatch refuses it, and ``put_metric`` only logs the refusal. The
test therefore asserts the stubbed call was made, rather than that nothing raised.
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.stub import Stubber

from idp_common.review_queues.models import SweepReport
from idp_common.review_queues.sweeper import ReviewSweeper


def _cloudwatch():
    return boto3.client(
        "cloudwatch",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )


def _sweeper(store):
    directory = MagicMock()
    directory.members.return_value = ([], [])
    return ReviewSweeper(
        store,
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        tracker_function_name="tracker",
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm",
        finalize_sender=MagicMock(),
        document_service=MagicMock(),
        directory=directory,
        notifier=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
        clock=lambda: datetime(2026, 12, 28, tzinfo=timezone.utc),
    )


@pytest.mark.unit
def test_the_depth_metric_is_published_with_a_non_empty_queue_dimension():
    store = MagicMock()
    # A registry row as the store returns it: the partition names only the queue.
    store.list_registry.return_value = [
        {"SK": "Q#claims", "MemberGroups": [], "MemberEmails": []}
    ]
    store.count_queue.return_value = 3
    client = _cloudwatch()
    with Stubber(client) as stub:
        stub.add_response(
            "put_metric_data",
            {},
            {
                "Namespace": "GENAIDP",
                "MetricData": [
                    {
                        "MetricName": "ReviewQueueDepth",
                        "Value": 3,
                        "Unit": "Count",
                        "Dimensions": [{"Name": "Queue", "Value": "claims"}],
                    }
                ],
            },
        )
        with (
            patch("idp_common.metrics.get_cloudwatch_client", return_value=client),
            patch.dict("os.environ", {"METRIC_NAMESPACE": "GENAIDP"}),
        ):
            _sweeper(store)._refresh_registry(SweepReport())
        # Unconsumed means put_metric_data never got past parameter validation.
        stub.assert_no_pending_responses()


@pytest.mark.unit
def test_every_published_dimension_value_is_non_empty():
    """Whatever dimensions the datum carries, none has an empty value."""
    store = MagicMock()
    store.list_registry.return_value = [{"SK": "Q#claims"}]
    store.count_queue.return_value = 0
    published = MagicMock()
    sweeper = _sweeper(store)
    sweeper.metric = published
    sweeper._refresh_registry(SweepReport())
    calls = [c for c in published.call_args_list if c.args[0] == "ReviewQueueDepth"]
    assert calls, "ReviewQueueDepth was not published"
    for call in calls:
        dimensions = call.kwargs.get("dimensions") or []
        assert dimensions
        assert all(str(d["Value"]) for d in dimensions), dimensions
