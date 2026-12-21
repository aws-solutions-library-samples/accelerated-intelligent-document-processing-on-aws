# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The tenant-isolation harness creates its access-point stack with the host's
CloudFormation service role.

CI deploys every host with a service role, and the CodeBuild role running the
harness may not call ``s3:CreateAccessPoint`` itself; creating the stack with the
caller's own permissions failed every access point in two weekly probe runs.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

HARNESS = (
    Path(__file__).resolve().parents[1]
    / "security"
    / "live_checks"
    / "verify_tenant_isolation.py"
)


def _service_role():
    spec = importlib.util.spec_from_file_location("verify_tenant_isolation", HARNESS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.service_role


class _Cfn:
    def __init__(self, stack: dict):
        self.stack = stack

    def describe_stacks(self, StackName):  # noqa: N803 - boto3 casing
        return {"Stacks": [self.stack]}


def test_the_hosts_service_role_is_used():
    role = "arn:aws:iam::123456789012:role/idp-run-iam-CloudFormationServiceRole"
    assert _service_role()(_Cfn({"RoleARN": role}), "host") == {"RoleARN": role}


def test_a_host_without_a_service_role_creates_with_the_callers_identity():
    assert _service_role()(_Cfn({}), "host") == {}


def test_the_access_point_stack_is_created_with_it():
    """The create call must spread service_role(...) into its arguments; a helper
    nothing calls would leave the failure in place."""
    tree = ast.parse(HARNESS.read_text())
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "create_stack"
    ]
    assert calls, "the harness no longer creates a stack"
    for call in calls:
        spread = [k.value for k in call.keywords if k.arg is None]
        assert any(
            isinstance(v, ast.Call) and getattr(v.func, "id", "") == "service_role"
            for v in spread
        ), "create_stack is not given the host's service role"


def _harness():
    spec = importlib.util.spec_from_file_location("verify_tenant_isolation", HARNESS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _StopAfterClients(Exception):
    pass


def test_the_uploader_roles_iam_client_rides_out_a_throttle(monkeypatch):
    """IAM's mutating-call rate is account-wide and CI shares the account with the
    primary suite and the other probes. With botocore's default retries (3
    attempts) a
    throttled DeleteRolePolicy in the cleanup turned a run whose every check passed
    into a failed one, so the uploader roles' client must use adaptive retries."""
    module = _harness()
    built = {}

    class _Sts:
        def get_caller_identity(self):
            raise _StopAfterClients

    def client(name, **kwargs):
        built[name] = kwargs
        return _Sts() if name == "sts" else object()

    monkeypatch.setattr(module.boto3, "client", client)
    with pytest.raises(_StopAfterClients):
        module._access_points(None, "idp-s", "us-east-1", [], [])
    # CloudFormation too: its waiters do not retry a throttled poll themselves, and a
    # throttled one in the cleanup fails the run the same way.
    for name in ("iam", "sts", "cloudformation"):
        retries = built[name]["config"].retries
        assert retries["mode"] == "adaptive", (name, retries)
        assert retries["max_attempts"] >= 10, (name, retries)


def test_the_mapping_store_lookup_rides_out_a_throttle(monkeypatch):
    """The prefix-mapping lookup lists the host stack's resources through its own
    CloudFormation client, which must retry the same way the others do."""
    module = _harness()
    built = {}

    class _Cfn:
        def get_paginator(self, name):
            raise _StopAfterClients

    def client(name, **kwargs):
        built[name] = kwargs
        return _Cfn()

    monkeypatch.setattr(module.boto3, "client", client)
    with pytest.raises(_StopAfterClients):
        module._mapping_store("idp-s", "us-east-1")
    retries = built["cloudformation"]["config"].retries
    assert retries["mode"] == "adaptive" and retries["max_attempts"] >= 10, retries
