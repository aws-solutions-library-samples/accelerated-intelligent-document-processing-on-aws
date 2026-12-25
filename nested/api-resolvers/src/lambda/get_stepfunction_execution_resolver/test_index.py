# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import functools
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

# Set BEFORE `import index`. That import reaches
# idp_common.utils.log_sanitizer, whose package __init__ pulls settings_helper,
# which builds an SSM client at module scope — and botocore raises NoRegionError at
# COLLECTION with no region configured. The Lambda runtime always sets AWS_REGION, so
# this is a test-harness assumption rather than a defect in the handler, but it means
# the suite passes on a developer machine (which has an ambient region) and aborts on
# a CI runner. No credentials are needed or used. Same trap as #988, and the reason
# `make test-packages-cicd` pins AWS_DEFAULT_REGION for three src/lambda suites.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

import index  # noqa: E402
import pytest  # noqa: E402
from index import (  # noqa: E402
    find_step_name_for_failure_event,
    parse_execution_history,
)

from idp_common.stepfunctions_history import (  # noqa: E402
    FAILED_CHILD_STATUSES,
    FAILURE_RECOVERY_EVENTS,
    TASK_LEVEL_FAILURE_EVENTS,
    failed_child,
    failure_detail_key,
    first_failed_child,
)


@pytest.mark.unit
def test_parse_execution_history_with_failure():
    """Test that parse_execution_history correctly handles task failures"""

    # Mock execution history events that simulate a failure scenario
    events = [
        {
            "id": 1,
            "type": "ExecutionStarted",
            "timestamp": datetime(2024, 1, 1, 10, 0, 0),
            "executionStartedEventDetails": {},
        },
        {
            "id": 2,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 1),
            "stateEnteredEventDetails": {
                "name": "ClassificationStep",
                "input": '{"document": "test.pdf"}',
            },
        },
        {
            "id": 3,
            "type": "TaskFailed",
            "timestamp": datetime(2024, 1, 1, 10, 0, 5),
            "previousEventId": 2,
            "taskFailedEventDetails": {
                "error": "ValidationException",
                "cause": '{"errorType": "ValidationException", "errorMessage": "Invalid document format"}',
            },
        },
    ]

    steps = parse_execution_history(events)

    # Should have one step
    assert len(steps) == 1

    # Check step details
    step = steps[0]
    assert step["name"] == "ClassificationStep"
    assert step["status"] == "FAILED"
    assert step["error"] == "ValidationException: Invalid document format"
    assert step["startDate"] == "2024-01-01T10:00:01"
    assert step["stopDate"] == "2024-01-01T10:00:05"


@pytest.mark.unit
def test_parse_execution_history_with_success():
    """Test that parse_execution_history correctly handles successful execution"""

    events = [
        {
            "id": 1,
            "type": "ExecutionStarted",
            "timestamp": datetime(2024, 1, 1, 10, 0, 0),
            "executionStartedEventDetails": {},
        },
        {
            "id": 2,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 1),
            "stateEnteredEventDetails": {
                "name": "ClassificationStep",
                "input": '{"document": "test.pdf"}',
            },
        },
        {
            "id": 3,
            "type": "TaskStateExited",
            "timestamp": datetime(2024, 1, 1, 10, 0, 5),
            "stateExitedEventDetails": {
                "name": "ClassificationStep",
                "output": '{"classification": "invoice"}',
            },
        },
    ]

    steps = parse_execution_history(events)

    # Should have one step
    assert len(steps) == 1

    # Check step details
    step = steps[0]
    assert step["name"] == "ClassificationStep"
    assert step["status"] == "SUCCEEDED"
    assert step["error"] is None
    assert step["output"] == '{"classification": "invoice"}'


@pytest.mark.unit
def test_find_step_name_for_failure_event():
    """Test that find_step_name_for_failure_event correctly identifies the failed step"""

    failure_event = {
        "id": 3,
        "type": "TaskFailed",
        "previousEventId": 2,
        "taskFailedEventDetails": {
            "error": "ValidationException",
            "cause": "Invalid input",
        },
    }

    all_events = [
        {
            "id": 1,
            "type": "ExecutionStarted",
            "timestamp": datetime(2024, 1, 1, 10, 0, 0),
        },
        {
            "id": 2,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 1),
            "stateEnteredEventDetails": {"name": "ClassificationStep"},
        },
        failure_event,
    ]

    event_id_to_step = {2: "ClassificationStep"}

    step_name = find_step_name_for_failure_event(
        failure_event, all_events, event_id_to_step
    )

    assert step_name == "ClassificationStep"


@pytest.mark.unit
def test_parse_execution_history_with_timeout():
    """Test that parse_execution_history correctly handles task timeouts"""

    events = [
        {
            "id": 1,
            "type": "ExecutionStarted",
            "timestamp": datetime(2024, 1, 1, 10, 0, 0),
            "executionStartedEventDetails": {},
        },
        {
            "id": 2,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 1),
            "stateEnteredEventDetails": {
                "name": "ProcessingStep",
                "input": '{"document": "test.pdf"}',
            },
        },
        {
            "id": 3,
            "type": "TaskTimedOut",
            "timestamp": datetime(2024, 1, 1, 10, 5, 0),
            "previousEventId": 2,
            "taskTimedOutEventDetails": {
                "error": "States.Timeout",
                "cause": "Task timed out after 300 seconds",
            },
        },
    ]

    steps = parse_execution_history(events)

    # Should have one step
    assert len(steps) == 1

    # Check step details
    step = steps[0]
    assert step["name"] == "ProcessingStep"
    assert step["status"] == "FAILED"
    assert "Task timed out" in step["error"]
    assert step["startDate"] == "2024-01-01T10:00:01"
    assert step["stopDate"] == "2024-01-01T10:05:00"


@pytest.mark.unit
def test_parse_execution_history_multiple_steps():
    """Test parsing execution history with multiple steps including failures"""

    events = [
        {
            "id": 1,
            "type": "ExecutionStarted",
            "timestamp": datetime(2024, 1, 1, 10, 0, 0),
            "executionStartedEventDetails": {},
        },
        # First step - succeeds
        {
            "id": 2,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 1),
            "stateEnteredEventDetails": {
                "name": "UploadStep",
                "input": '{"document": "test.pdf"}',
            },
        },
        {
            "id": 3,
            "type": "TaskStateExited",
            "timestamp": datetime(2024, 1, 1, 10, 0, 3),
            "stateExitedEventDetails": {
                "name": "UploadStep",
                "output": '{"uploaded": true}',
            },
        },
        # Second step - fails
        {
            "id": 4,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 4),
            "stateEnteredEventDetails": {
                "name": "ClassificationStep",
                "input": '{"document": "test.pdf"}',
            },
        },
        {
            "id": 5,
            "type": "TaskFailed",
            "timestamp": datetime(2024, 1, 1, 10, 0, 8),
            "previousEventId": 4,
            "taskFailedEventDetails": {
                "error": "ValidationException",
                "cause": '{"errorType": "ValidationException", "errorMessage": "Invalid document format"}',
            },
        },
    ]

    steps = parse_execution_history(events)

    # Should have two steps
    assert len(steps) == 2

    # Check first step (successful)
    upload_step = steps[0]
    assert upload_step["name"] == "UploadStep"
    assert upload_step["status"] == "SUCCEEDED"
    assert upload_step["error"] is None

    # Check second step (failed)
    classification_step = steps[1]
    assert classification_step["name"] == "ClassificationStep"
    assert classification_step["status"] == "FAILED"
    assert (
        classification_step["error"] == "ValidationException: Invalid document format"
    )


# ============================================================================
# Authorization
#
# The caller supplies `executionArn`, so the resolver has to decide two things
# itself: that the ARN names one of THIS deployment's executions, and that the
# caller's config-version scope covers the document that execution processed.
# Without them any authenticated user could read the input, output and step
# history of any execution the function's IAM role can describe — including the
# working-bucket S3 URI of the document's full state.
# ============================================================================

THIS_SM = "IDP-PATTERNUNIFIED-ABC-DocumentProcessingStateMachine-XYZ"
THIS_SM_ARN = f"arn:aws:states:us-west-2:123456789012:stateMachine:{THIS_SM}"


def _execution_arn(
    state_machine=THIS_SM, execution_id="11111111-2222-3333-4444-555555555555"
):
    return f"arn:aws:states:us-west-2:123456789012:execution:{state_machine}:{execution_id}"


def _event(execution_arn, groups=None, email="viewer@example.com"):
    """A dispatcher-normalized resolver event."""
    return {
        "arguments": {"executionArn": execution_arn},
        "identity": {
            "username": email,
            "claims": {
                "email": email,
                "cognito:username": email,
                "cognito:groups": groups if groups is not None else ["Viewer"],
            },
        },
        "info": {"fieldName": "getStepFunctionExecution"},
    }


def _describe_response(config_version="default", execution_arn=None):
    """A describe_execution response whose input is the compressed-document wrapper."""
    document = {
        "document_id": "acme/statement.pdf",
        "s3_uri": "s3://working-bucket/compressed_documents/acme/statement.pdf/1_state.json",
        "num_pages": 3,
    }
    if config_version is not None:
        document["config_version"] = config_version
    return {
        "executionArn": execution_arn or _execution_arn(),
        "status": "SUCCEEDED",
        "startDate": datetime(2024, 1, 1, 10, 0, 0),
        "input": json.dumps({"document": document}),
        "output": json.dumps({"document": document}),
    }


@pytest.fixture
def sfn(monkeypatch):
    """Stub Step Functions, pin this stack's state machine, empty the scope cache."""
    client = MagicMock()
    client.describe_execution.return_value = _describe_response()
    client.get_execution_history.return_value = {"events": []}
    monkeypatch.setattr(index, "stepfunctions", client)
    monkeypatch.setattr(index, "_STATE_MACHINE_ARN", THIS_SM_ARN)
    index._user_scope_cache.clear()
    return client


@pytest.fixture
def scoped_caller(monkeypatch):
    """Make UsersTable report a caller restricted to the versions the test names."""

    def _configure(allowed_versions, store=None):
        """The UsersTable double, covering both key spaces the lookup reads.

        ``store`` maps a raw ``PK`` to its item, which is how the ``sub`` join is
        modelled (a ``SUB#<sub>`` pointer, and the ``USER#<userId>`` row it names).
        Without it ``get_item`` would answer with a truthy Mock and a test could
        pass against a row that does not exist.
        """
        table = MagicMock()
        table.query.return_value = {
            "Items": [{"allowedConfigVersions": allowed_versions}]
            if allowed_versions
            else []
        }
        _store = dict(store or {})
        table.get_item.side_effect = lambda Key, **_kwargs: (
            {"Item": _store[Key["PK"]]} if Key["PK"] in _store else {}
        )
        resource = MagicMock()
        resource.Table.return_value = table
        monkeypatch.setattr(index, "_dynamodb", resource)
        monkeypatch.setenv("USERS_TABLE_NAME", "IDP-UsersTable")
        monkeypatch.setenv("TRACKING_TABLE", "IDP-TrackingTable")
        index._user_scope_cache.clear()
        return table

    return _configure


@pytest.mark.unit
class TestTestRunVisibility:
    """A Test Studio run document's execution is refused to a Viewer or Reviewer."""

    @staticmethod
    def _run_document_store():
        return {
            "doc#acme/statement.pdf": {"PK": "doc#acme/statement.pdf"},
            # The key's first folder names a test run with a record.
            "testrun#acme": {"PK": "testrun#acme"},
        }

    @pytest.mark.parametrize(
        "groups", [["Viewer"], ["Reviewer"], ["Viewer", "Reviewer"]]
    )
    def test_refused_to_a_role_without_test_studio(self, sfn, scoped_caller, groups):
        scoped_caller([], store=self._run_document_store())
        with pytest.raises(PermissionError, match="outside your configuration scope"):
            index.lambda_handler(_event(_execution_arn(), groups=groups), None)
        sfn.get_execution_history.assert_not_called()

    @pytest.mark.parametrize("groups", [["Admin"], ["Author"], ["Annotator"]])
    def test_served_to_a_role_with_test_studio(self, sfn, scoped_caller, groups):
        scoped_caller([], store=self._run_document_store())
        result = index.lambda_handler(_event(_execution_arn(), groups=groups), None)
        assert result["status"] == "SUCCEEDED"

    def test_an_upload_is_served_to_a_viewer(self, sfn, scoped_caller):
        scoped_caller([], store={"doc#acme/statement.pdf": {"PK": "x"}})
        result = index.lambda_handler(_event(_execution_arn()), None)
        assert result["status"] == "SUCCEEDED"

    def test_an_execution_naming_no_document_is_refused_to_a_viewer(
        self, sfn, scoped_caller
    ):
        scoped_caller([])
        sfn.describe_execution.return_value = {
            **_describe_response(),
            "input": json.dumps({"document": {"config_version": "default"}}),
        }
        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)


@pytest.mark.unit
class TestExecutionBelongsToThisStack:
    def test_rejects_execution_of_another_state_machine(self, sfn):
        """An ARN naming a different state machine is refused.

        The IAM grant is a `<stack-name>-*` prefix wildcard, which also matches a
        sibling deployment whose stack name extends this one's (`IDP` matching
        `IDP-prod-...`). The name comparison is what closes that.
        """
        arn = _execution_arn(
            state_machine="OTHER-STACK-DocumentProcessingStateMachine-QQQ"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(arn), None)

    def test_does_not_call_step_functions_for_a_rejected_arn(self, sfn):
        """A rejected ARN is never sent to the Step Functions data plane."""
        arn = _execution_arn(
            state_machine="OTHER-STACK-DocumentProcessingStateMachine-QQQ"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(arn), None)

        sfn.describe_execution.assert_not_called()
        sfn.get_execution_history.assert_not_called()

    @pytest.mark.parametrize(
        "owner",
        [
            "arn:aws:states:us-west-2:210987654321",  # another account
            "arn:aws:states:eu-west-1:123456789012",  # another Region
            "arn:aws-us-gov:states:us-west-2:123456789012",  # another partition
            "arn:aws:lambda:us-west-2:123456789012",  # another service
        ],
    )
    def test_rejects_this_state_machine_name_under_another_owner(self, sfn, owner):
        """Only the name segment used to be compared, so these reached Step Functions."""
        arn = f"{owner}:execution:{THIS_SM}:11111111-2222-3333-4444-555555555555"

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(arn), None)

        sfn.describe_execution.assert_not_called()

    def test_rejects_when_state_machine_arn_is_unset(self, sfn, monkeypatch):
        """With nothing to compare against, deny rather than fall back to IAM."""
        monkeypatch.setattr(index, "_STATE_MACHINE_ARN", "")

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)

    def test_rejects_a_malformed_arn(self, sfn):
        with pytest.raises(PermissionError):
            index.lambda_handler(_event("not-an-arn"), None)

    def test_accepts_an_execution_of_this_state_machine(self, sfn, scoped_caller):
        # An unrestricted caller (no scope row), not an unwired UsersTable: this
        # test is about the ARN check, and an unwired table now denies.
        scoped_caller([])

        result = index.lambda_handler(_event(_execution_arn()), None)

        assert result["status"] == "SUCCEEDED"
        sfn.describe_execution.assert_called_once()

    def test_accepts_a_distributed_map_child_execution(self, sfn, scoped_caller):
        """`NAME/mapRunLabel` in the ARN still names this state machine."""
        scoped_caller([])
        arn = _execution_arn(state_machine=f"{THIS_SM}/mapRunLabel")
        sfn.describe_execution.return_value = _describe_response(execution_arn=arn)

        result = index.lambda_handler(_event(arn), None)

        assert result["status"] == "SUCCEEDED"


@pytest.mark.unit
class TestConfigVersionScope:
    def test_scoped_caller_may_read_an_in_scope_execution(self, sfn, scoped_caller):
        scoped_caller(["tenant-a"])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-a"
        )

        result = index.lambda_handler(_event(_execution_arn()), None)

        assert result["status"] == "SUCCEEDED"

    def test_scoped_caller_may_not_read_an_out_of_scope_execution(
        self, sfn, scoped_caller
    ):
        """An out-of-scope execution names another tenant's document and state URI."""
        scoped_caller(["tenant-a"])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)

    def test_scoped_caller_denied_when_execution_names_no_version(
        self, sfn, scoped_caller
    ):
        """No version to authorize against means no authorization — deny."""
        scoped_caller(["tenant-a"])
        sfn.describe_execution.return_value = _describe_response(config_version=None)

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)

    def test_unscoped_caller_reads_any_execution_of_this_stack(
        self, sfn, scoped_caller
    ):
        """An empty allowedConfigVersions list means unrestricted, not denied."""
        scoped_caller([])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b"
        )

        result = index.lambda_handler(_event(_execution_arn()), None)

        assert result["status"] == "SUCCEEDED"

    def test_admin_is_not_config_scoped(self, sfn, scoped_caller):
        table = scoped_caller(["tenant-a"])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b"
        )

        result = index.lambda_handler(_event(_execution_arn(), groups=["Admin"]), None)

        assert result["status"] == "SUCCEEDED"
        table.query.assert_not_called()

    def test_no_users_table_configured_denies(self, sfn, monkeypatch):
        """An unwired UsersTable means the scope cannot be evaluated — deny.

        The parent template passes `UsersTableName` unconditionally to this nested
        stack, so an empty value is a wiring regression rather than a deployment
        that opted out of RBAC. Treating it as "unrestricted" made the control
        switch itself off on exactly the drift it exists to survive (AUTH.T07).
        """
        monkeypatch.delenv("USERS_TABLE_NAME", raising=False)
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)

    def test_dynamodb_failure_denies(self, sfn, monkeypatch):
        """A failed scope Query denies rather than reading as "unrestricted"."""
        table = MagicMock()
        table.query.side_effect = Exception("AccessDeniedException: dynamodb:Query")
        resource = MagicMock()
        resource.Table.return_value = table
        monkeypatch.setattr(index, "_dynamodb", resource)
        monkeypatch.setenv("USERS_TABLE_NAME", "IDP-UsersTable")
        index._user_scope_cache.clear()
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)

    def test_a_pattern_scope_admits_the_executions_it_covers(self, sfn, scoped_caller):
        """Scope entries may be globs; a membership test would deny all of them."""
        scoped_caller(["tenant-a_*"])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-a_v3"
        )

        assert index.lambda_handler(_event(_execution_arn()), None)["status"] == (
            "SUCCEEDED"
        )

    def test_a_pattern_scope_still_denies_what_it_does_not_cover(
        self, sfn, scoped_caller
    ):
        scoped_caller(["tenant-a_*"])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b_v1"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(_event(_execution_arn()), None)

    def test_identity_without_an_email_claim_denies_without_querying(
        self, sfn, scoped_caller
    ):
        """No email claim means no lookup key — deny, and issue no query.

        An access token carries no `email` and no `cognito:username`. The old
        fallback chain resolved such a caller to their bare `sub`, which matches
        no UsersTable row; the empty page then read as "no restriction".
        """
        table = scoped_caller(["tenant-a"])
        event = _event(_execution_arn())
        event["identity"]["claims"] = {
            "sub": "11111111-2222-3333-4444-555555555555",
            "cognito:groups": ["Viewer"],
        }
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-b"
        )

        with pytest.raises(PermissionError):
            index.lambda_handler(event, None)

        table.query.assert_not_called()

    def test_scope_lookup_is_cached_per_caller(self, sfn, scoped_caller):
        """A flow-viewer poll loop must not re-Query UsersTable on every call."""
        table = scoped_caller(["tenant-a"])
        sfn.describe_execution.return_value = _describe_response(
            config_version="tenant-a"
        )

        index.lambda_handler(_event(_execution_arn()), None)
        index.lambda_handler(_event(_execution_arn()), None)

        assert table.query.call_count == 1


@pytest.mark.unit
class TestAMissingExecution:
    """A name no execution has is answered, to a caller who can be refused an
    execution, as an execution outside their scope, so the answer does not say
    which executions exist."""

    @staticmethod
    def _missing(sfn):
        from botocore.exceptions import ClientError

        sfn.describe_execution.side_effect = ClientError(
            {"Error": {"Code": "ExecutionDoesNotExist", "Message": "no such"}},
            "DescribeExecution",
        )

    @pytest.mark.parametrize("groups", [["Viewer"], ["Reviewer"]])
    def test_refused_like_a_withheld_one_without_test_studio(
        self, sfn, scoped_caller, groups
    ):
        scoped_caller([])
        self._missing(sfn)
        with pytest.raises(PermissionError) as refused:
            index.lambda_handler(_event(_execution_arn(), groups=groups), None)
        assert str(refused.value) == (
            "Unauthorized: Execution is outside your configuration scope"
        )

    def test_refused_like_an_out_of_scope_one_to_a_scoped_caller(
        self, sfn, scoped_caller
    ):
        scoped_caller(["acme-*"])
        self._missing(sfn)
        with pytest.raises(PermissionError, match="outside your configuration scope"):
            index.lambda_handler(_event(_execution_arn(), groups=["Author"]), None)

    @pytest.mark.parametrize("groups", [["Admin"], ["Author"]])
    def test_answered_as_missing_to_an_unrestricted_caller(
        self, sfn, scoped_caller, groups
    ):
        scoped_caller([])
        self._missing(sfn)
        result = index.lambda_handler(_event(_execution_arn(), groups=groups), None)
        assert result["status"] == "ERROR"


@pytest.mark.unit
class TestDenialShape:
    def test_denial_is_raised_not_returned_as_an_error_payload(self, sfn):
        """The catch-all returns HTTP 200 with an error string; a denial must not.

        http_api_dispatcher only produces a 403 for a raised PermissionError, so
        swallowing the denial into the normal error payload would present it to
        the UI as an ordinary retrieval failure and answer 200.
        """
        arn = _execution_arn(state_machine="OTHER-STACK-SM")

        with pytest.raises(PermissionError) as excinfo:
            index.lambda_handler(_event(arn), None)

        assert str(excinfo.value).startswith("Unauthorized")

    def test_operational_failures_still_return_an_error_payload(self, sfn, monkeypatch):
        """Only denials raise; a Step Functions failure keeps the old behaviour."""
        monkeypatch.delenv("USERS_TABLE_NAME", raising=False)
        sfn.describe_execution.side_effect = RuntimeError("ExecutionDoesNotExist")

        result = index.lambda_handler(_event(_execution_arn()), None)

        assert result["status"] == "ERROR"
        assert "Failed to retrieve execution details" in result["error"]

    def test_an_aws_error_is_not_reported_verbatim(self, sfn, monkeypatch, caplog):
        """The result carries a request id, not the SDK text naming the role."""
        from botocore.exceptions import ClientError

        monkeypatch.delenv("USERS_TABLE_NAME", raising=False)
        role = "arn:aws:sts::123456789012:assumed-role/IDP-GetStepFunctionRole/fn"
        sfn.describe_execution.side_effect = ClientError(
            {
                "Error": {
                    "Code": "AccessDeniedException",
                    "Message": f"User: {role} is not authorized",
                }
            },
            "DescribeExecution",
        )
        context = MagicMock(aws_request_id="req-1234")

        with caplog.at_level("ERROR"):
            result = index.lambda_handler(_event(_execution_arn()), context)

        assert result["status"] == "ERROR"
        assert role not in result["error"]
        assert "AccessDenied" not in result["error"]
        assert "req-1234" in result["error"]
        # The detail is kept for the operator, under the id the caller was given.
        assert any(
            role in r.getMessage() and "req-1234" in r.getMessage()
            for r in caplog.records
        )


# ============================================================================
# #1185 — naming the step a failure belongs to, and the failure that ended the
# execution rather than the first one.
#
# Every event below is checked against the botocore service model as it is built:
# the type must be a real `HistoryEventType` and each detail member a real member of
# that type's detail shape. The fixtures that were here before this were not, and two
# of them describe a history the service cannot produce — a `TaskFailed` whose
# `previousEventId` names the `TaskStateEntered` directly. That is the shape that made
# the single-hop correlation look correct.
# ============================================================================


@functools.lru_cache(maxsize=1)
def _model():
    import botocore.session

    return botocore.session.get_session().get_service_model("stepfunctions")


class _Hist:
    """History events with real ids, a real `previousEventId` chain, and model checking."""

    _FILLERS = {
        "resource": "arn:aws:lambda:us-west-2:123456789012:function:placeholder",
        "resourceType": "lambda",
        "region": "us-west-2",
        "parameters": "{}",
        "state": "PlaceholderState",
        "name": "PlaceholderState",
    }

    def __init__(self):
        self.model = _model()
        self.types = set(self.model.shape_for("HistoryEventType").enum)
        self.members = dict(self.model.shape_for("HistoryEvent").members)
        self.events = []

    def add(self, event_type, previous=None, **detail):
        """Append an event. `previous` is the `previousEventId`; defaults to the last id."""
        assert event_type in self.types, (
            f"{event_type!r} is not a HistoryEventType; a fixture using it tests a "
            "service that does not exist"
        )
        event_id = len(self.events) + 1
        event = {
            "id": event_id,
            "type": event_type,
            "timestamp": datetime(2026, 3, 1, 10, 0, 0) + timedelta(seconds=event_id),
        }
        if previous is not None:
            event["previousEventId"] = previous
        elif event_id > 1:
            event["previousEventId"] = event_id - 1

        if event_type.endswith("StateEntered"):
            key = "stateEnteredEventDetails"
        elif event_type.endswith("StateExited"):
            key = "stateExitedEventDetails"
        else:
            candidate = f"{event_type[0].lower()}{event_type[1:]}EventDetails"
            key = candidate if candidate in self.members else None

        if key is not None:
            shape = self.members[key]
            for member in detail:
                assert member in shape.members, (
                    f"{shape.name} has no member {member!r}; the model lists "
                    f"{sorted(shape.members)}"
                )
            body = dict(detail)
            for member in shape.metadata.get("required") or []:
                body.setdefault(member, self._FILLERS[member])
            event[key] = body
        self.events.append(event)
        return self


@pytest.mark.unit
class TestTheFixtureBuilderIsDerivedFromTheServiceModel:
    def test_the_enum_was_read(self):
        assert len(_Hist().types) > 50

    def test_no_failure_detail_shape_declares_a_scheduled_event_id(self):
        """Why one correlation arm was removed rather than kept as a fallback.

        It read `taskFailedEventDetails["scheduledEventId"]`. No detail shape in the
        service model declares that member, on any event type, so the arm could not run
        against a real history — it was reachable only from a hand-built event. An arm
        that cannot run is not a fallback; it is a claim of coverage that is not there.
        """
        members = _model().shape_for("HistoryEvent").members
        with_scheduled = [
            name
            for name, shape in members.items()
            if hasattr(shape, "members") and "scheduledEventId" in shape.members
        ]
        assert with_scheduled == []

    def test_task_aborted_is_not_an_event_type(self):
        """The other arm removed: `TaskAborted` was matched, and does not exist. The
        real spelling is `TaskStateAborted`, which carries no error detail at all."""
        types = _Hist().types
        assert "TaskAborted" not in types
        assert "TaskStateAborted" in types


def _interleaved_branches():
    """Two `Parallel` branches in flight at once; the FIRST-entered state is the one
    that fails.

    Branch A enters, then branch B enters, then A's task fails. The iterations of a
    `Parallel` (and of a concurrent `Map`) share one history and interleave exactly like
    this, which is why the nearest-preceding-transition rule is unsound: the transition
    physically closest to A's failure belongs to B.
    """
    return (
        _Hist()
        .add("ExecutionStarted")
        .add("ParallelStateEntered", name="ProcessInParallel")
        .add("TaskStateEntered", name="BranchAExtraction")  # id 3
        .add("TaskScheduled", previous=3)  # id 4
        .add("TaskStateEntered", name="BranchBSummarisation")  # id 5
        .add("TaskScheduled", previous=5)  # id 6
        .add("TaskStarted", previous=4)  # id 7  — A's
        .add(
            "TaskFailed",
            previous=7,
            error="ExtractionBoom",
            cause='{"errorType": "ValueError", "errorMessage": "bad page"}',
        )  # id 8 — A failed
    )


@pytest.mark.unit
class TestTheCausalChainNamesTheStepThatFailed:
    """Correlation follows `previousEventId`, not position in the history."""

    def test_an_interleaved_sibling_branch_is_not_blamed(self):
        steps = parse_execution_history(_interleaved_branches().events)
        failed = [s for s in steps if s["status"] == "FAILED"]
        assert [s["name"] for s in failed] == ["BranchAExtraction"]

    def test_the_sibling_is_what_the_positional_rule_named(self):
        """The discriminator: `BranchBSummarisation` is the nearest preceding
        `TaskStateEntered`, so a positional rule returns it — and it did not fail."""
        events = _interleaved_branches().events
        failure = next(e for e in events if e["type"] == "TaskFailed")
        nearest = [
            e
            for e in events
            if e["type"] == "TaskStateEntered" and e["id"] < failure["id"]
        ][-1]
        assert nearest["stateEnteredEventDetails"]["name"] == "BranchBSummarisation"
        steps = parse_execution_history(events)
        summarisation = next(s for s in steps if s["name"] == "BranchBSummarisation")
        assert summarisation["status"] == "RUNNING"

    def test_the_chain_is_walked_not_hopped_once(self):
        """A real `TaskFailed` names `TaskStarted`, which names `TaskScheduled`, which
        names the transition — three hops. A single hop reaches none of them."""
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="Classification")
            .add("TaskScheduled")
            .add("TaskStarted")
            .add("TaskFailed", error="Boom", cause="a traceback")
        )
        failure = history.events[-1]
        assert failure["previousEventId"] == 4  # TaskStarted, not the transition
        step_key = find_step_name_for_failure_event(
            failure, history.events, {2: "Classification_2"}
        )
        assert step_key == "Classification_2"

    def test_a_chain_spanning_retries_is_still_walked(self):
        """Each `Retry` attempt lengthens the chain, so any fixed hop limit is a guess
        about the retry count. Six attempts here."""
        history = _Hist().add("ExecutionStarted").add("TaskStateEntered", name="OCR")
        for _ in range(6):
            history.add("TaskScheduled").add("TaskStarted").add(
                "TaskFailed", error="Throttling", cause="rate exceeded"
            )
        failure = history.events[-1]
        assert (
            find_step_name_for_failure_event(failure, history.events, {2: "OCR_2"})
            == "OCR_2"
        )

    def test_a_cyclic_chain_terminates_instead_of_hanging(self):
        """`previousEventId` always names a lower id, and that ordering is what makes the
        walk finite. A malformed event pointing forward must not be followed."""
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="OCR")
            .add("TaskScheduled", previous=4)  # points FORWARD, at itself+1
            .add("TaskFailed", previous=3, error="Boom", cause="c")
        )
        # Returns the positional answer rather than looping.
        assert (
            find_step_name_for_failure_event(
                history.events[-1], history.events, {2: "OCR_2"}
            )
            == "OCR_2"
        )


@pytest.mark.unit
class TestEveryTaskLevelFailureTypeEndsItsStep:
    """A failure type the loop did not name left its step showing RUNNING for good."""

    @pytest.mark.parametrize(
        "event_type,detail_key",
        [
            ("LambdaFunctionTimedOut", "lambdaFunctionTimedOutEventDetails"),
            (
                "LambdaFunctionScheduleFailed",
                "lambdaFunctionScheduleFailedEventDetails",
            ),
            ("TaskSubmitFailed", "taskSubmitFailedEventDetails"),
            ("TaskStartFailed", "taskStartFailedEventDetails"),
            ("ActivityFailed", "activityFailedEventDetails"),
            ("ActivityTimedOut", "activityTimedOutEventDetails"),
        ],
    )
    def test_the_step_is_marked_failed_and_carries_the_error(
        self, event_type, detail_key
    ):
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="Assessment")
            .add(event_type, error="SomethingBroke", cause="the reason")
        )
        steps = parse_execution_history(history.events)
        assessment = next(s for s in steps if s["name"] == "Assessment")
        assert assessment["status"] == "FAILED", (
            f"{event_type} left the step RUNNING, so the flow viewer shows it as still "
            "in progress on a workflow that stopped"
        )
        assert assessment["error"]
        assert "SomethingBroke" in assessment["error"]

    def test_every_type_in_the_shared_vocabulary_is_handled(self):
        """Closure: the dispatch is keyed on the shared set, so this cannot drift from
        it — but it can drift from what the *messages* handle, which is what this reads."""
        for event_type in TASK_LEVEL_FAILURE_EVENTS:
            message = index._failure_message(
                event_type,
                {
                    "type": event_type,
                    failure_detail_key(event_type): {
                        "error": "E",
                        "cause": "C",
                        "state": "S",
                    },
                },
            )
            assert message, event_type
            assert "E" in message, event_type


@pytest.mark.unit
class TestTheErrorShownForTheExecutionIsTheTerminalOne:
    """After a recovered retry, the first failed step's error is one the workflow
    survived."""

    def test_the_execution_level_failure_is_preferred_over_an_earlier_step(self):
        steps = [
            {"name": "OCR", "type": "Task", "status": "FAILED", "error": "Throttling"},
            {
                "name": "Execution",
                "type": "Execution",
                "status": "FAILED",
                "error": "States.TaskFailed",
            },
        ]
        assert index._terminal_failure_error(steps) == "States.TaskFailed"

    def test_the_order_of_the_list_does_not_decide_it(self):
        """The discriminator for the rule. Today the synthetic `Execution` step happens to
        sort first — it is the one step with no `startDate`, and the sort key maps that to
        `""` — so `failed_steps[0]` returns the right answer for the wrong reason. Given
        it a start time, or any second step sorting ahead of it, and the positional form
        returns the recovered failure. This form does not depend on the order.
        """
        steps = [
            {"name": "OCR", "type": "Task", "status": "FAILED", "error": "Throttling"},
            {
                "name": "Execution",
                "type": "Execution",
                "status": "FAILED",
                "error": "States.TaskFailed",
            },
        ]
        assert index._terminal_failure_error(steps) != steps[0]["error"]
        assert (
            index._terminal_failure_error(list(reversed(steps))) == "States.TaskFailed"
        )

    def test_with_no_execution_level_step_the_latest_failed_step_wins(self):
        steps = [
            {
                "name": "OCR",
                "type": "Task",
                "status": "FAILED",
                "error": "Throttling",
                "stopDate": "2026-03-01T10:00:05",
            },
            {
                "name": "Extraction",
                "type": "Task",
                "status": "FAILED",
                "error": "Boom",
                "stopDate": "2026-03-01T10:00:09",
            },
        ]
        assert index._terminal_failure_error(steps) == "Boom"

    def test_with_no_stop_dates_at_all_the_last_failure_wins_not_the_first(self):
        """No real response produces this — a recorded failure always sets `stopDate` — but
        the tie has to break away from "first", which is the answer this function exists to
        avoid."""
        steps = [
            {"name": "OCR", "type": "Task", "status": "FAILED", "error": "Throttling"},
            {"name": "Extraction", "type": "Task", "status": "FAILED", "error": "Boom"},
        ]
        assert index._terminal_failure_error(steps) == "Boom"

    def test_nothing_failed_returns_none_rather_than_an_empty_string(self):
        """`None` and `""` are different to the caller: it only sets the key when there
        is an error, and an empty string would render as a failed execution with a blank
        reason."""
        assert index._terminal_failure_error([]) is None
        assert (
            index._terminal_failure_error(
                [{"name": "OCR", "type": "Task", "status": "SUCCEEDED", "error": None}]
            )
            is None
        )


@pytest.mark.unit
class TestTheExistingErrorTextIsUnchanged:
    """The four per-type formatters became one. These pin the strings a user reads."""

    def test_a_lambda_error_payload_still_renders_as_type_and_message(self):
        assert (
            index._failure_message(
                "TaskFailed",
                {
                    "type": "TaskFailed",
                    "taskFailedEventDetails": {
                        "error": "ValidationException",
                        "cause": '{"errorType": "ValidationException", "errorMessage": "Invalid document format"}',
                    },
                },
            )
            == "ValidationException: Invalid document format"
        )

    def test_a_stack_trace_is_appended(self):
        message = index._failure_message(
            "LambdaFunctionFailed",
            {
                "type": "LambdaFunctionFailed",
                "lambdaFunctionFailedEventDetails": {
                    "error": "Unhandled",
                    "cause": '{"errorType": "KeyError", "errorMessage": "k", "stackTrace": ["line one", "line two"]}',
                },
            },
        )
        assert message.startswith("KeyError: k")
        assert "Stack trace:\nline one\nline two" in message

    def test_a_timeout_keeps_its_wording(self):
        message = index._failure_message(
            "TaskTimedOut",
            {
                "type": "TaskTimedOut",
                "taskTimedOutEventDetails": {
                    "error": "States.Timeout",
                    "cause": "Task timed out after 300 seconds",
                },
            },
        )
        assert "Task timed out" in message
        assert "States.Timeout" in message

    def test_a_non_json_cause_is_appended_verbatim(self):
        assert (
            index._failure_message(
                "TaskFailed",
                {
                    "type": "TaskFailed",
                    "taskFailedEventDetails": {"error": "Boom", "cause": "not json"},
                },
            )
            == "Boom: not json"
        )

    def test_a_missing_error_falls_back_to_something_nameable(self):
        """Never the empty string: a red step with no reason is the worst outcome."""
        for event_type in TASK_LEVEL_FAILURE_EVENTS:
            message = index._failure_message(event_type, {"type": event_type})
            assert message, event_type


@pytest.mark.unit
class TestARecoveredRetryDoesNotLeaveARedStep:
    """A step whose task failed and then SUCCEEDED on retry must not read `FAILED`.

    This is the half of the fix that is about an execution that **worked**. A `Retry`
    re-runs the task without re-entering the state, so there is one step for every attempt,
    and nothing else in this parser takes a terminal status back: the `*StateExited` handler
    matches only a step still `RUNNING`, so once a failure sets `FAILED` the later success
    cannot reach it. The flow viewer then shows a red step — and auto-selects it, with its
    error panel — on a document that processed successfully.

    ⚠️ Widening the failure vocabulary is what made this urgent rather than pre-existing.
    Measured against the base revision, **nine** of the twelve recoverable types previously
    left the step `RUNNING` at the failure, which let `*StateExited` mark it `SUCCEEDED` —
    the correct answer: `ActivityFailed`, `ActivityScheduleFailed`, `ActivityTimedOut`,
    `LambdaFunctionScheduleFailed`, `LambdaFunctionStartFailed`, `LambdaFunctionTimedOut`,
    `MapRunFailed`, `TaskStartFailed` and `TaskSubmitFailed`. Marking them `FAILED` without
    also clearing on the later success turns a correct answer into an incorrect one. The
    remaining three — `TaskFailed`, `TaskTimedOut` and `LambdaFunctionFailed` — were in the
    base dispatch and already read `FAILED` here, so they were wrong before and are fixed
    with the other nine.

    `MapRunFailed` is the one that nearly shipped: it was first classified as having no
    retryable attempt, on the ground that a distributed map run is not re-run into success
    inside one history. `ExtractionShardMap` in `patterns/unified` is a `DISTRIBUTED` map
    with a `Retry` on the **Map state**, so it is.
    """

    #: One (failure, success) pair per task integration. The success event is the signal;
    #: see `FAILURE_RECOVERY_EVENTS` for why it is not the state-exit transition.
    RECOVERABLE = [
        ("TaskFailed", "TaskSucceeded"),
        ("TaskTimedOut", "TaskSucceeded"),
        ("TaskStartFailed", "TaskSucceeded"),
        ("TaskSubmitFailed", "TaskSucceeded"),
        ("LambdaFunctionFailed", "LambdaFunctionSucceeded"),
        ("LambdaFunctionTimedOut", "LambdaFunctionSucceeded"),
        ("LambdaFunctionScheduleFailed", "LambdaFunctionSucceeded"),
        ("LambdaFunctionStartFailed", "LambdaFunctionSucceeded"),
        ("ActivityFailed", "ActivitySucceeded"),
        ("ActivityScheduleFailed", "ActivitySucceeded"),
        ("ActivityTimedOut", "ActivitySucceeded"),
        ("MapRunFailed", "MapRunSucceeded"),
    ]

    @staticmethod
    def _recovered(failure_type, success_type):
        """One state, one failed attempt, one successful attempt, then the state exits.

        A `MapRun` lives on a `Map` state rather than a `Task` one and its run events sit
        between the transitions, so that subject gets the shape the service actually
        produces instead of a Task-shaped stand-in.
        """
        if failure_type.startswith("MapRun"):
            return (
                _Hist()
                .add("ExecutionStarted")
                .add("MapStateEntered", name="OCR")
                .add("MapStateStarted", length=3)
                .add("MapRunStarted", mapRunArn="arn:aws:states:::mapRun:sm/first")
                .add(
                    failure_type,
                    error="States.ExceedToleratedFailureThreshold",
                    cause="one shard failed",
                )
                .add("MapRunStarted", mapRunArn="arn:aws:states:::mapRun:sm/second")
                .add(success_type)
                .add("MapStateExited", name="OCR")
            )
        return (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="OCR")
            .add("TaskScheduled")
            .add(failure_type, error="ThrottlingException", cause="rate exceeded")
            .add("TaskScheduled")
            .add(success_type)
            .add("TaskStateExited", name="OCR")
        )

    @pytest.mark.parametrize("failure_type,success_type", RECOVERABLE)
    def test_the_step_reads_succeeded(self, failure_type, success_type):
        steps = parse_execution_history(
            self._recovered(failure_type, success_type).events
        )
        ocr = next(s for s in steps if s["name"] == "OCR")
        assert ocr["status"] == "SUCCEEDED", (
            f"a recovered {failure_type} left the step {ocr['status']}, so the flow "
            "viewer shows a red step on an execution that succeeded"
        )
        assert ocr["error"] is None

    def test_every_recoverable_failure_type_in_the_vocabulary_is_covered(self):
        """Closure over the parametrisation, so a type added to the shared vocabulary cannot
        arrive with no recovered-retry case.

        A failure type is recoverable exactly when the service declares a
        ``<Subject>Succeeded`` for its subject — derived from `FAILURE_RECOVERY_EVENTS`
        rather than from a list of subjects, because the list is what got `MapRun` wrong.
        """
        covered = {failure_type for failure_type, _ in self.RECOVERABLE}
        recoverable_subjects = {
            event_type[: -len("Succeeded")] for event_type in FAILURE_RECOVERY_EVENTS
        }
        expected = {
            event_type
            for event_type in TASK_LEVEL_FAILURE_EVENTS
            if any(event_type.startswith(s) for s in recoverable_subjects)
        }
        assert covered == expected

    def test_each_pair_uses_the_success_event_for_its_own_subject(self):
        """A pair naming the wrong subject's success event would test nothing about the
        type it claims to cover."""
        for failure_type, success_type in self.RECOVERABLE:
            assert success_type in FAILURE_RECOVERY_EVENTS, success_type
            subject = success_type[: -len("Succeeded")]
            assert failure_type.startswith(subject), (failure_type, success_type)

    def test_no_failed_step_remains_for_the_flow_viewer_to_select(self):
        """The UI auto-selects the first `FAILED` step and opens its error panel, so what
        matters is that the response carries none at all."""
        steps = parse_execution_history(
            self._recovered("LambdaFunctionTimedOut", "LambdaFunctionSucceeded").events
        )
        assert [s for s in steps if s["status"] == "FAILED"] == []


@pytest.mark.unit
class TestClearingARecoveredFailureCannotHideARealOne:
    """The fail-safe half. Clearing on a SUCCESS event, never on `*StateExited`.

    Whether a failure routed through a `Catch` also emits a state-exit transition for the
    state that failed is a property of the service, not of its model, and is not
    established offline. The last test here is the one that matters: it supplies that
    transition, so if the service does emit one, a rule keyed on it would mark a genuinely
    failed state as succeeded — #1139 again — and this asserts that it does not.
    """

    def test_a_terminal_failure_still_reads_failed(self):
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="OCR")
            .add("TaskScheduled")
            .add("TaskFailed", error="Boom", cause="a traceback")
        )
        steps = parse_execution_history(history.events)
        assert next(s for s in steps if s["name"] == "OCR")["status"] == "FAILED"

    def test_a_retry_that_failed_again_still_reads_failed(self):
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="OCR")
            .add("TaskScheduled")
            .add("TaskFailed", error="Attempt1", cause="c")
            .add("TaskScheduled")
            .add("TaskFailed", error="Attempt2", cause="c")
        )
        steps = parse_execution_history(history.events)
        assert next(s for s in steps if s["name"] == "OCR")["status"] == "FAILED"

    def test_a_caught_failure_whose_state_exits_still_reads_failed(self):
        """⚠️ The assertion the design rests on. `TaskStateExited` for the failing state is
        present here; the step must stay `FAILED` regardless."""
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="Extraction")
            .add("TaskScheduled")
            .add("TaskFailed", error="ExtractionBoom", cause="a traceback")
            .add("TaskStateExited", name="Extraction")
            .add("FailStateEntered", name="ExtractionShardMapFailed")
            .add("ExecutionFailed", error="States.TaskFailed", cause="propagated")
        )
        steps = parse_execution_history(history.events)
        extraction = next(s for s in steps if s["name"] == "Extraction")
        assert extraction["status"] == "FAILED"
        assert extraction["error"]

    def test_a_success_for_a_different_state_does_not_clear_this_ones_failure(self):
        """Correlation is causal, so a sibling state succeeding must not clear it."""
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="Extraction")  # id 2
            .add("TaskScheduled", previous=2)  # id 3
            .add("TaskFailed", previous=3, error="Boom", cause="c")  # id 4
            .add("TaskStateEntered", name="Summarisation")  # id 5
            .add("TaskScheduled", previous=5)  # id 6
            .add("TaskSucceeded", previous=6)  # id 7 — Summarisation's
        )
        steps = parse_execution_history(history.events)
        assert next(s for s in steps if s["name"] == "Extraction")["status"] == "FAILED"


@pytest.mark.unit
class TestTheTerminalErrorIsOrderIndependentWithoutAnExecutionStep:
    """`_terminal_failure_error`'s second arm orders by `stopDate`, not list position."""

    @staticmethod
    def _two_failures():
        return [
            {
                "name": "OCR",
                "type": "Task",
                "status": "FAILED",
                "error": "RecoveredThrottling",
                "stopDate": "2026-03-01T10:00:05",
            },
            {
                "name": "Extraction",
                "type": "Task",
                "status": "FAILED",
                "error": "TerminalBoom",
                "stopDate": "2026-03-01T10:00:09",
            },
        ]

    def test_the_latest_failure_wins_in_either_order(self):
        steps = self._two_failures()
        assert index._terminal_failure_error(steps) == "TerminalBoom"
        assert index._terminal_failure_error(list(reversed(steps))) == "TerminalBoom"

    def test_a_step_with_no_stop_date_does_not_displace_one_that_has_it(self):
        steps = self._two_failures()
        steps[0]["stopDate"] = None
        assert index._terminal_failure_error(list(reversed(steps))) == "TerminalBoom"


@pytest.mark.unit
class TestTheClearOnlyAcceptsACausalCorrelation:
    """A misattributed clear ERASES a failure, which nobody can see. That asymmetry is
    why the recovered-retry clear consults the `previousEventId` chain alone.

    The failure direction and the success direction are not symmetric. `find_step_name_for_
    failure_event` falls back to a positional search and then to "the most recently
    correlated step", and when a *failure* lands on the wrong step an operator sees a red
    mark in the wrong place. When a *clear* lands on the wrong step, a real failure vanishes
    from the response. `get_execution_history` always populates `previousEventId`, so this is
    unreachable from the service — but the guard costs nothing and the comment beside it
    claims the clear "cannot" hide a failure, so something has to hold that claim.
    """

    @staticmethod
    def _failure_then_uncorrelated_success(success_previous):
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="Extraction")
            .add("TaskScheduled")
            .add("TaskFailed", error="ExtractionBoom", cause="a traceback")
        )
        history.add("TaskSucceeded", previous=success_previous)
        # `_Hist.add` defaults `previous` to the preceding id, so spell out the absence.
        if success_previous is None:
            history.events[-1].pop("previousEventId", None)
        return history

    @pytest.mark.parametrize(
        "success_previous,label",
        [
            (None, "no previousEventId at all"),
            (99, "previousEventId naming an event that is not in the history"),
            (9, "previousEventId pointing forward"),
            (0, "previousEventId of zero"),
            (-1, "negative previousEventId"),
        ],
    )
    def test_an_uncorrelated_success_clears_nothing(self, success_previous, label):
        steps = parse_execution_history(
            self._failure_then_uncorrelated_success(success_previous).events
        )
        failed = [
            s for s in steps if s["status"] == "FAILED" and s["type"] != "Execution"
        ]
        assert [s["name"] for s in failed] == ["Extraction"], (
            f"a success event with {label} erased a real failure"
        )

    def test_a_boolean_previous_event_id_is_not_followed(self):
        """`bool` is an `int` subclass, so `isinstance(x, int)` admits `True`. Inert on a
        real history — id 1 is `ExecutionStarted` and never owns a step — but the guard is
        claimed, so it is measured."""
        history = self._failure_then_uncorrelated_success(None)
        history.events[-1]["previousEventId"] = True
        steps = parse_execution_history(history.events)
        failed = [
            s for s in steps if s["status"] == "FAILED" and s["type"] != "Execution"
        ]
        assert [s["name"] for s in failed] == ["Extraction"]
        assert (
            index._causal_step_key(
                history.events[-1],
                {1: "Extraction_2"},
                {e["id"]: e for e in history.events},
            )
            is None
        )

    def test_a_correlated_success_does_still_clear(self):
        """Non-vacuity: the guard must not simply disable the clear."""
        history = (
            _Hist()
            .add("ExecutionStarted")
            .add("TaskStateEntered", name="Extraction")
            .add("TaskScheduled")
            .add("TaskFailed", error="ExtractionBoom", cause="a traceback")
            .add("TaskScheduled")
            .add("TaskSucceeded")
            .add("TaskStateExited", name="Extraction")
        )
        steps = parse_execution_history(history.events)
        assert (
            next(s for s in steps if s["name"] == "Extraction")["status"] == "SUCCEEDED"
        )


@pytest.mark.unit
class TestTheCausalWalkTerminates:
    """No hop limit: `previousEventId` names a strictly lower id, so the ordering makes the
    walk finite. These are the malformed shapes that would hang or mislead a walk that
    trusted the pointer instead."""

    @staticmethod
    def _index(events):
        return {e["id"]: e for e in events}

    @pytest.mark.parametrize("previous", [None, 5, 6, 0, -1, True, "4", 4.0, 99])
    def test_a_malformed_pointer_yields_no_correlation_instead_of_hanging(
        self, previous
    ):
        events = [
            {"id": 1, "type": "TaskStateEntered"},
            {"id": 5, "type": "TaskSucceeded", "previousEventId": previous},
        ]
        assert (
            index._causal_step_key(events[-1], {1: "OCR_1"}, self._index(events))
            is None
        )

    def test_a_two_cycle_terminates(self):
        events = [
            {"id": 1, "type": "TaskStateEntered"},
            {"id": 4, "type": "TaskScheduled", "previousEventId": 5},
            {"id": 5, "type": "TaskSucceeded", "previousEventId": 4},
        ]
        assert (
            index._causal_step_key(events[-1], {1: "OCR_1"}, self._index(events))
            is None
        )

    def test_a_long_chain_is_walked_to_the_end(self):
        """The reason there is no hop limit: chain length grows with the retry count."""
        events = [{"id": 1, "type": "TaskStateEntered"}]
        for i in range(2, 2002):
            events.append({"id": i, "type": "TaskScheduled", "previousEventId": i - 1})
        assert (
            index._causal_step_key(events[-1], {1: "OCR_1"}, self._index(events))
            == "OCR_1"
        )


@pytest.mark.unit
class TestACaughtFailureOnASucceededExecutionReadsFailed:
    """⚠️ The third operator-visible change on an execution that succeeded, pinned.

    A `Catch` that routes onto a recovery path means "this step failed and the workflow
    handled it", and the honest picture is a red step inside a green execution. Base already
    showed that for `TaskFailed`, `TaskTimedOut` and `LambdaFunctionFailed` — the three types
    its dispatch covered. For the **other ten** it showed `RUNNING` (a step still in progress
    on a finished execution) or, where the failing state also emitted `TaskStateExited`,
    `SUCCEEDED` — which is the one answer that is plainly wrong, since the state did fail.

    These now all read `FAILED`, which makes the ten consistent with the three rather than
    introducing a new behaviour. It is **not** the recovered-retry case: no later attempt
    succeeded, so there is nothing to clear.

    Parametrised over the **whole** task-level vocabulary, including `EvaluationFailed` and
    `MapRunFailed`. An earlier form of this class carved those two out as "neither is a
    Task-state failure", which is true of `MapRunFailed` — it belongs to a `Map` state, so it
    gets the Map-shaped history — and false of `EvaluationFailed`, whose state can be a
    `Task` and which is exactly the type most likely to be mis-handled, since it is the one
    that names its own state.
    """

    @staticmethod
    def _caught_then_recovered(failure_type, with_exit):
        if failure_type.startswith("MapRun"):
            history = (
                _Hist()
                .add("ExecutionStarted")
                .add("MapStateEntered", name="ExtractionShardMap")
                .add("MapStateStarted", length=3)
                .add("MapRunStarted", mapRunArn="arn:aws:states:::mapRun:sm/only")
                .add(failure_type, error="Boom", cause="a traceback")
            )
            if with_exit:
                history.add("MapStateExited", name="ExtractionShardMap")
            failing_state_name = "ExtractionShardMap"
        else:
            history = (
                _Hist()
                .add("ExecutionStarted")
                .add("TaskStateEntered", name="EvaluationStep")
                .add("TaskScheduled")
            )
            if failure_type == "EvaluationFailed":
                history.add(
                    failure_type, state="EvaluationStep", error="Boom", cause="c"
                )
            else:
                history.add(failure_type, error="Boom", cause="a traceback")
            if with_exit:
                history.add("TaskStateExited", name="EvaluationStep")
            failing_state_name = "EvaluationStep"
        history.add("TaskStateEntered", name="RecordEvaluationFailureStep").add(
            "TaskStateExited", name="RecordEvaluationFailureStep"
        ).add("ExecutionSucceeded")
        return history, failing_state_name

    @pytest.mark.parametrize("failure_type", sorted(TASK_LEVEL_FAILURE_EVENTS))
    @pytest.mark.parametrize("with_exit", [False, True])
    def test_the_failing_step_reads_failed(self, failure_type, with_exit):
        history, failing_state_name = self._caught_then_recovered(
            failure_type, with_exit
        )
        steps = parse_execution_history(history.events)
        failing = next(s for s in steps if s["name"] == failing_state_name)
        assert failing["status"] == "FAILED", (
            f"{failure_type} with_exit={with_exit}: a state that failed reads "
            f"{failing['status']} on a succeeded execution"
        )
        assert failing["error"]

    def test_the_parametrisation_covers_the_whole_vocabulary(self):
        """Closure, so a type added to the shared set cannot arrive uncovered here."""
        assert len(TASK_LEVEL_FAILURE_EVENTS) > 10

    def test_the_handler_step_is_not_the_one_marked_failed(self):
        """The #1139 shape at step scope: the state the `Catch` moved into succeeded."""
        history, _ = self._caught_then_recovered("LambdaFunctionTimedOut", True)
        steps = parse_execution_history(history.events)
        handler = next(s for s in steps if s["name"] == "RecordEvaluationFailureStep")
        assert handler["status"] == "SUCCEEDED"

    def test_the_execution_carries_no_top_level_error(self):
        """The envelope is unchanged: the top-level error is gated on the execution's own
        status, so a succeeded execution gains nothing from a red step."""
        history, _ = self._caught_then_recovered("LambdaFunctionTimedOut", True)
        steps = parse_execution_history(history.events)
        assert not [s for s in steps if s["type"] == "Execution"]


ACCOUNT_PREFIX = "arn:aws:states:us-west-2:123456789012"
SECTION_LABEL = "ProcessSectionsDistributed"
SECTION_RUN = f"{ACCOUNT_PREFIX}:mapRun:{THIS_SM}/{SECTION_LABEL}:run-1"
SHARD_RUN_1 = f"{ACCOUNT_PREFIX}:mapRun:{THIS_SM}/ChildExtractionShardMap:run-a"
SHARD_RUN_2 = f"{ACCOUNT_PREFIX}:mapRun:{THIS_SM}/ChildExtractionShardMap:run-b"
DOCUMENT_ARN = _execution_arn()
LAMBDA_ERROR = json.dumps({"errorType": "ValueError", "errorMessage": "bad page"})


class _FakeStepFunctions:
    """``describe_execution``, ``list_executions`` and ``get_execution_history`` over
    fixed data, both lists paginated as the service paginates them.

    ``history_page`` caps a history page below the ``maxResults`` asked for, so a
    test can make a child's history span pages without building a thousand events.
    """

    def __init__(
        self,
        histories,
        children=None,
        *,
        list_page=2,
        history_page=1000,
        describe=None,
        list_error=None,
    ):
        self.histories = histories
        self.children = children or {}
        self.list_page = list_page
        self.history_page = history_page
        self.describe = describe or _describe_response()
        self.list_error = list_error
        self.calls = []

    def describe_execution(self, executionArn):
        self.calls.append(("describe", executionArn, None))
        return self.describe

    def list_executions(
        self, mapRunArn, statusFilter=None, nextToken=None, maxResults=None
    ):
        self.calls.append(("list", mapRunArn, nextToken))
        if self.list_error is not None:
            raise self.list_error
        rows = [
            child
            for child in self.children.get(mapRunArn, [])
            if statusFilter is None or child["status"] == statusFilter
        ]
        start = int(nextToken or 0)
        page = {"executions": rows[start : start + self.list_page]}
        if start + self.list_page < len(rows):
            page["nextToken"] = str(start + self.list_page)
        return page

    def get_execution_history(
        self, executionArn, maxResults=1000, nextToken=None, reverseOrder=False
    ):
        self.calls.append(("history", executionArn, nextToken))
        events = self.histories.get(executionArn, [])
        size = min(maxResults, self.history_page)
        start = int(nextToken or 0)
        page = {"events": events[start : start + size]}
        if start + size < len(events):
            page["nextToken"] = str(start + size)
        return page

    def listed(self):
        return [arn for kind, arn, _ in self.calls if kind == "list"]

    def read(self):
        return [arn for kind, arn, _ in self.calls if kind == "history"]


def _child_arn(label, name):
    return f"{ACCOUNT_PREFIX}:execution:{THIS_SM}/{label}:{name}"


def _listed(run, label, number, status):
    """One ``ListExecutions`` row. Child ``number`` starts ``number`` minutes in, so
    its iteration is numbered ``number``."""
    start = datetime(2026, 3, 1, 11, 0, 0) + timedelta(minutes=number)
    row = {
        "executionArn": _child_arn(label, f"c{number:03d}"),
        "stateMachineArn": THIS_SM_ARN,
        "name": f"c{number:03d}",
        "status": status,
        "startDate": start,
        "mapRunArn": run,
    }
    if status != "RUNNING":
        row["stopDate"] = start + timedelta(seconds=30)
    return row


def _later(history, minutes):
    """The events of ``history`` moved ``minutes`` later, as a child's history is."""
    for event in history.events:
        event["timestamp"] += timedelta(minutes=minutes)
    return history.events


def _section_child(section, *, fail_extraction=False, message=None, shard_run=None):
    """A section child's history: the INLINE processor's states, each named Child.

    ``message`` is the Lambda error a failed extraction carries; ``shard_run`` gives the
    section a shard Map whose Map Run succeeded before its extraction.
    """
    history = (
        _Hist()
        .add("ExecutionStarted", input=json.dumps({"section_id": section}))
        .add("ChoiceStateEntered", name="CheckChildSectionStart")
        .add("ChoiceStateExited", name="CheckChildSectionStart")
    )
    if shard_run is not None:
        (
            history.add("MapStateEntered", name="ChildExtractionShardMap")
            .add("MapStateStarted", length=3)
            .add("MapRunStarted", mapRunArn=shard_run)
            .add("MapRunSucceeded")
            .add("MapStateSucceeded")
            .add("MapStateExited", name="ChildExtractionShardMap")
        )
    history.add("TaskStateEntered", name="ChildExtractionStep")
    history.add("TaskScheduled").add("TaskStarted")
    if fail_extraction:
        cause = (
            json.dumps({"errorType": "ValueError", "errorMessage": message})
            if message
            else LAMBDA_ERROR
        )
        history.add("TaskFailed", error="ValueError", cause=cause)
        history.add("ExecutionFailed", error="ValueError", cause=cause)
        return _later(history, 60)
    (
        history.add("TaskSucceeded")
        .add("TaskStateExited", name="ChildExtractionStep")
        .add("TaskStateEntered", name="ChildAssessmentStep")
        .add("TaskScheduled")
        .add("TaskStarted")
        .add("TaskSucceeded")
        .add("TaskStateExited", name="ChildAssessmentStep")
        .add("PassStateEntered", name="ChildSectionComplete")
        .add("PassStateExited", name="ChildSectionComplete")
        .add("ExecutionSucceeded", output=json.dumps({"section_id": section}))
    )
    return _later(history, 60)


def _shard_child(error_message=None, state="ChildShardExtractionStep"):
    """A shard child's history, failing with ``error_message`` when one is given.

    ``state`` is ``ShardExtractionStep`` for the shard Map of an INLINE section loop.
    """
    history = (
        _Hist()
        .add("ExecutionStarted")
        .add("TaskStateEntered", name=state)
        .add("TaskScheduled")
        .add("TaskStarted")
    )
    if error_message is None:
        history.add("TaskSucceeded").add("TaskStateExited", name=state).add(
            "ExecutionSucceeded"
        )
        return _later(history, 70)
    cause = json.dumps({"errorType": "ValueError", "errorMessage": error_message})
    history.add("TaskFailed", error="ValueError", cause=cause)
    history.add("ExecutionFailed", error="ValueError", cause=cause)
    return _later(history, 70)


def _distributed_document(failed, sections=120):
    """A document whose sections ran in ``ProcessSectionsDistributed``'s children."""
    history = (
        _Hist()
        .add("ExecutionStarted")
        .add("TaskStateEntered", name="ClassificationStep")
        .add("TaskStateExited", name="ClassificationStep")
        .add("PassStateEntered", name="SetSectionCount")
        .add("PassStateExited", name="SetSectionCount")
        .add("ChoiceStateEntered", name="CheckSectionCount")
        .add("ChoiceStateExited", name="CheckSectionCount")
        .add("MapStateEntered", name=SECTION_LABEL)
        .add("MapStateStarted", length=sections)
        .add("MapRunStarted", mapRunArn=SECTION_RUN)
    )
    if failed:
        (
            history.add(
                "MapRunFailed",
                error="States.ExceedToleratedFailureThreshold",
                cause="The specified tolerated failure threshold was exceeded",
            )
            .add("FailStateEntered", name="ProcessSectionsFailed")
            .add(
                "ExecutionFailed",
                error="ProcessSectionsFailed",
                cause=f"At least one of the {sections} sections did not complete "
                "extraction and assessment",
            )
        )
    else:
        (
            history.add("MapRunSucceeded")
            .add("MapStateExited", name=SECTION_LABEL)
            .add("TaskStateEntered", name="Pipeline_AssembleDocumentStep")
            .add("TaskStateExited", name="Pipeline_AssembleDocumentStep")
            .add("ExecutionSucceeded")
        )
    return history.events


def _inline_document():
    """Two sections run by the INLINE ``ProcessSections``: no Map Run anywhere."""
    history = (
        _Hist()
        .add("ExecutionStarted")
        .add("MapStateEntered", name="ProcessSections")
        .add("MapStateStarted", length=2)
    )
    for position in (0, 1):
        (
            history.add("MapIterationStarted", name="ProcessSections", index=position)
            .add("TaskStateEntered", name="ExtractionStep")
            .add("TaskScheduled")
            .add("TaskStarted")
            .add("TaskSucceeded")
            .add("TaskStateExited", name="ExtractionStep")
            .add("MapIterationSucceeded", name="ProcessSections", index=position)
        )
    history.add("MapStateSucceeded").add("MapStateExited", name="ProcessSections")
    history.add("ExecutionSucceeded")
    return history.events


INLINE_SHARD_RUNS = [
    f"{ACCOUNT_PREFIX}:mapRun:{THIS_SM}/ExtractionShardMap:{label}"
    for label in ("s0", "s1", "s1-retry")
]


def _inline_shard_fake(events, terminal=None):
    """A fake whose every shard Map Run has three children, so a resolver that listed
    one it should not would have rows to show.

    ``terminal``'s children succeeded, failed (``shard 2 too large``) and were aborted.
    The second section's first Map Run, where it is not ``terminal``, failed on its
    first child (``shard 1 too large``). Every other child succeeded.
    """
    children = {}
    histories = {DOCUMENT_ARN: events}
    for position, run in enumerate(INLINE_SHARD_RUNS):
        statuses = ["SUCCEEDED"] * 3
        if run == terminal:
            statuses = ["SUCCEEDED", "FAILED", "ABORTED"]
        elif position == 1:
            statuses = ["FAILED", "SUCCEEDED", "SUCCEEDED"]
        children[run] = [
            _listed(run, f"shards-{position}", number, status)
            for number, status in enumerate(statuses, start=1)
        ]
        for row in children[run]:
            failing = row["status"] == "FAILED"
            histories[row["executionArn"]] = _shard_child(
                f"shard {row['name'][-1]} too large" if failing else None,
                state="ShardExtractionStep",
            )
    return _FakeStepFunctions(histories, children)


def _inline_sharded_document(*, retried, ending="succeeded"):
    """Two sections run INLINE by ``ProcessSections``, each sharded, so each starts a
    DISTRIBUTED shard Map Run in the document's own history.

    ``retried``: the second section's first shard Map Run failed and the Map's ``Retry``
    started another. ``ending``: ``succeeded``; ``task`` for a failure in the second
    section's assessment after its shards succeeded; ``shard`` for the second
    section's last shard Map Run failing, caught into ``ExtractionShardMapFailed``; or
    ``retrying`` for a history that stops while the ``Retry`` waits.
    """
    history = (
        _Hist()
        .add("ExecutionStarted")
        .add("MapStateEntered", name="ProcessSections")
        .add("MapStateStarted", length=2)
    )
    for position in (0, 1):
        last = position == 1
        history.add("MapIterationStarted", name="ProcessSections", index=position)
        history.add("MapStateEntered", name="ExtractionShardMap")
        history.add("MapStateStarted", length=3)
        history.add("MapRunStarted", mapRunArn=INLINE_SHARD_RUNS[position])
        if last and (retried or ending == "retrying"):
            history.add(
                "MapRunFailed",
                error="States.ExceedToleratedFailureThreshold",
                cause="The specified tolerated failure threshold was exceeded",
            )
            if ending == "retrying":
                return history.events
            history.add("MapRunStarted", mapRunArn=INLINE_SHARD_RUNS[2])
        if last and ending == "shard":
            (
                history.add(
                    "MapRunFailed",
                    error="States.ExceedToleratedFailureThreshold",
                    cause="The specified tolerated failure threshold was exceeded",
                )
                .add("FailStateEntered", name="ExtractionShardMapFailed")
                .add("MapIterationFailed", name="ProcessSections", index=position)
                .add("MapStateFailed")
                .add(
                    "ExecutionFailed",
                    error="ExtractionShardMapFailed",
                    cause="Sharded extraction failed for section 2",
                )
            )
            return history.events
        history.add("MapRunSucceeded").add("MapStateSucceeded")
        history.add("MapStateExited", name="ExtractionShardMap")
        history.add("TaskStateEntered", name="AssessmentStep")
        history.add("TaskScheduled").add("TaskStarted")
        if last and ending == "task":
            (
                history.add("TaskFailed", error="AssessmentError", cause="refused")
                .add("MapIterationFailed", name="ProcessSections", index=position)
                .add("MapStateFailed")
                .add("ExecutionFailed", error="AssessmentError", cause="refused")
            )
            return history.events
        history.add("TaskSucceeded").add("TaskStateExited", name="AssessmentStep")
        history.add("MapIterationSucceeded", name="ProcessSections", index=position)
    history.add("MapStateSucceeded").add("MapStateExited", name="ProcessSections")
    history.add("ExecutionSucceeded")
    return history.events


def _handle(fake, monkeypatch, status="SUCCEEDED"):
    """The resolver's answer for the document, through the handler, as an Admin."""
    describe = _describe_response(execution_arn=DOCUMENT_ARN)
    describe["status"] = status
    if status != "SUCCEEDED":
        describe["output"] = None
    fake.describe = describe
    monkeypatch.setattr(index, "stepfunctions", fake)
    monkeypatch.setattr(index, "_STATE_MACHINE_ARN", THIS_SM_ARN)
    index._user_scope_cache.clear()
    return index.lambda_handler(_event(DOCUMENT_ARN, groups=["Admin"]), None)


def _named(steps, name):
    return [step for step in steps if step["name"] == name]


@pytest.mark.unit
class TestAnInlineHistoryIsUnchanged:
    """A document within the inline section threshold records no Map Run, so nothing is listed."""

    def test_the_steps_are_the_parse_of_the_history(self):
        fake = _FakeStepFunctions({})
        events = _inline_document()

        steps = index._steps_with_child_executions(fake, events)

        assert steps == parse_execution_history(events)
        assert fake.calls == []

    def test_the_handler_lists_no_child_execution(self, monkeypatch):
        events = _inline_document()
        fake = _FakeStepFunctions({DOCUMENT_ARN: events})

        result = _handle(fake, monkeypatch)

        assert result["steps"] == parse_execution_history(events)
        assert fake.listed() == []
        assert fake.read() == [DOCUMENT_ARN]


def _as_before(fake, monkeypatch, status):
    """The handler's answer with the parse it made before section children (#2498)."""
    with monkeypatch.context() as patch:
        patch.setattr(
            index,
            "_steps_with_child_executions",
            lambda client, events, status=None: parse_execution_history(events),
        )
        return _handle(fake, patch, status=status)


@pytest.mark.unit
class TestAnInlineDocumentsShardMapRunsAreNotListed:
    """Every sharded section of an INLINE document starts a DISTRIBUTED shard Map Run in
    the document's own history, and the viewer refreshes every few seconds. None of
    those Map Runs is listed unless the execution failed on it, so the answer is the
    one the resolver gave before section children (#2498)."""

    CASES = [
        pytest.param(False, "succeeded", "SUCCEEDED", id="shards-succeeded"),
        pytest.param(True, "succeeded", "SUCCEEDED", id="shard-retried-then-succeeded"),
        pytest.param(False, "task", "FAILED", id="failed-in-a-task"),
        pytest.param(True, "task", "FAILED", id="shard-retried-then-task-failed"),
    ]

    @pytest.mark.parametrize(("retried", "ending", "status"), CASES)
    def test_the_answer_is_the_one_before_section_children(
        self, monkeypatch, retried, ending, status
    ):
        events = _inline_sharded_document(retried=retried, ending=ending)
        fake = _inline_shard_fake(events)

        result = _handle(fake, monkeypatch, status=status)

        assert result == _as_before(_inline_shard_fake(events), monkeypatch, status)
        assert result["steps"] == parse_execution_history(events)
        assert fake.listed() == []
        assert fake.read() == [DOCUMENT_ARN]

    @pytest.mark.parametrize(("retried", "ending", "status"), CASES)
    def test_the_history_alone_names_no_map_run_to_follow(
        self, retried, ending, status
    ):
        """Without the execution's status the history decides, and it decides the same:
        a retried shard Map Run is not where the execution ended."""
        events = _inline_sharded_document(retried=retried, ending=ending)
        fake = _inline_shard_fake(events)

        steps = index._steps_with_child_executions(fake, events)

        assert steps == parse_execution_history(events)
        assert fake.calls == []

    def test_a_running_execution_waiting_on_a_shard_retry_lists_nothing(
        self, monkeypatch
    ):
        """Until the ``Retry`` starts its Map Run, the history ends on the failed one."""
        events = _inline_sharded_document(retried=False, ending="retrying")
        fake = _inline_shard_fake(events, terminal=INLINE_SHARD_RUNS[1])

        result = _handle(fake, monkeypatch, status="RUNNING")

        assert result["steps"] == parse_execution_history(events)
        assert fake.listed() == []

    def test_the_same_history_is_followed_once_the_execution_failed(self):
        """The discriminator for the test above: the status is what stops it there."""
        events = _inline_sharded_document(retried=False, ending="retrying")
        fake = _inline_shard_fake(events, terminal=INLINE_SHARD_RUNS[1])

        index._steps_with_child_executions(fake, events, "FAILED")

        assert set(fake.listed()) == {INLINE_SHARD_RUNS[1]}


@pytest.mark.unit
@pytest.mark.parametrize("retried", [False, True], ids=["once", "retried"])
class TestAnInlineDocumentThatFailedOnAShardMapRunFollowsThatRunOnly:
    """The INLINE document's second section failed on its shard Map, whose last Map
    Run is the one the execution ended in. That Map Run is listed and its failed child
    read; the first section's Map Run, and a Map Run the ``Retry`` replaced, are not."""

    def _run(self, monkeypatch, retried):
        events = _inline_sharded_document(retried=retried, ending="shard")
        terminal = INLINE_SHARD_RUNS[2 if retried else 1]
        fake = _inline_shard_fake(events, terminal=terminal)
        return events, fake, terminal, _handle(fake, monkeypatch, status="FAILED")

    def test_only_the_map_run_the_failure_ended_in_is_listed(
        self, monkeypatch, retried
    ):
        _, fake, terminal, _ = self._run(monkeypatch, retried)

        assert set(fake.listed()) == {terminal}

    def test_only_its_failed_childs_history_is_read(self, monkeypatch, retried):
        _, fake, _, _ = self._run(monkeypatch, retried)

        label = f"shards-{2 if retried else 1}"
        assert fake.read() == [DOCUMENT_ARN, _child_arn(label, "c002")]

    def test_the_execution_error_names_the_shards_step(self, monkeypatch, retried):
        _, _, _, result = self._run(monkeypatch, retried)

        assert result["error"] == "ShardExtractionStep: ValueError: shard 2 too large"
        [failed] = _named(result["steps"], "ShardExtractionStep")
        assert failed["status"] == "FAILED"

    def test_its_map_step_alone_shows_iterations(self, monkeypatch, retried):
        _, _, _, result = self._run(monkeypatch, retried)

        shard_maps = _named(result["steps"], "ExtractionShardMap")
        assert len(shard_maps) == 2
        [failed_map] = [s for s in shard_maps if "mapIterationDetails" in s]
        details = failed_map["mapIterationDetails"]
        assert [i["status"] for i in details] == ["SUCCEEDED", "FAILED", "ABORTED"]
        assert (
            details[1]["error"] == "ShardExtractionStep: ValueError: shard 2 too large"
        )
        assert failed_map["error"] == "Map state failed: 1 of 3 iterations failed"

    def test_the_shared_helper_names_the_same_child(self, monkeypatch, retried):
        events, _, terminal, result = self._run(monkeypatch, retried)

        found = failed_child(_inline_shard_fake(events, terminal=terminal), events)

        assert found["mapRunArn"] == terminal
        assert result["error"] == index._own_failure(found["events"])


@pytest.mark.unit
class TestADistributedSectionMapShowsItsChildren:
    """The children's iterations and steps reach the viewer in the INLINE shape."""

    CHILDREN = 7

    def _fake(self):
        children = [
            _listed(SECTION_RUN, SECTION_LABEL, number, "SUCCEEDED")
            for number in range(1, self.CHILDREN + 1)
        ]
        histories = {
            child["executionArn"]: _section_child(str(child["name"]))
            for child in children
        }
        histories[DOCUMENT_ARN] = _distributed_document(failed=False)
        return _FakeStepFunctions(histories, {SECTION_RUN: children})

    def test_every_child_is_an_iteration_of_the_map_step(self, monkeypatch):
        fake = self._fake()

        steps = _handle(fake, monkeypatch)["steps"]

        [map_step] = _named(steps, SECTION_LABEL)
        assert map_step["mapIterations"] == self.CHILDREN
        assert [i["name"] for i in map_step["mapIterationDetails"]] == [
            f"{SECTION_LABEL} (Iteration {n})" for n in range(1, self.CHILDREN + 1)
        ]
        assert {i["type"] for i in map_step["mapIterationDetails"]} == {"MapIteration"}
        assert {i["status"] for i in map_step["mapIterationDetails"]} == {"SUCCEEDED"}

    def test_every_page_of_children_is_listed(self, monkeypatch):
        fake = self._fake()

        _handle(fake, monkeypatch)

        assert fake.listed() == [SECTION_RUN] * 4

    def test_a_sampled_childs_steps_join_the_list_under_their_inline_names(
        self, monkeypatch
    ):
        fake = self._fake()

        steps = _handle(fake, monkeypatch)["steps"]

        extraction = _named(steps, "ExtractionStep")
        assert len(extraction) == index.MAX_SAMPLED_CHILD_HISTORIES
        assert {s["status"] for s in extraction} == {"SUCCEEDED"}
        assert _named(steps, "AssessmentStep")
        assert not [s for s in steps if "Child" in s["name"]]

    def test_only_a_bounded_number_of_successful_histories_is_read(self, monkeypatch):
        fake = self._fake()

        _handle(fake, monkeypatch)

        children_read = [arn for arn in fake.read() if arn != DOCUMENT_ARN]
        assert len(children_read) == index.MAX_SAMPLED_CHILD_HISTORIES
        assert len(set(children_read)) == len(children_read)

    def test_a_read_child_carries_its_input_and_output_and_an_unread_one_none(
        self, monkeypatch
    ):
        fake = self._fake()

        steps = _handle(fake, monkeypatch)["steps"]

        [map_step] = _named(steps, SECTION_LABEL)
        details = map_step["mapIterationDetails"]
        read = details[: index.MAX_SAMPLED_CHILD_HISTORIES]
        unread = details[index.MAX_SAMPLED_CHILD_HISTORIES :]
        assert all(json.loads(i["input"])["section_id"] for i in read)
        assert all(json.loads(i["output"])["section_id"] for i in read)
        assert all(i["input"] is None and i["output"] is None for i in unread)

    def test_no_internal_field_reaches_the_response(self, monkeypatch):
        fake = self._fake()

        steps = _handle(fake, monkeypatch)["steps"]

        internal = {"eventId", "isMapState", "mapRunArns", "isExecutionFailure"}
        for step in steps:
            assert not internal & set(step), step["name"]
        json.dumps(steps)

    def test_a_sampled_sections_shard_map_run_is_not_listed(self, monkeypatch):
        """A section child that sharded records its own shard Map Run, and only the
        section Map's Map Run is listed."""
        children = [
            _listed(SECTION_RUN, SECTION_LABEL, number, "SUCCEEDED")
            for number in range(1, 4)
        ]
        shard_runs = {
            child["executionArn"]: f"{SHARD_RUN_1}-{child['name']}"
            for child in children
        }
        histories = {
            child["executionArn"]: _section_child(
                child["name"], shard_run=shard_runs[child["executionArn"]]
            )
            for child in children
        }
        histories[DOCUMENT_ARN] = _distributed_document(failed=False)
        listings = {SECTION_RUN: children}
        for number, run in enumerate(shard_runs.values(), start=1):
            listings[run] = [_listed(run, f"shards-{number}", 1, "SUCCEEDED")]
        fake = _FakeStepFunctions(histories, listings)

        steps = _handle(fake, monkeypatch)["steps"]

        assert set(fake.listed()) == {SECTION_RUN}
        shard_maps = _named(steps, "ExtractionShardMap")
        assert len(shard_maps) == len(children)
        assert not [s for s in shard_maps if "mapIterationDetails" in s]
        assert len(_named(steps, "ExtractionStep")) == len(children)


@pytest.mark.unit
class TestAFailedSectionIsNamedNotTheFailState:
    """``ProcessSectionsFailed`` is where the Map Run's failure is caught; the step that
    failed is in a child, and the view names it."""

    FAILED_NUMBER = 3

    def _fake(self):
        statuses = {self.FAILED_NUMBER: "FAILED", 5: "ABORTED", 6: "ABORTED"}
        children = [
            _listed(SECTION_RUN, SECTION_LABEL, n, statuses.get(n, "SUCCEEDED"))
            for n in range(1, 13)
        ]
        histories = {
            child["executionArn"]: _section_child(
                child["name"], fail_extraction=child["status"] == "FAILED"
            )
            for child in children
        }
        histories[DOCUMENT_ARN] = _distributed_document(failed=True)
        return _FakeStepFunctions(histories, {SECTION_RUN: children}, history_page=3)

    def test_the_execution_error_names_the_childs_step_and_error(self, monkeypatch):
        result = _handle(self._fake(), monkeypatch, status="FAILED")

        assert result["error"] == "ExtractionStep: ValueError: bad page"

    def test_the_childs_failed_step_is_in_the_list(self, monkeypatch):
        steps = _handle(self._fake(), monkeypatch, status="FAILED")["steps"]

        [failed] = [
            s for s in _named(steps, "ExtractionStep") if s["status"] == "FAILED"
        ]
        assert failed["error"] == "ValueError: bad page"

    def test_the_map_step_and_the_iteration_read_as_an_inline_map_would(
        self, monkeypatch
    ):
        steps = _handle(self._fake(), monkeypatch, status="FAILED")["steps"]

        [map_step] = _named(steps, SECTION_LABEL)
        assert map_step["status"] == "FAILED"
        assert map_step["error"] == "Map state failed: 1 of 12 iterations failed"
        iteration = map_step["mapIterationDetails"][self.FAILED_NUMBER - 1]
        assert iteration["status"] == "FAILED"
        assert iteration["error"] == "ExtractionStep: ValueError: bad page"
        assert map_step["mapIterationDetails"][4]["status"] == "ABORTED"

    def test_the_failed_childs_history_is_read_in_full(self, monkeypatch):
        """The failure is on the history's third page, past what a sample reads."""
        fake = self._fake()

        _handle(fake, monkeypatch, status="FAILED")

        failed_arn = _child_arn(SECTION_LABEL, f"c{self.FAILED_NUMBER:03d}")
        assert fake.read().count(failed_arn) == 3

    def test_the_execution_step_no_longer_names_the_fail_state(self, monkeypatch):
        steps = _handle(self._fake(), monkeypatch, status="FAILED")["steps"]

        [execution] = [s for s in steps if s["type"] == "Execution"]
        assert "ProcessSectionsFailed" not in execution["error"]
        assert execution["error"] == "ExtractionStep: ValueError: bad page"


@pytest.mark.unit
class TestOfSeveralFailedSectionsTheEarliestToStopIsNamed:
    """Sections still running when the first one fails can fail too before the Map Run
    aborts them. The one named is the shared rule's, :func:`first_failed_child`, which
    every reader of the history uses: the earliest to stop, which is neither the first
    listed nor the first started here."""

    STOPPED_AT = {2: 9, 4: 5, 5: 7}

    def _fake(self):
        children = []
        for number in range(1, 7):
            failed = number in self.STOPPED_AT
            row = _listed(
                SECTION_RUN, SECTION_LABEL, number, "FAILED" if failed else "SUCCEEDED"
            )
            if failed:
                row["stopDate"] = datetime(2026, 3, 1, 11, self.STOPPED_AT[number], 0)
            children.append(row)
        histories = {
            child["executionArn"]: _section_child(
                child["name"],
                fail_extraction=child["status"] == "FAILED",
                message=f"section {child['name']} failed",
            )
            for child in children
        }
        histories[DOCUMENT_ARN] = _distributed_document(failed=True)
        return _FakeStepFunctions(histories, {SECTION_RUN: children})

    def _failed_rows(self, fake):
        return [
            row
            for row in fake.children[SECTION_RUN]
            if row["status"] in FAILED_CHILD_STATUSES
        ]

    def test_the_earliest_to_stop_is_named(self, monkeypatch):
        result = _handle(self._fake(), monkeypatch, status="FAILED")

        assert result["error"] == "ExtractionStep: ValueError: section c004 failed"

    def test_it_is_the_child_the_shared_rules_choose(self, monkeypatch):
        fake = self._fake()
        result = _handle(fake, monkeypatch, status="FAILED")

        found = failed_child(self._fake(), fake.histories[DOCUMENT_ARN])

        assert first_failed_child(self._failed_rows(fake))["name"] == "c004"
        assert found["name"] == "c004"
        assert result["error"] == index._own_failure(found["events"])

    def test_the_fixture_discriminates(self):
        """The first failed child listed, and the first started, are another one."""
        rows = self._failed_rows(self._fake())

        assert rows[0]["name"] == "c002"
        assert min(rows, key=lambda row: row["startDate"])["name"] == "c002"

    def test_every_other_failed_section_carries_its_own_error(self, monkeypatch):
        steps = _handle(self._fake(), monkeypatch, status="FAILED")["steps"]

        [map_step] = _named(steps, SECTION_LABEL)
        errors = {
            number: map_step["mapIterationDetails"][number - 1]["error"]
            for number in self.STOPPED_AT
        }
        assert errors == {
            number: f"ExtractionStep: ValueError: section c{number:03d} failed"
            for number in self.STOPPED_AT
        }
        assert map_step["error"] == "Map state failed: 3 of 6 iterations failed"


def _shard_failed_section(recovered):
    """A section child whose shard Map ran twice.

    Not ``recovered``: both Map Runs failed and the Map's ``Catch`` failed the section.
    ``recovered``: the retry succeeded and the section failed later, in assessment.
    """
    history = (
        _Hist()
        .add("ExecutionStarted")
        .add("MapStateEntered", name="ChildExtractionShardMap")
        .add("MapStateStarted", length=2)
        .add("MapRunStarted", mapRunArn=SHARD_RUN_1)
        .add("MapRunFailed", error="States.ExceedToleratedFailureThreshold", cause="x")
        .add("MapRunStarted", mapRunArn=SHARD_RUN_2)
    )
    if not recovered:
        (
            history.add(
                "MapRunFailed",
                error="States.ExceedToleratedFailureThreshold",
                cause="x",
            )
            .add("FailStateEntered", name="ChildExtractionShardMapFailed")
            .add(
                "ExecutionFailed",
                error="ChildExtractionShardMapFailed",
                cause="Sharded extraction failed for section 2",
            )
        )
        return _later(history, 60)
    assessment_error = json.dumps(
        {"errorType": "AssessmentError", "errorMessage": "model refused"}
    )
    (
        history.add("MapRunSucceeded")
        .add("MapStateExited", name="ChildExtractionShardMap")
        .add("TaskStateEntered", name="ChildAssessmentStep")
        .add("TaskScheduled")
        .add("TaskStarted")
        .add("TaskFailed", error="AssessmentError", cause=assessment_error)
        .add("ExecutionFailed", error="AssessmentError", cause=assessment_error)
    )
    return _later(history, 60)


def _sharded_fake(recovered):
    section = _listed(SECTION_RUN, SECTION_LABEL, 2, "FAILED")
    first = _listed(SHARD_RUN_1, "ChildExtractionShardMap", 1, "FAILED")
    second = _listed(
        SHARD_RUN_2,
        "ChildExtractionShardMap",
        2,
        "SUCCEEDED" if recovered else "FAILED",
    )
    histories = {
        DOCUMENT_ARN: _distributed_document(failed=True),
        section["executionArn"]: _shard_failed_section(recovered),
        first["executionArn"]: _shard_child("shard 1 throttled"),
        second["executionArn"]: _shard_child(
            None if recovered else "shard 2 too large"
        ),
    }
    children = {
        SECTION_RUN: [_listed(SECTION_RUN, SECTION_LABEL, 1, "SUCCEEDED"), section],
        SHARD_RUN_1: [first],
        SHARD_RUN_2: [second],
    }
    histories[children[SECTION_RUN][0]["executionArn"]] = _section_child("1")
    return _FakeStepFunctions(histories, children)


@pytest.mark.unit
class TestAShardFailureInsideASectionChildIsFollowed:
    """The section child failed on its own DISTRIBUTED shard Map, whose child holds the
    Lambda error, so the attribution descends one more level."""

    def test_the_last_shard_map_runs_failed_child_is_named(self, monkeypatch):
        result = _handle(_sharded_fake(recovered=False), monkeypatch, status="FAILED")

        assert result["error"] == "ShardExtractionStep: ValueError: shard 2 too large"

    def test_the_shard_map_shows_the_run_it_failed_in_under_its_inline_name(
        self, monkeypatch
    ):
        """The shard Map ran twice; the first Map Run, which the ``Retry`` replaced, is
        not listed, so the Map step shows the second one's child."""
        fake = _sharded_fake(recovered=False)
        steps = _handle(fake, monkeypatch, "FAILED")["steps"]

        [shard_map] = _named(steps, "ExtractionShardMap")
        assert shard_map["mapIterations"] == 1
        assert [i["status"] for i in shard_map["mapIterationDetails"]] == ["FAILED"]
        assert len(_named(steps, "ShardExtractionStep")) == 1
        assert SHARD_RUN_1 not in fake.listed()
        assert set(fake.listed()) == {SECTION_RUN, SHARD_RUN_2}

    def test_the_shared_helper_names_the_same_child(self, monkeypatch):
        result = _handle(_sharded_fake(recovered=False), monkeypatch, status="FAILED")

        fake = _sharded_fake(recovered=False)
        found = failed_child(fake, fake.histories[DOCUMENT_ARN])

        assert found["mapRunArn"] == SHARD_RUN_2
        assert result["error"] == index._own_failure(found["events"])

    def test_a_shard_map_the_retry_recovered_is_not_blamed(self, monkeypatch):
        """The deepest failed child is the first shard Map Run's, which the retry
        recovered; the section failed afterwards, in assessment, so no shard Map Run
        is listed at all."""
        fake = _sharded_fake(recovered=True)
        result = _handle(fake, monkeypatch, status="FAILED")

        assert result["error"] == "AssessmentStep: AssessmentError: model refused"
        assert set(fake.listed()) == {SECTION_RUN}


@pytest.mark.unit
class TestTheCostOfOneCallIsBounded:
    def test_every_failed_and_timed_out_child_is_read_whatever_the_sample(self):
        statuses = ["FAILED"] * 4 + ["TIMED_OUT"] * 4 + ["SUCCEEDED"] * 10
        children = [
            _listed(SECTION_RUN, SECTION_LABEL, n, status)
            for n, status in enumerate(statuses, start=1)
        ]
        fake = _FakeStepFunctions({}, {SECTION_RUN: children})

        steps = index._steps_with_child_executions(
            fake, _distributed_document(failed=True)
        )

        read = fake.read()
        failed_arns = {
            c["executionArn"] for c in children if c["status"] != "SUCCEEDED"
        }
        assert failed_arns <= set(read)
        assert len(set(read)) == len(failed_arns) + index.MAX_SAMPLED_CHILD_HISTORIES
        [map_step] = _named(steps, SECTION_LABEL)
        assert [i["status"] for i in map_step["mapIterationDetails"]][:8] == [
            "FAILED"
        ] * 8

    def test_running_children_are_sampled_before_finished_ones(self):
        statuses = ["SUCCEEDED"] * 6 + ["RUNNING"] * 3
        children = [
            _listed(SECTION_RUN, SECTION_LABEL, n, status)
            for n, status in enumerate(statuses, start=1)
        ]
        fake = _FakeStepFunctions({}, {SECTION_RUN: children})

        index._steps_with_child_executions(fake, _distributed_document(failed=False))

        running = {c["executionArn"] for c in children if c["status"] == "RUNNING"}
        assert running <= set(fake.read())

    def test_of_many_shard_map_runs_only_the_one_the_failure_ended_in_is_listed(self):
        """An INLINE document whose sections shard records a Map Run per section."""
        runs = [f"{ACCOUNT_PREFIX}:mapRun:{THIS_SM}/shards:r{n}" for n in range(14)]
        history = _Hist().add("ExecutionStarted")
        for run in runs[:-1]:
            (
                history.add("MapStateEntered", name="ExtractionShardMap")
                .add("MapStateStarted", length=1)
                .add("MapRunStarted", mapRunArn=run)
                .add("MapRunSucceeded")
                .add("MapStateExited", name="ExtractionShardMap")
            )
        (
            history.add("MapStateEntered", name="ExtractionShardMap")
            .add("MapStateStarted", length=1)
            .add("MapRunStarted", mapRunArn=runs[-1])
            .add("MapRunFailed", error="States.ExceedToleratedFailureThreshold")
        )
        children = {
            run: [_listed(run, "shards", n, "SUCCEEDED")]
            for n, run in enumerate(runs[:-1], start=1)
        }
        children[runs[-1]] = [_listed(runs[-1], "shards", 99, "FAILED")]
        fake = _FakeStepFunctions({}, children)

        index._steps_with_child_executions(fake, history.events)

        assert fake.listed() == [runs[-1]]

    def test_a_failure_to_list_shows_the_executions_own_steps(self):
        events = _distributed_document(failed=True)
        fake = _FakeStepFunctions({}, list_error=RuntimeError("ThrottlingException"))

        steps = index._steps_with_child_executions(fake, events)

        assert steps == parse_execution_history(events)


def _workflow_definition():
    """The unified workflow, read through the reachability generator's own loader."""
    root = Path(__file__).resolve().parents[5]
    name = "hook_point_reachability_for_the_execution_resolver_tests"
    spec = importlib.util.spec_from_file_location(
        name, root / "scripts" / "generate_hook_point_reachability.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.load_asl(
        root / "patterns" / "unified" / "statemachine" / "workflow.asl.json"
    )


def _processor_states(map_state):
    names = []
    for name, state in map_state["ItemProcessor"]["States"].items():
        names.append(name)
        if state.get("Type") == "Map":
            names.extend(_processor_states(state))
    return names


@pytest.mark.unit
class TestTheInlineNamesAreTheWorkflowsOwn:
    """``_inline_state_name`` is a rule, so it is checked against the definition: each
    DISTRIBUTED section Map's states map one to one onto its INLINE twin's."""

    def _pairs(self):
        states = _workflow_definition()["States"]
        pairs = []
        for name, state in states.items():
            mode = state.get("ItemProcessor", {}).get("ProcessorConfig", {}).get("Mode")
            if state.get("Type") == "Map" and mode == "DISTRIBUTED":
                twin = states[name.removesuffix("Distributed")]
                pairs.append((_processor_states(state), _processor_states(twin)))
        return pairs

    def test_both_section_maps_have_a_distributed_twin(self):
        assert len(self._pairs()) == 2

    def test_the_section_maps_listed_are_the_workflows_distributed_section_maps(self):
        states = _workflow_definition()["States"]
        distributed = {
            name
            for name, state in states.items()
            if state.get("Type") == "Map"
            and state.get("ItemProcessor", {}).get("ProcessorConfig", {}).get("Mode")
            == "DISTRIBUTED"
        }

        assert distributed == index.SECTION_MAP_STATES

    def test_every_child_state_maps_onto_its_inline_twin(self):
        for child_states, inline_states in self._pairs():
            mapped = [index._inline_state_name(name) for name in child_states]
            assert sorted(mapped) == sorted(inline_states)

    def test_every_child_state_is_renamed(self):
        for child_states, _ in self._pairs():
            assert all("Child" in name for name in child_states)


def _two_shard_maps(failed_previous):
    """Two sections' shard Maps in flight at once in one INLINE document's history;
    the failure's ``previousEventId`` is ``failed_previous``."""
    history = (
        _Hist()
        .add("ExecutionStarted")
        .add("MapStateEntered", name="ExtractionShardMap")
        .add("MapRunStarted", mapRunArn=SHARD_RUN_1)
        .add("MapStateEntered", name="ExtractionShardMap")
        .add("MapRunStarted", mapRunArn=SHARD_RUN_2)
        .add(
            "MapRunFailed",
            previous=failed_previous,
            error="States.ExceedToleratedFailureThreshold",
        )
    )
    return history.events


@pytest.mark.unit
class TestAMapRunIsCorrelatedCausally:
    """Concurrent shard Maps interleave in one history, so the nearest Map Run can be a
    sibling's; the ``previousEventId`` chain decides, and position is the fallback."""

    @staticmethod
    def _fake():
        return _FakeStepFunctions(
            {},
            {
                SHARD_RUN_1: [_listed(SHARD_RUN_1, "shards-1", 1, "FAILED")],
                SHARD_RUN_2: [_listed(SHARD_RUN_2, "shards-2", 1, "FAILED")],
            },
        )

    def test_the_failed_map_run_is_the_one_its_chain_names(self):
        fake = self._fake()

        steps = index._steps_with_child_executions(
            fake, _two_shard_maps(failed_previous=3)
        )

        assert fake.listed() == [SHARD_RUN_1]
        maps = [s for s in steps if s["name"] == "ExtractionShardMap"]
        assert [s.get("mapIterations") for s in maps] == [1, None]

    def test_without_a_chain_the_latest_map_run_is_taken(self):
        events = _two_shard_maps(failed_previous=3)
        del events[-1]["previousEventId"]
        fake = self._fake()

        index._steps_with_child_executions(fake, events)

        assert fake.listed() == [SHARD_RUN_2]

    def test_a_map_run_that_did_not_end_the_execution_is_not_followed(self):
        events = _two_shard_maps(failed_previous=5)
        later = _Hist()
        later.events = events
        later.add("TaskStateEntered", name="AssessmentStep").add("TaskScheduled")
        later.add("TaskFailed", error="Boom", cause="c")
        fake = self._fake()

        steps = index._steps_with_child_executions(fake, later.events)

        assert fake.calls == []
        assert steps == parse_execution_history(later.events)

    def test_each_map_run_is_recorded_on_its_own_map_step(self):
        events = _two_shard_maps(failed_previous=5)
        events[4]["previousEventId"] = 2

        steps = index._parse_steps(events)

        maps = [s for s in steps if s["name"] == "ExtractionShardMap"]
        assert [s.get("mapRunArns") for s in maps] == [[SHARD_RUN_1, SHARD_RUN_2], None]

    def test_without_a_chain_a_map_run_goes_to_the_latest_map_step(self):
        events = _two_shard_maps(failed_previous=5)
        del events[4]["previousEventId"]

        steps = index._parse_steps(events)

        maps = [s for s in steps if s["name"] == "ExtractionShardMap"]
        assert [s.get("mapRunArns") for s in maps] == [[SHARD_RUN_1], [SHARD_RUN_2]]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cause", "expected"),
    [
        ("", "E"),
        ("not json", "E: not json"),
        ('["a list"]', "E"),
        ('{"errorMessage": "m"}', "E: m"),
        ('{"other": 1}', 'E: {\n  "other": 1\n}'),
    ],
)
def test_an_execution_failure_renders_its_cause_as_before(cause, expected):
    """The rendering the ``ExecutionFailed`` step has always had, now shared with the
    failure a child execution is attributed."""
    assert index._error_with_cause("E", cause) == expected


# --------------------------------------------------------------------------- #
# Failure detail: the processing functions' stack traces are shown to an Admin only
# --------------------------------------------------------------------------- #
_TRACE_LINE = 'File "/var/task/index.py", line 216, in handler'
_LAMBDA_CAUSE = json.dumps(
    {
        "errorMessage": "Profile not found",
        "errorType": "ConfigurationError",
        "stackTrace": [f"  {_TRACE_LINE}\n"],
    }
)


def _failed_execution_history():
    """A Lambda step that fails with a Python error payload, its Catch carrying the
    cause into the state's output, and the execution failing with the same cause."""
    caught = json.dumps(
        {
            "document": "x",
            "error": {"Error": "ConfigurationError", "Cause": _LAMBDA_CAUSE},
        }
    )
    return [
        {
            "id": 1,
            "type": "ExecutionStarted",
            "timestamp": datetime(2024, 1, 1, 10, 0, 0),
            "executionStartedEventDetails": {"input": "{}"},
        },
        {
            "id": 2,
            "type": "TaskStateEntered",
            "timestamp": datetime(2024, 1, 1, 10, 0, 1),
            "previousEventId": 1,
            "stateEnteredEventDetails": {"name": "OCRStep", "input": "{}"},
        },
        {
            "id": 3,
            "type": "TaskFailed",
            "timestamp": datetime(2024, 1, 1, 10, 0, 2),
            "previousEventId": 2,
            "taskFailedEventDetails": {
                "error": "ConfigurationError",
                "cause": _LAMBDA_CAUSE,
            },
        },
        {
            "id": 4,
            "type": "TaskStateExited",
            "timestamp": datetime(2024, 1, 1, 10, 0, 3),
            "previousEventId": 3,
            "stateExitedEventDetails": {"name": "OCRStep", "output": caught},
        },
        {
            "id": 5,
            "type": "ExecutionFailed",
            "timestamp": datetime(2024, 1, 1, 10, 0, 4),
            "previousEventId": 4,
            "executionFailedEventDetails": {
                "error": "ConfigurationError",
                "cause": _LAMBDA_CAUSE,
            },
        },
    ]


@pytest.fixture
def failed_execution(sfn):
    sfn.describe_execution.return_value = {
        **_describe_response(),
        "status": "FAILED",
        "output": json.dumps({"Error": "ConfigurationError", "Cause": _LAMBDA_CAUSE}),
    }
    sfn.get_execution_history.return_value = {"events": _failed_execution_history()}
    return sfn


@pytest.mark.unit
class TestStackTraceDetail:
    @pytest.mark.parametrize(
        "groups", [["Viewer"], ["Author"], ["Reviewer"], ["Annotator"]]
    )
    def test_withheld_from_a_caller_who_is_not_an_admin(
        self, failed_execution, scoped_caller, groups
    ):
        scoped_caller([], store={"doc#acme/statement.pdf": {"PK": "x"}})
        result = index.lambda_handler(_event(_execution_arn(), groups=groups), None)
        text = json.dumps(result)
        assert "/var/task" not in text
        assert "stackTrace" not in text
        assert "Stack trace:" not in text
        # The error itself is still shown, so a user can see why it failed.
        assert "Profile not found" in text
        failed = [s for s in result["steps"] if s["status"] == "FAILED"]
        assert failed and all("ConfigurationError" in s["error"] for s in failed)

    def test_shown_to_an_admin(self, failed_execution, scoped_caller):
        scoped_caller([])
        result = index.lambda_handler(_event(_execution_arn(), groups=["Admin"]), None)
        assert "/var/task/index.py" in json.dumps(result)

    @pytest.mark.parametrize(
        "text,kept",
        [
            ("Task timed out: X - " + json.dumps({"stackTrace": ["a"], "m": 1}), "m"),
            ("plain error", "plain error"),
            ("E: boom\n\nStack trace:\n  " + _TRACE_LINE, "E: boom"),
        ],
    )
    def test_every_error_shape_loses_its_trace(self, text, kept):
        out = index.withhold_stack_traces({"error": text})["error"]
        assert kept in out
        assert "stackTrace" not in out and _TRACE_LINE not in out

    def test_an_unparseable_trace_is_withheld_not_returned(self):
        out = index.withhold_stack_traces({"error": 'E: {"stackTrace": [broken'})
        assert "broken" not in out["error"]
        assert out["error"].startswith("E")
