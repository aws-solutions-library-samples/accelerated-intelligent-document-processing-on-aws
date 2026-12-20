# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Custom::CustomerManagedKmsKeyCloudFrontGrantCheck: a supplied key's policy must
let the Web UI's CloudFront distribution decrypt, or the UI answers 403 (#2626).

Pinned here: the verdict over the key-policy shapes (grants, non-grants, an
unconditional deny, statements the check does not model); the request rules (a
missing grant refused on Create and Update, a rollback never failed, API Gateway
hosting answered without a call, an unreadable policy passing with a note); the
handler reading the key policy through the real KMS service model (``Stubber``),
so an operation or parameter name the model does not have fails here; every
verdict logged at WARNING, the stack's default level, because the response body is
not logged; and a Delete that removes nothing in any row of the contract's table.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "customer_managed_kms_key_grant_check_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

REGION = "us-east-1"
ACCOUNT = "123456789012"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab"  # arn-partition-ok: a test fixture
OTHER_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0987dcba-09fe-87dc-65ba-ab0987654321"  # arn-partition-ok: a test fixture
DIST = f"arn:aws:cloudfront::{ACCOUNT}:distribution/E1ABCDEFGHIJKL"  # arn-partition-ok: a test fixture
ROOT = {
    "Sid": "Enable IAM User Permissions",
    "Effect": "Allow",
    "Principal": {
        "AWS": f"arn:aws:iam::{ACCOUNT}:root"
    },  # arn-partition-ok: a test fixture
    "Action": "kms:*",
    "Resource": "*",
}


def _cf(condition=None, **overrides):
    s = {
        "Sid": "cf",
        "Effect": "Allow",
        "Principal": {"Service": "cloudfront.amazonaws.com"},
        "Action": "kms:Decrypt",
        "Resource": "*",
    }
    if condition is not None:
        s["Condition"] = condition
    s.update(overrides)
    return s


def _verdict(*statements):
    return mod.cloudfront_grant_verdict(
        {"Version": "2012-10-17", "Statement": list(statements)}, KEY, DIST
    )


class TestCloudFrontGrantVerdict:
    @pytest.mark.parametrize(
        "statement",
        [
            _cf({"StringEquals": {"AWS:SourceArn": DIST}}),
            _cf({"ArnEquals": {"aws:sourcearn": [DIST, "arn:x"]}}),
            _cf(
                {
                    "ArnLike": {
                        "AWS:SourceArn": f"arn:aws:cloudfront::{ACCOUNT}:distribution/*"  # arn-partition-ok: a test fixture
                    }
                }
            ),
            _cf({"StringEquals": {"AWS:SourceAccount": ACCOUNT}}),
            _cf({"StringEqualsIfExists": {"AWS:SourceArn": DIST}}),
            _cf(None),
            _cf(None, Action=["kms:Decrypt*", "kms:GenerateDataKey*"]),
            _cf(None, Action="kms:*", Resource=KEY),
            _cf(
                None,
                Principal={"Service": ["s3.amazonaws.com", "cloudfront.amazonaws.com"]},
            ),
            _cf({"StringEquals": {"AWS:SourceAccount": ACCOUNT}}, Principal="*"),
        ],
        ids=[
            "exact",
            "arn-equals-list",
            "account-wildcard",
            "source-account",
            "if-exists",
            "unconditional",
            "action-wildcard",
            "key-resource",
            "service-list",
            "star-principal",
        ],
    )
    def test_a_grant_passes(self, statement):
        status, reason = _verdict(ROOT, statement)
        assert status == mod.SUCCESS and "grants CloudFront" in reason

    @pytest.mark.parametrize(
        "statements",
        [
            [ROOT],
            [ROOT, _cf({"StringEquals": {"AWS:SourceArn": DIST + "X"}})],
            [ROOT, _cf({"StringEquals": {"AWS:SourceAccount": "999988887777"}})],
            [ROOT, _cf(None, Action="kms:Encrypt")],
            [ROOT, _cf(None, Effect="Deny", Sid="deny")],
            [ROOT, _cf(None, Resource=OTHER_KEY)],
            [ROOT, _cf(None, Principal={"Service": "logs.amazonaws.com"})],
            [ROOT, _cf(None, NotAction="kms:Decrypt")],
        ],
        ids=[
            "root-only",
            "other-distribution",
            "other-account",
            "wrong-action",
            "deny-only",
            "other-key",
            "other-service",
            "not-action-decrypt",
        ],
    )
    def test_no_grant_is_refused_with_the_statement_to_add(self, statements):
        status, reason = _verdict(*statements)
        assert status == mod.FAILED
        assert DIST in reason and "kms:Decrypt" in reason

    def test_the_statement_to_add_is_one_this_check_accepts(self):
        """The refusal tells the operator what to add; adding it must pass."""
        added = mod.cloudfront_statement(DIST)
        assert added["Principal"] == {"Service": "cloudfront.amazonaws.com"}
        assert _verdict(ROOT, added)[0] == mod.SUCCESS

    def test_an_unconditional_deny_wins_over_a_grant(self):
        deny = _cf(None, Effect="Deny", Sid="no-cloudfront")
        status, reason = _verdict(ROOT, _cf(None), deny)
        assert status == mod.FAILED and "no-cloudfront" in reason

    @pytest.mark.parametrize(
        "statement",
        [
            _cf({"Bool": {"aws:SecureTransport": "true"}}),
            _cf({"StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}}),
            _cf({"ForAnyValue:StringEquals": {"AWS:SourceArn": [DIST]}}),
            _cf(
                None, NotPrincipal={"AWS": "arn:aws:iam::1:root"}, Principal=None
            ),  # arn-partition-ok: a test fixture
        ],
        ids=["bool", "unmodelled-key", "set-operator", "not-principal"],
    )
    def test_an_unmodelled_statement_passes_with_a_note(self, statement):
        """Refusing a key that does work would block a valid deployment."""
        status, reason = _verdict(ROOT, statement)
        assert status == mod.SUCCESS and "Could not confirm" in reason

    @pytest.mark.parametrize(
        "statement",
        [
            _cf(None, Principal={"AWS": "*"}),
            _cf({"StringEqualsIgnoreCase": {"AWS:SourceArn": DIST.upper()}}),
            _cf({"StringNotEquals": {"AWS:SourceAccount": "999988887777"}}),
            _cf(
                {"ArnNotLike": {"AWS:SourceArn": "arn:aws:cloudfront::9:*"}}
            ),  # arn-partition-ok: a test fixture
            _cf(None, NotResource=OTHER_KEY, Resource=None),
        ],
        ids=[
            "aws-star-principal",
            "ignore-case",
            "not-equals-other-account",
            "not-like-other-account",
            "not-resource-other-key",
        ],
    )
    def test_more_grant_shapes_pass(self, statement):
        status, reason = _verdict(ROOT, statement)
        assert status == mod.SUCCESS and "grants CloudFront" in reason

    @pytest.mark.parametrize(
        "statement",
        [
            _cf(
                None, Principal=f"arn:aws:iam::{ACCOUNT}:root"
            ),  # arn-partition-ok: a test fixture
            _cf(None, NotResource=KEY, Resource=None),
            _cf({"StringNotEquals": {"AWS:SourceArn": DIST}}),
            _cf(
                {"StringNotLike": {"AWS:SourceArn": "arn:aws:cloudfront::*"}}
            ),  # arn-partition-ok: a test fixture
        ],
        ids=[
            "string-principal",
            "not-resource-this-key",
            "not-equals-this-distribution",
            "not-like-this-distribution",
        ],
    )
    def test_more_non_grants_are_refused(self, statement):
        assert _verdict(ROOT, statement)[0] == mod.FAILED

    @pytest.mark.parametrize(
        "statement",
        [
            _cf(None, Condition=["not", "a", "map"]),
            _cf({"NumericLessThan": {"AWS:SourceAccount": "1"}}),
        ],
        ids=["condition-not-a-map", "unmodelled-operator"],
    )
    def test_an_unreadable_condition_passes_with_a_note(self, statement):
        status, reason = _verdict(ROOT, statement)
        assert status == mod.SUCCESS and "Could not confirm" in reason

    def test_a_conditional_deny_is_not_read_as_a_refusal(self):
        deny = _cf({"Bool": {"aws:SecureTransport": "false"}}, Effect="Deny")
        assert _verdict(ROOT, _cf(None), deny)[0] == mod.SUCCESS

    def test_china_partition_statement(self):
        dist = "arn:aws-cn:cloudfront::111122223333:distribution/E1"
        assert mod.cloudfront_statement(dist)["Principal"] == {
            "Service": "cloudfront.amazonaws.com.cn"
        }


def _props(dist=DIST, key=KEY):
    return {
        "Check": mod.CLOUDFRONT_GRANT_CHECK,
        "KeyArn": key,
        "DistributionArn": dist,
        "StackName": "test-stack",
    }


def _policy(*statements):
    return lambda arn: {"Statement": list(statements)}


def _boom(*_):
    raise AssertionError("must not be read")


class TestDecideCloudFrontGrant:
    def test_create_refuses_a_missing_grant(self):
        status, _ = mod.decide_cloudfront_grant(
            "Create", _props(), lambda: "CREATE_IN_PROGRESS", _policy(ROOT)
        )
        assert status == mod.FAILED

    def test_update_checks_again(self):
        status, _ = mod.decide_cloudfront_grant(
            "Update", _props(), lambda: "UPDATE_IN_PROGRESS", _policy(ROOT)
        )
        assert status == mod.FAILED

    @pytest.mark.parametrize(
        "status",
        ["UPDATE_ROLLBACK_IN_PROGRESS", "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"],
    )
    def test_a_rollback_is_never_failed(self, status):
        verdict, _ = mod.decide_cloudfront_grant(
            "Update", _props(), lambda: status, _boom
        )
        assert verdict == mod.SUCCESS

    def test_a_missing_key_arn_is_refused(self):
        status, reason = mod.decide_cloudfront_grant(
            "Create", _props(key=""), lambda: "CREATE_IN_PROGRESS", _policy(ROOT)
        )
        assert status == mod.FAILED and "KeyArn" in reason

    def test_an_update_still_checks_when_the_stack_status_cannot_be_read(self):
        status, _ = mod.decide_cloudfront_grant(
            "Update", _props(), lambda: None, _policy(ROOT)
        )
        assert status == mod.FAILED

    def test_an_unreadable_policy_passes_with_a_note(self):
        def denied(arn):
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "x"}},
                "GetKeyPolicy",
            )

        status, reason = mod.decide_cloudfront_grant(
            "Create", _props(), lambda: "CREATE_IN_PROGRESS", denied
        )
        assert status == mod.SUCCESS and "AccessDeniedException" in reason

    def test_api_gateway_hosting_has_nothing_to_check(self):
        """WebUIHosting=APIGateway: DistributionArn is empty and no call is made."""
        status, reason = mod.decide_cloudfront_grant(
            "Create", _props(dist=""), _boom, _boom
        )
        assert status == mod.SUCCESS and "not served through CloudFront" in reason


# --- the handler, through the contract and the KMS service model ----------------------


@pytest.fixture
def kms(monkeypatch):
    """A real KMS client behind a Stubber, returned for every ``client("kms")``."""
    real = boto3.client("kms", region_name=REGION)
    stubber = Stubber(real)

    def client(service, region=""):
        assert service == "kms"
        return real

    monkeypatch.setattr(mod.custom_resource, "client", client)
    with stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def _policy_response(stubber, *statements):
    stubber.add_response(
        "get_key_policy",
        {
            "Policy": json.dumps(
                {"Version": "2012-10-17", "Statement": list(statements)}
            )
        },
        {"KeyId": KEY, "PolicyName": "default"},
    )


def _event(request_type, **kwargs):
    return testing.event(
        request_type,
        _props(**kwargs),
        logical_id="CustomerManagedKmsKeyCloudFrontGrantCheck",
        resource_type="Custom::CustomerManagedKmsKeyCloudFrontGrantCheck",
    )


def test_handler_reads_the_key_policy_through_the_kms_service_model(monkeypatch, kms):
    harness = testing.Harness(monkeypatch, status="CREATE_IN_PROGRESS")
    _policy_response(kms, ROOT)

    response = harness.invoke(mod.handler, _event("Create"))

    assert response.status == mod.FAILED
    assert DIST in response.reason


def test_a_grant_passes_with_the_key_arn_and_a_stable_physical_id(monkeypatch, kms):
    harness = testing.Harness(monkeypatch, status="CREATE_IN_PROGRESS")
    _policy_response(kms, ROOT, _cf(None))

    response = harness.invoke(mod.handler, _event("Create"))

    assert response.status == mod.SUCCESS
    assert response.data == {"KeyArn": KEY}
    assert response.physical_id == "test-stack-kms-key-cloudfront-grant-check"


def test_an_update_keeps_the_physical_id(monkeypatch, kms):
    harness = testing.Harness(monkeypatch, status="UPDATE_IN_PROGRESS")
    _policy_response(kms, ROOT, _cf(None))
    event = _event("Update")
    event["PhysicalResourceId"] = "test-stack-kms-key-cloudfront-grant-check"

    response = harness.invoke(mod.handler, event)

    assert response.status == mod.SUCCESS
    assert response.physical_id == "test-stack-kms-key-cloudfront-grant-check"


def test_a_rollback_update_reads_nothing_and_passes(monkeypatch, kms):
    harness = testing.Harness(
        monkeypatch, status="UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    event = _event("Update")
    event["PhysicalResourceId"] = "test-stack-kms-key-cloudfront-grant-check"

    response = harness.invoke(mod.handler, event)

    assert response.status == mod.SUCCESS


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
def test_a_delete_removes_nothing_and_reads_nothing(monkeypatch, row):
    status, stack_id, _kind = row
    harness = testing.Harness(monkeypatch, status=status)

    def no_client(*_args, **_kwargs):
        raise AssertionError("a Delete must make no call")

    monkeypatch.setattr(mod.custom_resource, "client", no_client)
    event = testing.event(
        "Delete",
        _props(),
        physical_id="test-stack-kms-key-cloudfront-grant-check",
        stack_id=stack_id,
    )

    response = harness.invoke(mod.handler, event)

    assert response.status == mod.SUCCESS
    assert response.physical_id == "test-stack-kms-key-cloudfront-grant-check"


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_an_unreadable_policy_pass_is_logged_at_the_default_level(
    monkeypatch, kms, caplog
):
    """At LogLevel WARN (the stack default) the reason a grant check passed without
    reading the policy reaches the log; the response body is not logged anywhere."""
    harness = testing.Harness(monkeypatch, status="CREATE_IN_PROGRESS")
    kms.add_client_error("get_key_policy", service_error_code="AccessDeniedException")

    with caplog.at_level(logging.WARNING):
        response = harness.invoke(mod.handler, _event("Create"))

    assert response.status == mod.SUCCESS
    assert any(
        "Could not read the key policy" in m and "SUCCESS" in m
        for m in _warnings(caplog)
    )


def test_an_unconfirmed_grant_pass_is_logged_at_the_default_level(
    monkeypatch, kms, caplog
):
    harness = testing.Harness(monkeypatch, status="CREATE_IN_PROGRESS")
    _policy_response(kms, ROOT, _cf({"NumericLessThan": {"AWS:SourceAccount": "1"}}))

    with caplog.at_level(logging.WARNING):
        response = harness.invoke(mod.handler, _event("Create"))

    assert response.status == mod.SUCCESS
    assert any("Could not confirm" in m for m in _warnings(caplog))


def test_a_refusal_is_logged_at_the_default_level(monkeypatch, kms, caplog):
    harness = testing.Harness(monkeypatch, status="CREATE_IN_PROGRESS")
    _policy_response(kms, ROOT)

    with caplog.at_level(logging.WARNING):
        response = harness.invoke(mod.handler, _event("Create"))

    assert response.status == mod.FAILED
    assert any(m.startswith("FAILED: ") and DIST in m for m in _warnings(caplog))


def test_the_response_url_is_not_logged(monkeypatch, kms, caplog):
    harness = testing.Harness(monkeypatch, status="CREATE_IN_PROGRESS")
    _policy_response(kms, ROOT, _cf(None))
    event = _event("Create")

    with caplog.at_level(logging.DEBUG):
        harness.invoke(mod.handler, event)

    assert not [r for r in caplog.records if event["ResponseURL"] in r.getMessage()]
