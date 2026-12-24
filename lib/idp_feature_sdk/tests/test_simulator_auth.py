# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Calling a simulator whose control routes sit behind an IAM-authorized endpoint.

A marketplace simulator may serve ``/admin/*`` only through a Lambda function URL
with ``AuthType: AWS_IAM`` (the host's ``FeaturePlatformSimulatorControlEndpoint``).
These tests pin what the CLI sends there: SigV4 for service ``lambda`` in the
URL's Region, TLS verified, no credential in any output, and the unsigned legacy
path left exactly as it was for an older or local simulator.
"""

from __future__ import annotations

import io
import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

import pytest
from botocore.credentials import Credentials
from rich.console import Console

from idp_feature_sdk import host_values, simulator_auth
from idp_feature_sdk.cli import _seed_simulator_product
from idp_feature_sdk.publisher import FeaturePublisher

pytestmark = pytest.mark.unit

FRONT_DOOR = "https://abc123def.lambda-url.us-west-2.on.aws/"
PUBLIC = "https://1-2-3-4.nip.io"
KEY_ID = "AKIAIOSFODNN7EXAMPLE"
SESSION_TOKEN = "fake-session-token"


@dataclass
class _Marketplace:
    productCode: Optional[str] = "prod-demo"  # noqa: N815
    pricingModel: Optional[str] = None  # noqa: N815
    dimensions: list = field(default_factory=list)


@dataclass
class _Manifest:
    displayName: str = "Demo Feature"  # noqa: N815
    marketplace: _Marketplace = field(default_factory=_Marketplace)


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self):
        return b"{}"


class _Session:
    def get_credentials(self):
        return Credentials(KEY_ID, "fake-secret-for-tests", SESSION_TOKEN)


class _NoCredentials:
    def get_credentials(self):
        return None


@pytest.fixture()
def calls(monkeypatch):
    seen: list = []

    def fake_urlopen(req, timeout=None, context=None):
        seen.append((req, context))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr("boto3.Session", lambda *a, **k: _Session())
    return seen


def _refusing(code: int, body: dict):
    def refuse(req, timeout=None, context=None):
        raise urllib.error.HTTPError(
            req.full_url, code, "Forbidden", {}, io.BytesIO(json.dumps(body).encode())
        )

    return refuse


def test_function_url_region() -> None:
    assert simulator_auth.function_url_region(FRONT_DOOR) == "us-west-2"
    assert simulator_auth.function_url_region(PUBLIC) is None
    assert simulator_auth.function_url_region("") is None
    # Plain HTTP is never signed.
    assert (
        simulator_auth.function_url_region("http://abc.lambda-url.us-west-2.on.aws")
        is None
    )
    # A host that only ends in the function URL domain is not one.
    assert (
        simulator_auth.function_url_region(
            "https://abc.lambda-url.us-west-2.on.aws.example.com"
        )
        is None
    )


def test_the_host_key_is_the_contract_name() -> None:
    assert (
        simulator_auth.CONTROL_ENDPOINT_HOST_KEY
        == host_values.SIMULATOR_CONTROL_ENDPOINT_NAME
    )
    assert host_values.SIMULATOR_CONTROL_ENDPOINT_NAME in host_values.CONTRACT_NAMES
    assert int(host_values.CONTRACT_REVISION) >= 5


def test_sign_refuses_a_url_that_is_not_a_function_url(monkeypatch) -> None:
    monkeypatch.setattr("boto3.Session", lambda *a, **k: _Session())
    req = urllib.request.Request(PUBLIC + "/admin/products", data=b"{}")
    with pytest.raises(simulator_auth.SimulatorAuthError):
        simulator_auth.sign(req, "us-west-2")
    assert req.get_header("Authorization") is None


def test_the_front_door_gets_both_calls_signed_for_lambda(calls) -> None:
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC,
        manifest=_Manifest(),
        console=console,
        control_endpoint=FRONT_DOOR,
    )
    assert [r.full_url for r, _ in calls] == [
        "https://abc123def.lambda-url.us-west-2.on.aws/admin/products",
        "https://abc123def.lambda-url.us-west-2.on.aws/admin/products/prod-demo/publish",
    ]
    for req, ctx in calls:
        auth = req.get_header("Authorization")
        assert auth.startswith(f"AWS4-HMAC-SHA256 Credential={KEY_ID}/")
        assert "/us-west-2/lambda/aws4_request" in auth
        assert req.get_header("X-amz-security-token") == SESSION_TOKEN
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    # Nothing the signature is made of reaches the console.
    text = console.export_text()
    signature = calls[0][0].get_header("Authorization").rsplit("Signature=", 1)[1]
    assert SESSION_TOKEN not in text and signature not in text


def test_without_a_front_door_the_legacy_call_is_unchanged(calls) -> None:
    _seed_simulator_product(
        simulator_endpoint=PUBLIC, manifest=_Manifest(), console=Console(quiet=True)
    )
    assert calls[0][0].full_url == PUBLIC + "/admin/products"
    assert calls[0][0].get_header("Authorization") is None
    assert calls[0][1].verify_mode == ssl.CERT_NONE


def test_a_control_endpoint_that_is_not_a_function_url_is_used_unsigned(
    calls,
) -> None:
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC,
        manifest=_Manifest(),
        console=console,
        control_endpoint="http://localhost:8443",
    )
    assert calls[0][0].full_url == "http://localhost:8443/admin/products"
    assert calls[0][0].get_header("Authorization") is None
    assert "sent unsigned" in console.export_text()


def test_the_public_endpoints_refusal_names_the_fix(monkeypatch) -> None:
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        _refusing(403, {"__type": simulator_auth.CONTROL_REFUSAL_TYPE}),
    )
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC, manifest=_Manifest(), console=console
    )
    text = console.export_text()
    assert simulator_auth.CONTROL_ENDPOINT_ENV in text
    assert simulator_auth.CONTROL_ENDPOINT_HOST_KEY in text


def test_a_refused_signed_call_names_the_missing_grant(monkeypatch) -> None:
    monkeypatch.setattr("boto3.Session", lambda *a, **k: _Session())
    monkeypatch.setattr(urllib.request, "urlopen", _refusing(403, {}))
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC,
        manifest=_Manifest(),
        console=console,
        control_endpoint=FRONT_DOOR,
    )
    assert "lambda:InvokeFunctionUrl" in console.export_text()


def test_no_credentials_skip_the_seed_without_sending_anything(monkeypatch) -> None:
    sent: list = []
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, **_k: sent.append(req) or _Resp()
    )
    monkeypatch.setattr("boto3.Session", lambda *a, **k: _NoCredentials())
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC,
        manifest=_Manifest(),
        console=console,
        control_endpoint=FRONT_DOOR,
    )
    assert sent == []
    assert "No AWS credentials" in console.export_text()


def test_the_control_endpoint_can_come_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv(simulator_auth.CONTROL_ENDPOINT_ENV, FRONT_DOOR)
    assert simulator_auth.control_endpoint_from_env() == FRONT_DOOR.rstrip("/")
    monkeypatch.setenv(simulator_auth.CONTROL_ENDPOINT_ENV, "  ")
    assert simulator_auth.control_endpoint_from_env() is None


@pytest.mark.parametrize(
    ("url", "signed"),
    [(FRONT_DOOR, True), ("http://localhost:8080", False)],
)
def test_register_with_simulator_signs_only_a_function_url(
    calls, tmp_path, url, signed
) -> None:
    publisher = FeaturePublisher(tmp_path, console=Console(quiet=True))
    publisher._register_with_simulator(
        simulator_url=url, product_code="prod-demo", manifest=_Manifest()
    )
    (req, _ctx) = calls[0]
    assert req.full_url == url.rstrip("/") + "/admin/products"
    assert (req.get_header("Authorization") is not None) is signed


def test_the_published_control_endpoint_is_read_from_parameter_store(
    monkeypatch,
) -> None:
    """``/idp/<host>/FeaturePlatformSimulatorControlEndpoint`` (contract revision 5)
    is read with its trailing slash dropped; an absent one reads as no endpoint."""
    import boto3
    from moto import mock_aws

    from idp_feature_sdk.cli import _published_control_endpoint

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake-secret-for-tests")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        assert _published_control_endpoint(ssm, "host-a") is None
        ssm.put_parameter(
            Name="/idp/host-a/FeaturePlatformSimulatorControlEndpoint",
            Value=FRONT_DOOR,
            Type="String",
        )
        # A host of an earlier revision is not read, as the compatibility rule says.
        ssm.put_parameter(Name="/idp/host-a/ContractRevision", Value="4", Type="String")
        assert _published_control_endpoint(ssm, "host-a") is None
        ssm.put_parameter(
            Name="/idp/host-a/ContractRevision",
            Value="5",
            Type="String",
            Overwrite=True,
        )
        assert _published_control_endpoint(ssm, "host-a") == FRONT_DOOR.rstrip("/")
        assert _published_control_endpoint(ssm, "host-b") is None


def test_an_unreadable_contract_revision_reads_as_no_control_endpoint() -> None:
    """A ContractRevision that is not a number is a host-value source error; the
    seed treats it as no control endpoint rather than failing the deploy."""
    from idp_feature_sdk.cli import _published_control_endpoint

    class _Ssm:
        def get_parameter(self, Name):  # noqa: N803 - boto3 keyword
            return {"Parameter": {"Value": "not-a-number"}}

    assert _published_control_endpoint(_Ssm(), "host-a") is None


@pytest.mark.parametrize(
    "body",
    [b"not json", json.dumps({"__type": "SomethingElse"}).encode()],
)
def test_a_403_that_is_not_the_control_refusal_is_reported_plainly(
    monkeypatch, body
) -> None:
    def refuse(req, timeout=None, context=None):
        raise urllib.error.HTTPError(
            req.full_url, 403, "Forbidden", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC, manifest=_Manifest(), console=console
    )
    text = console.export_text()
    assert simulator_auth.CONTROL_ENDPOINT_ENV not in text
    assert "Could not create simulator product" in text


def test_a_refused_signed_publish_step_names_the_missing_grant(monkeypatch) -> None:
    """Create succeeds and publish is refused: the publish step explains and stops."""
    monkeypatch.setattr("boto3.Session", lambda *a, **k: _Session())
    seen: list = []

    def create_then_refuse(req, timeout=None, context=None):
        seen.append(req.full_url)
        if req.full_url.endswith("/publish"):
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", {}, io.BytesIO(b"{}")
            )
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", create_then_refuse)
    console = Console(record=True, width=200)
    _seed_simulator_product(
        simulator_endpoint=PUBLIC,
        manifest=_Manifest(),
        console=console,
        control_endpoint=FRONT_DOOR,
    )
    text = console.export_text()
    assert len(seen) == 2 and seen[1].endswith("/publish")
    assert "lambda:InvokeFunctionUrl and lambda:InvokeFunction" in text
    assert "Could not publish" not in text
