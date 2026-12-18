# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The stack's Textract Insights OCR project custom resource."""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from idp_common.cfn import testing

PROJECT_ARN = "arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1"


@pytest.fixture(autouse=True)
def index():
    """A fresh ``index`` per test so patches stick."""
    sys.modules.pop("index", None)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if here not in sys.path:
        sys.path.insert(0, here)
    import index as module

    yield module
    sys.modules.pop("index", None)


def _event(request_type="Create", stack_name="mystack", physical=None):
    event = {
        "RequestType": request_type,
        "ResourceProperties": {"StackName": stack_name},
        "ResponseURL": "https://example.com/cfn",
        "StackId": "stack-id",
        "RequestId": "req-id",
        "LogicalResourceId": "TextractInsightsOCRProject",
    }
    if physical:
        event["PhysicalResourceId"] = physical
    return event


@pytest.fixture(autouse=True)
def _harness(monkeypatch):
    """Capture the one response each request sends (the contract's ``send``).

    These tests predate the contract; a Delete in them is a stack delete."""
    global HARNESS
    HARNESS = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    yield HARNESS


HARNESS = None


def _sent(index):
    """``(status, data, {"physicalResourceId", "reason"})`` of the last response."""
    assert HARNESS.responses, "the handler sent no response"
    response = HARNESS.responses[-1]
    return (
        response.status,
        response.data,
        {"physicalResourceId": response.physical_id, "reason": response.reason},
    )


@pytest.mark.unit
def test_the_settings_match_the_library(index):
    """The function cannot import idp_common, so its copy is held to the library's."""
    from idp_common.ocr import textract_insights_ocr as lib

    assert index.ocr_extraction_configuration() == lib.ocr_extraction_configuration()
    for name in ("mystack", "My Stack!", "", "a" * 200):
        assert index.ocr_project_name(name) == lib.ocr_project_name(name)


@pytest.mark.unit
def test_create_makes_the_project_and_returns_its_arn(index):
    client = MagicMock()
    client.list_projects.return_value = {"Projects": []}
    client.create_project.return_value = {
        "ProjectArn": PROJECT_ARN,
        "Status": "COMPLETED",
    }
    with patch.object(index, "_client", return_value=client):
        index.handler(_event(), None)
    status, data, kwargs = _sent(index)
    assert status == "SUCCESS" and data == {"ProjectArn": PROJECT_ARN}
    assert kwargs["physicalResourceId"] == "textract-insights-ocr-project/mystack-ocr"
    created = client.create_project.call_args.kwargs
    assert created["ProjectName"] == "mystack-ocr"
    assert "CustomConfiguration" not in created
    assert created["ExtractionConfiguration"]["BoundingBox"] == {"State": "ENABLED"}


@pytest.mark.unit
def test_an_existing_project_is_reused_and_its_settings_brought_current(index):
    client = MagicMock()
    client.list_projects.side_effect = [
        {"Projects": [{"ProjectName": "other", "ProjectArn": "x"}], "NextToken": "t"},
        {"Projects": [{"ProjectName": "mystack-ocr", "ProjectArn": PROJECT_ARN}]},
    ]
    with patch.object(index, "_client", return_value=client):
        index.handler(_event("Update"), None)
    assert _sent(index)[1] == {"ProjectArn": PROJECT_ARN}
    client.create_project.assert_not_called()
    client.update_project.assert_called_once()


@pytest.mark.unit
def test_delete_removes_the_project_named_by_the_physical_id(index):
    client = MagicMock()
    client.list_projects.return_value = {
        "Projects": [{"ProjectName": "old-name-ocr", "ProjectArn": PROJECT_ARN}]
    }
    with patch.object(index, "_client", return_value=client):
        index.handler(
            _event("Delete", physical="textract-insights-ocr-project/old-name-ocr"),
            None,
        )
    client.delete_project.assert_called_once_with(ProjectArn=PROJECT_ARN)
    assert _sent(index)[0] == "SUCCESS"


@pytest.mark.unit
def test_a_failed_delete_does_not_block_the_teardown(index):
    client = MagicMock()
    client.list_projects.return_value = {
        "Projects": [{"ProjectName": "mystack-ocr", "ProjectArn": PROJECT_ARN}]
    }
    client.delete_project.side_effect = RuntimeError("boom")
    with patch.object(index, "_client", return_value=client):
        index.handler(_event("Delete"), None)
    assert _sent(index)[0] == "SUCCESS"


@pytest.mark.unit
@pytest.mark.parametrize(
    "error",
    [
        ClientError(
            {
                "Error": {
                    "Code": "AccessDeniedException",
                    "Message": "This account is not allow listed",
                }
            },
            "ListProjects",
        ),
        EndpointConnectionError(endpoint_url="https://textract.example"),
    ],
)
def test_a_region_without_the_service_deploys_with_an_empty_arn(index, error):
    client = MagicMock()
    client.list_projects.side_effect = error
    with patch.object(index, "_client", return_value=client):
        index.handler(_event(), None)
    status, data, kwargs = _sent(index)
    assert status == "SUCCESS" and data == {"ProjectArn": ""}
    assert kwargs["physicalResourceId"].startswith(index._UNAVAILABLE_PREFIX)


_UNREACHABLE = EndpointConnectionError(endpoint_url="https://textract.example")


@pytest.mark.unit
def test_an_update_of_a_working_project_fails_rather_than_empty_the_arn(index):
    client = MagicMock()
    client.list_projects.side_effect = _UNREACHABLE
    event = _event("Update", physical="textract-insights-ocr-project/mystack-ocr")
    with patch.object(index, "_client", return_value=client):
        index.handler(event, None)
    assert _sent(index)[0] == "FAILED"


@pytest.mark.unit
def test_an_update_where_the_service_never_answered_still_degrades(index):
    client = MagicMock()
    client.list_projects.side_effect = _UNREACHABLE
    event = _event("Update", physical="textract-insights-ocr-unavailable/mystack-ocr")
    with patch.object(index, "_client", return_value=client):
        index.handler(event, None)
    status, data, kwargs = _sent(index)
    assert status == "SUCCESS" and data == {"ProjectArn": ""}
    assert kwargs["physicalResourceId"] == event["PhysicalResourceId"]


@pytest.mark.unit
def test_deleting_the_unavailable_marker_deletes_no_project(index):
    """An update that finally creates the project changes the physical id, and
    CloudFormation then deletes the old one: that must not delete the new project."""
    client = MagicMock()
    client.list_projects.return_value = {
        "Projects": [{"ProjectName": "mystack-ocr", "ProjectArn": PROJECT_ARN}]
    }
    event = _event("Delete", physical="textract-insights-ocr-unavailable/mystack-ocr")
    with patch.object(index, "_client", return_value=client):
        index.handler(event, None)
    client.delete_project.assert_not_called()
    assert _sent(index)[0] == "SUCCESS"


@pytest.mark.unit
def test_an_access_denial_from_the_stacks_own_permissions_fails_the_deployment(index):
    """Only the service's own 'not allow listed' answer means unavailable; a
    boundary or SCP denying the call must not deploy a silently empty backend."""
    client = MagicMock()
    client.list_projects.side_effect = ClientError(
        {
            "Error": {
                "Code": "AccessDeniedException",
                "Message": "User is not authorized to perform textract:ListProjects",
            }
        },
        "ListProjects",
    )
    with patch.object(index, "_client", return_value=client):
        index.handler(_event(), None)
    assert _sent(index)[0] == "FAILED"


@pytest.mark.unit
def test_any_other_failure_fails_the_stack_operation(index):
    client = MagicMock()
    client.list_projects.return_value = {"Projects": []}
    client.create_project.side_effect = ClientError(
        {"Error": {"Code": "ValidationException", "Message": "bad"}}, "CreateProject"
    )
    with patch.object(index, "_client", return_value=client):
        index.handler(_event(), None)
    assert _sent(index)[0] == "FAILED"


@pytest.mark.unit
def test_the_client_gives_up_on_a_connection_well_inside_the_function_timeout(index):
    with patch.object(index.boto3, "client") as make:
        index._client()
    config = make.call_args.kwargs["config"]
    assert config.connect_timeout == 5
    assert config.retries == {"mode": "standard", "max_attempts": 3}


@pytest.mark.unit
def test_a_connect_timeout_fails_the_stack_naming_the_endpoint_and_the_switch(index):
    from botocore.exceptions import ConnectTimeoutError

    client = MagicMock()
    client.list_projects.side_effect = ConnectTimeoutError(
        endpoint_url="https://textract.us-east-1.amazonaws.com"
    )
    with patch.object(index, "_client", return_value=client):
        index.handler(_event(), None)
    status, _, kwargs = _sent(index)
    assert status == "FAILED"
    assert "textract interface endpoint" in kwargs["reason"]
    assert "EnableTextractInsightsOCRProject" in kwargs["reason"]


@pytest.mark.unit
def test_a_denial_from_the_stacks_own_permissions_names_the_switch(index):
    client = MagicMock()
    client.list_projects.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "explicit deny"}},
        "ListProjects",
    )
    with patch.object(index, "_client", return_value=client):
        index.handler(_event(), None)
    assert "EnableTextractInsightsOCRProject" in _sent(index)[2]["reason"]
