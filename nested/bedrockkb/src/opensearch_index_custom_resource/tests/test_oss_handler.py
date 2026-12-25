# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""InvokeCreateOSSIndexLambdaFunction under the custom-resource contract.

Create adopts an index that already exists instead of failing after ten attempts
(an adopt-or-create fix), and Delete removes the index only where the contract's table says the
resource is really going away.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import oss_handler
import oss_utils
import pytest
from opensearchpy import AuthorizationException
from opensearchpy import ConnectionError as OpenSearchConnectionError

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

INDEX = "bedrock-knowledge-base-default-index"
PROPS = {
    "data_access_policy_name": "policy",
    "collection_endpoint": "https://abc.us-east-1.aoss.amazonaws.com",
    "index_name": INDEX,
    "embedding_model_id": next(iter(oss_utils.MODEL_ID_TO_INDEX_REQUEST_MAP)),
}


@pytest.fixture
def session(monkeypatch):
    """The boto3 session the handler builds its clients from. Only the
    collection's HTTP client is replaced, so any other client the handler asks
    the session for is recorded on ``session.client``."""
    session = MagicMock()
    monkeypatch.setattr(oss_handler, "get_session", lambda: session)
    return session


@pytest.fixture
def oss(monkeypatch, session):
    http = MagicMock()
    http.indices.exists.return_value = False
    monkeypatch.setattr(oss_handler, "get_oss_http_client", lambda *a: http)
    monkeypatch.setattr(oss_utils, "sleep", lambda seconds: None)
    return http


@pytest.mark.parametrize("existing", [True, False], ids=["exists", "absent"])
def test_create_adopts_an_existing_index(monkeypatch, oss, existing):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    oss.indices.exists.return_value = existing
    response = harness.invoke(
        oss_handler.lambda_handler, testing.event("Create", PROPS)
    )
    assert response.status == cr.SUCCESS
    base, record = cr.split_physical_id(response.physical_id)
    assert base == INDEX
    assert bool(record.get("adopted")) is existing
    assert oss.indices.create.called is not existing


def test_an_index_created_concurrently_is_success_not_ten_retries(monkeypatch, oss):
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    oss.indices.create.side_effect = Exception(
        "RequestError(400, 'resource_already_exists_exception', 'index exists')"
    )
    response = harness.invoke(
        oss_handler.lambda_handler, testing.event("Create", PROPS)
    )
    assert response.status == cr.SUCCESS
    assert oss.indices.create.call_count == 1


def test_a_failing_create_answers_failed(monkeypatch, oss):
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    oss.indices.create.side_effect = Exception("boom")
    response = harness.invoke(
        oss_handler.lambda_handler, testing.event("Create", PROPS)
    )
    assert response.status == cr.FAILED and "boom" in response.reason


def test_an_unchanged_update_keeps_the_index_and_its_id(monkeypatch, oss):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    pid = testing.adopted_id(INDEX)
    response = harness.invoke(
        oss_handler.lambda_handler,
        testing.event("Update", PROPS, physical_id=pid, old_properties=PROPS),
    )
    assert response.physical_id == pid
    oss.indices.delete.assert_not_called()


def test_a_renamed_index_is_a_replacement(monkeypatch, oss):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    new = dict(PROPS, index_name="renamed")
    response = harness.invoke(
        oss_handler.lambda_handler,
        testing.event("Update", new, physical_id=INDEX, old_properties=PROPS),
    )
    assert response.physical_id == "renamed"
    oss.indices.delete.assert_called_once_with(index=INDEX)


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, oss, row, adopted):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    pid = cr.physical_id_with(INDEX, adopted=adopted)
    response = harness.invoke(
        oss_handler.lambda_handler,
        testing.event("Delete", PROPS, physical_id=pid, stack_id=stack_id),
    )
    assert response.status == cr.SUCCESS
    acted = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    if acted:
        oss.indices.delete.assert_called_once_with(index=INDEX)
    else:
        oss.indices.delete.assert_not_called()


@pytest.mark.parametrize("request_type", ["Create", "Update", "Delete"])
def test_the_handler_never_edits_the_data_access_policy(
    monkeypatch, oss, session, request_type
):
    """The template grants this function's role in the data access policy, so the
    handler needs no control-plane client at all. It used to append its own session
    to the policy and write a description, a change neither CloudFormation nor
    Terraform made, which failed every later Terraform apply (#3096)."""
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    new = dict(PROPS, index_name="renamed")
    event = {
        "Create": testing.event("Create", PROPS),
        "Update": testing.event("Update", new, physical_id=INDEX, old_properties=PROPS),
        "Delete": testing.event("Delete", PROPS, physical_id=INDEX),
    }[request_type]
    response = harness.invoke(oss_handler.lambda_handler, event)
    assert response.status == cr.SUCCESS, response.reason
    assert session.client.call_args_list == []


def test_a_create_waits_while_the_new_policy_takes_effect(monkeypatch, oss):
    """The policy that admits this role is made or changed just before the
    resource runs, so the collection can refuse the first requests (403)."""
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    refused = AuthorizationException("403 not authorized")
    unanswered = OpenSearchConnectionError("connection refused")
    oss.indices.exists.side_effect = [unanswered, refused, False]
    response = harness.invoke(
        oss_handler.lambda_handler, testing.event("Create", PROPS)
    )
    assert response.status == cr.SUCCESS, response.reason
    assert oss.indices.exists.call_count == 3
    oss.indices.create.assert_called_once()


def test_a_refusal_that_outlasts_the_wait_fails_the_create(monkeypatch, oss):
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    clock = iter(range(0, 10_000, oss_utils.ACCESS_POLL_SECONDS))
    monkeypatch.setattr(oss_utils, "monotonic", lambda: next(clock))
    oss.indices.exists.side_effect = AuthorizationException("403 not authorized")
    response = harness.invoke(
        oss_handler.lambda_handler, testing.event("Create", PROPS)
    )
    assert response.status == cr.FAILED and "403" in response.reason
    # One request per poll, each one poll later on the clock, until the deadline.
    expected = oss_utils.ACCESS_WAIT_SECONDS // oss_utils.ACCESS_POLL_SECONDS
    assert oss.indices.exists.call_count == expected
    oss.indices.create.assert_not_called()


def test_other_errors_are_not_waited_out(monkeypatch, oss):
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    oss.indices.exists.side_effect = RuntimeError("connection reset")
    response = harness.invoke(
        oss_handler.lambda_handler, testing.event("Create", PROPS)
    )
    assert response.status == cr.FAILED
    assert oss.indices.exists.call_count == 1
