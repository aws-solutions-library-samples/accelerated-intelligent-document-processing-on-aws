# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The test-run mutations hold every named run to the caller's configuration scope.

``abortTestRuns`` and ``deleteTests`` act on runs named by id. A run is scoped by the
profile it ran under (``ConfigVersion`` on its ``testrun#<id>`` record), as the
test-run reads are, so a caller whose ``allowedConfigVersions`` excludes that profile
is refused before any document is told to stop, any status is written or anything is
deleted. A missing run is refused with the same message, so the refusal does not say
which ids exist.
"""

import importlib.util
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.unit

_LAMBDA_ROOT = os.path.join(
    os.path.dirname(__file__), "../../../../nested/api-resolvers/src/lambda"
)


def _load(function_dir, module_name):
    with patch("boto3.resource"), patch("boto3.client"):
        spec = importlib.util.spec_from_file_location(
            module_name, os.path.join(_LAMBDA_ROOT, function_dir, "index.py")
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    return module


class _Table:
    """A tracking table holding the given ``testrun#<id>`` records."""

    def __init__(self, runs):
        self.runs = runs
        self.updates = []
        self.deletes = []

    def get_item(self, Key, **_kwargs):
        run_id = Key["PK"].removeprefix("testrun#")
        if run_id in self.runs:
            return {"Item": {"PK": Key["PK"], **self.runs[run_id]}}
        return {}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)
        return {}

    def delete_item(self, **kwargs):
        self.deletes.append(kwargs)
        return {}


def _event(groups, run_ids):
    return {
        "identity": {
            "claims": {
                "cognito:groups": groups,
                "email": "author@example.com",
                "sub": "sub-1",
            }
        },
        "arguments": {"testRunIds": run_ids},
    }


_RUNS = {
    "run-a": {"Status": "RUNNING", "ConfigVersion": "team-a", "Files": ["x.pdf"]},
    "run-b": {"Status": "RUNNING", "ConfigVersion": "team-b", "Files": ["y.pdf"]},
}


@pytest.fixture
def abort_index(monkeypatch):
    monkeypatch.setenv("TRACKING_TABLE_NAME", "tracking")
    monkeypatch.setenv("ABORT_WORKFLOW_FUNCTION_NAME", "abort-workflow")
    monkeypatch.setenv("TEST_RESULT_CACHE_UPDATE_QUEUE_URL", "https://queue")
    monkeypatch.setenv("USERS_TABLE_NAME", "users")
    index = _load("abort_test_runs", "abort_test_runs_scope_index")
    table = _Table(dict(_RUNS))
    index.dynamodb = MagicMock()
    index.dynamodb.Table.return_value = table
    index.lambda_client = MagicMock()
    index.sqs_client = MagicMock()
    index._user_scope_cache.clear()
    return index, table


@pytest.fixture
def delete_index(monkeypatch):
    monkeypatch.setenv("TRACKING_TABLE_NAME", "tracking")
    monkeypatch.setenv("DELETE_DOCUMENT_FUNCTION_NAME", "delete-document")
    monkeypatch.delenv("BASELINE_BUCKET", raising=False)
    monkeypatch.setenv("USERS_TABLE_NAME", "users")
    index = _load("delete_tests", "delete_tests_scope_index")
    table = _Table(dict(_RUNS))
    index.dynamodb = MagicMock()
    index.dynamodb.Table.return_value = table
    index.lambda_client = MagicMock()
    index._user_scope_cache.clear()
    return index, table


def _scoped_to(*profiles):
    return patch(
        "idp_common.document_scope.resolve_allowed_config_versions",
        return_value=list(profiles),
    )


@pytest.mark.parametrize("run_ids", [["run-b"], ["run-a", "run-b"], ["no-such-run"]])
def test_abort_refuses_a_run_outside_the_callers_scope(abort_index, run_ids):
    index, table = abort_index
    with _scoped_to("team-a"), pytest.raises(PermissionError, match="Unauthorized"):
        index.lambda_handler(_event(["Author"], run_ids), None)
    # Refused before anything was acted on, including the in-scope run.
    index.lambda_client.invoke.assert_not_called()
    index.sqs_client.send_message.assert_not_called()
    assert table.updates == []


def test_abort_proceeds_for_a_run_inside_the_callers_scope(abort_index):
    index, table = abort_index
    index._stop_documents = MagicMock(return_value={})
    index._wait_for_documents_terminal_state = MagicMock(return_value=set())
    index._queue_metrics_calculation = MagicMock(return_value=False)
    with _scoped_to("team-a"):
        result = index.lambda_handler(_event(["Author"], ["run-a"]), None)
    assert result["abortedCount"] == 1
    assert len(table.updates) == 1


def test_abort_does_not_scope_an_admin(abort_index):
    index, table = abort_index
    index._stop_documents = MagicMock(return_value={})
    index._wait_for_documents_terminal_state = MagicMock(return_value=set())
    index._queue_metrics_calculation = MagicMock(return_value=False)
    with patch("idp_common.document_scope.resolve_allowed_config_versions") as lookup:
        result = index.lambda_handler(_event(["Admin"], ["run-b"]), None)
    lookup.assert_not_called()
    assert result["abortedCount"] == 1


@pytest.mark.parametrize("run_ids", [["run-b"], ["run-a", "run-b"], ["no-such-run"]])
def test_delete_refuses_a_run_outside_the_callers_scope(delete_index, run_ids):
    index, table = delete_index
    with _scoped_to("team-a"), pytest.raises(PermissionError, match="Unauthorized"):
        index.lambda_handler(_event(["Author"], run_ids), None)
    assert table.deletes == []
    index.lambda_client.invoke.assert_not_called()


def test_delete_proceeds_for_a_run_inside_the_callers_scope(delete_index):
    index, table = delete_index
    with _scoped_to("team-a"):
        assert index.lambda_handler(_event(["Author"], ["run-a"]), None) is True
    assert len(table.deletes) == 1
