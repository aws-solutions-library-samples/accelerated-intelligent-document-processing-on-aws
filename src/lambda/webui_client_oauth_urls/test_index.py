# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the WebUIClientOAuthUrls custom-resource Lambda.

That handler (index.py beside this file) does a read-modify-write
of the Cognito user-pool client's CallbackURLs/LogoutURLs to add the API Gateway
``/api`` URLs post-deploy (WebUIHosting=APIGateway). This is the most bug-prone
new code in the API Gateway hosting change, so this test runs the handler's
source with a fake Cognito client:
add-on-create, remove-on-delete, placeholder removal, and field preservation.
"""

import importlib.util
import logging
import sys
import types
from pathlib import Path

import pytest

# Imported before the fake boto3 below replaces the real one in sys.modules.
from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

# The handler's own directory: index.py imports its vendored siblings
# (log_sanitizer) by name, as the Lambda runtime's task root provides them.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

PLACEHOLDER = "https://localhost/apigw-placeholder"
BASE_URL = "https://abc123.execute-api.us-gov-west-1.amazonaws.com/api"


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "template.yaml").is_file() and (parent / "publish.py").is_file():
            return parent
    raise RuntimeError("Could not locate repo root containing template.yaml")


class _Sent(dict):
    """The last response the handler sent, read from the contract's harness."""

    def __init__(self, harness):
        super().__init__()
        self.harness = harness

    def __getitem__(self, key):
        response = self.harness.responses[-1]
        return {
            "status": response.status,
            "data": response.data,
            "physical": response.physical_id,
            "reason": response.reason,
        }[key]


def _load_handler_module(fake_cognito, monkeypatch, status="CREATE_IN_PROGRESS"):
    """Exec the handler's source with a fake ``boto3`` (returning fake_cognito),
    under the contract's test harness with the given stack status."""

    code = (_HERE / "index.py").read_text(encoding="utf-8")
    assert isinstance(code, str) and "def handler" in code

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda name, *a, **k: fake_cognito  # noqa: ARG005

    # The handler module binds the name when it runs, so the real module is put
    # back straight afterwards rather than leaking the fake into later tests.
    saved = {name: sys.modules.get(name) for name in ("boto3",)}
    sys.modules["boto3"] = fake_boto3
    try:
        spec = importlib.util.spec_from_file_location(
            "webui_oauth_handler", _HERE / "index.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return mod, _Sent(testing.Harness(monkeypatch, status))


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


def test_create_adds_both_url_forms_and_removes_placeholder(monkeypatch):
    fake = _FakeCognito(callback=[PLACEHOLDER], logout=[PLACEHOLDER])
    mod, sent = _load_handler_module(fake, monkeypatch)
    mod.handler({"RequestType": "Create", "ResourceProperties": _props()}, None)

    assert sent["status"] == "SUCCESS"
    cb = set(fake.updated_with["CallbackURLs"])
    lo = set(fake.updated_with["LogoutURLs"])
    assert cb == {BASE_URL, BASE_URL + "/"}
    assert lo == {BASE_URL, BASE_URL + "/"}
    assert PLACEHOLDER not in cb and PLACEHOLDER not in lo


def test_update_is_idempotent_and_reapplies_urls(monkeypatch):
    # Simulate drift: client got reset to just the placeholder.
    fake = _FakeCognito(callback=[PLACEHOLDER], logout=[PLACEHOLDER])
    mod, _ = _load_handler_module(fake, monkeypatch)
    mod.handler({"RequestType": "Update", "ResourceProperties": _props()}, None)
    cb = set(fake.updated_with["CallbackURLs"])
    assert BASE_URL in cb and BASE_URL + "/" in cb and PLACEHOLDER not in cb


def test_delete_removes_the_urls(monkeypatch):
    fake = _FakeCognito(
        callback=[BASE_URL, BASE_URL + "/", "https://keep.example.com"],
        logout=[BASE_URL, BASE_URL + "/"],
    )
    mod, sent = _load_handler_module(fake, monkeypatch, "DELETE_IN_PROGRESS")
    mod.handler({"RequestType": "Delete", "ResourceProperties": _props()}, None)
    assert sent["status"] == "SUCCESS"
    cb = set(fake.updated_with["CallbackURLs"])
    assert BASE_URL not in cb and BASE_URL + "/" not in cb
    # Unrelated URLs are preserved.
    assert {"https://keep.example.com"} <= cb


def test_preserves_existing_writable_fields(monkeypatch):
    fake = _FakeCognito(callback=[PLACEHOLDER])
    mod, _ = _load_handler_module(fake, monkeypatch)
    mod.handler({"RequestType": "Create", "ResourceProperties": _props()}, None)
    # Fields present on the client must be carried into the update call.
    assert fake.updated_with["ExplicitAuthFlows"] == ["ALLOW_USER_SRP_AUTH"]
    assert fake.updated_with["SupportedIdentityProviders"] == ["COGNITO"]
    assert fake.updated_with["AllowedOAuthFlows"] == ["code"]


def test_keeps_every_writable_field_and_drops_describe_only_ones(monkeypatch):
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
    mod, sent = _load_handler_module(fake, monkeypatch)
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


def test_delete_never_blocks_teardown_on_error(monkeypatch):
    class _Boom(_FakeCognito):
        def describe_user_pool_client(self, UserPoolId, ClientId):  # noqa: N803
            raise RuntimeError("cognito unavailable")

    fake = _Boom()
    mod, sent = _load_handler_module(fake, monkeypatch, "DELETE_IN_PROGRESS")
    mod.handler({"RequestType": "Delete", "ResourceProperties": _props()}, None)
    # Delete must still report SUCCESS so stack teardown is not blocked.
    assert sent["status"] == "SUCCESS"


# Under Terraform the client ignores later changes to its URL lists and the
# module passes the client's declared lists as DeclaredOAuthUrls, which this
# resource then writes exactly, plus the API Gateway URLs in that hosting mode
# (terraform/translator/idp_tf/oauth_urls.py).
CUSTOM_DOMAIN = "https://idp.example.com"


def test_declared_lists_replace_what_the_client_holds(monkeypatch):
    # A URL the declared lists no longer name (a custom domain that was removed)
    # leaves the client, which the merge alone would never do.
    fake = _FakeCognito(callback=[BASE_URL, CUSTOM_DOMAIN], logout=[CUSTOM_DOMAIN])
    mod, sent = _load_handler_module(fake, monkeypatch)
    props = {**_props(), "DeclaredOAuthUrls": {"CallbackURLs": [PLACEHOLDER]}}
    mod.handler({"RequestType": "Update", "ResourceProperties": props}, None)
    assert sent["status"] == "SUCCESS"
    assert set(fake.updated_with["CallbackURLs"]) == {BASE_URL, BASE_URL + "/"}
    assert set(fake.updated_with["LogoutURLs"]) == {BASE_URL, BASE_URL + "/"}


def test_declared_lists_are_written_in_cloudfront_hosting(monkeypatch):
    # CloudFront hosting passes no base URL, and the resource still writes the
    # declared lists: there it is the only writer of them.
    cloudfront = "https://d111111abcdef8.cloudfront.net"
    fake = _FakeCognito(callback=[cloudfront])
    mod, sent = _load_handler_module(fake, monkeypatch)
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


def test_without_declared_lists_cloudfront_hosting_writes_nothing(monkeypatch):
    # The CloudFormation stack never passes DeclaredOAuthUrls, and in CloudFront
    # hosting it never creates this resource; with neither input there is
    # nothing to write.
    fake = _FakeCognito(callback=["https://d111111abcdef8.cloudfront.net"])
    mod, sent = _load_handler_module(fake, monkeypatch)
    props = {**_props(), "WebUIBaseUrl": ""}
    mod.handler({"RequestType": "Update", "ResourceProperties": props}, None)
    assert sent["status"] == "SUCCESS"
    assert fake.updated_with is None


def test_delete_with_declared_lists_removes_only_the_api_gateway_urls(monkeypatch):
    fake = _FakeCognito(callback=[BASE_URL, BASE_URL + "/", CUSTOM_DOMAIN])
    mod, _ = _load_handler_module(fake, monkeypatch, "DELETE_IN_PROGRESS")
    props = {**_props(), "DeclaredOAuthUrls": {"CallbackURLs": [CUSTOM_DOMAIN]}}
    mod.handler({"RequestType": "Delete", "ResourceProperties": props}, None)
    assert set(fake.updated_with["CallbackURLs"]) == {CUSTOM_DOMAIN}


# --------------------------------------------------------------------------- #
# the custom-resource contract: adoption, and the Delete table
# --------------------------------------------------------------------------- #

BOTH = [BASE_URL, BASE_URL + "/"]
OTHER = "https://keep.example.com"


def _create(monkeypatch, fake):
    mod, sent = _load_handler_module(fake, monkeypatch)
    mod.handler(testing.event("Create", _props()), None)
    return cr.split_physical_id(sent["physical"])[1]


def test_create_adopts_when_every_url_is_present(monkeypatch):
    fake = _FakeCognito(callback=BOTH + [OTHER], logout=BOTH)
    assert _create(monkeypatch, fake) == {"adopted": True}


def test_create_records_the_urls_it_added(monkeypatch):
    fake = _FakeCognito(callback=[BASE_URL, OTHER], logout=[PLACEHOLDER])
    assert _create(monkeypatch, fake) == {"added": ["cb/", "lo", "lo/"]}


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, row, adopted):
    status, stack_id, kind = row
    fake = _FakeCognito(callback=BOTH + [OTHER], logout=BOTH)
    mod, sent = _load_handler_module(fake, monkeypatch, status)
    # A created resource added the callback URL without the slash, and both
    # sign-out URLs; the other two were there already.
    pid = cr.physical_id_with(
        "p",
        adopted=adopted,
        companion=None if adopted else {"added": ["cb", "lo", "lo/"]},
    )
    mod.handler(
        testing.event("Delete", _props(), physical_id=pid, stack_id=stack_id), None
    )
    assert sent["status"] == "SUCCESS"
    action = testing.expected_action(
        kind, adopted, cr.DeleteAction.DESTROY_UNLESS_RENAMED
    )
    if action is cr.DeleteAction.KEEP:
        assert fake.updated_with is None, (kind, adopted)
        return
    cb = set(fake.updated_with["CallbackURLs"])
    lo = set(fake.updated_with["LogoutURLs"])
    if action is cr.DeleteAction.DESTROY:
        assert cb == {OTHER} and lo == set()
    else:
        assert cb == {BASE_URL + "/", OTHER} and lo == set(), (cb, lo)


def test_the_cleanup_delete_of_a_renamed_resource_keeps_the_urls(monkeypatch):
    """What the old code did: it stripped the URLs the successor uses."""
    fake = _FakeCognito(callback=BOTH, logout=BOTH)
    mod, _sent = _load_handler_module(
        fake, monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    mod.handler(testing.event("Delete", _props(), physical_id="old"), None)
    assert fake.updated_with is None


@pytest.mark.parametrize(
    "resources,cleanup", testing.CLEANUP_ROWS, ids=lambda v: getattr(v, "value", None)
)
def test_a_cleanup_delete_removes_the_urls_only_when_the_resource_is_gone(
    monkeypatch, resources, cleanup
):
    """A rename keeps them for the successor; leaving API Gateway hosting removes them."""
    fake = _FakeCognito(callback=BOTH, logout=BOTH)
    mod, _sent = _load_handler_module(
        fake, monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    monkeypatch.setattr(cr, "classify_cleanup", lambda _event: cleanup)
    mod.handler(testing.event("Delete", _props(), physical_id="old"), None)
    action = testing.expected_action(
        cr.DeleteKind.UPDATE_CLEANUP,
        False,
        cr.DeleteAction.DESTROY_UNLESS_RENAMED,
        cleanup,
    )
    assert (fake.updated_with is not None) is (action is cr.DeleteAction.DESTROY), (
        cleanup
    )


@pytest.fixture
def root_level():
    root = logging.getLogger()
    before = root.level
    yield root
    root.setLevel(before)


@pytest.mark.parametrize(
    "value, expected",
    [("WARN", logging.WARNING), ("DEBUG", logging.DEBUG), (None, logging.INFO)],
)
def test_the_log_level_comes_from_log_level(monkeypatch, root_level, value, expected):
    """The function's LogLevel parameter, not a hardcoded INFO."""
    if value is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", value)
    _load_handler_module(object(), monkeypatch)

    assert root_level.level == expected
