# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the WebUIClientOAuthUrls custom-resource inline Lambda.

That handler (embedded in template.yaml as InlineCode) does a read-modify-write
of the Cognito user-pool client's CallbackURLs/LogoutURLs to add the API Gateway
``/api`` URLs post-deploy (WebUIHosting=APIGateway). This is the most bug-prone
new code in the API Gateway hosting change, so this test extracts the inline
source straight from the template and exercises it with a fake Cognito client:
add-on-create, remove-on-delete, placeholder removal, and field preservation.
"""

import sys
import types
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

PLACEHOLDER = "https://localhost/apigw-placeholder"
BASE_URL = "https://abc123.execute-api.us-gov-west-1.amazonaws.com/api"


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "template.yaml").is_file() and (parent / "publish.py").is_file():
            return parent
    raise RuntimeError("Could not locate repo root containing template.yaml")


def _load_handler_module(fake_cognito):
    """Extract the inline handler source from template.yaml and exec it.

    Injects a fake ``boto3`` (returning fake_cognito) and a no-op ``cfnresponse``
    so the module imports cleanly outside Lambda.
    """

    cfnlint_decode = pytest.importorskip("cfnlint.decode.cfn_yaml")

    # Annotated `-> Any` on purpose: the recursive branches make the inferred
    # return a `dict | list | str | ...` union, and subscripting that union is
    # a reportCallIssue on an assertion that is correct at runtime.
    def _plain(node) -> Any:
        if isinstance(node, dict):
            return {str(k): _plain(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_plain(x) for x in node]
        if isinstance(node, str):
            return str(node)
        return node

    template = _plain(cfnlint_decode.load(str(_repo_root() / "template.yaml")))
    code = template["Resources"]["WebUIClientOAuthUrlsFunction"]["Properties"][
        "InlineCode"
    ]
    assert isinstance(code, str) and "def handler" in code

    # Fake boto3 + cfnresponse so the inline module runs outside Lambda.
    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda name, *a, **k: fake_cognito  # noqa: ARG005

    sent = {}
    fake_cfnresponse = types.ModuleType("cfnresponse")
    fake_cfnresponse.SUCCESS = "SUCCESS"
    fake_cfnresponse.FAILED = "FAILED"

    def _send(event, context, status, data, *a, **k):  # noqa: ARG001
        sent["status"] = status
        sent["data"] = data

    fake_cfnresponse.send = _send

    # The inline module binds both names when it runs, so the real modules are
    # put back straight afterwards rather than leaking the fakes into later tests.
    saved = {name: sys.modules.get(name) for name in ("boto3", "cfnresponse")}
    sys.modules["boto3"] = fake_boto3
    sys.modules["cfnresponse"] = fake_cfnresponse
    try:
        mod = types.ModuleType("webui_oauth_handler")
        exec(compile(code, "<WebUIClientOAuthUrlsFunction>", "exec"), mod.__dict__)  # nosec B102 - executes this repo's own shipped handler source under test
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return mod, sent


def _real_cognito():
    import boto3

    return boto3.client(
        "cognito-idp",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="1234abcd" * 5,
    )


class _FakeCognito:
    """Stand-in for the cognito-idp client used by the handler.

    ``meta`` is a real client's, so the handler's field filter reads the installed
    botocore model, and every update is validated against that model through the
    real client under a ``Stubber``: a field the update rejects fails here as it
    would in Lambda."""

    def __init__(self, callback=None, logout=None, extra=None):
        self._real = _real_cognito()
        self.meta = self._real.meta
        self.client = {
            "ClientName": "stack-Client",
            "CallbackURLs": list(callback or []),
            "LogoutURLs": list(logout or []),
            "ExplicitAuthFlows": ["ALLOW_USER_SRP_AUTH"],
            "SupportedIdentityProviders": ["COGNITO"],
            "AllowedOAuthFlows": ["code"],
        }
        if extra:
            self.client.update(extra)
        self.updated_with = None

    def describe_user_pool_client(self, UserPoolId, ClientId):  # noqa: N803
        return {"UserPoolClient": dict(self.client)}

    def update_user_pool_client(self, **kwargs):
        from botocore.stub import Stubber

        self.updated_with = kwargs
        with Stubber(self._real) as stub:
            stub.add_response("update_user_pool_client", {"UserPoolClient": {}})
            return self._real.update_user_pool_client(**kwargs)


def _props():
    return {
        "UserPoolId": "us-gov-west-1_pool",
        "UserPoolClientId": "client123",
        "WebUIBaseUrl": BASE_URL,
    }


def test_create_adds_both_url_forms_and_removes_placeholder():
    fake = _FakeCognito(callback=[PLACEHOLDER], logout=[PLACEHOLDER])
    mod, sent = _load_handler_module(fake)
    mod.handler({"RequestType": "Create", "ResourceProperties": _props()}, None)

    assert sent["status"] == "SUCCESS"
    cb = set(fake.updated_with["CallbackURLs"])
    lo = set(fake.updated_with["LogoutURLs"])
    assert cb == {BASE_URL, BASE_URL + "/"}
    assert lo == {BASE_URL, BASE_URL + "/"}
    assert PLACEHOLDER not in cb and PLACEHOLDER not in lo


def test_update_is_idempotent_and_reapplies_urls():
    # Simulate drift: client got reset to just the placeholder.
    fake = _FakeCognito(callback=[PLACEHOLDER], logout=[PLACEHOLDER])
    mod, _ = _load_handler_module(fake)
    mod.handler({"RequestType": "Update", "ResourceProperties": _props()}, None)
    cb = set(fake.updated_with["CallbackURLs"])
    assert BASE_URL in cb and BASE_URL + "/" in cb and PLACEHOLDER not in cb


def test_delete_removes_the_urls():
    fake = _FakeCognito(
        callback=[BASE_URL, BASE_URL + "/", "https://keep.example.com"],
        logout=[BASE_URL, BASE_URL + "/"],
    )
    mod, sent = _load_handler_module(fake)
    mod.handler({"RequestType": "Delete", "ResourceProperties": _props()}, None)
    assert sent["status"] == "SUCCESS"
    cb = set(fake.updated_with["CallbackURLs"])
    assert BASE_URL not in cb and BASE_URL + "/" not in cb
    # Unrelated URLs are preserved.
    assert "https://keep.example.com" in cb


def test_preserves_existing_writable_fields():
    fake = _FakeCognito(callback=[PLACEHOLDER])
    mod, _ = _load_handler_module(fake)
    mod.handler({"RequestType": "Create", "ResourceProperties": _props()}, None)
    # Fields present on the client must be carried into the update call.
    assert fake.updated_with["ExplicitAuthFlows"] == ["ALLOW_USER_SRP_AUTH"]
    assert fake.updated_with["SupportedIdentityProviders"] == ["COGNITO"]
    assert fake.updated_with["AllowedOAuthFlows"] == ["code"]


def test_keeps_every_writable_field_and_drops_describe_only_ones():
    """The update is a full replace: a writable field outside any hand-kept list
    (``RefreshTokenRotation``, ``AuthSessionValidity``) must be sent back, and a
    describe-only one (``ClientType``, ``ClientSecret``, the dates) must not, or
    the update is rejected."""
    fake = _FakeCognito(
        callback=[PLACEHOLDER],
        extra={
            "UserPoolId": "us-gov-west-1_pool",
            "ClientId": "client123",
            "RefreshTokenRotation": {
                "Feature": "ENABLED",
                "RetryGracePeriodSeconds": 10,
            },
            "AuthSessionValidity": 5,
            "EnablePropagateAdditionalUserContextData": False,
            "ClientType": "PUBLIC",
            "ClientSecret": "not-a-real-secret-placeholder",
            "CreationDate": "2026-01-01T00:00:00Z",
            "LastModifiedDate": "2026-01-02T00:00:00Z",
            "WriteAttributes": None,
        },
    )
    mod, sent = _load_handler_module(fake)
    mod.handler({"RequestType": "Create", "ResourceProperties": _props()}, None)
    assert sent["status"] == "SUCCESS", sent
    update = fake.updated_with
    assert update["RefreshTokenRotation"] == {
        "Feature": "ENABLED",
        "RetryGracePeriodSeconds": 10,
    }
    assert update["AuthSessionValidity"] == 5
    assert update["EnablePropagateAdditionalUserContextData"] is False
    assert not {
        "ClientType",
        "ClientSecret",
        "CreationDate",
        "LastModifiedDate",
        "WriteAttributes",
    } & set(update)
    assert update["UserPoolId"] == "us-gov-west-1_pool"
    assert update["ClientId"] == "client123"


def test_delete_never_blocks_teardown_on_error():
    class _Boom(_FakeCognito):
        def describe_user_pool_client(self, UserPoolId, ClientId):  # noqa: N803
            raise RuntimeError("cognito unavailable")

    fake = _Boom()
    mod, sent = _load_handler_module(fake)
    mod.handler({"RequestType": "Delete", "ResourceProperties": _props()}, None)
    # Delete must still report SUCCESS so stack teardown is not blocked.
    assert sent["status"] == "SUCCESS"


# Under Terraform the client ignores later changes to its URL lists and the
# module passes the client's declared lists as DeclaredOAuthUrls, which this
# resource then writes exactly, plus the API Gateway URLs in that hosting mode
# (terraform/translator/idp_tf/oauth_urls.py).
CUSTOM_DOMAIN = "https://idp.example.com"


def test_declared_lists_replace_what_the_client_holds():
    # A URL the declared lists no longer name (a custom domain that was removed)
    # leaves the client, which the merge alone would never do.
    fake = _FakeCognito(callback=[BASE_URL, CUSTOM_DOMAIN], logout=[CUSTOM_DOMAIN])
    mod, sent = _load_handler_module(fake)
    props = {**_props(), "DeclaredOAuthUrls": {"CallbackURLs": [PLACEHOLDER]}}
    mod.handler({"RequestType": "Update", "ResourceProperties": props}, None)
    assert sent["status"] == "SUCCESS"
    assert set(fake.updated_with["CallbackURLs"]) == {BASE_URL, BASE_URL + "/"}
    assert set(fake.updated_with["LogoutURLs"]) == {BASE_URL, BASE_URL + "/"}


def test_declared_lists_are_written_in_cloudfront_hosting():
    # CloudFront hosting passes no base URL, and the resource still writes the
    # declared lists: there it is the only writer of them.
    cloudfront = "https://d111111abcdef8.cloudfront.net"
    fake = _FakeCognito(callback=[cloudfront])
    mod, sent = _load_handler_module(fake)
    props = {
        **_props(),
        "WebUIBaseUrl": "",
        "DeclaredOAuthUrls": {
            "CallbackURLs": [cloudfront, CUSTOM_DOMAIN],
            "LogoutURLs": [CUSTOM_DOMAIN],
        },
    }
    mod.handler({"RequestType": "Create", "ResourceProperties": props}, None)
    assert sent["status"] == "SUCCESS"
    assert set(fake.updated_with["CallbackURLs"]) == {cloudfront, CUSTOM_DOMAIN}
    assert set(fake.updated_with["LogoutURLs"]) == {CUSTOM_DOMAIN}


def test_without_declared_lists_cloudfront_hosting_writes_nothing():
    # The CloudFormation stack never passes DeclaredOAuthUrls, and in CloudFront
    # hosting it never creates this resource; with neither input there is
    # nothing to write.
    fake = _FakeCognito(callback=["https://d111111abcdef8.cloudfront.net"])
    mod, sent = _load_handler_module(fake)
    props = {**_props(), "WebUIBaseUrl": ""}
    mod.handler({"RequestType": "Update", "ResourceProperties": props}, None)
    assert sent["status"] == "SUCCESS"
    assert fake.updated_with is None


def test_delete_with_declared_lists_removes_only_the_api_gateway_urls():
    fake = _FakeCognito(callback=[BASE_URL, BASE_URL + "/", CUSTOM_DOMAIN])
    mod, _ = _load_handler_module(fake)
    props = {**_props(), "DeclaredOAuthUrls": {"CallbackURLs": [CUSTOM_DOMAIN]}}
    mod.handler({"RequestType": "Delete", "ResourceProperties": props}, None)
    assert set(fake.updated_with["CallbackURLs"]) == {CUSTOM_DOMAIN}
