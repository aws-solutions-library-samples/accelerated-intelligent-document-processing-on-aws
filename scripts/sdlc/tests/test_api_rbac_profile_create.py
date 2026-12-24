# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The live RBAC harness's profile-create suite reaches the right verdicts (#2366).

`run_profile_create_suite` asks an Author (unscoped, or scoped to every profile on a
stack under Strict isolation) and a scoped Author to create profiles through the
real API. These tests drive it offline against a fake API:
one that applies the rule (every cell passes and the created profile is removed)
and ones that break it in each direction (the cell fails, and anything wrongly
created is removed).
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


h = _load("_rbac_harness_profile_create", ROOT / "scripts" / "test_api_rbac.py")

TOKENS = {"Admin": "admin-token", "Author": "author-token", "scoped": "scoped-token"}
CTX = {"api_base": "https://abc.execute-api.us-west-2.amazonaws.com/api"}


class _Server:
    """A fake API that applies the create rule, with switches to break it."""

    def __init__(self, author_creates=True, managed_refused=True, scoped_refused=True):
        self.author_creates = author_creates
        self.managed_refused = managed_refused
        self.scoped_refused = scoped_refused
        self.profiles = {"default", "lending"}
        self.deleted = []

    def call(self, api_base, field, args, token):
        assert field == "updateConfiguration"
        name = args["versionName"]
        delta = json.loads(args["customConfig"])
        if token == TOKENS["scoped"] and self.scoped_refused:
            if "copyOf" in delta:
                message = f"Access denied: configuration profile '{delta['copyOf']}' is not in your allowed scope"
                return h.ApiResult(
                    200,
                    None,
                    "Unauthorized",
                    "",
                    message=message,
                    body=json.dumps(
                        {
                            "success": False,
                            "error": {"type": "Unauthorized", "message": message},
                        }
                    ),
                )
            return h.ApiResult(403, "Unauthorized", None, "", message="ROLE: no")
        if name == h._MANAGED_PROFILE_NAME and self.managed_refused:
            return h.ApiResult(
                403, "Unauthorized", None, "", message="ROLE: stack-managed"
            )
        if token == TOKENS["Author"] and not self.author_creates:
            return h.ApiResult(
                403, "Unauthorized", None, "", message="ROLE: Admin only"
            )
        self.profiles.add(name)
        return h.ApiResult(200, None, None, "", body=json.dumps({"success": True}))

    def call_body(self, api_base, field, args, token):
        if field == "getConfigVersions":
            versions = [{"versionName": n} for n in sorted(self.profiles)]
            return 200, json.dumps({"versions": versions})
        assert field == "deleteConfigVersion" and token == TOKENS["Admin"]
        self.deleted.append(args["versionName"])
        self.profiles.discard(args["versionName"])
        return 200, json.dumps({"success": True})


def _run(monkeypatch, server):
    monkeypatch.setattr(h, "call", server.call)
    monkeypatch.setattr(h, "call_body", server.call_body)
    results = []
    h.run_profile_create_suite(CTX, dict(TOKENS), results)
    return {r["principal"]: r["outcome"] for r in results}


def test_a_server_applying_the_rule_passes_every_cell(monkeypatch):
    server = _Server()

    outcomes = _run(monkeypatch, server)

    assert set(outcomes.values()) == {"PASS"}, outcomes
    assert len(outcomes) == 7
    assert [n for n in server.deleted if n.startswith("sectest-rbac-create-")]
    assert server.profiles == {"default", "lending"}


def test_an_author_refused_a_create_fails(monkeypatch):
    outcomes = _run(monkeypatch, _Server(author_creates=False))

    assert outcomes["author(create)"] == "FAIL"


def test_a_stack_managed_name_created_fails_and_is_removed(monkeypatch):
    server = _Server(managed_refused=False)

    outcomes = _run(monkeypatch, server)

    assert outcomes["author(stack-managed-name)"] == "FAIL"
    assert h._MANAGED_PROFILE_NAME in server.deleted


def test_a_scoped_create_allowed_fails_and_is_removed(monkeypatch):
    server = _Server(scoped_refused=False)

    outcomes = _run(monkeypatch, server)

    failed = {p for p, o in outcomes.items() if o == "FAIL"}
    assert failed == {
        "scoped(create exact scope entry grants no create)",
        "scoped(create name outside the scope)",
        "scoped(copyOf out of scope)",
        "scoped(copyOf refused for the source)",
    }
    assert server.profiles == {"default", "lending"}


def test_without_the_scoped_user_the_scoped_arms_skip(monkeypatch):
    server = _Server()
    monkeypatch.setattr(h, "call", server.call)
    monkeypatch.setattr(h, "call_body", server.call_body)
    tokens = {k: v for k, v in TOKENS.items() if k != "scoped"}
    results = []

    h.run_profile_create_suite(CTX, tokens, results)

    assert results[-1]["outcome"] == "SKIP"
