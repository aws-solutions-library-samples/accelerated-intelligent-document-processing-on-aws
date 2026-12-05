# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Workflow API Lambda on both routes, against moto tables."""

import importlib.util
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

HANDLER = Path(__file__).resolve().parents[1] / "index.py"

DEFINITION = {
    "schema": "idp-workflow/1",
    "id": "wf",
    "steps": [{"id": "done", "type": "verdict", "verdict": "approve"}],
}


def _table(resource, name, gsi=False):
    attrs = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    kwargs = dict(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attrs,
        BillingMode="PAY_PER_REQUEST",
    )
    if gsi:
        attrs += [
            {"AttributeName": "wfIndexPk", "AttributeType": "S"},
            {"AttributeName": "wfIndexSk", "AttributeType": "S"},
            {"AttributeName": "allIndexPk", "AttributeType": "S"},
        ]
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "WorkflowCases",
                "KeySchema": [
                    {"AttributeName": "wfIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
            {
                "IndexName": "AllCases",
                "KeySchema": [
                    {"AttributeName": "allIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
        ]
    resource.create_table(**kwargs)


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CASES_TABLE", "cases")
    monkeypatch.setenv("WORKFLOWS_TABLE", "workflows")
    monkeypatch.setenv("POLICIES_TABLE", "policies")
    monkeypatch.setenv("INSTALLED_FEATURES_TABLE", "installed")
    monkeypatch.delenv("DMN_ENGINE_FUNCTION", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        _table(resource, "cases", gsi=True)
        _table(resource, "workflows")
        _table(resource, "policies")
        resource.create_table(
            TableName="installed",
            KeySchema=[{"AttributeName": "featureId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "featureId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        spec = importlib.util.spec_from_file_location("workflows_api_index", HANDLER)
        module = importlib.util.module_from_spec(spec)
        sys.modules["workflows_api_index"] = module
        spec.loader.exec_module(module)
        yield module


def _user_event(field, arguments, groups=("Author",)):
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {"claims": {"sub": "u-1", "cognito:groups": list(groups)}},
    }


def _iam_event(field, arguments, arn="arn:aws:sts::111122223333:assumed-role/pack/s"):
    return {
        "httpMethod": "POST",
        "pathParameters": {"field": field},
        "requestContext": {"identity": {"userArn": arn}},
        "body": json.dumps({"arguments": arguments}),
    }


def test_the_cognito_route_runs_an_operation_with_input_as_json_text(handler):
    out = handler.handler(
        _user_event(
            "putWorkflowDraft", {"input": json.dumps({"definition": DEFINITION})}
        )
    )
    assert (out["id"], out["revision"], out["status"]) == ("wf", 1, "draft")
    got = handler.handler(
        _user_event("getWorkflowRevision", {"input": {"workflowId": "wf"}}, ("Viewer",))
    )
    assert got["definition"]["id"] == "wf"


@pytest.mark.parametrize(
    ("field", "arguments", "groups", "raised"),
    [
        (
            "putWorkflowDraft",
            {"input": {"definition": DEFINITION}},
            ("Viewer",),
            PermissionError,
        ),
        (
            "getCase",
            {"input": {"caseId": "c-missing"}},
            ("Viewer",),
            "ResourceNotFound",
        ),
        ("startCase", {"input": {}}, ("Author",), ValueError),
        ("listTasks", {"input": {}}, ("Admin",), "UnknownOperation"),
        ("getCase", {"input": "{not json"}, ("Viewer",), ValueError),
    ],
)
def test_errors_reach_the_dispatcher_as_the_class_names_it_maps(
    handler, field, arguments, groups, raised
):
    with pytest.raises(Exception) as caught:
        handler.handler(_user_event(field, arguments, groups))
    if isinstance(raised, str):
        assert type(caught.value).__name__ == raised
    else:
        assert isinstance(caught.value, raised)


def test_an_index_still_building_reaches_the_dispatcher_as_a_reported_500(
    handler, monkeypatch
):
    """The dispatcher passes a ReportedServerError's message through; any other
    unexpected error would reach the caller as a generic 500 with no reason."""
    from botocore.exceptions import ClientError

    def backfilling(*args, **kwargs):
        raise ClientError(
            {
                "Error": {
                    "Code": "ValidationException",
                    "Message": "Cannot read from backfilling global secondary index: AllCases",
                }
            },
            "Query",
        )

    monkeypatch.setattr(handler._API.cases, "list_cases", backfilling)
    with pytest.raises(Exception) as caught:
        handler.handler(_user_event("listCases", {"input": {}}, ("Admin",)))
    assert type(caught.value).__name__ == "ReportedServerError"
    assert "AllCases index is still being built" in str(caught.value)


def test_an_unauthorized_refusal_keeps_the_prefix_the_dispatcher_reads(handler):
    with pytest.raises(PermissionError, match="^Unauthorized"):
        handler.handler(
            _user_event(
                "putWorkflowDraft", {"input": {"definition": DEFINITION}}, ("Viewer",)
            )
        )


def test_an_event_with_no_identity_is_refused(handler):
    with pytest.raises(PermissionError):
        handler.handler(
            {"info": {"fieldName": "listWorkflows"}, "arguments": {"input": {}}}
        )


def test_the_iam_route_refuses_a_role_with_no_registered_service_role(handler):
    out = handler.handler(_iam_event("listWorkflows", {"input": {}}))
    assert out["statusCode"] == 403
    assert json.loads(out["body"])["errors"][0]["errorType"] == "Unauthorized"


def test_the_iam_route_admits_a_registered_role_for_its_operations_only(
    handler, monkeypatch
):
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    ok = handler.handler(
        _iam_event("putWorkflowDraft", {"input": {"definition": DEFINITION}})
    )
    assert ok["statusCode"] == 200 and json.loads(ok["body"])["source"] == "designer"
    denied = handler.handler(_iam_event("approveRevision", {"input": {}}))
    assert denied["statusCode"] == 403
    bad = handler.handler({**_iam_event("listWorkflows", {}), "body": "{oops"})
    assert bad["statusCode"] == 400


def test_the_iam_route_refuses_a_user_arn(handler, monkeypatch):
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    out = handler.handler(
        _iam_event(
            "listWorkflows", {"input": {}}, arn="arn:aws:iam::111122223333:user/alice"
        )
    )
    assert out["statusCode"] == 403


def test_a_policy_round_trips_through_the_cognito_route(handler):
    policy = {
        "policyNumber": "HPM-1",
        "insured": {"id": "pet-1"},
        "startDate": "2026-01-15",
        "endDate": "2027-01-14",
        "policyFormId": "HPM-COMPLETE-2026",
    }
    handler.handler(_user_event("putPolicy", {"input": {"policy": policy}}))
    got = handler.handler(
        _user_event("getPolicy", {"input": {"policyNumber": "HPM-1"}}, ("Viewer",))
    )
    assert got["policyFormId"] == "HPM-COMPLETE-2026"
    acc = handler.handler(
        _user_event(
            "getAccumulators",
            {
                "input": {
                    "policyNumber": "HPM-1",
                    "on": "2026-03-01",
                    "names": ["limit_used"],
                }
            },
            ("Viewer",),
        )
    )
    assert acc == {"periodStart": "2026-01-15", "values": {"limit_used": "0"}}


def _install(status, roles=("designer",), role="pack"):
    boto3.resource("dynamodb").Table("installed").put_item(
        Item={
            "featureId": "designer-ext",
            "workflowServicePrincipals": {
                f"arn:aws:iam::111122223333:role/{role}": list(roles)
            },
            "workflowServiceRolesStatus": status,
        }
    )


def test_the_iam_route_admits_an_approved_feature_registration_only(handler):
    _install("pending")
    assert (
        handler.handler(_iam_event("listWorkflows", {"input": {}}))["statusCode"] == 403
    )
    # A pending registration is approved by an Admin on the Cognito route.
    with pytest.raises(PermissionError):
        handler.handler(
            _user_event(
                "approveFeatureServiceRoles", {"input": {"featureId": "designer-ext"}}
            )
        )
    approved = handler.handler(
        _user_event(
            "approveFeatureServiceRoles",
            {"input": {"featureId": "designer-ext"}},
            ("Admin",),
        )
    )
    assert approved["status"] == "approved"
    ok = handler.handler(_iam_event("listWorkflows", {"input": {}}))
    assert ok["statusCode"] == 200
    # Its service role admits its own operations only.
    assert handler.handler(_iam_event("startCase", {"input": {}}))["statusCode"] == 403
    # Approving a registration is never a service's operation.
    refused = handler.handler(
        _iam_event("approveFeatureServiceRoles", {"input": {"featureId": "x"}})
    )
    assert refused["statusCode"] == 403


def test_the_iam_route_admits_an_admin_registered_principal(handler):
    class Context:
        invoked_function_arn = (
            "arn:aws:lambda:us-east-1:111122223333:function:stack-workflows-api"
        )

    handler.handler(
        _user_event(
            "putServicePrincipal",
            {
                "input": {
                    "roleArn": "arn:aws:iam::111122223333:role/pack",
                    "roles": ["case-starter"],
                }
            },
            ("Admin",),
        ),
        Context(),
    )
    # The account is learned from the context: another account's role is refused.
    with pytest.raises(ValueError):
        handler.handler(
            _user_event(
                "putServicePrincipal",
                {
                    "input": {
                        "roleArn": "arn:aws:iam::999999999999:role/pack",
                        "roles": ["case-starter"],
                    }
                },
                ("Admin",),
            ),
            Context(),
        )
    listed = handler.handler(
        _user_event("listServicePrincipals", {"input": {}}, ("Admin",))
    )
    assert [e["roleKey"] for e in listed["items"]] == ["aws:111122223333:pack"]
    assert (
        handler.handler(_iam_event("getCase", {"input": {"caseId": "c-x"}}))[
            "statusCode"
        ]
        == 404
    )


def test_approving_with_nothing_pending_is_a_conflict(handler):
    with pytest.raises(Exception) as caught:
        handler.handler(
            _user_event(
                "approveFeatureServiceRoles",
                {"input": {"featureId": "nothing"}},
                ("Admin",),
            )
        )
    assert type(caught.value).__name__ == "Conflict"


def test_a_case_summary_names_the_claim_and_is_never_logged(handler, caplog):
    import logging

    handler.handler(
        _user_event("putWorkflowDraft", {"input": {"definition": DEFINITION}})
    )
    with caplog.at_level(logging.DEBUG):
        case = handler.handler(
            _user_event(
                "startCase",
                {
                    "input": {
                        "workflowId": "wf",
                        "test": True,
                        "identifiers": {"claim_number": "CLM-SECRET-4"},
                    }
                },
            )
        )
        got = handler.handler(
            _user_event("getCase", {"input": {"caseId": case["caseId"]}})
        )
    assert got["events"][0]["summary"] == "Claim CLM-SECRET-4 received"
    ours = [
        r.getMessage()
        for r in caplog.records
        if not r.name.startswith(("botocore", "boto3", "urllib3", "moto"))
    ]
    assert any("getCase" in m for m in ours)
    assert not any("CLM-SECRET-4" in m for m in ours)


def test_the_runtime_is_wired_when_the_stack_provides_it(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name, value in {
        "CASES_TABLE": "cases",
        "WORKFLOWS_TABLE": "workflows",
        "POLICIES_TABLE": "policies",
        "STACK_NAME": "idp",
        "STATE_MACHINE_ARN_PREFIX": "arn:aws:states:us-east-1:111122223333:stateMachine:",
        "STATE_MACHINE_ROLE_ARN": "arn:aws:iam::111122223333:role/wf",
        "STATE_MACHINE_LOG_GROUP_ARN": "arn:aws:logs:us-east-1:111122223333:log-group:g:*",
        "WORKFLOW_STEPS_FUNCTION_ARN": "arn:aws:lambda:us-east-1:111122223333:function:s",
        "WORKFLOW_TRACING": "true",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        spec = importlib.util.spec_from_file_location("workflows_api_wired", HANDLER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        machines = module._API.state_machines
        assert machines.name_for("claim", 2) == "idp-wf-claim-r2"
        assert machines.tracing is True and machines.log_group_arn.endswith(":*")
