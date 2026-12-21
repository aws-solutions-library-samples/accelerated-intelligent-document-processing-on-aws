# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``update_document`` for a writer that owns part of the row, or one run.

``only`` writes the named attributes and no other; ``same_execution`` refuses
the write once another execution is on the row. The routing rerun sender uses
both (``idp_common.run_plan.routing_rerun``), against a real table in
``tests/unit/run_plan/test_routing_rerun_races.py``. These pin the update the
service builds.
"""

from unittest.mock import MagicMock

import pytest

from idp_common.dynamodb.service import DocumentDynamoDBService, _restrict_update
from idp_common.models import Document, Section, Status

pytestmark = pytest.mark.unit


def _document():
    return Document(
        id="a.pdf",
        input_key="a.pdf",
        status=Status.QUEUED,
        config_version="careful",
        workflow_execution_arn="arn:run-1",
        trace_id="trace-1",
        metering={"OCR": {"pages": 1}},
        sections=[Section(section_id="1", classification="Invoice", page_ids=["1"])],
    )


def _sent(document, **options):
    client = MagicMock()
    client.update_item.return_value = {"Attributes": {}}
    DocumentDynamoDBService(dynamodb_client=client).update_document(
        document, **options
    )
    return client.update_item.call_args.kwargs


class TestOnly:
    def test_it_sets_the_named_attributes_and_declares_only_what_it_uses(self):
        sent = _sent(_document(), only=("ObjectStatus", "ConfigVersion"))

        assert sent["update_expression"] == (
            "SET #ObjectStatus = :ObjectStatus, #ConfigVersion = :ConfigVersion"
        )
        assert set(sent["expression_attribute_names"]) == {
            "#ObjectStatus",
            "#ConfigVersion",
        }
        assert set(sent["expression_attribute_values"]) == {
            ":ObjectStatus",
            ":ConfigVersion",
        }

    def test_without_it_the_whole_document_is_written(self):
        sent = _sent(_document())

        for name in ("#Metering", "#TraceId", "#WorkflowExecutionArn"):
            assert name in sent["expression_attribute_names"]

    def test_a_clause_it_cannot_read_is_refused(self):
        with pytest.raises(ValueError, match="cannot tell"):
            _restrict_update(
                "SET #h = list_append(#h, :e)", {"#h": "H"}, {":e": []}, ("H",)
            )

    def test_naming_nothing_the_update_writes_is_refused(self):
        with pytest.raises(ValueError, match="none of the attributes"):
            _restrict_update("SET #A = :A", {"#A": "A"}, {":A": 1}, ("B",))


class TestSameExecution:
    def test_it_combines_with_the_status_condition(self):
        sent = _sent(
            _document(),
            only=("ConfigVersion",),
            unless_status=Status.ABORTED,
            same_execution="arn:run-1",
        )

        assert sent["condition_expression"] == (
            "(attribute_not_exists(#ObjectStatus) OR #ObjectStatus <> "
            ":UnlessObjectStatus) AND (attribute_not_exists(#WorkflowExecutionArn) "
            "OR #WorkflowExecutionArn = :SameExecution)"
        )
        # Named for the condition, though the update sets neither.
        assert sent["expression_attribute_names"]["#ObjectStatus"] == "ObjectStatus"
        assert sent["expression_attribute_values"][":SameExecution"] == "arn:run-1"

    def test_alone_it_is_the_whole_condition(self):
        sent = _sent(_document(), same_execution="arn:run-1")

        assert sent["condition_expression"] == (
            "(attribute_not_exists(#WorkflowExecutionArn) "
            "OR #WorkflowExecutionArn = :SameExecution)"
        )
