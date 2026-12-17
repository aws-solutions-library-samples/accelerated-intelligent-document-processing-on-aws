# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Custom::CustomerManagedKmsKeyCheck keeps CustomerManagedKmsKeyArn a
creation-time choice (#2016).

Pinned here: an update that changes the value is refused in either direction
(set, cleared, swapped), except while the stack rolls back; a create that adds
a supplied key to an existing stack is refused; a supplied key on a new stack
is checked for account, Region, manager, spec, usage and state; and the empty
default makes no API call at all.

The handler test drives real botocore clients behind ``Stubber``, so an
operation or parameter name the CloudFormation or KMS service model does not
have fails here rather than in a deployment.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "customer_managed_kms_key_check_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

REGION = "us-east-1"
ACCOUNT = "111122223333"
STACK_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/idp/0a1b2c3d-1111-2222-3333-abcdef012345"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab"
OTHER_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0987dcba-09fe-87dc-65ba-ab0987654321"

GOOD_META = {
    "AWSAccountId": ACCOUNT,
    "KeyManager": "CUSTOMER",
    "KeySpec": "SYMMETRIC_DEFAULT",
    "KeyUsage": "ENCRYPT_DECRYPT",
    "KeyState": "Enabled",
}


def _event(request, new, old=None):
    e = {
        "RequestType": request,
        "StackId": STACK_ID,
        "ResourceProperties": {"KeyArn": new, "StackName": "idp"},
    }
    if old is not None:
        e["OldResourceProperties"] = {"KeyArn": old, "StackName": "idp"}
    return e


class _Calls:
    def __init__(self, status="CREATE_IN_PROGRESS", meta=None, key_error=None):
        self.status, self.meta, self.key_error = status, meta or GOOD_META, key_error
        self.status_calls, self.key_calls = [], []

    def stack_status(self, stack_id):
        self.status_calls.append(stack_id)
        if isinstance(self.status, Exception):
            raise self.status
        return self.status

    def describe_key(self, arn):
        self.key_calls.append(arn)
        if self.key_error:
            raise self.key_error
        return self.meta


def _decide(event, calls):
    return mod.decide(event, calls.stack_status, calls.describe_key, REGION, ACCOUNT)


class TestUpdate:
    @pytest.mark.parametrize(
        "old,new",
        [("", KEY), (KEY, ""), (KEY, OTHER_KEY)],
        ids=["set-on-existing", "cleared", "swapped"],
    )
    def test_a_change_in_either_direction_is_refused(self, old, new):
        calls = _Calls(status="UPDATE_IN_PROGRESS")
        status, reason = _decide(_event("Update", new, old), calls)
        assert status == mod.FAILED
        assert "fixed when the stack is created" in reason
        assert calls.key_calls == []

    def test_an_unchanged_value_passes_without_reading_anything(self):
        calls = _Calls(status=RuntimeError("must not be read"))
        assert _decide(_event("Update", KEY, KEY), calls)[0] == mod.SUCCESS
        assert calls.status_calls == []

    @pytest.mark.parametrize(
        "status", ["UPDATE_ROLLBACK_IN_PROGRESS", "ROLLBACK_IN_PROGRESS"]
    )
    def test_a_rollback_restoring_the_previous_value_passes(self, status):
        assert (
            _decide(_event("Update", "", KEY), _Calls(status=status))[0] == mod.SUCCESS
        )

    @pytest.mark.parametrize(
        "status",
        [RuntimeError("throttled"), mod.NO_STACK],
        ids=["lookup-error", "terraform"],
    )
    def test_a_change_fails_closed_when_the_status_is_not_a_rollback(self, status):
        assert (
            _decide(_event("Update", KEY, ""), _Calls(status=status))[0] == mod.FAILED
        )


class TestCreate:
    def test_the_empty_default_makes_no_call(self):
        calls = _Calls(status=RuntimeError("must not be read"))
        assert _decide(_event("Create", ""), calls)[0] == mod.SUCCESS
        assert calls.status_calls == [] and calls.key_calls == []

    def test_a_supplied_key_on_an_existing_stack_being_updated_is_refused(self):
        calls = _Calls(status="UPDATE_IN_PROGRESS")
        status, reason = _decide(_event("Create", KEY), calls)
        assert status == mod.FAILED and "only be set when a stack is created" in reason
        assert calls.key_calls == []

    @pytest.mark.parametrize("status", ["CREATE_IN_PROGRESS", mod.NO_STACK])
    def test_a_good_key_on_a_new_stack_passes(self, status):
        calls = _Calls(status=status)
        assert _decide(_event("Create", KEY), calls)[0] == mod.SUCCESS
        assert calls.key_calls == [KEY]

    def test_a_status_lookup_error_fails_a_supplied_key(self):
        assert (
            _decide(_event("Create", KEY), _Calls(status=RuntimeError("x")))[0]
            == mod.FAILED
        )

    @pytest.mark.parametrize(
        "field,value,needle",
        [
            ("AWSAccountId", "999988887777", "account"),
            ("KeyManager", "AWS", "AWS managed"),
            ("KeySpec", "RSA_2048", "symmetric"),
            ("KeyUsage", "SIGN_VERIFY", "ENCRYPT_DECRYPT"),
            ("KeyState", "PendingDeletion", "Enabled"),
            ("KeyState", "Disabled", "Enabled"),
        ],
    )
    def test_an_unusable_key_is_refused_with_its_reason(self, field, value, needle):
        calls = _Calls(meta=dict(GOOD_META, **{field: value}))
        status, reason = _decide(_event("Create", KEY), calls)
        assert status == mod.FAILED and needle in reason

    def test_a_key_in_another_region_is_refused(self):
        other = KEY.replace(REGION, "eu-west-1")
        status, reason = _decide(_event("Create", other), _Calls())
        assert status == mod.FAILED and "Region" in reason

    def test_a_key_that_cannot_be_described_is_refused(self):
        err = ClientError(
            {"Error": {"Code": "NotFoundException", "Message": "x"}}, "DescribeKey"
        )
        status, reason = _decide(_event("Create", KEY), _Calls(key_error=err))
        assert status == mod.FAILED and "NotFoundException" in reason


def test_delete_always_succeeds():
    calls = _Calls(status=RuntimeError("must not be read"))
    assert _decide(_event("Delete", KEY), calls)[0] == mod.SUCCESS
    assert calls.status_calls == []


def _run_handler(event, cfn_responses, kms_responses):
    cfn = boto3.client("cloudformation", region_name=REGION)
    kms = boto3.client("kms", region_name=REGION)
    sent = {}
    with Stubber(cfn) as cs, Stubber(kms) as ks:
        for op, resp, params in cfn_responses:
            if isinstance(resp, dict):
                cs.add_response(op, resp, params)
            else:
                cs.add_client_error(
                    op,
                    service_error_code=resp[0],
                    service_message=resp[1],
                    expected_params=params,
                )
        for op, resp, params in kms_responses:
            if isinstance(resp, dict):
                ks.add_response(op, resp, params)
            else:
                ks.add_client_error(
                    op,
                    service_error_code=resp[0],
                    service_message=resp[1],
                    expected_params=params,
                )

        def client(name, **_):
            return {"cloudformation": cfn, "kms": kms}[name]

        def send(
            event, context, status, data, physicalResourceId=None, reason=None, **_
        ):
            sent.update(
                status=status, data=data, physical=physicalResourceId, reason=reason
            )

        ctx = SimpleNamespace(
            invoked_function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:f"
        )
        with (
            patch.object(mod.boto3, "client", side_effect=client),
            patch.object(mod.cfnresponse, "send", side_effect=send),
            patch.dict("os.environ", {"AWS_REGION": REGION}),
        ):
            mod.handler(dict(event, ResponseURL="https://example.invalid/r"), ctx)
        cs.assert_no_pending_responses()
        ks.assert_no_pending_responses()
    return sent


def test_handler_checks_a_new_stack_key_through_the_service_models():
    sent = _run_handler(
        _event("Create", KEY),
        [
            (
                "describe_stacks",
                {
                    "Stacks": [
                        {
                            "StackName": "idp",
                            "CreationTime": "2026-01-01T00:00:00Z",
                            "StackStatus": "CREATE_IN_PROGRESS",
                        }
                    ]
                },
                {"StackName": STACK_ID},
            )
        ],
        [
            (
                "describe_key",
                {
                    "KeyMetadata": dict(
                        GOOD_META, KeyId="1234abcd-12ab-34cd-56ef-1234567890ab"
                    )
                },
                {"KeyId": KEY},
            )
        ],
    )
    assert sent["status"] == mod.SUCCESS
    assert sent["data"] == {"KeyArn": KEY}
    assert sent["physical"] == "idp-kms-key-check"


def test_handler_reads_a_missing_stack_as_terraform():
    """A stack id CloudFormation does not know, that is not the bridge's:
    DescribeStacks answers ValidationError and the key is checked as new."""
    sent = _run_handler(
        _event("Create", KEY),
        [
            (
                "describe_stacks",
                ("ValidationError", f"Stack with id {STACK_ID} does not exist"),
                {"StackName": STACK_ID},
            )
        ],
        [("describe_key", {"KeyMetadata": dict(GOOD_META, KeyId="k")}, {"KeyId": KEY})],
    )
    assert sent["status"] == mod.SUCCESS


BRIDGE_STACK_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/idp/terraform"


def test_the_terraform_bridge_stack_id_is_answered_without_cloudformation():
    """The bridge's stack id ends in ``/terraform``. No CloudFormation response
    is stubbed, so a DescribeStacks call fails the lookup and refuses the key: a
    service control policy denying ``cloudformation:*`` would make that call
    AccessDenied and refuse a supplied key on every Terraform deployment."""
    sent = _run_handler(
        dict(_event("Create", KEY), StackId=BRIDGE_STACK_ID),
        [],
        [("describe_key", {"KeyMetadata": dict(GOOD_META, KeyId="k")}, {"KeyId": KEY})],
    )
    assert sent["status"] == mod.SUCCESS


def test_handler_refuses_a_clear_and_keeps_the_physical_id():
    event = dict(_event("Update", "", KEY), PhysicalResourceId="idp-kms-key-check")
    sent = _run_handler(
        event,
        [
            (
                "describe_stacks",
                {
                    "Stacks": [
                        {
                            "StackName": "idp",
                            "CreationTime": "2026-01-01T00:00:00Z",
                            "StackStatus": "UPDATE_IN_PROGRESS",
                        }
                    ]
                },
                {"StackName": STACK_ID},
            )
        ],
        [],
    )
    assert sent["status"] == mod.FAILED
    assert sent["physical"] == "idp-kms-key-check"
    json.dumps(sent)  # the response body must serialise


@pytest.mark.parametrize(
    "request_type,status", [("Delete", "SUCCESS"), ("Create", "FAILED")]
)
def test_an_unexpected_error_never_blocks_a_delete(request_type, status):
    """A Delete that failed would wedge the stack's deletion; anything else that
    errors is reported as FAILED rather than left waiting."""
    sent = {}

    def send(event, context, s, data, physicalResourceId=None, reason=None, **_):
        sent.update(status=s, reason=reason)

    ctx = SimpleNamespace(
        invoked_function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:f"
    )
    with (
        patch.object(mod, "decide", side_effect=RuntimeError("boom")),
        patch.object(mod.boto3, "client"),
        patch.object(mod.cfnresponse, "send", side_effect=send),
        patch.dict("os.environ", {"AWS_REGION": REGION}),
    ):
        mod.handler(
            dict(_event(request_type, KEY), ResponseURL="https://example.invalid/r"),
            ctx,
        )
    assert sent["status"] == status
    assert "boom" in sent["reason"]


@pytest.mark.parametrize(
    "code,message",
    [
        ("ValidationError", "Rate exceeded for this operation"),
        ("AccessDenied", "Role does not exist or is not authorized"),
    ],
)
def test_only_a_missing_stack_reads_as_terraform(code, message):
    """Any other DescribeStacks error is a failed lookup, so a supplied key on a
    Create is refused rather than checked as if no stack existed."""
    sent = _run_handler(
        _event("Create", KEY),
        [("describe_stacks", (code, message), {"StackName": STACK_ID})],
        [],
    )
    assert sent["status"] == mod.FAILED
    assert "Could not read this stack's status" in sent["reason"]


# ---------------------------------------------------------------------------
# Custom::CustomerManagedKmsKeyCloudFrontGrantCheck (#2626): a supplied key must
# let the Web UI's CloudFront distribution decrypt, or the UI answers 403.
# ---------------------------------------------------------------------------
DIST = f"arn:aws:cloudfront::{ACCOUNT}:distribution/E1ABCDEFGHIJKL"
ROOT = {
    "Sid": "Enable IAM User Permissions",
    "Effect": "Allow",
    "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"},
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
                        "AWS:SourceArn": f"arn:aws:cloudfront::{ACCOUNT}:distribution/*"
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
            _cf(None, NotPrincipal={"AWS": "arn:aws:iam::1:root"}, Principal=None),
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
            _cf({"ArnNotLike": {"AWS:SourceArn": "arn:aws:cloudfront::9:*"}}),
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
            _cf(None, Principal="arn:aws:iam::111122223333:root"),
            _cf(None, NotResource=KEY, Resource=None),
            _cf({"StringNotEquals": {"AWS:SourceArn": DIST}}),
            _cf({"StringNotLike": {"AWS:SourceArn": "arn:aws:cloudfront::*"}}),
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


def _grant_event(request, dist=DIST):
    return {
        "RequestType": request,
        "StackId": STACK_ID,
        "ResourceProperties": {
            "Check": mod.CLOUDFRONT_GRANT_CHECK,
            "KeyArn": KEY,
            "DistributionArn": dist,
            "StackName": "idp",
        },
    }


class TestDecideCloudFrontGrant:
    def _policy(self, *statements):
        return lambda arn: {"Statement": list(statements)}

    def test_create_refuses_a_missing_grant(self):
        status, _ = mod.decide_cloudfront_grant(
            _grant_event("Create"), lambda s: "CREATE_IN_PROGRESS", self._policy(ROOT)
        )
        assert status == mod.FAILED

    def test_update_checks_again(self):
        status, _ = mod.decide_cloudfront_grant(
            _grant_event("Update"), lambda s: "UPDATE_IN_PROGRESS", self._policy(ROOT)
        )
        assert status == mod.FAILED

    def test_a_rollback_is_never_failed(self):
        def boom(arn):
            raise AssertionError("must not be read")

        status, _ = mod.decide_cloudfront_grant(
            _grant_event("Update"), lambda s: "UPDATE_ROLLBACK_IN_PROGRESS", boom
        )
        assert status == mod.SUCCESS

    def test_a_missing_key_arn_is_refused(self):
        event = _grant_event("Create")
        event["ResourceProperties"]["KeyArn"] = ""
        status, reason = mod.decide_cloudfront_grant(
            event, lambda s: "CREATE_IN_PROGRESS", self._policy(ROOT)
        )
        assert status == mod.FAILED and "KeyArn" in reason

    def test_an_update_still_checks_when_the_stack_status_cannot_be_read(self):
        def unreadable(stack_id):
            raise RuntimeError("throttled")

        status, _ = mod.decide_cloudfront_grant(
            _grant_event("Update"), unreadable, self._policy(ROOT)
        )
        assert status == mod.FAILED

    def test_delete_reads_nothing(self):
        def boom(*_):
            raise AssertionError("must not be read")

        assert mod.decide_cloudfront_grant(_grant_event("Delete"), boom, boom)[0] == (
            mod.SUCCESS
        )

    def test_an_unreadable_policy_passes_with_a_note(self):
        def denied(arn):
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "x"}},
                "GetKeyPolicy",
            )

        status, reason = mod.decide_cloudfront_grant(
            _grant_event("Create"), lambda s: "CREATE_IN_PROGRESS", denied
        )
        assert status == mod.SUCCESS and "AccessDeniedException" in reason


def test_handler_reads_the_key_policy_through_the_kms_service_model():
    policy = json.dumps({"Version": "2012-10-17", "Statement": [ROOT]})
    sent = _run_handler(
        _grant_event("Create"),
        [],
        [
            (
                "get_key_policy",
                {"Policy": policy},
                {"KeyId": KEY, "PolicyName": "default"},
            )
        ],
    )
    assert sent["status"] == mod.FAILED
    assert DIST in sent["reason"]
    assert sent["physical"] == "idp-kms-key-cloudfront-grant-check"


def test_api_gateway_hosting_has_nothing_to_check():
    """WebUIHosting=APIGateway: DistributionArn is empty and no call is made."""

    def boom(*_):
        raise AssertionError("must not be read")

    status, reason = mod.decide_cloudfront_grant(
        _grant_event("Create", dist=""), boom, boom
    )
    assert status == mod.SUCCESS and "not served through CloudFront" in reason


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_an_unreadable_policy_pass_is_logged_at_the_default_level(caplog):
    """At LogLevel WARN (the stack default) the reason a grant check passed without
    reading the policy reaches the log; the response body is not logged anywhere."""
    with caplog.at_level(logging.WARNING):
        sent = _run_handler(
            _grant_event("Create"),
            [],
            [("get_key_policy", ("AccessDeniedException", "no"), None)],
        )
    assert sent["status"] == mod.SUCCESS
    logged = _warnings(caplog)
    assert any("Could not read the key policy" in m and "SUCCESS" in m for m in logged)


def test_an_unconfirmed_grant_pass_is_logged_at_the_default_level(caplog):
    statement = _cf({"NumericLessThan": {"AWS:SourceAccount": "1"}})
    policy = json.dumps({"Version": "2012-10-17", "Statement": [ROOT, statement]})
    with caplog.at_level(logging.WARNING):
        sent = _run_handler(
            _grant_event("Create"),
            [],
            [
                (
                    "get_key_policy",
                    {"Policy": policy},
                    {"KeyId": KEY, "PolicyName": "default"},
                )
            ],
        )
    assert sent["status"] == mod.SUCCESS
    assert any("Could not confirm" in m for m in _warnings(caplog))


def test_a_refusal_is_logged_at_the_default_level(caplog):
    policy = json.dumps({"Version": "2012-10-17", "Statement": [ROOT]})
    with caplog.at_level(logging.WARNING):
        sent = _run_handler(
            _grant_event("Create"),
            [],
            [
                (
                    "get_key_policy",
                    {"Policy": policy},
                    {"KeyId": KEY, "PolicyName": "default"},
                )
            ],
        )
    assert sent["status"] == mod.FAILED
    assert any(m.startswith("FAILED: ") and DIST in m for m in _warnings(caplog))


def test_a_refused_key_change_is_logged_at_the_default_level(caplog):
    with caplog.at_level(logging.WARNING):
        sent = _run_handler(
            _event("Update", "", old=KEY),
            [
                (
                    "describe_stacks",
                    {
                        "Stacks": [
                            {
                                "StackName": "idp",
                                "CreationTime": "2026-01-01T00:00:00Z",
                                "StackStatus": "UPDATE_IN_PROGRESS",
                            }
                        ]
                    },
                    {"StackName": STACK_ID},
                )
            ],
            [],
        )
    assert sent["status"] == mod.FAILED
    assert any(m.startswith("FAILED: ") for m in _warnings(caplog))


def test_an_accepted_key_is_not_logged_at_warning(caplog):
    with caplog.at_level(logging.WARNING):
        sent = _run_handler(_event("Create", ""), [], [])
    assert sent["status"] == mod.SUCCESS
    assert not [m for m in _warnings(caplog) if m.startswith("SUCCESS")]
