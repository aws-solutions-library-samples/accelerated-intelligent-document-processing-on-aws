# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What an MCP tool's reply says when the work behind it fails.

The MCP client's own model reads every reply. The text of an AWS SDK error names
the role the function runs as, the account and the resource the call was refused
on, so an unexpected failure is answered with the shared generic message and a
request id (``idp_common.api_adapter.caller_safe_error_message``) while the detail
goes to the log. A refusal of the caller's input, and a not-found composed from the
caller's own argument, keep their messages.
"""

import importlib
import io
import json
import logging
import os
import sys
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from idp_common import mcp_access as ma

pytestmark = pytest.mark.unit

HANDLER_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__), "../../../../../src/lambda/agentcore_mcp_handler"
    )
)
KEY = b"k" * 32
REQUEST = "req-1"
LAMBDA_REQUEST_ID = "5f0c1d2e-aaaa-bbbb-cccc-0123456789ab"

#: Text an AWS SDK refusal carries: the role, the account and the resource.
INTERNAL = (
    "User: arn:aws:sts::111122223333:assumed-role/idp-McpHandlerRole/fn is not "
    "authorized to perform: dynamodb:Query on resource: "
    "arn:aws:dynamodb:us-east-1:111122223333:table/idp-TrackingTable"
)
INTERNAL_MARKERS = ("111122223333", "idp-McpHandlerRole", "idp-TrackingTable")


def aws_error(code="AccessDeniedException"):
    return ClientError({"Error": {"Code": code, "Message": INTERNAL}}, "Query")


def assert_generic(text):
    assert isinstance(text, str)
    assert "Request ID:" in text, text
    for marker in INTERNAL_MARKERS:
        assert marker not in text, text


def _evict():
    for name in list(sys.modules):
        if name in ("index", "tools") or name.startswith("tools."):
            del sys.modules[name]


@pytest.fixture(autouse=True)
def _path():
    sys.path.insert(0, HANDLER_DIR)
    _evict()
    yield
    _evict()
    sys.path.remove(HANDLER_DIR)


def caller(roles=("Admin",), scope=None):
    return ma.Caller(
        kind="user",
        id="u",
        name="u",
        roles=list(roles),
        scope=scope,
        tenant=None,
        write_tools=True,
    )


def tool_module(name):
    return importlib.import_module(f"tools.{name}")


# --- the handler ----------------------------------------------------------------


def context(tool):
    custom = {
        "bedrockAgentCoreToolName": f"IDPTools___{tool}",
        "bedrockAgentCoreAwsRequestId": REQUEST,
    }
    return SimpleNamespace(
        client_context=SimpleNamespace(custom=custom),
        aws_request_id=LAMBDA_REQUEST_ID,
    )


def invoke(tool_name, args, tool=None):
    index = importlib.import_module("index")
    block = ma.sign_caller(caller(), key=KEY, request_id=REQUEST)
    with ExitStack() as stack:
        stack.enter_context(patch.object(index, "_key", return_value=KEY))
        if tool is not None:
            stack.enter_context(patch.object(index, "get_tool", return_value=tool))
        result = index.lambda_handler({**args, "_caller": block}, context(tool_name))
    return result["statusCode"], json.loads(result["body"])


class _RaisingTool:
    def __init__(self, error):
        self.error = error

    def execute(self, caller=None, **kwargs):
        raise self.error


def test_an_unexpected_tool_error_is_answered_with_the_lambda_request_id():
    from idp_common import api_adapter

    with patch.object(api_adapter.logger, "error") as log_error:
        status, body = invoke("status", {"batch_id": "b"}, _RaisingTool(aws_error()))

    assert status == 500
    assert_generic(body["error"])
    assert LAMBDA_REQUEST_ID in body["error"]
    # The operator finds the detail under the same id.
    [(args, _kwargs)] = log_error.call_args_list
    logged = args[0] % args[1:]
    assert LAMBDA_REQUEST_ID in logged and "idp-McpHandlerRole" in logged


def test_a_value_error_from_a_tool_keeps_its_message():
    status, body = invoke(
        "status", {}, _RaisingTool(ValueError("batch_id must not be empty"))
    )

    assert status == 500
    assert body["error"] == "batch_id must not be empty"


def test_arguments_that_do_not_fit_the_tool_are_refused_naming_the_parameter():
    class Tool:
        def execute(self, batch_id, caller=None):
            raise AssertionError("not reached")

    status, body = invoke("status", {}, Tool())

    assert status == 400
    assert "batch_id" in body["error"]


def test_a_tool_error_raised_in_a_tool_reply_names_the_lambda_request_id(
    monkeypatch,
):
    """The request id a tool's own reply carries is the invocation's, set by the
    handler for the duration of the call."""
    base = importlib.import_module("tools.base")

    class Tool:
        def execute(self, caller=None, **kwargs):
            return {
                "success": False,
                "error": base.unexpected_error_text(aws_error(), operation="t"),
            }

    _, body = invoke("status", {}, Tool())

    assert LAMBDA_REQUEST_ID in body["error"]
    assert base.REQUEST_CONTEXT.get() is None


# --- the tools ------------------------------------------------------------------


class FailingBatch:
    """An SDK batch client whose every read fails with an AWS SDK error, except
    for the batch id ``missing``, which is not found."""

    def __init__(self):
        self.error = aws_error()

    def _fail_or_missing(self, batch_id):
        if batch_id == "missing":
            from idp_sdk.exceptions import IDPResourceNotFoundError

            raise IDPResourceNotFoundError(f"Batch not found: {batch_id}")
        raise self.error

    def get_status(self, batch_id):
        self._fail_or_missing(batch_id)

    def get_document_ids(self, batch_id):
        self._fail_or_missing(batch_id)

    def get_results(self, batch_id, **_kwargs):
        self._fail_or_missing(batch_id)

    def get_document_results(self, **_kwargs):
        raise self.error

    def process(self, **_kwargs):
        raise self.error


@pytest.fixture
def sdk(monkeypatch):
    batch = FailingBatch()
    client = SimpleNamespace(batch=batch)
    import idp_sdk.client

    monkeypatch.setattr(idp_sdk.client, "IDPClient", lambda **_k: client)
    return batch


def test_status_reports_an_aws_failure_without_its_text(sdk, caplog):
    caplog.set_level(logging.ERROR)
    out = (
        tool_module("batch_status")
        .BatchStatusTool()
        .execute(batch_id="b", caller=caller())
    )

    assert out["success"] is False
    assert_generic(out["error"])
    assert "idp-McpHandlerRole" in caplog.text


def test_status_keeps_the_not_found_for_the_batch_the_caller_named(sdk):
    out = (
        tool_module("batch_status")
        .BatchStatusTool()
        .execute(batch_id="missing", caller=caller())
    )

    assert out["error"] == "Batch not found: missing"


def test_status_does_not_pass_on_a_not_found_naming_anything_else(sdk):
    from idp_sdk.exceptions import IDPResourceNotFoundError

    sdk.error = IDPResourceNotFoundError(
        "TrackingTable not found in stack 'idp-prod-stack'"
    )
    out = (
        tool_module("batch_status")
        .BatchStatusTool()
        .execute(batch_id="b", caller=caller())
    )

    assert "Request ID:" in out["error"]
    assert "idp-prod-stack" not in out["error"]


def test_status_keeps_a_value_error_message(sdk):
    sdk.error = ValueError("batch_id is not a batch id")
    out = (
        tool_module("batch_status")
        .BatchStatusTool()
        .execute(batch_id="b", caller=caller())
    )

    assert out["error"] == "batch_id is not a batch id"


def test_get_results_reports_an_aws_failure_without_its_text(sdk):
    tool = tool_module("batch_results").GetResultsTool()

    for args in ({"batch_id": "b"}, {"document_id": "a.pdf"}):
        out = tool.execute(caller=caller(), **args)
        assert out["success"] is False and out["error"] == "results_retrieval_failed"
        assert_generic(out["message"])

    missing = tool.execute(batch_id="missing", caller=caller())
    assert missing["message"] == "Failed to retrieve results: Batch not found: missing"


def test_process_from_a_location_reports_an_aws_failure_without_its_text(sdk):
    out = (
        tool_module("batch_run")
        .BatchRunTool()
        .execute(location="s3://some-bucket/docs/", caller=caller())
    )

    assert out["error"] == "processing_failed"
    assert_generic(out["message"])


def test_process_of_content_reports_an_aws_failure_without_its_text(sdk, monkeypatch):
    module = tool_module("batch_run")
    monkeypatch.setenv("MCP_SERVER_BUCKET", "content")
    put = MagicMock(side_effect=aws_error())
    monkeypatch.setattr(
        module.boto3, "client", lambda *_a, **_k: SimpleNamespace(put_object=put)
    )

    out = module.BatchRunTool().execute(content="eA==", name="x.pdf", caller=caller())

    put.assert_called_once()
    assert out["error"] == "processing_failed"
    assert_generic(out["message"])


class Resolver:
    """The reprocess resolver behind ``Invoke``: queues each document, or raises
    as scripted for the n-th request."""

    def __init__(self):
        self.requests = 0
        self.errors = {}

    def invoke(self, FunctionName, InvocationType, Payload):
        self.requests += 1
        error = self.errors.get(self.requests)
        if error is not None:
            body = {"errorType": error[0], "errorMessage": error[1]}
            return {
                "FunctionError": "Unhandled",
                "Payload": io.BytesIO(json.dumps(body).encode()),
            }
        keys = json.loads(Payload)["arguments"]["objectKeys"]
        results = [
            {"objectKey": k, "status": "QUEUED", "startStep": "extraction"}
            for k in keys
        ]
        body = {"queued": len(results), "results": results}
        return {"Payload": io.BytesIO(json.dumps(body).encode())}


@pytest.fixture
def resolver(monkeypatch):
    module = tool_module("batch_reprocess")
    fake = Resolver()
    monkeypatch.setattr(module, "_lambda", lambda: fake)
    monkeypatch.setenv(
        "REPROCESS_FUNCTION_ARN",
        "arn:aws:lambda:us-east-1:111122223333:function:idp-ReprocessResolver",
    )
    return fake


def reprocess(**kwargs):
    return (
        tool_module("batch_reprocess")
        .BatchReprocessTool()
        .execute(step="extraction", caller=caller(("Author",)), **kwargs)
    )


def test_reprocess_reports_a_failed_batch_read_without_its_text(sdk, resolver):
    out = reprocess(batch_id="b")

    assert out["success"] is False
    assert_generic(out["error"])
    assert resolver.requests == 0


def test_reprocess_keeps_the_not_found_for_the_batch_the_caller_named(sdk, resolver):
    assert reprocess(batch_id="missing")["error"] == "Batch not found: missing"


def test_reprocess_reports_a_resolver_failure_without_its_text(sdk, resolver):
    resolver.errors = {1: ("ClientError", INTERNAL)}

    out = reprocess(document_ids="a.pdf")

    assert out["success"] is False
    assert_generic(out["error"])


def test_reprocess_keeps_the_resolvers_refusal(sdk, resolver):
    resolver.errors = {1: ("ValueError", "extraction is not a step of this mode")}

    out = reprocess(document_ids="a.pdf")

    assert out["error"] == "extraction is not a step of this mode"


def test_reprocess_reports_a_later_requests_failure_per_document_without_its_text(
    sdk, resolver
):
    from idp_common.run_plan.resolver_requests import DOCUMENTS_PER_REQUEST

    keys = [f"d{n}.pdf" for n in range(DOCUMENTS_PER_REQUEST + 1)]
    resolver.errors = {2: ("ClientError", INTERNAL)}

    out = reprocess(document_ids=",".join(keys))

    [failed] = [r for r in out["results"] if r["status"] == "FAILED"]
    assert failed["document_id"] == keys[-1]
    assert failed["reason"] == "ClientError"
    for marker in INTERNAL_MARKERS:
        assert marker not in failed["message"]
    assert failed["message"] == tool_module("batch_reprocess").REQUEST_FAILED_MESSAGE


def test_reprocess_reports_an_answer_with_no_results_without_its_text(
    sdk, resolver, monkeypatch
):
    module = tool_module("batch_reprocess")
    monkeypatch.setattr(
        resolver,
        "invoke",
        lambda **_k: {"Payload": io.BytesIO(json.dumps({"detail": INTERNAL}).encode())},
    )

    out = module.BatchReprocessTool().execute(
        step="extraction", document_ids="a.pdf", caller=caller(("Author",))
    )

    assert out["success"] is False
    assert_generic(out["error"])


def test_search_reports_an_aws_failure_without_its_text(monkeypatch):
    from idp_common.agents.analytics import agent as analytics_agent
    from idp_common.agents.analytics import config as analytics_config

    def failing_agent(_query):
        raise aws_error()

    monkeypatch.setattr(
        analytics_agent, "create_analytics_agent", lambda **_k: failing_agent
    )
    monkeypatch.setattr(analytics_config, "get_analytics_config", lambda: {})
    module = tool_module("search")
    monkeypatch.setattr(module.boto3, "Session", lambda *a, **k: MagicMock())

    out = module.SearchTool().execute(query="q", caller=caller(("Viewer",)))

    assert out["success"] is False
    assert_generic(out["error"])

    def throttled(_query):
        raise aws_error("ThrottlingException")

    monkeypatch.setattr(
        analytics_agent, "create_analytics_agent", lambda **_k: throttled
    )
    out = module.SearchTool().execute(query="q", caller=caller(("Viewer",)))
    assert "temporarily unavailable" in out["error"]


@pytest.mark.parametrize("unconfirmed", [False, True])
def test_search_reports_a_hook_only_refusal_with_its_message(monkeypatch, unconfirmed):
    """The agent backstop's refusal is written for the caller, so it is the reply;
    an unconfirmed model-routing policy (#2765) says to retry."""
    from idp_common.agents.analytics import agent as analytics_agent
    from idp_common.agents.analytics import config as analytics_config
    from idp_common.config import hook_only

    refused = (
        hook_only.HookOnlyPolicyUnconfirmed(None)
        if unconfirmed
        else hook_only.HookOnlyFeatureRefused(None)
    )

    def refusing(**_k):
        raise refused

    monkeypatch.setattr(analytics_agent, "create_analytics_agent", refusing)
    monkeypatch.setattr(analytics_config, "get_analytics_config", lambda: {})
    module = tool_module("search")
    monkeypatch.setattr(module.boto3, "Session", lambda *a, **k: MagicMock())

    out = module.SearchTool().execute(query="q", caller=caller(("Viewer",)))

    assert out == {"success": False, "query": "q", "error": str(refused)}
    assert ("retry" in out["error"]) is unconfirmed
