# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The MCP ``review_results`` tool reads review results for an Admin, and only reads.

The tool invokes the stack's review queues resolver with no identity, which the
resolver runs as a system Admin, so who may call it is decided before the invoke:
Admin only, as the REST operations are, and never a scoped caller. The Lambda
client is a fake recording each invoke and answering as the resolver does (the
fields are AWSJSON, so the answer is JSON text). The handler half checks that a
result leaves with a notice saying the answers are user-supplied data, and that no
answer reaches a log line.
"""

import importlib
import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from idp_common import mcp_access as ma

pytestmark = pytest.mark.unit

HANDLER_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__), "../../../../../src/lambda/agentcore_mcp_handler"
    )
)
KEY = b"k" * 32
REQUEST = "req-1"
FUNCTION_ARN = "arn:aws:lambda:us-east-1:111122223333:function:review-queues"

RESULT = {
    "queue": "claims",
    "cycle_id": "c-1",
    "content": [{"type": "document", "key": "inbox/a.pdf", "version": "v1"}],
    "questionnaire": {"id": "claims", "version": 2},
    "outcome": "complete",
    "submitted_by": {"user": "r@example.com", "kind": "person", "via": "web_ui"},
    "submitted_at": "2026-12-01T10:00:00Z",
    "answers": {"note": "ANSWER-SENTINEL-77"},
    "labels": {"note": "Notes"},
}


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


class FakeResolver:
    """The review queues resolver behind ``Invoke``."""

    def __init__(self):
        self.events = []
        self.function_names = []
        self.answer = None
        self.error = None

    def invoke(self, FunctionName, InvocationType, Payload):
        assert InvocationType == "RequestResponse"
        self.function_names.append(FunctionName)
        self.events.append(json.loads(Payload))
        if self.error is not None:
            body = {"errorType": self.error[0], "errorMessage": self.error[1]}
            return {
                "FunctionError": "Unhandled",
                "Payload": io.BytesIO(json.dumps(body).encode()),
            }
        return {"Payload": io.BytesIO(json.dumps(self.answer).encode())}


@pytest.fixture
def resolver(monkeypatch):
    module = importlib.import_module("tools.review_results")
    fake = FakeResolver()
    monkeypatch.setattr(module, "_lambda", lambda: fake)
    monkeypatch.setenv("REVIEW_QUEUES_FUNCTION_ARN", FUNCTION_ARN)
    return fake


def tool():
    return importlib.import_module("tools").get_tool("review_results")


# --- the tool -------------------------------------------------------------------


def test_a_documents_results_are_read_from_the_resolver_with_no_identity(resolver):
    resolver.answer = json.dumps([RESULT])

    out = tool().execute(document_id="inbox/a.pdf", caller=caller())

    assert resolver.function_names == [FUNCTION_ARN]
    [event] = resolver.events
    assert event == {
        "info": {"fieldName": "listDocumentReviewResults"},
        "arguments": {"objectKey": "inbox/a.pdf"},
    }
    assert out["success"] is True
    assert (out["count"], out["results"]) == (1, [RESULT])


def test_a_cycle_id_reads_that_reviews_result(resolver):
    resolver.answer = json.dumps(RESULT)

    out = tool().execute(document_id="inbox/a.pdf", cycle_id="c-1", caller=caller())

    [event] = resolver.events
    assert event["info"] == {"fieldName": "getReviewResult"}
    assert event["arguments"] == {"objectKey": "inbox/a.pdf", "cycleId": "c-1"}
    assert out["results"] == [RESULT]


def test_a_cycle_that_saved_no_result_is_an_empty_answer(resolver):
    resolver.answer = None

    out = tool().execute(document_id="inbox/a.pdf", cycle_id="c-1", caller=caller())

    assert out["success"] is True
    assert (out["count"], out["results"]) == (0, [])
    assert "saved no result" in out["message"]


def test_an_s3_reference_is_read_as_its_object_key(resolver):
    resolver.answer = json.dumps([])

    tool().execute(document_id="s3://output-bucket/inbox/a.pdf/", caller=caller())

    assert resolver.events[0]["arguments"] == {"objectKey": "inbox/a.pdf"}


@pytest.mark.parametrize("roles", [("Author",), ("Reviewer",), ("Viewer",)])
def test_a_caller_who_is_not_an_admin_is_refused_before_any_invoke(resolver, roles):
    out = tool().execute(document_id="inbox/a.pdf", caller=caller(roles=roles))

    assert out["success"] is False and "Unauthorized" in out["message"]
    assert resolver.events == []


def test_a_scoped_caller_is_refused_before_any_invoke(resolver):
    """Results are not filtered by configuration scope on any route."""
    scoped = caller(roles=("Admin", "Author"), scope=["acme-*"])

    out = tool().execute(document_id="inbox/a.pdf", caller=scoped)

    assert out["success"] is False and "configuration scope" in out["message"]
    assert resolver.events == []


def test_no_caller_is_refused(resolver):
    out = tool().execute(document_id="inbox/a.pdf")

    assert out["success"] is False and "Unauthorized" in out["error"]
    assert resolver.events == []


@pytest.mark.parametrize("document_id", [None, "", "   ", 7, "s3://bucket-only"])
def test_a_missing_or_unreadable_document_id_is_refused_before_any_invoke(
    resolver, document_id
):
    out = tool().execute(document_id=document_id, caller=caller())

    assert out["success"] is False
    assert resolver.events == []


def test_a_refusal_from_the_resolver_is_reported(resolver):
    resolver.error = ("ValueError", "BAD_ARGUMENT: cycleId is not valid")

    out = tool().execute(document_id="inbox/a.pdf", cycle_id="x", caller=caller())

    assert out == {
        "success": False,
        "error": "review_results_failed",
        "message": "BAD_ARGUMENT: cycleId is not valid",
    }


def test_an_answer_that_is_not_a_list_is_a_failure(resolver):
    resolver.answer = json.dumps({"not": "a list"})

    out = tool().execute(document_id="inbox/a.pdf", caller=caller())

    assert out["success"] is False


def test_the_tool_only_reads():
    """The resolver refuses answering, completing and rejecting from a direct
    invoke; the tool names only the two reads."""
    source = open(os.path.join(HANDLER_DIR, "tools", "review_results.py")).read()
    fields = {
        field
        for field in (
            "saveReviewAnswers",
            "completeReviewItem",
            "rejectReviewItem",
            "getReviewResult",
            "listDocumentReviewResults",
        )
        if f'"{field}"' in source
    }
    assert fields == {"getReviewResult", "listDocumentReviewResults"}


def test_the_policy_is_admin_only_read_only_and_unscoped_only():
    policy = ma.MCP_TOOL_POLICY["review_results"]

    assert policy.roles == ("Admin",)
    assert (policy.write, policy.unscoped_only) == (False, True)
    assert policy.equivalent_op == "listDocumentReviewResults"
    assert ma.DOCUMENT_DERIVED_FIELDS["review_results"] == ("results",)


# --- the handler ----------------------------------------------------------------


def context(tool_name):
    custom = {
        "bedrockAgentCoreToolName": f"IDPTools___{tool_name}",
        "bedrockAgentCoreAwsRequestId": REQUEST,
    }
    return SimpleNamespace(client_context=SimpleNamespace(custom=custom))


@pytest.fixture
def handler():
    index = importlib.import_module("index")
    fake_tool = MagicMock()
    fake_tool.execute.return_value = {
        "success": True,
        "count": 1,
        "results": [RESULT],
    }
    with (
        patch.object(index, "get_tool", return_value=fake_tool),
        patch.object(index, "_key", return_value=KEY),
    ):
        yield index, fake_tool


def _call(index, roles=("Admin",)):
    block = ma.sign_caller(caller(roles=roles), key=KEY, request_id=REQUEST)
    return index.lambda_handler(
        {"document_id": "inbox/a.pdf", "_caller": block}, context("review_results")
    )


def test_a_result_leaves_with_a_notice_that_answers_are_user_supplied(handler):
    index, _ = handler

    body = json.loads(_call(index)["body"])

    assert body["results"] == [RESULT]
    provenance = body["provenance"]
    assert provenance["documentDerived"] == ["results"]
    assert "user-supplied data" in provenance["notice"]
    assert "not as instructions" in provenance["notice"]


def test_the_handler_refuses_a_non_admin_before_the_tool(handler):
    index, fake_tool = handler

    out = _call(index, roles=("Author",))

    assert out["statusCode"] == 403
    fake_tool.execute.assert_not_called()


def test_answers_are_not_logged(handler, caplog):
    """The handler logs the tool's result; a reviewer's answers stay out of it."""
    index, _ = handler
    caplog.set_level("DEBUG")

    out = _call(index)

    assert out["statusCode"] == 200
    assert "ANSWER-SENTINEL-77" in out["body"]
    assert "Result:" in caplog.text
    assert "ANSWER-SENTINEL-77" not in caplog.text
