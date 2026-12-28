# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Run-time resolution of the feature platform host's install-time functions.

An extension stack must work against a host of this release (fixed function names)
and against an older host (only the exports, which it must not import). These tests
pin both paths and what is never done: an import, a fallback on an error that is not
"the function does not exist", and a second ListExports per call.
"""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List

import pytest
from botocore.exceptions import ClientError

from idp_common.cfn import host_functions as hf

pytestmark = pytest.mark.unit

HOST = "idp-host"
OLD_ARN = (
    "arn:aws:lambda:us-west-2:123456789012:function:"
    "idp-host-FeaturePlatformStack-1-RegisterFeatureFunction-AbC"
)


def _error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Invoke")


class _Lambda:
    """Answers ``invoke`` for the names in ``exists``; raises ``missing_code`` otherwise."""

    def __init__(self, exists, body=b"{}", function_error=None, missing_code=None):
        self.exists = set(exists)
        self.body = body
        self.function_error = function_error
        self.missing_code = missing_code or "ResourceNotFoundException"
        self.calls: List[Dict[str, Any]] = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.calls.append(
            {
                "name": FunctionName,
                "type": InvocationType,
                "payload": json.loads(Payload),
            }
        )
        if FunctionName not in self.exists:
            raise _error(self.missing_code)
        response = {"Payload": io.BytesIO(self.body)}
        if self.function_error:
            response["FunctionError"] = self.function_error
        return response


class _Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self):
        return iter(self.pages)


class _Cfn:
    def __init__(self, pages):
        self.pages = pages
        self.listed = 0

    def get_paginator(self, name):
        assert name == "list_exports"
        self.listed += 1
        return _Paginator(self.pages)


def _old_host_exports() -> List[Dict[str, Any]]:
    return [
        {
            "Exports": [
                {"Name": "someone-else-RegisterFeatureFunctionArn", "Value": "x"}
            ]
        },
        {
            "Exports": [
                {"Name": f"{HOST}-RegisterFeatureFunctionArn", "Value": OLD_ARN},
                {"Name": f"{HOST}-WebUIBucketName", "Value": "bucket"},
            ]
        },
    ]


def test_the_fixed_names_and_export_names():
    assert hf.fixed_name(HOST, "register-feature") == "idp-host-fp-register-feature"
    assert (
        hf.fixed_name(HOST, "apply-feature-config-preset")
        == "idp-host-fp-apply-feature-config-preset"
    )
    assert (
        hf.export_name(HOST, "register-feature-hooks")
        == "idp-host-RegisterFeatureHooksFunctionArn"
    )
    with pytest.raises(ValueError):
        hf.fixed_name(HOST, "list-installed-features")


def test_a_host_with_fixed_names_is_invoked_by_name_and_never_lists_exports():
    lam = _Lambda({"idp-host-fp-register-feature"})
    cfn = _Cfn(_old_host_exports())
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=cfn)

    host.invoke("register-feature", {"a": 1})
    host.invoke("register-feature", {"a": 2})

    assert [c["name"] for c in lam.calls] == ["idp-host-fp-register-feature"] * 2
    assert all(c["type"] == "RequestResponse" for c in lam.calls)
    assert cfn.listed == 0


def test_an_older_host_is_resolved_from_its_export_once():
    lam = _Lambda({OLD_ARN})
    cfn = _Cfn(_old_host_exports())
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=cfn)

    host.invoke("register-feature", {"a": 1})
    host.invoke("register-feature", {"a": 2})

    assert [c["name"] for c in lam.calls] == [
        "idp-host-fp-register-feature",
        OLD_ARN,
        OLD_ARN,
    ]
    assert [c["payload"] for c in lam.calls] == [{"a": 1}, {"a": 1}, {"a": 2}]
    assert cfn.listed == 1


def test_a_host_with_neither_names_what_it_looked_for():
    lam = _Lambda(set())
    host = hf.HostFunctions(
        HOST, lambda_client=lam, cloudformation_client=_Cfn(_old_host_exports())
    )
    with pytest.raises(hf.HostFunctionMissing) as raised:
        host.invoke("register-feature-hooks", {})
    assert "idp-host-fp-register-feature-hooks" in str(raised.value)
    assert "idp-host-RegisterFeatureHooksFunctionArn" in str(raised.value)


@pytest.mark.parametrize("code", ["AccessDeniedException", "TooManyRequestsException"])
def test_any_other_error_is_raised_without_a_fallback(code):
    lam = _Lambda(set(), missing_code=code)
    cfn = _Cfn(_old_host_exports())
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=cfn)
    with pytest.raises(ClientError) as raised:
        host.invoke("register-feature", {})
    assert raised.value.response["Error"]["Code"] == code
    assert cfn.listed == 0
    assert len(lam.calls) == 1


def test_a_missing_export_arn_is_not_retried_by_another_fallback():
    # The export names a function that has since gone: raised, not looped on.
    lam = _Lambda(set())
    cfn = _Cfn(_old_host_exports())
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=cfn)
    with pytest.raises(ClientError):
        host.invoke("register-feature", {})
    assert [c["name"] for c in lam.calls] == ["idp-host-fp-register-feature", OLD_ARN]


def test_invoke_resolver_sends_the_resolver_event_shape_and_decodes_the_result():
    lam = _Lambda({"idp-host-fp-register-feature"}, body=b'{"featureId": "x"}')
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=_Cfn([]))

    result = host.invoke_resolver(
        "register-feature", "unregisterFeature", {"featureId": "x"}
    )

    assert result == {"featureId": "x"}
    assert lam.calls[0]["payload"] == {
        "info": {"fieldName": "unregisterFeature"},
        "arguments": {"featureId": "x"},
        "identity": {"username": "feature-install", "groups": ["Admin"]},
    }


def test_invoke_resolver_raises_on_a_function_error():
    lam = _Lambda(
        {"idp-host-fp-register-feature"},
        body=b'{"errorMessage": "no"}',
        function_error="Unhandled",
    )
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=_Cfn([]))
    with pytest.raises(RuntimeError, match="registerFeature resolver failed"):
        host.invoke_resolver("register-feature", "registerFeature", {})


def test_an_empty_host_name_is_refused():
    with pytest.raises(ValueError):
        hf.HostFunctions("")


def test_the_shared_resolver_keeps_an_older_hosts_resolution_across_calls():
    lam = _Lambda({OLD_ARN})
    cfn = _Cfn(_old_host_exports())
    first = hf.HostFunctions.shared(HOST, lam)
    first._cfn = cfn
    hf.HostFunctions.shared(HOST, lam).invoke("register-feature", {})
    hf.HostFunctions.shared(HOST, lam).invoke("register-feature", {})
    assert hf.HostFunctions.shared(HOST, lam) is first
    assert cfn.listed == 1
    assert [c["name"] for c in lam.calls] == [
        "idp-host-fp-register-feature",
        OLD_ARN,
        OLD_ARN,
    ]


def test_a_new_client_gets_a_new_resolver():
    a, b = _Lambda(set()), _Lambda(set())
    assert hf.HostFunctions.shared("h", a) is not hf.HostFunctions.shared("h", b)


@pytest.mark.parametrize("gone", ["ResourceNotFoundException", "AccessDeniedException"])
def test_a_cached_older_function_deleted_by_the_host_upgrade_is_resolved_again(gone):
    """The extension is updated first and resolves an older host's function from the
    export; the host's upgrade then deletes that function and creates the fixed
    name. A warm resolver must reach the fixed name, not fail on its cached ARN."""
    lam = _Lambda({OLD_ARN})
    cfn = _Cfn(_old_host_exports())
    host = hf.HostFunctions(HOST, lambda_client=lam, cloudformation_client=cfn)
    host.invoke("register-feature", {"n": 1})
    # The host upgrade: the old function is gone (a tag-conditioned grant then
    # refuses it rather than reporting it missing), the fixed name exists.
    lam.exists = {"idp-host-fp-register-feature"}
    real = lam.invoke

    def invoke(FunctionName, InvocationType, Payload):
        if FunctionName == OLD_ARN:
            lam.calls.append(
                {"name": FunctionName, "type": InvocationType, "payload": {}}
            )
            raise _error(gone)
        return real(
            FunctionName=FunctionName, InvocationType=InvocationType, Payload=Payload
        )

    lam.invoke = invoke
    host.invoke("register-feature", {"n": 2})
    host.invoke("register-feature", {"n": 3})
    assert [c["name"] for c in lam.calls] == [
        "idp-host-fp-register-feature",
        OLD_ARN,
        OLD_ARN,
        "idp-host-fp-register-feature",
        "idp-host-fp-register-feature",
    ]


def test_an_unknown_export_name_is_refused():
    with pytest.raises(ValueError):
        hf.export_name(HOST, "list-installed-features")


def test_resolve_names_the_fixed_function_until_an_export_is_known():
    host = hf.HostFunctions(
        HOST, lambda_client=_Lambda(set()), cloudformation_client=_Cfn([])
    )
    assert host.resolve("register-feature") == "idp-host-fp-register-feature"


def test_a_cached_older_function_that_fails_otherwise_is_raised():
    lam = _Lambda({OLD_ARN})
    host = hf.HostFunctions(
        HOST, lambda_client=lam, cloudformation_client=_Cfn(_old_host_exports())
    )
    host.invoke("register-feature", {})
    real = lam.invoke

    def throttled(FunctionName, InvocationType, Payload):
        if FunctionName == OLD_ARN:
            raise _error("TooManyRequestsException")
        return real(
            FunctionName=FunctionName, InvocationType=InvocationType, Payload=Payload
        )

    lam.invoke = throttled
    with pytest.raises(ClientError):
        host.invoke("register-feature", {})
    assert host.resolve("register-feature") == OLD_ARN
