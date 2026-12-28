# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""syncBdaIdp: what a failure reports, and which project ARNs it accepts.

A failed sync reports a generic message with a request id in its result, and the
exception detail goes to the log. A caller-supplied ``bdaProjectArn`` must be a
Bedrock Data Automation project in this function's own partition, account and
Region, and is refused with a ``ValueError`` (HTTP 400 at the dispatcher) before
any BDA call is made.
"""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

OWN_ACCOUNT = "123456789012"
OWN_PROJECT = f"arn:aws:bedrock:us-east-1:{OWN_ACCOUNT}:data-automation-project/p1"
FUNCTION_ARN = f"arn:aws:lambda:us-east-1:{OWN_ACCOUNT}:function:IDP-SyncBdaIdp"
ROLE = f"arn:aws:sts::{OWN_ACCOUNT}:assumed-role/IDP-SyncBdaIdpRole/session"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "sync_bda_idp_resolver_index_errors", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_bda_idp_resolver_index_errors"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _event(arn):
    return {
        "info": {"fieldName": "syncBdaIdp"},
        "arguments": {
            "versionName": "default",
            "direction": "bda_to_idp",
            "bdaProjectArn": arn,
            "saveArn": False,
        },
        "identity": {"claims": {"cognito:groups": ["Admin"], "email": "a@example.com"}},
    }


@pytest.fixture
def context():
    return MagicMock(invoked_function_arn=FUNCTION_ARN, aws_request_id="req-42")


@pytest.fixture
def service(monkeypatch):
    # A manager double whose profile exists: the resolver refuses a profile that
    # does not exist before it reads the named ARN (test_missing_profile.py).
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "IDP-ConfigurationTable")
    manager = MagicMock()
    manager.get_bda_project_arn.return_value = None
    monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: manager)
    monkeypatch.setattr(
        index, "configured_backend_for_version", lambda *a, **k: index.BACKEND_BDA
    )
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    svc = MagicMock()
    svc.orphaned_blueprint_arns = []
    with patch.object(index, "BlueprintService", return_value=svc) as cls:
        yield cls, svc


@pytest.mark.unit
@pytest.mark.parametrize(
    "arn",
    [
        "arn:aws:bedrock:us-east-1:210987654321:data-automation-project/p1",
        f"arn:aws:bedrock:eu-west-1:{OWN_ACCOUNT}:data-automation-project/p1",
        f"arn:aws-us-gov:bedrock:us-east-1:{OWN_ACCOUNT}:data-automation-project/p1",
        "arn:aws:bedrock:us-east-1:aws:data-automation-project/public-default",
        f"arn:aws:bedrock:us-east-1:{OWN_ACCOUNT}:blueprint/p1",
        "not-an-arn",
    ],
)
def test_a_project_arn_outside_this_deployment_is_refused(service, context, arn):
    cls, _svc = service

    with pytest.raises(ValueError) as excinfo:
        index.handler(_event(arn), context)

    # The dispatcher maps a resolver's ValueError to 400 by this exact class name.
    assert type(excinfo.value) is ValueError
    assert "bdaProjectArn" in str(excinfo.value)
    cls.assert_not_called()


@pytest.mark.unit
def test_this_deployments_project_arn_is_accepted(service, context):
    cls, svc = service
    svc.create_blueprints_from_custom_configuration.return_value = []

    index.handler(_event(OWN_PROJECT), context)

    cls.assert_called_once_with(dataAutomationProjectArn=OWN_PROJECT)


@pytest.mark.unit
def test_a_failed_sync_reports_a_request_id_not_the_aws_error(service, context, caplog):
    from botocore.exceptions import ClientError

    _cls, svc = service
    svc.create_blueprints_from_custom_configuration.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": f"User: {ROLE}"}},
        "GetDataAutomationProject",
    )
    event = _event(OWN_PROJECT)
    event["arguments"]["direction"] = "idp_to_bda"

    with caplog.at_level("ERROR"):
        result = index.handler(event, context)

    assert result["success"] is False
    message = result["error"]["message"]
    assert svc.create_blueprints_from_custom_configuration.called
    assert ROLE not in message
    assert "AccessDenied" not in message
    assert "req-42" in message
    assert any(
        ROLE in r.getMessage() and "req-42" in r.getMessage() for r in caplog.records
    )
