# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The run record ``create_document_run`` writes keeps the run's timestamps.

A prior version of a document is rendered from its run record, so each timestamp the
document carries has to be copied onto it under the attribute the reader expects. The
tests were written against a fault the rest of the suite let through (#3182): with the
condition on the start time reversed, it would be dropped from every run.
"""

from unittest.mock import MagicMock

import pytest

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Status

pytestmark = pytest.mark.unit


def _run_item(document):
    client = MagicMock()
    DocumentDynamoDBService(dynamodb_client=client).create_document_run(
        document, run_id="20261224T100000Z-r1", manifest_uri="s3://out/m.json"
    )
    return client.put_item.call_args[0][0]


def test_each_timestamp_of_the_document_is_kept_on_its_run():
    item = _run_item(
        Document(
            id="d.pdf",
            input_key="d.pdf",
            status=Status.COMPLETED,
            initial_event_time="2026-12-24T09:59:00Z",
            queued_time="2026-12-24T10:00:00Z",
            start_time="2026-12-24T10:00:05Z",
            completion_time="2026-12-24T10:01:00Z",
        )
    )

    assert item["RunInitialEventTime"] == "2026-12-24T09:59:00Z"
    assert item["QueuedTime"] == "2026-12-24T10:00:00Z"
    assert item["WorkflowStartTime"] == "2026-12-24T10:00:05Z"
    assert item["CompletionTime"] == "2026-12-24T10:01:00Z"


def test_a_timestamp_the_document_lacks_is_left_off_the_run():
    item = _run_item(Document(id="d.pdf", input_key="d.pdf", status=Status.COMPLETED))

    for name in (
        "RunInitialEventTime",
        "QueuedTime",
        "WorkflowStartTime",
        "CompletionTime",
    ):
        assert name not in item
