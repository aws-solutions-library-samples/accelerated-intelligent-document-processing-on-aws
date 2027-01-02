# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The second-line retry behind the pipeline-hooks role and the OCR-projects probe.

The weekly deployment-variant run failed Step 14 (pipeline hooks) when
AttachRolePolicy was throttled past the client's ten adaptive retries while other
runs were tearing down, and the "OCR projects off" probe was throttled on
GetFunctionConfiguration, where the client had no adaptive retries at all. Both
calls now go through
`_retry_transient_aws_call`: a throttle or 5xx is retried a bounded number of
times, and any other error is raised at once.

Every client here is a real boto3 client under botocore's Stubber with fake
credentials, so no call reaches AWS, and `time.sleep` is replaced so no test waits.
"""

import boto3
import pytest
from botocore.stub import Stubber

ROLE = "idp-citest-hook-abc-role"
ROLE_ARN = f"arn:aws:iam::123456789012:role/{ROLE}"
ROLE_RESPONSE = {
    "Role": {
        "Path": "/",
        "RoleName": ROLE,
        "RoleId": "AROAROLEID0001EXAMPLE",
        "Arn": ROLE_ARN,
        "CreateDate": "2027-01-01T00:00:00Z",
    }
}


def _client(service):
    return boto3.client(
        service,
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="fake-secret-key-EXAMPLE",
    )


@pytest.fixture
def sleeps(cbd, monkeypatch):
    recorded = []
    monkeypatch.setattr(cbd.time, "sleep", recorded.append)
    return recorded


def _throttle(stub, method, code="Throttling", status=400):
    stub.add_client_error(
        method,
        service_error_code=code,
        service_message="Rate exceeded",
        http_status_code=status,
    )


@pytest.mark.unit
def test_a_throttled_attach_role_policy_is_retried_and_succeeds(cbd, sleeps):
    iam = _client("iam")
    with Stubber(iam) as stub:
        stub.add_response("create_role", ROLE_RESPONSE)
        _throttle(stub, "attach_role_policy")
        _throttle(stub, "attach_role_policy", code="ThrottlingException")
        stub.add_response("attach_role_policy", {})
        stub.add_response("put_role_policy", {})
        assert cbd._hook_iam_role(iam, ROLE) == ROLE_ARN
        stub.assert_no_pending_responses()
    assert len(sleeps) == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    "method", ["create_role", "attach_role_policy", "put_role_policy"]
)
def test_every_iam_call_rides_out_a_throttle_or_a_5xx(cbd, sleeps, method):
    iam = _client("iam")
    with Stubber(iam) as stub:
        for name in ("create_role", "attach_role_policy", "put_role_policy"):
            if name == method:
                _throttle(stub, name, code="RequestLimitExceeded")
                _throttle(stub, name, code="ServiceFailure", status=500)
            stub.add_response(name, ROLE_RESPONSE if name == "create_role" else {})
        assert cbd._hook_iam_role(iam, ROLE) == ROLE_ARN
        stub.assert_no_pending_responses()
    assert len(sleeps) == 2


@pytest.mark.unit
def test_an_existing_role_is_read_through_the_retry(cbd, sleeps):
    iam = _client("iam")
    with Stubber(iam) as stub:
        stub.add_client_error(
            "create_role",
            service_error_code="EntityAlreadyExists",
            http_status_code=409,
        )
        _throttle(stub, "get_role")
        stub.add_response("get_role", ROLE_RESPONSE)
        stub.add_response("attach_role_policy", {})
        stub.add_response("put_role_policy", {})
        assert cbd._hook_iam_role(iam, ROLE) == ROLE_ARN
        stub.assert_no_pending_responses()
    assert len(sleeps) == 1


@pytest.mark.unit
def test_access_denied_is_not_retried(cbd, sleeps):
    from botocore.exceptions import ClientError

    iam = _client("iam")
    with Stubber(iam) as stub:
        stub.add_response("create_role", ROLE_RESPONSE)
        stub.add_client_error(
            "attach_role_policy",
            service_error_code="AccessDenied",
            http_status_code=403,
        )
        with pytest.raises(ClientError) as raised:
            cbd._hook_iam_role(iam, ROLE)
        stub.assert_no_pending_responses()
    assert raised.value.response["Error"]["Code"] == "AccessDenied"
    assert sleeps == []


@pytest.mark.unit
def test_a_throttle_that_never_clears_is_raised_after_a_bounded_number_of_attempts(
    cbd, sleeps
):
    from botocore.exceptions import ClientError

    attempts = cbd._TRANSIENT_RETRY_ATTEMPTS
    assert 1 < attempts <= 10
    iam = _client("iam")
    with Stubber(iam) as stub:
        stub.add_response("create_role", ROLE_RESPONSE)
        for _ in range(attempts):
            _throttle(stub, "attach_role_policy")
        # One more queued response proves the loop stopped rather than ran out.
        stub.add_response("attach_role_policy", {})
        with pytest.raises(ClientError) as raised:
            cbd._hook_iam_role(iam, ROLE)
    assert raised.value.response["Error"]["Code"] == "Throttling"
    assert len(sleeps) == attempts - 1
    assert all(0 < d <= cbd._TRANSIENT_RETRY_MAX_DELAY for d in sleeps)
    # Capped exponential: each delay lies in [cap/2, cap] for its attempt's cap.
    for attempt, delay in enumerate(sleeps):
        cap = min(
            cbd._TRANSIENT_RETRY_MAX_DELAY, cbd._TRANSIENT_RETRY_BASE_DELAY * 2**attempt
        )
        assert cap / 2 <= delay <= cap


@pytest.mark.unit
def test_the_ocr_projects_probe_rides_out_a_throttled_function_read(
    cbd, sleeps, monkeypatch
):
    from unittest.mock import MagicMock

    def describe(StackName, LogicalResourceId):
        if LogicalResourceId in ("PATTERNSTACK", "OCRFunction"):
            return {
                "StackResourceDetail": {"PhysicalResourceId": f"{LogicalResourceId}-id"}
            }
        raise _not_found(LogicalResourceId)

    cfn = MagicMock()
    cfn.describe_stack_resource.side_effect = describe
    lam = _client("lambda")
    monkeypatch.setattr(
        cbd.boto3,
        "client",
        lambda service, **_: {"cloudformation": cfn, "lambda": lam}[service],
    )
    monkeypatch.setattr(cbd, "test_step3_default_config", lambda s: {"success": True})
    with Stubber(lam) as stub:
        _throttle(
            stub,
            "get_function_configuration",
            code="TooManyRequestsException",
            status=429,
        )
        stub.add_response(
            "get_function_configuration",
            {"Environment": {"Variables": {"BDA_OCR_PROJECT_ARN": ""}}},
        )
        assert cbd.validate_ocr_projects_disabled("stack") == {"success": True}
        stub.assert_no_pending_responses()
    assert len(sleeps) == 1


def _not_found(logical_id):
    from botocore.exceptions import ClientError

    return ClientError(
        {
            "Error": {
                "Code": "ValidationError",
                "Message": f"Resource {logical_id} does not exist for stack",
            }
        },
        "DescribeStackResource",
    )
