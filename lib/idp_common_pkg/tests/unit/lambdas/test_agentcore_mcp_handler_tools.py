# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the AgentCore MCP handler tools.

Covers the two defects reported by external MCP consumers:
  1. get_results was batch-only — it now also accepts document_id, so a
     consumer holding only a document reference (e.g. from a post-processing
     hook event) can retrieve results without a batch id.
  2. A missing agents dependency (strands) in the Lambda layer used to fail
     the handler module import (Runtime.ImportModuleError), taking down ALL
     tools. Imports are now lazy/guarded: batch tools keep working and the
     search tool returns a structured, diagnosable error.
"""

import importlib
import os
import sys
from unittest.mock import MagicMock

import pytest

from idp_common.mcp_access import Caller

#: An unscoped Admin: these tests are about the tools' own behaviour, which the
#: caller's scope does not change for an unscoped caller.
ADMIN = Caller("user", "u", "u", ["Admin"], None, None, True)

HANDLER_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../src/lambda/agentcore_mcp_handler",
    )
)

# Modules this handler owns; evicted around each test so imports re-execute
# against this test's sys.path and sys.modules state.
_HANDLER_MODULES = ("index", "tools")


def _evict_handler_modules():
    for name in list(sys.modules):
        if name in _HANDLER_MODULES or name.startswith("tools."):
            del sys.modules[name]


@pytest.fixture(autouse=True)
def _path_setup():
    sys.path.insert(0, HANDLER_DIR)
    _evict_handler_modules()
    yield
    _evict_handler_modules()
    sys.path.remove(HANDLER_DIR)


def _block_strands(monkeypatch):
    """Make `import strands` raise ImportError and force agents re-import."""
    # None in sys.modules makes any import of the module raise ImportError.
    monkeypatch.setitem(sys.modules, "strands", None)
    for name in list(sys.modules):
        if name.startswith("idp_common.agents"):
            monkeypatch.delitem(sys.modules, name)


@pytest.mark.unit
def test_registry_tools_load_without_strands(monkeypatch):
    """Batch tools must be constructible when the agents stack is broken."""
    _block_strands(monkeypatch)
    tools = importlib.import_module("tools")

    for tool_name in ["get_results", "status", "process", "reprocess"]:
        tool = tools.get_tool(tool_name)
        assert tool is not None, f"{tool_name} should load without strands"


@pytest.mark.unit
def test_handler_module_imports_without_strands(monkeypatch):
    """index.py must import (no Runtime.ImportModuleError) without strands."""
    _block_strands(monkeypatch)
    index = importlib.import_module("index")

    # Handler is functional: routes a tool-less event to a 400, not a crash.
    result = index.lambda_handler({}, object())
    assert result["statusCode"] == 400


@pytest.mark.unit
def test_search_returns_structured_error_without_strands(monkeypatch):
    _block_strands(monkeypatch)
    tools = importlib.import_module("tools")

    result = tools.get_tool("search").execute(query="how many documents?", caller=ADMIN)

    assert result["success"] is False
    assert "dependencies are not installed" in result["error"]


@pytest.mark.unit
def test_get_results_requires_batch_or_document_id():
    tools = importlib.import_module("tools")

    result = tools.get_tool("get_results").execute(caller=ADMIN)

    assert result["success"] is False
    assert result["error"] == "missing_identifier"


def _mock_idp_sdk(monkeypatch):
    """Install a fake idp_sdk.client.IDPClient and return its batch mock."""
    batch = MagicMock()
    client_cls = MagicMock(return_value=MagicMock(batch=batch))
    client_module = MagicMock(IDPClient=client_cls)
    monkeypatch.setitem(sys.modules, "idp_sdk", MagicMock(client=client_module))
    monkeypatch.setitem(sys.modules, "idp_sdk.client", client_module)
    return batch


@pytest.mark.unit
def test_get_results_by_document_id(monkeypatch):
    tools = importlib.import_module("tools")
    batch = _mock_idp_sdk(monkeypatch)
    batch.get_document_results.return_value = {
        "document_id": "Borrowing_Notice_#3.pdf",
        "document_class": "Borrowing Notice",
        "fields": {"amount": "1000.00"},
        "confidence": {"amount": 0.99},
        "page_count": 1,
        "status": "COMPLETED",
    }

    result = tools.get_tool("get_results").execute(
        caller=ADMIN, document_id="s3://output-bucket/Borrowing_Notice_#3.pdf/"
    )

    assert result["success"] is True
    assert result["count"] == 1
    assert result["documents"][0]["document_id"] == "Borrowing_Notice_#3.pdf"
    batch.get_document_results.assert_called_once_with(
        document_id="s3://output-bucket/Borrowing_Notice_#3.pdf/",
        section_id=1,
    )
    batch.get_results.assert_not_called()


@pytest.mark.unit
def test_get_results_by_batch_id_still_works(monkeypatch):
    tools = importlib.import_module("tools")
    batch = _mock_idp_sdk(monkeypatch)
    batch.get_results.return_value = {
        "batch_id": "mcp-batch-1",
        "section_id": 1,
        "count": 2,
        "total_in_batch": 2,
        "documents": [{"document_id": "a.pdf"}, {"document_id": "b.pdf"}],
    }

    result = tools.get_tool("get_results").execute(batch_id="mcp-batch-1", caller=ADMIN)

    assert result["success"] is True
    assert result["count"] == 2
    batch.get_results.assert_called_once()
    batch.get_document_results.assert_not_called()


def test_batch_run_ids_from_the_same_second_differ(monkeypatch):
    """#2113: the content path passes its own id to the SDK and uploads under
    ``temp/{batch_id}/``, so it must not be timestamp-only. The clock is frozen in
    the SDK's id helper and in the `datetime` module itself, which a local
    `from datetime import datetime` in the tool would read."""
    import datetime as datetime_module
    import re

    import idp_sdk

    real_datetime = datetime_module.datetime
    frozen = real_datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime_module.timezone.utc)

    class _FrozenDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen if tz is None else frozen.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return frozen.replace(tzinfo=None)

    # The helper's own module globals, reached through the public export.
    monkeypatch.setitem(
        idp_sdk.generate_timestamped_id.__globals__, "datetime", _FrozenDatetime
    )
    monkeypatch.setattr(datetime_module, "datetime", _FrozenDatetime)

    batch_run = importlib.import_module("tools.batch_run")
    if hasattr(batch_run, "datetime"):
        monkeypatch.setattr(batch_run, "datetime", _FrozenDatetime)
    tool = batch_run.BatchRunTool.__new__(batch_run.BatchRunTool)

    first = tool._generate_batch_id("mcp-content")
    second = tool._generate_batch_id("mcp-content")
    assert first != second
    for batch_id in (first, second):
        assert re.fullmatch(r"mcp-content-20260102-030405-[0-9a-f]{8}", batch_id)
    assert tool._generate_batch_id(None).startswith("mcp-batch-20260102-030405-")


# --- process: caller-supplied document attributes (#1851) -----------------------


@pytest.fixture
def process_tool(monkeypatch):
    """The `process` tool with the SDK and the MCP bucket's S3 client faked."""
    batch = _mock_idp_sdk(monkeypatch)
    batch.process.return_value = MagicMock(
        batch_id="b-1", documents_queued=1, documents_failed=0
    )
    monkeypatch.setenv("MCP_SERVER_BUCKET", "mcp-bucket")
    batch_run = importlib.import_module("tools.batch_run")
    s3 = MagicMock()
    monkeypatch.setattr(batch_run.boto3, "client", lambda *a, **k: s3)
    tool = batch_run.BatchRunTool.__new__(batch_run.BatchRunTool)
    tool.stack_name = "stack"
    return tool, batch, s3


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [{"location": "s3://bucket/docs/"}, {"content": "eA==", "name": "x.pdf"}],
    ids=["location", "content"],
)
def test_process_passes_attributes_to_the_sdk(process_tool, source):
    tool, batch, _ = process_tool
    attributes = {"account_id": "ACME-0042", "priority": 2, "tags": ["a", "b"]}

    result = tool.execute(caller=ADMIN, attributes=attributes, **source)

    assert result["success"] is True
    assert batch.process.call_args.kwargs["attributes"] == attributes


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [{"location": "s3://bucket/docs/"}, {"content": "eA==", "name": "x.pdf"}],
    ids=["location", "content"],
)
def test_process_without_attributes_is_unchanged(process_tool, source):
    tool, batch, _ = process_tool

    assert tool.execute(caller=ADMIN, **source)["success"] is True
    assert batch.process.call_args.kwargs["attributes"] is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "attributes",
    [
        {"Account": "ACME-SENTINEL"},  # key breaks the rule
        {"account_id": {"nested": "ACME-SENTINEL"}},  # nested object
        {"account_id": "x" * 1025},  # string over the bound
        ["ACME-SENTINEL"],  # not an object
    ],
    ids=["key", "nested", "too-long", "not-an-object"],
)
def test_process_refuses_invalid_attributes_before_writing_anything(
    process_tool, attributes
):
    tool, batch, s3 = process_tool

    result = tool.execute(
        caller=ADMIN, content="eA==", name="x.pdf", attributes=attributes
    )

    assert result["success"] is False
    assert result["error"] == "invalid_attributes"
    # Keys and reasons, never values.
    assert "ACME-SENTINEL" not in result["message"]
    assert "x" * 1025 not in result["message"]
    s3.put_object.assert_not_called()
    batch.process.assert_not_called()
