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


# ===========================================================================
# the harness scopes its users (#3043)
# ===========================================================================
SCOPED_STRICT = {**STRICT, "matrix_scope": list(h.MATRIX_SCOPE)}


@pytest.mark.parametrize(
    "refusal", [RESOLVER, RESOURCE, IN_BAND], ids=lambda r: str(r[0])
)
def test_a_refusal_of_a_scoped_admitted_role_is_judged(monkeypatch, capsys, refusal):
    rows = _drive(
        monkeypatch,
        capsys,
        SCOPED_STRICT,
        "getDocument",
        {"Admin": OK, "Author": refusal},
    )
    assert rows["Author"]["outcome"] in ("FAIL", "ERROR")
    assert rows["Admin"]["outcome"] == "PASS"


def test_a_scoped_object_scoped_refusal_is_judged_as_off(monkeypatch, capsys):
    rows = _drive(
        monkeypatch, capsys, SCOPED_STRICT, "claimReview", {"Annotator": RESOLVER}
    )
    assert rows["Annotator"]["outcome"] == "PASS"


def test_a_served_scoped_role_passes(monkeypatch, capsys):
    rows = _drive(monkeypatch, capsys, SCOPED_STRICT, "getMyProfile", {"NoGroup": OK})
    assert rows["NoGroup"]["outcome"] == "PASS"


class _FakeAws:
    """``aws`` and ``admin-get-user`` for the seeding functions."""

    def __init__(self, fail_on=None):
        self.puts = []
        self.fail_on = fail_on

    def __call__(self, *argv, region=None):
        if argv[:2] == ("cognito-idp", "admin-get-user"):
            email = argv[argv.index("--username") + 1]
            return {"UserAttributes": [{"Name": "sub", "Value": f"sub-{email}"}]}
        assert argv[:2] == ("dynamodb", "put-item"), argv
        item = json.loads(argv[argv.index("--item") + 1])
        if self.fail_on and self.fail_on in json.dumps(item):
            raise RuntimeError("put-item failed")
        self.puts.append(item)
        return {}


def _ctx(**extra):
    return {
        "users_table": "Users",
        "region": "us-west-2",
        "user_pool": "pool",
        **extra,
    }


def _scopes(puts):
    return {
        p["email"]["S"]: [e["S"] for e in p["allowedConfigVersions"]["L"]]
        for p in puts
        if "email" in p and "allowedConfigVersions" in p
    }


def test_every_non_admin_principal_is_scoped_on_a_strict_stack(monkeypatch):
    fake = _FakeAws()
    monkeypatch.setattr(h, "aws", fake)
    # The Annotator's test-set row was written, and carries the scope.
    annotator_row = [{"PK": {"S": "USER#a"}, "SK": {"S": "USER#a"}}]
    ctx = _ctx(unscoped_denied="Strict isolation", _annotator_scope_keys=annotator_row)

    h.seed_matrix_scopes(ctx)

    expected = {
        h.test_email(p)
        for p in (*h.MATRIX_PRINCIPALS, h.USER_B)
        if p not in (h.ADMIN_ROLE, h.ANNOTATOR_ROLE)
    }
    assert set(_scopes(fake.puts)) == expected
    assert set(map(tuple, _scopes(fake.puts).values())) == {tuple(h.MATRIX_SCOPE)}
    assert h.test_email(h.ADMIN_ROLE) not in _scopes(fake.puts)
    assert ctx["matrix_scope"] == h.MATRIX_SCOPE
    # One row and one sub pointer per principal, every key recorded for teardown.
    assert len(ctx["_matrix_scope_keys"]) == len(fake.puts) == 2 * len(expected)
    assert ("_matrix_scope_keys", None) in h._SEEDED_USER_ROWS


def test_an_annotator_with_no_test_set_row_gets_a_scope_row(monkeypatch):
    """With no test-set id in play no Annotator row is written, so the Annotator
    would be left unscoped while its cells are judged."""
    fake = _FakeAws()
    monkeypatch.setattr(h, "aws", fake)
    ctx = _ctx(unscoped_denied="Strict isolation")

    h.seed_matrix_scopes(ctx)

    assert _scopes(fake.puts)[h.test_email(h.ANNOTATOR_ROLE)] == h.MATRIX_SCOPE
    assert ctx["matrix_scope"] == h.MATRIX_SCOPE


def test_the_scope_matches_every_profile_name():
    from idp_common.config_scope import scope_allows

    for name in ("default", "lending-package-sample", "rbac-test-scope-v1", "x.y_z"):
        assert scope_allows(h.MATRIX_SCOPE, name)


def test_nothing_is_seeded_where_an_unscoped_user_is_unrestricted(monkeypatch):
    fake = _FakeAws()
    monkeypatch.setattr(h, "aws", fake)
    ctx = _ctx(unscoped_denied=None)

    h.seed_matrix_scopes(ctx)

    assert fake.puts == []
    assert ctx["matrix_scope"] is None


def test_a_failed_write_leaves_the_users_unscoped_and_its_key_recorded(monkeypatch):
    target = h.test_email(h.USER_B)
    monkeypatch.setattr(h, "aws", _FakeAws(fail_on=target))
    ctx = _ctx(unscoped_denied="Strict isolation")

    with pytest.raises(RuntimeError):
        h.seed_matrix_scopes(ctx)

    assert ctx["matrix_scope"] is None
    assert ctx["_matrix_scope_keys"]


@pytest.mark.parametrize(
    ("reason", "scoped"), [("Strict isolation", True), (None, False)]
)
def test_the_annotator_row_carries_the_scope_only_where_it_is_needed(
    monkeypatch, reason, scoped
):
    fake = _FakeAws()
    monkeypatch.setattr(h, "aws", fake)
    ops = {"getTestSet": {"args": {"testSetId": "ts-1"}}}
    monkeypatch.setattr(h, "test_set_ids_in_play", lambda _ops: ["ts-1"])

    h._seed_annotator_scope(_ctx(unscoped_denied=reason), ops)

    (row,) = fake.puts
    assert ("allowedConfigVersions" in row) is scoped
    assert row["allowedTestSets"]["L"] == [{"S": "ts-1"}]


def test_the_unscoped_author_arms_run_once_the_author_is_scoped(monkeypatch):
    calls = []

    def call(api_base, field, args, token):
        calls.append(token)
        return h.ApiResult(403, "Unauthorized", None, "", message="ROLE: no")

    def call_body(api_base, field, args, token):
        return 200, json.dumps({"versions": [{"versionName": "default"}]})

    monkeypatch.setattr(h, "call", call)
    monkeypatch.setattr(h, "call_body", call_body)
    results = []
    tokens = {"Admin": "admin-token", "Author": "author-token", "scoped": "scoped"}
    h.run_profile_create_suite(SCOPED_STRICT, tokens, results)
    outcomes = {r["principal"]: r for r in results}

    assert "author-token" in calls
    assert outcomes["author(create)"]["outcome"] != "SKIP"
    assert not outcomes["author(create)"]["passed"]
    # The detail names the branch of the create rule the arm exercised.
    assert "pattern-scoped Author" in outcomes["author(create)"]["detail"]


# ===========================================================================
# strict_refusal: the cells that cannot be exercised there
# ===========================================================================
@pytest.mark.parametrize("kind", sorted(h.STRICT_REFUSAL_REASONS))
def test_a_declared_cell_refused_on_a_scoped_strict_stack_is_skipped(
    monkeypatch, capsys, kind
):
    OPS["getDocument"]["strict_refusal"] = kind
    try:
        rows = _drive(
            monkeypatch,
            capsys,
            SCOPED_STRICT,
            "getDocument",
            {"Admin": OK, "Author": RESOLVER},
        )
    finally:
        del OPS["getDocument"]["strict_refusal"]
    assert rows["Author"]["outcome"] == "SKIP"
    assert h.STRICT_REFUSAL_REASONS[kind] in rows["Author"]["detail"]
    assert not rows["Author"]["passed"]
    assert rows["Admin"]["outcome"] == "PASS"


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [(OK, "PASS"), (FLOOR, "FAIL")],
    ids=["served", "floor-refused"],
)
def test_a_declared_cell_that_is_not_a_tenant_refusal_is_judged(
    monkeypatch, capsys, answer, outcome
):
    OPS["getDocument"]["strict_refusal"] = "unrecorded_object"
    try:
        rows = _drive(
            monkeypatch, capsys, SCOPED_STRICT, "getDocument", {"Author": answer}
        )
    finally:
        del OPS["getDocument"]["strict_refusal"]
    assert rows["Author"]["outcome"] == outcome


def test_a_declared_cell_on_an_off_stack_is_judged(monkeypatch, capsys):
    OPS["getDocument"]["strict_refusal"] = "unrecorded_object"
    try:
        rows = _drive(monkeypatch, capsys, OFF, "getDocument", {"Author": RESOLVER})
    finally:
        del OPS["getDocument"]["strict_refusal"]
    assert rows["Author"]["outcome"] in ("FAIL", "ERROR")


def test_an_unknown_strict_refusal_value_stops_the_run(capsys):
    with pytest.raises(SystemExit):
        h._reject_unknown_operation_keys(
            {"getDocument": {"groups": ["Admin"], "strict_refusal": "admin-only"}}
        )
    assert "strict_refusal: admin-only" in capsys.readouterr().err


def _declared():
    import yaml

    ops = yaml.safe_load(h.EXPECTATIONS_PATH.read_text())["operations"]
    return {
        field: cfg
        for field, cfg in ops.items()
        if isinstance(cfg, dict) and cfg.get("strict_refusal")
    }


def test_every_declaration_is_on_an_operation_a_non_admin_may_call():
    declared = _declared()
    assert declared
    for field, cfg in declared.items():
        groups = cfg.get("groups")
        assert groups == "ANY_GROUP" or set(groups) - {h.ADMIN_ROLE}, field


def test_an_admin_only_operation_refuses_non_admins_in_its_code():
    """The refusal is the code's own: the enforcing file applies the tenant rule
    (``unscoped_is_denied``) or refuses any scoped caller (``refuse_if_scoped``)."""
    for field, cfg in _declared().items():
        if cfg["strict_refusal"] != "admin_only":
            continue
        source = (ROOT / cfg["enforced_in"]).read_text(encoding="utf-8")
        assert "unscoped_is_denied" in source or "refuse_if_scoped" in source, field


def test_an_unrecorded_object_cell_names_a_bogus_object():
    for field, cfg in _declared().items():
        if cfg["strict_refusal"] != "unrecorded_object":
            continue
        assert "__" in json.dumps(cfg.get("args") or {}), field


def test_no_declaration_is_on_an_operation_whose_admitted_cells_are_not_called():
    """A skip_allowed operation's admitted cells are never called, so a
    strict_refusal there could never change a verdict and would read as coverage."""
    inert = [f for f, cfg in _declared().items() if cfg.get("skip_allowed")]
    assert inert == []
