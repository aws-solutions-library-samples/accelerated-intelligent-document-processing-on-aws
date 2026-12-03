# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Error Analyzer's tools answer within the authority of the user they serve.

Each tool that reads a document, its execution history, its trace or the stack's
logs applies the rule the REST operation returning the same data applies:

* a document's own record, history, trace or logs: the ``getDocument`` checks, the
  caller's configuration-profile scope and the Test Studio run-document rule;
* a read across every document of the stack (``fetch_recent_records``, a log search
  with no document, ``search_performance_issues``): the rule of
  ``listDocumentsDateHour``, the groups with Test Studio and no scope;
* a named configuration profile: the caller's scope, as ``getConfigVersion``.

The tables are real (moto), and the scope comes from a real UsersTable row, so the
lookup is the shared one in ``idp_common.config_scope`` rather than a stub.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from idp_common.agents.common.caller_context import (
    _SCOPE_CACHE,
    authorize_document,
    caller_scope,
)
from idp_common.agents.error_analyzer.tools import (
    analyze_document_trace,
    analyze_workflow_execution,
    fetch_document_record,
    fetch_pipeline_configuration,
    fetch_recent_records,
    retrieve_document_context,
    search_cloudwatch_logs,
    search_performance_issues,
)
from idp_common.document_scope import REFUSAL

pytestmark = pytest.mark.unit

TOOLS = "idp_common.agents.error_analyzer.tools"

VIEWER = {"cognito:groups": ["Viewer"], "sub": "viewer-sub", "email": "v@x.test"}
AUTHOR = {"cognito:groups": ["Author"], "sub": "author-sub", "email": "au@x.test"}
SCOPED_AUTHOR = {
    "cognito:groups": ["Author"],
    "sub": "scoped-sub",
    "email": "scoped@x.test",
}

PRODUCTION_DOC = "invoices/a.pdf"
OTHER_PROFILE_DOC = "claims/b.pdf"
TEST_RUN_DOC = "run-1/c.pdf"


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("TRACKING_TABLE_NAME", "tracking")
    monkeypatch.setenv("USERS_TABLE_NAME", "users")
    monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
    monkeypatch.delenv("TENANT_GRANT_SOURCE", raising=False)
    _SCOPE_CACHE.clear()
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        tracking = ddb.create_table(
            TableName="tracking",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        for key, profile, extra in (
            (PRODUCTION_DOC, "lending", {}),
            (OTHER_PROFILE_DOC, "claims", {}),
            (TEST_RUN_DOC, "lending", {"TestSetId": "set-1"}),
        ):
            tracking.put_item(
                Item={
                    "PK": f"doc#{key}",
                    "SK": "none",
                    "ObjectKey": key,
                    "ConfigVersion": profile,
                    "ObjectStatus": "FAILED",
                    "TraceId": "1-abc",
                    "WorkflowExecutionArn": (
                        "arn:aws:states:us-east-1:111122223333:execution:"
                        "Stack-DocumentProcessingWorkflow:x"
                    ),
                    **extra,
                }
            )
        users = ddb.create_table(
            TableName="users",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "email", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "EmailIndex",
                    "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        users.put_item(
            Item={
                "PK": "USER#u-1",
                "SK": "USER#u-1",
                "email": "scoped@x.test",
                "allowedConfigVersions": ["lending"],
            }
        )
        yield tracking


def _refused(result) -> bool:
    return result.get("success") is False and str(result.get("error", "")).startswith(
        "Unauthorized"
    )


class TestNoRecordedCaller:
    def test_every_document_tool_refuses_without_a_caller(self):
        with caller_scope(None):
            assert _refused(fetch_document_record(object_key=PRODUCTION_DOC))
            assert _refused(fetch_recent_records())
            assert _refused(search_cloudwatch_logs())
            assert _refused(retrieve_document_context(document_id=PRODUCTION_DOC))
            assert _refused(analyze_document_trace(document_id=PRODUCTION_DOC))
            assert _refused(fetch_pipeline_configuration(config_version="lending"))
            result = analyze_workflow_execution(document_id=PRODUCTION_DOC)
            assert result["analysis_summary"] == REFUSAL


class TestDocumentRecord:
    def test_a_viewer_reads_a_production_document(self):
        with caller_scope(VIEWER):
            result = fetch_document_record(object_key=PRODUCTION_DOC)
        assert result["document_found"] is True
        assert result["document"]["ObjectKey"] == PRODUCTION_DOC

    def test_a_viewer_is_refused_a_test_run_document(self):
        with caller_scope(VIEWER):
            result = fetch_document_record(object_key=TEST_RUN_DOC)
        assert _refused(result)
        assert "document" not in result

    def test_an_author_reads_a_test_run_document(self):
        with caller_scope(AUTHOR):
            result = fetch_document_record(object_key=TEST_RUN_DOC)
        assert result["document_found"] is True

    def test_a_scoped_caller_reads_only_their_profiles_documents(self):
        with caller_scope(SCOPED_AUTHOR):
            allowed = fetch_document_record(object_key=PRODUCTION_DOC)
            refused = fetch_document_record(object_key=OTHER_PROFILE_DOC)
        assert allowed["document_found"] is True
        assert _refused(refused)
        assert "document" not in refused

    def test_a_scoped_caller_gets_the_same_answer_for_a_missing_key(self):
        # One refusal for out-of-scope and untracked, so it is not an existence
        # oracle.
        with caller_scope(SCOPED_AUTHOR):
            result = fetch_document_record(object_key="nope.pdf")
        assert result["error"] == REFUSAL


class TestDocumentScopedReadsStopBeforeAnyAwsCall:
    """History, trace and logs of a refused document are never fetched."""

    @pytest.mark.parametrize(
        "call",
        [
            lambda key: retrieve_document_context(document_id=key),
            lambda key: analyze_document_trace(document_id=key),
            lambda key: search_cloudwatch_logs(document_id=key),
        ],
        ids=["retrieve_document_context", "analyze_document_trace", "logs"],
    )
    def test_refused_without_calling_lambda_xray_or_logs(self, call):
        with (
            patch(f"{TOOLS}.lambda_tool.boto3.client") as lambda_client,
            patch(f"{TOOLS}.xray_tool.boto3.client") as xray_client,
            patch(f"{TOOLS}.cloudwatch_tool.get_stack_log_groups") as log_groups,
            caller_scope(VIEWER),
        ):
            result = call(TEST_RUN_DOC)
        assert _refused(result)
        lambda_client.assert_not_called()
        xray_client.assert_not_called()
        log_groups.assert_not_called()

    def test_workflow_history_of_an_out_of_scope_document_is_not_read(self):
        with (
            patch(f"{TOOLS}.stepfunction_tool._get_execution_data") as history,
            caller_scope(SCOPED_AUTHOR),
        ):
            result = analyze_workflow_execution(document_id=OTHER_PROFILE_DOC)
        assert result["analysis_summary"] == REFUSAL
        history.assert_not_called()

    def test_an_in_scope_document_reaches_the_lookup(self, monkeypatch):
        monkeypatch.setenv("LOOKUP_FUNCTION_NAME", "lookup")
        payload = MagicMock()
        payload.read.return_value = b'{"status": "NOT_FOUND"}'
        with (
            patch(f"{TOOLS}.lambda_tool.boto3.client") as client,
            caller_scope(SCOPED_AUTHOR),
        ):
            client.return_value.invoke.return_value = {"Payload": payload}
            retrieve_document_context(document_id=PRODUCTION_DOC)
        client.return_value.invoke.assert_called_once()


class TestReadsAcrossEveryDocument:
    @pytest.mark.parametrize(
        "call",
        [
            lambda: fetch_recent_records(),
            lambda: search_cloudwatch_logs(),
            lambda: search_performance_issues(),
        ],
        ids=["fetch_recent_records", "search_cloudwatch_logs", "performance"],
    )
    @pytest.mark.parametrize(
        "claims", [VIEWER, SCOPED_AUTHOR], ids=["viewer", "scoped-author"]
    )
    def test_refused_to_a_viewer_and_to_a_scoped_caller(self, call, claims):
        with (
            patch(f"{TOOLS}.cloudwatch_tool.get_stack_log_groups") as log_groups,
            caller_scope(claims),
        ):
            result = call()
        assert _refused(result)
        log_groups.assert_not_called()

    def test_served_to_an_unscoped_author(self):
        with caller_scope(AUTHOR):
            result = fetch_recent_records(date="2026-01-01", hours_back=1)
        assert "items" in result and "error" not in result


class TestNamedProfile:
    def test_a_scoped_caller_is_refused_another_profile(self):
        with (
            patch("idp_common.config.get_config") as get_config,
            caller_scope(SCOPED_AUTHOR),
        ):
            result = fetch_pipeline_configuration(config_version="claims")
        assert _refused(result)
        get_config.assert_not_called()

    def test_a_scoped_caller_naming_no_profile_is_refused(self):
        with patch("idp_common.config.get_config"), caller_scope(SCOPED_AUTHOR):
            result = fetch_pipeline_configuration()
        assert _refused(result)


def test_authorize_document_reads_the_row_itself_when_none_is_given():
    with caller_scope(VIEWER), pytest.raises(PermissionError):
        authorize_document(TEST_RUN_DOC)
    with caller_scope(VIEWER):
        authorize_document(PRODUCTION_DOC)


def test_the_caller_reaches_a_tool_run_by_the_strands_executor():
    """Strands runs a tool in a worker thread; the caller set around the turn must
    be the one that tool sees, or every check here is decided on no caller."""
    import strands

    agent = strands.Agent(tools=[fetch_document_record], model=MagicMock())
    with caller_scope(VIEWER):
        refused = agent.tool.fetch_document_record(
            object_key=TEST_RUN_DOC, record_direct_tool_call=False
        )
        served = agent.tool.fetch_document_record(
            object_key=PRODUCTION_DOC, record_direct_tool_call=False
        )
    assert "Unauthorized" in str(refused)
    assert PRODUCTION_DOC in str(served) and "Unauthorized" not in str(served)
