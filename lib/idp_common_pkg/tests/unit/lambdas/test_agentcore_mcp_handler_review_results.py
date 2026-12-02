# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The MCP ``review_results`` tool reads review results for an Admin, and only reads.

The tool reads the tracking and review tables itself, with projections the
handler role's IAM condition allows, and never invokes the review queues resolver
(a direct invoke of which can also answer and administer reviews). Who may call it
is decided before any read: Admin only, as the REST operations are, and never a
scoped caller. The tables are a fake recording each read and its projection. The handler half checks that a
result leaves with a notice saying the answers are user-supplied data, and that no
answer reaches a log line.
"""

import importlib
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

RESULT = {
    "queue": "claims",
    "cycle_id": "c-1",
    "content": [{"type": "document", "key": "inbox/a.pdf", "version": "v1"}],
    "questionnaire": {"id": "claims", "version": 2},
    "outcome": "complete",
    "submitted_by": {
        "user": "REVIEWER-SENTINEL@example.com",
        "kind": "person",
        "via": "web_ui",
    },
    "submitted_at": "2026-12-01T10:00:00Z",
    "answers": {"note": "ANSWER-SENTINEL-77"},
    "labels": {"note": "LABEL-SENTINEL-31"},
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


#: What the role's IAM condition lets the tool read from the review table.
IAM_ALLOWED_ATTRIBUTES = {
    "PK",
    "SK",
    "ResultJson",
    "State",
    "ResultOutcome",
    "CycleId",
    "Queue",
}


class FakeTables:
    """The tracking and review tables behind ``Table(...).get_item``.

    Records every read with its projection, so a test can assert the tool asks
    only for what the role's IAM condition allows.
    """

    def __init__(self):
        self.rows = {}
        self.reads = []
        self.fail = False

    def put(self, table, key, item):
        self.rows[(table, key["PK"], key["SK"])] = item

    def Table(self, name):  # noqa: N802 - boto3's spelling
        tables = self

        class _Table:
            def get_item(self, Key, ProjectionExpression, ConsistentRead, **kw):
                tables.reads.append(
                    (name, Key["PK"], Key["SK"], ProjectionExpression, kw)
                )
                if tables.fail:
                    raise RuntimeError("AccessDeniedException")
                item = tables.rows.get((name, Key["PK"], Key["SK"]))
                return {"Item": item} if item else {}

        return _Table()


def _projected(read):
    """The attribute names a read projects, with #names resolved."""
    _, _, _, projection, kw = read
    names = kw.get("ExpressionAttributeNames") or {}
    return {names.get(p.strip(), p.strip()) for p in projection.split(",")}


@pytest.fixture
def tables(monkeypatch):
    module = importlib.import_module("tools.review_results")
    fake = FakeTables()
    monkeypatch.setattr(module, "_resource", lambda: fake)
    monkeypatch.setenv("HITL_TABLE_NAME", "hitl")
    monkeypatch.setenv("TRACKING_TABLE_NAME", "tracking")
    return fake


def _store(tables, cycle="c-1", result=RESULT, ref=True, item=None):
    if ref:
        tables.put(
            "tracking",
            {"PK": "doc#inbox/a.pdf", "SK": "none"},
            {"ReviewResults": [{"Queue": "claims", "CycleId": cycle}]},
        )
    if result is not None:
        tables.put(
            "hitl",
            {"PK": "DOC#inbox/a.pdf", "SK": f"RESULT#{cycle}"},
            {"ResultJson": json.dumps(result)},
        )
    if item is not None:
        tables.put("hitl", {"PK": "DOC#inbox/a.pdf", "SK": "ITEM"}, item)


CYCLE = "1764583200000a3f9c2e1"


def tool():
    return importlib.import_module("tools").get_tool("review_results")


# --- the tool -------------------------------------------------------------------


def test_a_documents_results_are_read_oldest_first(tables):
    _store(tables, cycle=CYCLE)

    out = tool().execute(document_id="inbox/a.pdf", caller=caller())

    assert out["success"] is True
    assert (out["count"], out["results"]) == (1, [RESULT])


def test_every_read_stays_inside_what_the_role_allows(tables):
    """The IAM condition admits document partitions and these attributes only, so
    a projection naming anything else would be refused in a deployed stack."""
    _store(tables, cycle=CYCLE, item={"State": "COMPLETE"})

    tool().execute(document_id="inbox/a.pdf", caller=caller())
    tool().execute(document_id="inbox/a.pdf", cycle_id=CYCLE, caller=caller())

    hitl_reads = [r for r in tables.reads if r[0] == "hitl"]
    assert hitl_reads, "the probe read nothing"
    for read in hitl_reads:
        assert read[1].startswith("DOC#")
        assert _projected(read) <= IAM_ALLOWED_ATTRIBUTES, read


def test_the_template_grants_exactly_those_attributes():
    template = open(
        os.path.join(HANDLER_DIR, "../../../template.yaml"), encoding="utf-8"
    ).read()
    start = template.index("The review_results tool (#1980) reads review results")
    block = template[start : start + 2000]
    granted = {
        line.strip()[2:]
        for line in block.split("dynamodb:Attributes:")[1]
        .split("StringEqualsIfExists")[0]
        .splitlines()
        if line.strip().startswith("- ")
    }
    assert granted == IAM_ALLOWED_ATTRIBUTES
    assert '"DOC#*"' in block and "SPECIFIC_ATTRIBUTES" in block
    # The tool no longer invokes the review queues resolver, whose direct invoke
    # can also answer and administer reviews.
    assert "REVIEW_QUEUES_FUNCTION_ARN" not in template


def test_a_cycle_id_reads_that_reviews_result(tables):
    _store(tables, cycle=CYCLE)

    out = tool().execute(document_id="inbox/a.pdf", cycle_id=CYCLE, caller=caller())

    assert out["results"] == [RESULT]
    assert [r[2] for r in tables.reads] == [f"RESULT#{CYCLE}"]


def test_a_cycle_that_saved_no_result_is_an_empty_answer(tables):
    out = tool().execute(document_id="inbox/a.pdf", cycle_id=CYCLE, caller=caller())

    assert out["success"] is True
    assert (out["count"], out["results"]) == (0, [])
    assert "saved no result" in out["message"]


def test_a_finalizing_items_result_is_included_before_its_run_records_it(tables):
    _store(
        tables,
        cycle=CYCLE,
        ref=False,
        item={
            "State": "FINALIZING",
            "ResultOutcome": "complete",
            "CycleId": CYCLE,
            "Queue": "claims",
        },
    )

    out = tool().execute(document_id="inbox/a.pdf", caller=caller())

    assert out["results"] == [RESULT]


def test_a_reprocessed_document_lists_nothing(tables):
    _store(
        tables,
        cycle=CYCLE,
        ref=False,
        item={"State": "COMPLETE", "ResultOutcome": "complete", "CycleId": CYCLE},
    )

    out = tool().execute(document_id="inbox/a.pdf", caller=caller())

    assert out["results"] == []


def test_an_s3_reference_is_read_as_its_object_key(tables):
    tool().execute(document_id="s3://output-bucket/inbox/a.pdf/", caller=caller())

    assert tables.reads[0][1] == "doc#inbox/a.pdf"


@pytest.mark.parametrize("roles", [("Author",), ("Reviewer",), ("Viewer",)])
def test_a_caller_who_is_not_an_admin_is_refused_before_any_read(tables, roles):
    out = tool().execute(document_id="inbox/a.pdf", caller=caller(roles=roles))

    assert out["success"] is False and "Unauthorized" in out["message"]
    assert tables.reads == []


def test_a_scoped_caller_is_refused_before_any_read(tables):
    """Results are not filtered by configuration scope on any route."""
    scoped = caller(roles=("Admin", "Author"), scope=["acme-*"])

    out = tool().execute(document_id="inbox/a.pdf", caller=scoped)

    assert out["success"] is False and "configuration scope" in out["message"]
    assert tables.reads == []


def test_no_caller_is_refused(tables):
    out = tool().execute(document_id="inbox/a.pdf")

    assert out["success"] is False and "Unauthorized" in out["error"]
    assert tables.reads == []


@pytest.mark.parametrize("document_id", [None, "", "   ", 7, "s3://bucket-only"])
def test_a_missing_or_unreadable_document_id_is_refused_before_any_read(
    tables, document_id
):
    out = tool().execute(document_id=document_id, caller=caller())

    assert out["success"] is False
    assert tables.reads == []


@pytest.mark.parametrize("cycle_id", ["x", "../RESULT#y", "1" * 22, 7])
def test_a_malformed_cycle_id_is_refused_before_any_read(tables, cycle_id):
    out = tool().execute(document_id="inbox/a.pdf", cycle_id=cycle_id, caller=caller())

    assert out["success"] is False
    assert tables.reads == []


def test_a_read_that_fails_is_reported_without_detail(tables):
    tables.fail = True

    out = tool().execute(document_id="inbox/a.pdf", caller=caller())

    assert out == {
        "success": False,
        "error": "review_results_failed",
        "message": "The review results could not be read.",
    }


def test_the_tool_never_invokes_a_function_or_writes():
    """It reads two tables with GetItem and nothing else."""
    source = open(os.path.join(HANDLER_DIR, "tools", "review_results.py")).read()
    code = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith("#")
    )
    for forbidden in (
        'client("lambda"',
        ".invoke(",
        "put_item",
        "update_item",
        "delete_item",
        "transact_write",
        "saveReviewAnswers",
        "completeReviewItem",
        "rejectReviewItem",
    ):
        assert forbidden not in code, forbidden
    assert ".get_item(" in code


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
    for sentinel in ("ANSWER-SENTINEL-77", "LABEL-SENTINEL-31", "REVIEWER-SENTINEL"):
        assert sentinel in out["body"], sentinel
    assert "Result:" in caplog.text
    for sentinel in ("ANSWER-SENTINEL-77", "LABEL-SENTINEL-31", "REVIEWER-SENTINEL"):
        assert sentinel not in caplog.text, sentinel
