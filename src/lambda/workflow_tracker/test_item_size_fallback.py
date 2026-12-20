# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2499: a completion the tracking item has no room for still ends the run.

``update_document`` makes room in the page list when DynamoDB refuses a write
for the item's size (``lib/idp_common_pkg/tests/unit/dynamodb/
test_tracking_item_room.py``). When that is not enough, because the page list is
not what fills the item, the tracker writes the terminal status and completion
time alone, so the document is not shown as running indefinitely. Any other
error from the completion write propagates as before.
"""

import importlib.util
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_INDEX_PATH = os.path.join(os.path.dirname(__file__), "index.py")
_MODULE_NAME = "workflow_tracker_item_size_under_test"


class _Status:
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ABORTED = "ABORTED"
    REDACTED_SUPERSEDED = "REDACTED_SUPERSEDED"


class _DynamoDBError(Exception):
    """The shape of ``idp_common.dynamodb.client.DynamoDBError``."""

    def __init__(self, message, error_code):
        super().__init__(message)
        self.error_code = error_code


SIZE_REFUSAL = _DynamoDBError(
    "Update item failed: Item size to update has exceeded the maximum allowed size",
    "ValidationException",
)


@pytest.fixture
def index_module(monkeypatch):
    env_vars = {
        "CONCURRENCY_TABLE": "test-concurrency",
        "METRIC_NAMESPACE": "TEST_NS",
        "TRACKING_TABLE": "test-tracking",
        "INPUT_BUCKET": "test-input",
        "OUTPUT_BUCKET": "test-output",
    }
    fake_models = MagicMock()
    fake_models.Status = _Status
    fake_models.document_wrapper_status = MagicMock(return_value=None)
    fake_models.terminal_document_status = MagicMock(
        side_effect=lambda workflow, wrapper: {
            "SUCCEEDED": _Status.COMPLETED,
            "ABORTED": _Status.ABORTED,
        }.get(workflow, _Status.FAILED)
    )
    fake_docs_service = MagicMock()
    fake_docs_service.create_document_service = MagicMock(return_value=MagicMock())
    patches = {
        "idp_common": MagicMock(),
        "idp_common.models": fake_models,
        "idp_common.docs_service": fake_docs_service,
        "idp_common.document_versions": MagicMock(),
        "idp_common.delete_documents": MagicMock(),
    }
    for name, mod in patches.items():
        monkeypatch.setitem(sys.modules, name, mod)

    with (
        patch.dict(os.environ, env_vars, clear=False),
        patch("boto3.resource") as mock_resource,
        patch("boto3.client") as mock_client,
    ):
        mock_resource.return_value.Table.return_value = MagicMock()
        mock_client.return_value = MagicMock()
        spec = importlib.util.spec_from_file_location(_MODULE_NAME, _INDEX_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[_MODULE_NAME] = module
        spec.loader.exec_module(module)
        module.cloudwatch = MagicMock()
        yield module
        sys.modules.pop(_MODULE_NAME, None)


def test_the_size_check_is_the_real_one(index_module):
    # A stub would answer truthy for every error and hide the propagation below.
    assert index_module.is_item_size_error.__module__ == "idp_common.stored_pages"


def test_a_refused_completion_writes_the_terminal_status_alone(index_module):
    m = index_module
    m.document_service.update_document.side_effect = SIZE_REFUSAL

    result = m.update_document_completion("long.pdf", "FAILED", None)

    m.document_service.update_document_status.assert_called_once()
    call = m.document_service.update_document_status.call_args
    document = m.Document.return_value
    assert call.args == ("long.pdf", document.status)
    assert call.kwargs == {
        "extra_attributes": {"CompletionTime": document.completion_time}
    }
    assert m.Document.call_args.kwargs["status"] == _Status.FAILED
    assert m.Document.call_args.kwargs["completion_time"]
    assert result is document


def test_another_error_propagates_and_writes_nothing_else(index_module):
    m = index_module
    m.document_service.update_document.side_effect = _DynamoDBError(
        "Update item failed: Rate exceeded", "ProvisionedThroughputExceededException"
    )

    with pytest.raises(_DynamoDBError):
        m.update_document_completion("long.pdf", "FAILED", None)
    m.document_service.update_document_status.assert_not_called()


def test_a_refusal_of_the_status_write_too_propagates(index_module):
    m = index_module
    m.document_service.update_document.side_effect = SIZE_REFUSAL
    m.document_service.update_document_status.side_effect = SIZE_REFUSAL

    with pytest.raises(_DynamoDBError):
        m.update_document_completion("long.pdf", "FAILED", None)
