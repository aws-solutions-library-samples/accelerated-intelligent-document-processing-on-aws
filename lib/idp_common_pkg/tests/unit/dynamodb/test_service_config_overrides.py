# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A run's overrides on the document and its tracking row (``ConfigOverrides``).

A routing rule's run_from action can change settings for the run it asks for.
The document carries them through Step Functions as ``config_overrides``, and the
tracking row records them. The field has three states, because a later run must
remove what an earlier run recorded: ``None`` says nothing, a dict is written,
and ``{}`` removes the attribute.
"""

from decimal import Decimal
from unittest.mock import Mock

import pytest

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Status

pytestmark = pytest.mark.unit

ESCALATION = {
    "extraction.model": "us.anthropic.claude-sonnet-4-6",
    "extraction.top_p": 0.5,
}


def _document(**fields):
    return Document(
        **{"id": "a.pdf", "input_key": "a.pdf", "status": Status.RUNNING, **fields}
    )


class TestTheDocument:
    def test_a_document_without_overrides_serializes_as_before(self):
        assert "config_overrides" not in _document().to_dict()

    @pytest.mark.parametrize("overrides", [{}, ESCALATION])
    def test_the_overrides_travel_through_the_dict(self, overrides):
        data = _document(config_overrides=overrides).to_dict()

        assert data["config_overrides"] == overrides
        assert Document.from_dict(data).config_overrides == overrides

    def test_absent_reads_back_as_unset(self):
        assert Document.from_dict({"id": "a.pdf"}).config_overrides is None

    def test_a_value_that_is_not_a_mapping_reads_as_unset(self):
        assert (
            Document.from_dict(
                {"id": "a.pdf", "config_overrides": "x"}
            ).config_overrides
            is None
        )


class TestTheRow:
    def setup_method(self):
        self.client = Mock()
        self.service = DocumentDynamoDBService(dynamodb_client=self.client)

    def _update(self, **fields):
        return self.service._document_to_update_expressions(_document(**fields))

    def test_unset_overrides_write_nothing(self):
        expression, names, values = self._update()

        assert "#ConfigOverrides" not in names
        assert "ConfigOverrides" not in expression

    def test_overrides_are_set_with_numbers_as_decimals(self):
        expression, names, values = self._update(config_overrides=ESCALATION)

        assert "#ConfigOverrides = :ConfigOverrides" in expression
        assert names["#ConfigOverrides"] == "ConfigOverrides"
        assert values[":ConfigOverrides"] == {
            "extraction.model": "us.anthropic.claude-sonnet-4-6",
            "extraction.top_p": Decimal("0.5"),
        }

    def test_a_run_without_overrides_removes_them(self):
        expression, names, values = self._update(config_overrides={})

        assert (
            expression.split(" REMOVE ")[1].split(", ").count("#ConfigOverrides") == 1
        )
        assert names["#ConfigOverrides"] == "ConfigOverrides"
        assert ":ConfigOverrides" not in values

    def test_the_create_path_writes_them_when_there_are_some(self):
        created = self.service._document_to_create_item(
            _document(config_overrides=ESCALATION)
        )
        plain = self.service._document_to_create_item(_document(config_overrides={}))

        assert created["ConfigOverrides"]["extraction.top_p"] == Decimal("0.5")
        assert "ConfigOverrides" not in plain

    def test_they_are_read_back_from_the_row(self):
        document = self.service._dynamodb_item_to_document(
            {
                "ObjectKey": "a.pdf",
                "ObjectStatus": "COMPLETED",
                "ConfigOverrides": {
                    "extraction.model": "us.anthropic.claude-sonnet-4-6",
                    "extraction.top_p": Decimal("0.5"),
                    "summarization.max_tokens": Decimal("2048"),
                    "summarization.enabled": False,
                },
            }
        )

        assert document.config_overrides == {
            "extraction.model": "us.anthropic.claude-sonnet-4-6",
            "extraction.top_p": 0.5,
            "summarization.max_tokens": 2048,
            "summarization.enabled": False,
        }
        assert isinstance(document.config_overrides["summarization.max_tokens"], int)

    def test_a_row_without_them_reads_as_unset(self):
        document = self.service._dynamodb_item_to_document(
            {"ObjectKey": "a.pdf", "ObjectStatus": "COMPLETED"}
        )

        assert document.config_overrides is None

    def test_the_run_record_keeps_the_runs_overrides(self):
        """A later run removes them from the row; the run's own record keeps them."""
        document = _document(
            status=Status.COMPLETED,
            completion_time="2026-12-16T10:00:00Z",
            config_overrides=ESCALATION,
        )

        self.service.create_document_run(
            document, run_id="r-1", manifest_uri="s3://out/m.json", file_count=1
        )

        item = self.client.put_item.call_args[0][0]
        assert item["ConfigOverrides"]["extraction.top_p"] == Decimal("0.5")

    def test_a_run_record_without_overrides_has_none(self):
        self.service.create_document_run(
            _document(status=Status.COMPLETED, config_overrides={}),
            run_id="r-1",
            manifest_uri="s3://out/m.json",
            file_count=1,
        )

        assert "ConfigOverrides" not in self.client.put_item.call_args[0][0]
