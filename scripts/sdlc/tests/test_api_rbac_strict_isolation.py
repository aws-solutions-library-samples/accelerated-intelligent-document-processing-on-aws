# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The live RBAC harness on a stack that refuses unscoped users every profile (#3027).

Under `TenantIsolationMode=Strict`, or a `TenantGrantSource` that grants tenants from
outside, the harness's unscoped role users are refused by the scope check before the
control a cell tests. Those cells are reported as skipped with the reason, never as a
pass and never as a failure; everything the tenant rule cannot produce is still
judged.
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


h = _load("_rbac_harness_strict", ROOT / "scripts" / "test_api_rbac.py")

API = "https://abc.execute-api.us-west-2.amazonaws.com/api"
STRICT = {
    "api_base": API,
    "circuit_breaker": False,
    "unscoped_denied": "Strict isolation",
}
OFF = {"api_base": API, "circuit_breaker": False, "unscoped_denied": None}
TOKENS = {p: f"tok-{p}" for p in h.MATRIX_PRINCIPALS}

#: The refusal shapes a Strict stack answered the matrix's unscoped role users with.
RESOLVER = h.ApiResult(403, "Unauthorized", None, "rid", control=h.CONTROL_RESOLVER)
RESOURCE = h.ApiResult(403, "Unauthorized", None, "rid", control=h.CONTROL_RESOURCE)
IN_BAND = h.ApiResult(200, None, "Unauthorized", "rid")
FLOOR = h.ApiResult(403, "Unauthorized", None, "rid", control=h.CONTROL_GROUP_FLOOR)
OK = h.ApiResult(200, None, None, "rid")
SERVER_ERROR = h.ApiResult(500, "InternalError", None, "rid")


# ===========================================================================
# the mode
# ===========================================================================
@pytest.mark.parametrize(
    ("mode", "source", "reason"),
    [
        ("Strict", "Manual", "Strict isolation"),
        ("Strict", "IdpClaim", "Strict isolation"),
        ("Off", "IdpClaim", "TenantGrantSource=IdpClaim"),
        ("Off", "Api", "TenantGrantSource=Api"),
        ("Off", "Manual", None),
        ("Unknown", "Manual", None),
        (None, None, None),
    ],
)
def test_the_reason_follows_the_stack_rule(mode, source, reason):
    assert h.unscoped_denial_reason(mode, source) == reason


def test_the_mode_is_read_from_both_parameters():
    values = {"TenantIsolationMode": "Strict", "TenantGrantSource": "Manual"}
    assert h.detect_unscoped_denial("s", "r", values.get) == "Strict isolation"


def test_an_unreadable_mode_judges_every_cell(capsys):
    """Fail-safe: a mode the harness cannot read is the unrestricted reading, under
    which a refusal it cannot attribute is a failure rather than a skip."""

    def unreadable(key):
        raise RuntimeError("AccessDenied")

    assert h.detect_unscoped_denial("s", "r", unreadable) is None
    assert "could not read TenantIsolationMode" in capsys.readouterr().out


# ===========================================================================
# the group matrix
# ===========================================================================
OPS = {
    "getDocument": {"groups": ["Admin", "Author", "Reviewer", "Viewer"], "args": {}},
    "listUsers": {"groups": ["Admin"], "args": {}},
    "getMyProfile": {"groups": "ANY", "args": {}},
    "claimReview": {
        "groups": ["Admin", "Annotator", "Reviewer"],
        "args": {},
        "object_scoped_roles": ["Annotator"],
    },
}


def _drive(monkeypatch, capsys, ctx, field, answers):
    """Run the matrix over one operation; ``answers`` maps a principal to its
    response, and every other principal is refused by the group floor."""

    def call(api_base, f, args, token):
        if token is None:
            return h.ApiResult(401, None, None, "rid")
        return answers.get(token.replace("tok-", ""), FLOOR)

    monkeypatch.setattr(h, "call", call)
    results = []
    h.run_group_matrix({field: dict(OPS[field])}, ctx, TOKENS, results)
    capsys.readouterr()
    return {r["principal"]: r for r in results}


@pytest.mark.parametrize(
    "refusal", [RESOLVER, RESOURCE, IN_BAND], ids=lambda r: str(r[0])
)
def test_an_admitted_role_refused_by_the_scope_check_is_skipped(
    monkeypatch, capsys, refusal
):
    rows = _drive(
        monkeypatch, capsys, STRICT, "getDocument", {"Admin": OK, "Author": refusal}
    )
    assert rows["Author"]["outcome"] == "SKIP"
    assert rows["Author"]["detail"].startswith("skipped: Strict isolation")
    assert rows["Admin"]["outcome"] == "PASS"


@pytest.mark.parametrize(
    "refusal", [RESOLVER, RESOURCE, IN_BAND], ids=lambda r: str(r[0])
)
def test_the_same_refusal_without_strict_isolation_is_still_judged(
    monkeypatch, capsys, refusal
):
    rows = _drive(
        monkeypatch, capsys, OFF, "getDocument", {"Admin": OK, "Author": refusal}
    )
    assert rows["Author"]["outcome"] in ("FAIL", "ERROR")


def test_an_admitted_role_the_floor_refuses_still_fails(monkeypatch, capsys):
    """The floor runs before any resolver, so the tenant rule cannot produce it."""
    rows = _drive(monkeypatch, capsys, STRICT, "getDocument", {"Author": FLOOR})
    assert rows["Author"]["outcome"] == "FAIL"


def test_an_admitted_role_that_is_served_still_passes(monkeypatch, capsys):
    rows = _drive(monkeypatch, capsys, STRICT, "getMyProfile", {"NoGroup": OK})
    assert rows["NoGroup"]["outcome"] == "PASS"


def test_a_refused_admitted_groupless_caller_is_skipped(monkeypatch, capsys):
    rows = _drive(monkeypatch, capsys, STRICT, "getMyProfile", {"NoGroup": RESOLVER})
    assert rows["NoGroup"]["outcome"] == "SKIP"


def test_an_admin_refused_by_a_resolver_still_fails(monkeypatch, capsys):
    """No tenant rule restricts an Admin."""
    rows = _drive(monkeypatch, capsys, STRICT, "getDocument", {"Admin": RESOLVER})
    assert rows["Admin"]["outcome"] == "FAIL"


def test_a_role_the_policy_refuses_is_still_judged(monkeypatch, capsys):
    """A role the floor must refuse reaching a resolver is a finding on any stack."""
    rows = _drive(monkeypatch, capsys, STRICT, "listUsers", {"Author": RESOURCE})
    assert rows["Author"]["outcome"] == "FAIL"
    rows = _drive(monkeypatch, capsys, STRICT, "listUsers", {"Author": OK})
    assert rows["Author"]["outcome"] == "FAIL"


def test_an_object_scoped_refusal_is_skipped_not_passed(monkeypatch, capsys):
    """The per-object control and the scope check both refuse from the resolver, so
    a refused Annotator shows nothing about the control this cell tests."""
    rows = _drive(monkeypatch, capsys, STRICT, "claimReview", {"Annotator": RESOLVER})
    assert rows["Annotator"]["outcome"] == "SKIP"
    rows = _drive(monkeypatch, capsys, OFF, "claimReview", {"Annotator": RESOLVER})
    assert rows["Annotator"]["outcome"] == "PASS"


def test_an_object_scoped_role_that_is_served_still_fails(monkeypatch, capsys):
    rows = _drive(monkeypatch, capsys, STRICT, "claimReview", {"Annotator": OK})
    assert rows["Annotator"]["outcome"] == "FAIL"


def test_an_inconclusive_cell_is_still_an_error(monkeypatch, capsys):
    rows = _drive(monkeypatch, capsys, STRICT, "getDocument", {"Author": SERVER_ERROR})
    assert rows["Author"]["outcome"] in ("ERROR", "WARN")
    assert rows["Author"]["inconclusive"] is True


def test_no_skipped_cell_is_counted_as_passed(monkeypatch, capsys):
    answers = {p: RESOLVER for p in h.MATRIX_PRINCIPALS if p != h.ADMIN_ROLE}
    rows = _drive(monkeypatch, capsys, STRICT, "getMyProfile", {**answers, "Admin": OK})
    skipped = [r for r in rows.values() if r["outcome"] == "SKIP"]
    assert len(skipped) == len(h.MATRIX_PRINCIPALS) - 1
    assert not [r for r in skipped if r["passed"]]


# ===========================================================================
# the profile-create suite
# ===========================================================================
def test_the_unscoped_author_arms_are_skipped_and_not_called(monkeypatch):
    calls = []

    def call(api_base, field, args, token):
        calls.append(token)
        return h.ApiResult(403, "Unauthorized", None, "", message="ROLE: no")

    def call_body(api_base, field, args, token):
        assert field == "getConfigVersions"
        return 200, json.dumps({"versions": [{"versionName": "default"}]})

    monkeypatch.setattr(h, "call", call)
    monkeypatch.setattr(h, "call_body", call_body)
    results = []
    tokens = {"Admin": "admin-token", "Author": "author-token", "scoped": "scoped"}
    h.run_profile_create_suite(STRICT, tokens, results)
    outcomes = {r["principal"]: r for r in results}

    for arm in ("author(create)", "author(stack-managed-name)"):
        assert outcomes[arm]["outcome"] == "SKIP"
        assert outcomes[arm]["detail"].startswith("skipped: Strict isolation")
    assert "author-token" not in calls
    # The scoped Author is scoped on any stack, so its arms still run.
    assert outcomes["scoped(create name outside the scope)"]["outcome"] == "PASS"
