#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Live RBAC + auth test for the IDP UI REST API (the /op/<field> dispatcher that
replaced AppSync). This is the DYNAMIC half of `make api-test`; the static half
is scripts/sdlc/scan_api_rbac.py.

WHY THIS EXISTS
---------------
Under AppSync, per-field @aws_cognito_user_pools(cognito_groups:[...]) directives
gated operations *before* the resolver ran. The REST API Gateway uses a Cognito
authorizer that only *authenticates* — so each resolver (and the dispatcher's
ddb_direct module) must re-enforce the group check itself. curl/idp-cli smoke
tests with an admin identity don't exercise this, so role regressions slip
through. This script drives the API as each Cognito group (Admin/Author/Viewer/
Reviewer), a config-version-SCOPED Author, and unauthenticated, and asserts the
authorization outcome for every UI operation.

The expected policy per operation is loaded from scripts/api_rbac_expectations.yaml
(the single source of truth, shared with the static scanner). Do NOT hardcode
expectations here — edit the YAML.

WHAT IT CHECKS
--------------
  * unauthenticated            -> 401 for a protected op
  * a DISALLOWED role          -> 403 (errorType "Unauthorized")
  * an ALLOWED role            -> NOT denied (a 400 from intentionally-bogus
                                 mutation args is fine — proves auth passed)
  * IAM-only backend ops       -> 403 for every Cognito role
  * config-version scope       -> a scoped Author is denied an out-of-scope
                                 version (in-band Unauthorized) and Admin is not;
                                 the discovery operations refuse it (403)
  * token negatives            -> tampered / wrong-issuer / no-token -> 401

SAFETY
------
* Read ops use harmless args. Mutation ops use nonexistent ids so an *allowed*
  caller fails benign validation instead of mutating real data — with ONE
  exception, stated here because it is the kind of thing a blanket assurance
  hides: createUser[Admin] is authorized with valid arguments, so it really
  creates a Cognito user. It targets test_email(CREATED), which is deleted
  before the matrix runs and again in teardown, so the cell asserts "an allowed
  role creates" on every run rather than "created" once and "already exists"
  thereafter. That create sends the user a Cognito invitation email, so with
  IDP_RBAC_REAL_CREATE=0 (every CI run but the nightly primary) the cell instead
  sends an address the resolver rejects before any write: the dispatcher's
  authorization is still exercised, and the allowed role reads 400 BadRequest.
* Ops flagged skip_allowed in the YAML (live-agent / KB / chat starts) are
  exercised ONLY for their denied cells; the allowed-role call is skipped.
* Test users (test-rbac-<role>@example.invalid) are created in setup with a
  random per-run password and removed in teardown. The script temporarily adds
  ALLOW_ADMIN_USER_PASSWORD_AUTH to the UI app client and ALWAYS reverts the
  client to its prior auth flows — even with --no-teardown, which only keeps
  the test users. Both UsersTable items the scoped user needs — the USER# row
  and its SUB#<sub> pointer — are deleted in teardown, and --teardown-only
  re-derives their keys from the table when it has no record of them.
* Nothing here is destructive to real stack data.

USAGE
-----
  AWS_PROFILE=default python3 scripts/test_api_rbac.py --stack-name IDP1 --region us-west-2
  ... --report-dir api-test-results   # write auditable report.json/.md/meta.json
  ... --setup-only | --no-teardown | --teardown-only

Requires: awscli v2 on PATH; credentials with Cognito admin + CloudFormation read
+ DynamoDB read/write on the UsersTable, AgentTable and NotificationsTable (the
deploy account creds are enough).
"""

import argparse
import base64
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import NamedTuple, Optional

# Stack resolution and Cognito token helpers are shared with the ZAP DAST probe
# (scripts/sdlc/codebuild_deployment.py) via scripts/rbac_common.py so the two
# can't drift on the stack shape or auth-flow capture/restore logic.
sys.path.insert(0, str(Path(__file__).resolve().parent))
# Mandatory security-focused test cases (IDOR, token lifecycle, deleted-resource,
# input validation, TLS) layered on top of the RBAC matrix below.
import api_security_cases as sec  # noqa: E402
from rbac_common import (  # noqa: E402
    AWS_BIN,
    aws,
    cognito_groups_for_user,
    create_cognito_user,
    delete_cognito_user,
    enable_admin_auth,
    get_id_token,
    global_sign_out,
    resolve_stack,
    restore_auth_flows,
    template_group_names,
)

# Injected by the offline tests (scripts/sdlc/tests/test_api_security_cases.py).
_sleep = time.sleep
_monotonic = time.monotonic

#: Every Cognito group `template.yaml` creates, which is the population the matrix
#: has to report over: it reports a verdict per (operation, role) cell, so a role
#: the deployment has and this list does not is a row of the policy that nothing
#: drives while the report reads complete.
#:
#: `Annotator` was the missing one, and it is the role whose access is scoped PER
#: OBJECT (`allowedTestSets` — the only such role), so the seven test-set
#: operations that admit it had no live cell at all. See `_seed_annotator_scope`
#: for why driving it needs a scope seeded first. Issue #1065.
#: Read from template.yaml (Admin first), so a new role joins the live matrix
#: without editing a list here.
ROLES = template_group_names()
#: A caller holding NO Cognito group. Not a role and deliberately not in `ROLES`:
#: no `AWS::Cognito::UserPoolGroup` has this name, which is the whole point — every
#: group-restricted policy must refuse it, `ANY_GROUP` must refuse it (that is what
#: the sentinel exists to say), `IAM_ONLY` must refuse it, and the 8 `ANY`
#: operations must admit it, since they consult authentication only.
#:
#: It is a principal the deployment really produces rather than a synthetic one:
#: with `AllowedSignUpEmailDomain` set the user pool permits self-service sign-up,
#: so anyone at that domain can register and hold a valid token with an empty
#: `cognito:groups` claim, and a half-finished onboarding leaves the same account
#: behind. `classify()` needs no new branch for it — a name no group list contains
#: takes the "disallowed role" arm, where the assertion is "refused", which is the
#: polarity this harness is already built around.
NO_GROUP = "NoGroup"
#: Every principal the group matrix drives, in report order. The role users plus the
#: groupless one; the unauthenticated cell is driven separately inside the matrix.
MATRIX_PRINCIPALS = [*ROLES, NO_GROUP]
#: Named because this role needs setup no other role needs — a seeded
#: `allowedTestSets` row — so the seeding and the matrix must agree on the spelling.
ANNOTATOR_ROLE = "Annotator"
assert ANNOTATOR_ROLE in ROLES, "the Annotator row is seeded but never driven"
# A second, independent user for indirect-object-reference (IDOR) tests: proves
# User B cannot reach User A's data. Created as an Author (a normal, non-admin
# authenticated user).
USER_B = "UserB"
SCOPED = "ScopedAuthor"  # an Author with a restrictive allowedConfigVersions
#: The scoped Reviewer of `run_scoped_reviewer_suite`. Its address has capitals ON
#: PURPOSE, and its user row has no `SUB#` pointer: the scope lookup's email index
#: matches the stored address exactly, so this is the user a lowercased lookup
#: would read as unrestricted. A reserved-domain test address, not a real one.
SCOPED_REVIEWER_EMAIL = "Test-Rbac-ScopedReviewer@example.invalid"
SCOPED_REVIEWER = "ScopedReviewer"
#: The account createUser[Admin] actually creates. It is a REAL mutation with a
#: persistent side effect, so it is torn down with the rest — see the note in
#: apply_dynamic_args for why a fixed address that is always removed is what
#: keeps that cell asserting one property instead of two.
CREATED = "CreateUserTarget"
#: Set to 0 (CI does this on every run but the nightly primary) for the
#: validation-only createUser call; unset or 1 for the real create. The real create
#: sends a Cognito invitation email, and the CI account's daily quota for those is
#: about a dozen (see integration_test_deployment.rbac_real_create_requested).
REAL_CREATE_ENV = "IDP_RBAC_REAL_CREATE"
#: An address createUser's own format check rejects (no "@"), so the call stops in
#: the resolver before any write. It is not a user anyone can hold.
VALIDATION_ONLY_CREATE_EMAIL = "rbac-createuser-validation-only"


def real_create_requested(environ=None):
    """False only when REAL_CREATE_ENV says so; a run by hand keeps the real create."""
    env = os.environ if environ is None else environ
    value = str(env.get(REAL_CREATE_ENV, "1")).strip().lower()
    return value not in ("0", "false", "no", "off")


# Random per-run password (one test user is an Admin — a static password in a
# public repo would be a standing credential if teardown is ever skipped/killed).
# The "Aa1!" prefix guarantees the Cognito policy classes regardless of what
# token_urlsafe happens to produce.
TEST_PW = "Aa1!" + secrets.token_urlsafe(24)
# .invalid TLD (RFC 2606) can never be a real address.
SCOPE_VERSION = "rbac-test-scope-v1"  # a version the scoped user is limited to
OUT_OF_SCOPE_VERSION = "default"  # exists, but outside the scoped user's set

#: Discovery operations the scope suite drives with the scoped Author against
#: OUT_OF_SCOPE_VERSION. Each must refuse (403) before doing any work.
SCOPED_DISCOVERY_CELLS = (
    (
        "startMultiDocDiscovery",
        {"configVersion": OUT_OF_SCOPE_VERSION, "zipFileName": "rbac-scope-probe.zip"},
    ),
    (
        "uploadMultiDocDiscoveryZip",
        {
            "fileName": "rbac-scope-probe.zip",
            "fileSize": 1,
            "configVersion": OUT_OF_SCOPE_VERSION,
        },
    ),
    (
        "uploadDiscoveryDocument",
        # No bucket: the scope check runs before the bucket is read, and a bucket
        # outside the allow-list would be refused by THAT check in either build,
        # which would make the cell pass for the wrong reason.
        {
            "fileName": "rbac-scope-probe.pdf",
            "contentType": "application/pdf",
            "version": OUT_OF_SCOPE_VERSION,
            "skipJobCreation": True,
        },
    ),
)

ANY = "ANY"
IAM = "IAM_ONLY"
# Resolved to the stack's group names by _resolve_any_group before the matrix
# runs, so nothing downstream has to handle a third sentinel.
ANY_GROUP = "ANY_GROUP"
EXPECTATIONS_PATH = Path(__file__).resolve().parent / "api_rbac_expectations.yaml"


def test_email(role):
    return f"test-rbac-{role.lower()}@example.invalid"


# ----------------------------------------------------------------------------
# Expectations loading
# ----------------------------------------------------------------------------
def load_expectations():
    try:
        import yaml
    except ImportError:
        print("ERROR: PyYAML required (pip install pyyaml).", file=sys.stderr)
        sys.exit(2)
    with EXPECTATIONS_PATH.open() as fh:
        spec = yaml.safe_load(fh)
    ops = spec["operations"]
    _reject_unknown_operation_keys(ops)
    _resolve_any_group(ops)
    _check_object_scoped_roles(ops)
    return ops, (spec.get("known_gaps") or {})


def _check_object_scoped_roles(ops):
    """``object_scoped_roles:`` must name a principal the operation ADMITS.

    The key inverts a cell's assertion from "the group floor let this caller
    through" to "the group floor let this caller through and a per-object control
    then refused the object" (see :func:`classify_object_scoped`). Both readings
    require the field-level policy to admit the role. Named on a role the policy
    *excludes*, the cell would assert that the group floor is NOT what refuses a
    caller the group floor exists to refuse — the exact inversion of the property,
    scored as a pass. Fatal before the first request, since no response can tell
    the two apart afterwards.
    """
    bad = []
    for field, cfg in ops.items():
        declared = cfg.get("object_scoped_roles") or []
        if not declared:
            continue
        if not isinstance(declared, list):
            bad.append(f"{field}: object_scoped_roles must be a list, got {declared!r}")
            continue
        groups = cfg.get("groups")
        for role in declared:
            if role not in MATRIX_PRINCIPALS:
                bad.append(
                    f"{field}: object_scoped_roles names '{role}', which is not a "
                    f"principal the matrix drives ({MATRIX_PRINCIPALS})"
                )
            elif not isinstance(groups, list) or role not in groups:
                bad.append(
                    f"{field}: object_scoped_roles names '{role}', but the "
                    f"operation's policy is {groups!r}, which does not admit it — "
                    "the cell would assert the opposite of the group floor's job"
                )
    if not bad:
        return
    for line in bad:
        print(f"ERROR: {line}", file=sys.stderr)
    sys.exit(2)


#: Every key an operation entry may declare. The scanner already enforces this for
#: the `function_url_endpoints:` section, with the reason spelled out there: each key
#: is read by name, so a misspelling makes the setting VANISH rather than misfire,
#: and `residual_gapp:` for `residual_gap:` was measured leaving that scan at zero
#: failures while quietly dropping a gap from the register.
#:
#: The `operations:` section had no such check, and it carries keys that invert a
#: cell's expected polarity — `object_scoped_roles` and `skip_allowed` both do — so a
#: typo there turns an assertion into a different assertion with nothing printed.
#: Fatal rather than a warning: this runs before any request, and continuing would
#: report verdicts the file did not ask for.
OPERATION_ENTRY_KEYS = frozenset(
    {
        "alias_of",
        "args",
        "conditional",
        # Read by scan_api_rbac.py (S10), like testset_checked below.
        "document_scope_checked",
        "enforced_in",
        "groups",
        "kind",
        "known_gap",
        "note",
        "object_scoped_roles",
        "ownership",
        # Read by scan_api_rbac.py rather than here (documented intentional drift
        # between the code's group set and the schema directive's). No operation
        # declares it today, which is exactly why it has to be listed: a key only
        # the other consumer reads is the one this check would otherwise reject.
        "schema_groups",
        "scope_checked",
        "scope_enforced_in",
        "scope_filtered",
        "skip_allowed",
        # Why a cell cannot be exercised where an unscoped non-admin is refused
        # every profile (STRICT_REFUSAL_REASONS).
        "strict_refusal",
        # Read by scan_api_rbac.py (S10): a document key governed by the test-set
        # scope rather than the profile scope.
        "testset_checked",
    }
)


def _reject_unknown_operation_keys(ops):
    """Fail before the first request if an operation declares a key nothing reads."""
    bad = {
        field: sorted(set(cfg) - OPERATION_ENTRY_KEYS)
        for field, cfg in ops.items()
        if isinstance(cfg, dict) and set(cfg) - OPERATION_ENTRY_KEYS
    }
    # A value is read by name too: one the harness has no reason for would end the
    # run with a KeyError halfway through the matrix.
    for field, cfg in ops.items():
        value = cfg.get("strict_refusal") if isinstance(cfg, dict) else None
        if value is not None and value not in STRICT_REFUSAL_REASONS:
            bad.setdefault(field, []).append(f"strict_refusal: {value}")
    if not bad:
        return
    for field, keys in sorted(bad.items()):
        print(
            f"ERROR: {field} declares unknown key(s) {keys} in "
            f"{EXPECTATIONS_PATH.name} — a key read by name is silently ignored "
            f"when it is misspelled (known: {sorted(OPERATION_ENTRY_KEYS)})",
            file=sys.stderr,
        )
    sys.exit(2)


def _resolve_any_group(ops):
    """Expand ``groups: ANY_GROUP`` into the group names the stack creates.

    Done here, once, so the rest of the harness only ever sees a plain group
    list or one of the two sentinels it already understands. Leaving the string
    in place would be actively wrong rather than merely unhandled: the matrix
    builds ``set(groups)`` for a non-sentinel policy, and ``set("ANY_GROUP")``
    is a set of nine CHARACTERS, which no role matches — every role would be
    expected to be denied, and every role being correctly allowed would be
    reported as a failure.

    The vocabulary is read by ``generate_api_rbac_manifest.cognito_group_names``,
    the same function the generator resolves the manifest with and the same one
    ``scan_api_rbac.app_group_names`` delegates to — so the harness asserts the
    group set the dispatcher actually enforces, and there is no fourth regex of
    this fact to drift. An unresolvable sentinel is fatal: running the matrix
    against a policy we could not read would report passes that mean nothing.
    """
    if not any(o.get("groups") == ANY_GROUP for o in ops.values()):
        return
    repo = EXPECTATIONS_PATH.resolve().parent.parent
    template = repo / "template.yaml"
    # Loaded by path, not imported: this script is run directly, so `scripts/sdlc`
    # is not on sys.path.
    spec = importlib.util.spec_from_file_location(
        "_gen_api_rbac_manifest_for_harness",
        repo / "scripts" / "sdlc" / "generate_api_rbac_manifest.py",
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        print(
            f"ERROR: could not load the manifest generator from {repo}", file=sys.stderr
        )
        sys.exit(2)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    names = sorted(gen.cognito_group_names(template.read_text()))
    if not names:
        print(
            f"ERROR: no AWS::Cognito::UserPoolGroup found in {template}, so "
            f"'{ANY_GROUP}' cannot be resolved.",
            file=sys.stderr,
        )
        sys.exit(2)
    for o in ops.values():
        if o.get("groups") == ANY_GROUP:
            o["groups"] = names
    print(f"  {ANY_GROUP} resolves to {names}")


def setup_users(ctx, ops=None):
    for role in ROLES:
        create_cognito_user(ctx, test_email(role), role, TEST_PW)
    # A caller in NO group. `group=None` is what skips the add-to-group call; the
    # membership is read back below, because "created" and "in no group" are two
    # separate Cognito API calls and this principal's entire value is the second.
    create_cognito_user(ctx, test_email(NO_GROUP), None, TEST_PW)
    # Scoped user: an Author in Cognito, restricted via UsersTable.
    create_cognito_user(ctx, test_email(SCOPED), "Author", TEST_PW)
    # Second independent user (Author) for IDOR tests — a distinct Cognito sub so
    # "User B cannot reach User A's data" is a real cross-identity check.
    create_cognito_user(ctx, test_email(USER_B), "Author", TEST_PW)
    _verify_group_memberships(ctx)
    _seed_scoped_user(ctx)
    _seed_annotator_scope(ctx, ops)
    seed_matrix_scopes(ctx)
    enable_admin_auth(ctx)
    print(
        f"Created test users: {', '.join(test_email(r) for r in ROLES)}, "
        f"{test_email(NO_GROUP)} (no group), "
        f"{test_email(SCOPED)} (scoped to [{SCOPE_VERSION}])"
    )


def _verify_group_memberships(ctx):
    """Read every matrix principal's group membership back out of the pool.

    The matrix reports a verdict per (operation, role) cell and names the role in
    every row, so the one assumption it cannot afford is that a user is in the group
    its name says. ``admin-add-user-to-group`` is a separate call from
    ``admin-create-user`` and this harness tolerates a pre-existing user, so a
    leftover account from an interrupted run — or a groupless user that quietly
    acquired a group — would have the whole row reported under the wrong role.

    The groupless principal is the one that matters most, and it fails in the
    direction that is otherwise invisible: a ``NoGroup`` user holding, say,
    ``Viewer`` is refused by nothing it should be refused by, every
    ``ANY_GROUP`` cell reads as correctly admitted, and the run is green while
    asserting the opposite of what it claims.

    Fatal, not a warning. Continuing would publish a matrix whose row labels are
    wrong, which is worse than not running.
    """
    wrong = []
    for role in ROLES:
        held = cognito_groups_for_user(ctx, test_email(role))
        if held != [role]:
            wrong.append(f"{role} user holds {held or 'no group'}, expected ['{role}']")
    held = cognito_groups_for_user(ctx, test_email(NO_GROUP))
    if held:
        wrong.append(f"{NO_GROUP} user holds {held}, expected no group at all")
    if wrong:
        print("ERROR: test-user group membership is not what the matrix assumes:")
        for line in wrong:
            print(f"  {line}")
        raise RuntimeError(
            "test-user group membership does not match the matrix's row labels"
        )
    print(f"  group membership verified for {', '.join(MATRIX_PRINCIPALS)}")


def test_set_ids_in_play(ops):
    """Every ``testSetId`` the matrix will send, from the expectations file.

    Derived rather than written down, so the Annotator's seeded scope is exactly the
    set of ids the requests name. Writing the ids here instead would leave the scope
    and the arguments free to drift: change an operation's ``testSetId`` in the YAML
    and the seeded Annotator stops being scoped to the set it addresses, which turns
    seven cells from "the group floor admitted this caller" into "a per-object
    control refused the object" with no diff anywhere near the seeding.

    Reads nested ``input:`` maps too, because four of these operations take their id
    inside one.
    """
    found = set()

    def _walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "testSetId" and isinstance(value, str) and value:
                    found.add(value)
                else:
                    _walk(value)
        elif isinstance(node, list):
            for value in node:
                _walk(value)

    for cfg in (ops or {}).values():
        _walk((cfg or {}).get("args"))
    return sorted(found)


def _seed_annotator_scope(ctx, ops):
    """Give the Annotator an ``allowedTestSets`` covering the ids the matrix sends.

    ``assert_can_access_test_set`` requires an **explicit** scope for an Annotator —
    an Annotator with none is denied everything rather than granted everything — so
    an unseeded Annotator is refused by a PER-OBJECT control on all seven test-set
    operations it is admitted to. Those cells exist to assert that the group floor
    admits the role; a per-object refusal means they measured something else, which
    `classify()` correctly scores as a cell that did not run (#1308).

    The remedy #1308 prescribes is to give the operation an argument the per-object
    control admits, so the group floor is what answers. Here the argument is fixed
    (a test-set id that does not exist, shared with every other role's cell) and the
    scope is the movable half, so this seeds the scope instead: the Annotator is
    assigned exactly the ids the requests name. The sets still do not exist, so each
    operation then answers its own 404 — the same conclusive not-found Admin and
    Author get, and the same cell semantics as every other role.

    This does NOT make the per-object control untested: `allowedTestSets` enforcement
    is asserted directly in `lib/idp_common_pkg/tests/unit/test_testset_scope.py`, and
    the three review operations keep driving it live through `object_scoped_roles`,
    where the refusal is the expected answer.

    ⚠️ The row carries no ``allowedConfigVersions``. Adding one would scope this
    caller on a second, unrelated axis and turn its `getConfigVersion` cell into a
    config-scope assertion; absence means "unrestricted" there, which is what every
    ordinary user has. The exception is a stack that refuses an unscoped non-admin
    every profile (``ctx["unscoped_denied"]``), where absence means "refused": there
    the row carries :data:`MATRIX_SCOPE`, as every other matrix user's does
    (:func:`seed_matrix_scopes`).
    """
    if not ctx.get("users_table"):
        print("WARN: UsersTable not found — Annotator test-set scope not seeded.")
        return
    ids = test_set_ids_in_play(ops)
    if not ids:
        print("WARN: no testSetId in the expectations file — nothing to scope to.")
        return
    uid = f"rbac-test-annotator-{uuid.uuid4()}"
    email = test_email(ANNOTATOR_ROLE)
    item = {
        "PK": {"S": f"USER#{uid}"},
        "SK": {"S": f"USER#{uid}"},
        "userId": {"S": uid},
        "email": {"S": email},
        "persona": {"S": ANNOTATOR_ROLE},
        "status": {"S": "active"},
        # The Cognito account exists already (created with SUPPRESS); this marker
        # stops the UsersTable stream (src/lambda/user_sync) creating it again.
        "source": {"S": "cognito"},
        "allowedTestSets": {"L": [{"S": i} for i in ids]},
    }
    if ctx.get("unscoped_denied"):
        item["allowedConfigVersions"] = {"L": [{"S": e} for e in MATRIX_SCOPE]}
    sub = _cognito_sub(ctx, email)
    if sub:
        # Recorded so the row matches what user_management writes. No SUB# pointer
        # is written: `get_allowed_test_sets` resolves through EmailIndex only, and a
        # pointer carries no `allowedTestSets`, so an emailless pointer would be
        # litter and an email-bearing one could be returned in the row's place.
        item["cognitoSub"] = {"S": sub}
    # Key recorded BEFORE the write, so a put that fails halfway still leaves
    # teardown something to delete. This is a live stack's own table.
    ctx["_annotator_scope_keys"] = [
        {"PK": {"S": f"USER#{uid}"}, "SK": {"S": f"USER#{uid}"}}
    ]
    aws(
        "dynamodb",
        "put-item",
        "--table-name",
        ctx["users_table"],
        "--item",
        json.dumps(item),
        region=ctx["region"],
    )
    print(f"  Annotator row USER#{uid} scoped to {ids}")


#: The configuration scope the harness gives its users on a stack that refuses an
#: unscoped non-admin every profile (Strict isolation, or tenants granted from
#: outside). One pattern that matches every profile name, so each user reaches
#: every profile, as an unscoped user does where isolation is off, while the scope
#: check reads them as scoped. The cells then reach the control they test instead
#: of being refused by the scope check first (#3043).
#:
#: ⚠️ The rows carry no expiry (the UsersTable has no TTL), so a run killed before
#: its teardown leaves users scoped to every profile on that stack, with a
#: password nobody knows (it is random per run). ``--teardown-only`` removes them:
#: it sweeps every address the harness owns, with their ``SUB#`` pointers.
MATRIX_SCOPE = ["*"]


def matrix_scope_principals():
    """The principals :func:`seed_matrix_scopes` gives :data:`MATRIX_SCOPE`.

    Every principal the harness signs in except the Admin, whom no tenant rule
    restricts (and whom ``upload_resolver`` holds to a scope row it finds), the
    scoped Author and the scoped Reviewer, whose own rows are the scopes under
    test, and the Annotator, whose test-set row carries it
    (:func:`_seed_annotator_scope`). The review-queue IDOR users are scoped when
    that suite seeds them.
    """
    return [
        p for p in (*MATRIX_PRINCIPALS, USER_B) if p not in (ADMIN_ROLE, ANNOTATOR_ROLE)
    ]


def seed_matrix_scopes(ctx):
    """Give the harness's users :data:`MATRIX_SCOPE` on a stack that needs one.

    Does nothing where an unscoped non-admin is unrestricted. Otherwise each
    principal of :func:`matrix_scope_principals` gets a UsersTable row the way
    ``user_management`` writes one, with a ``SUB#`` pointer as
    :func:`_seed_scoped_user` writes it, and ``ctx["matrix_scope"]`` is set once
    every row is written. The Annotator is scoped on its test-set row
    (:func:`_seed_annotator_scope`, which runs first); when that row was not written
    (no test-set id in play) it gets a row of its own here. Teardown removes the
    rows (``_SEEDED_USER_ROWS``, and the sweep by address).

    A write that fails raises, which ends the run before the first request
    (teardown still runs), so no cell is judged with a user left unscoped. With no
    UsersTable the users stay unscoped and ``ctx["matrix_scope"]`` is unset, so
    the cells the scope check refuses are reported as skipped rather than judged.
    """
    ctx["matrix_scope"] = None
    if not ctx.get("unscoped_denied"):
        return
    if not ctx.get("users_table"):
        print("WARN: UsersTable not found - the matrix users are left unscoped.")
        return
    principals = matrix_scope_principals()
    if not ctx.get("_annotator_scope_keys"):
        principals.append(ANNOTATOR_ROLE)
    for principal in principals:
        persona = principal if principal in ROLES else "Author"
        _seed_scope_row(ctx, test_email(principal), persona)
    ctx["matrix_scope"] = list(MATRIX_SCOPE)
    annotator = "" if ANNOTATOR_ROLE in principals else ", and the Annotator"
    print(
        f"  {ctx['unscoped_denied']}: matrix users scoped to {MATRIX_SCOPE} "
        f"({', '.join(principals)}{annotator})"
    )


def _seed_scope_row(ctx, email, persona):
    """One user's UsersTable row carrying :data:`MATRIX_SCOPE`, and its pointer.

    Every key is recorded in ``ctx["_matrix_scope_keys"]`` before it is written.
    """
    uid = f"rbac-test-scope-{uuid.uuid4()}"
    sub = _cognito_sub(ctx, email)
    row_key = {"PK": {"S": f"USER#{uid}"}, "SK": {"S": f"USER#{uid}"}}
    item = {
        **row_key,
        "userId": {"S": uid},
        "email": {"S": email},
        "persona": {"S": persona},
        "status": {"S": "active"},
        # The Cognito account exists already; this marker stops the UsersTable
        # stream (src/lambda/user_sync) creating it again.
        "source": {"S": "cognito"},
        "allowedConfigVersions": {"L": [{"S": e} for e in MATRIX_SCOPE]},
    }
    items = [item]
    keys = ctx.setdefault("_matrix_scope_keys", [])
    keys.append(row_key)
    if sub:
        item["cognitoSub"] = {"S": sub}
        pointer_key = {"PK": {"S": f"SUB#{sub}"}, "SK": {"S": f"SUB#{sub}"}}
        items.append({**pointer_key, "userId": {"S": uid}, "cognitoSub": {"S": sub}})
        keys.append(pointer_key)
    for entry in items:
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            ctx["users_table"],
            "--item",
            json.dumps(entry),
            region=ctx["region"],
        )


def _cognito_sub(ctx, email):
    """The immutable Cognito ``sub`` of a user we just created, or "".

    ``create_cognito_user`` discards ``admin-create-user``'s response (it tolerates
    a pre-existing user, whose response would carry nothing), so the sub is read
    back with ``admin-get-user`` — the authoritative value either way.

    Returns "" rather than raising on any failure. The sub is used only to seed an
    *additional* route to the same row; without it the seeding degrades to the
    email-only shape, which is what every deployment predating pointers has, and
    the scope suite still runs.
    """
    try:
        resp = aws(
            "cognito-idp",
            "admin-get-user",
            "--user-pool-id",
            ctx["user_pool"],
            "--username",
            email,
            region=ctx["region"],
        )
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: could not read the Cognito sub for {email}: {exc}")
        return ""
    for attr in (resp or {}).get("UserAttributes") or []:
        if attr.get("Name") == "sub":
            return str(attr.get("Value") or "").strip()
    return ""


def _seed_scoped_user(ctx):
    """Seed the scoped user's UsersTable row the way user_management writes one.

    Two items, because a verified caller reaches their row through one of two
    disjoint key spaces on this table (see idp_common.config_scope):

      * the row itself at PK/SK = ``USER#<userId>``, found by the ``email`` claim
        through the EmailIndex GSI;
      * a pointer at PK/SK = ``SUB#<sub>`` carrying that ``userId``, found by the
        immutable Cognito ``sub``.

    The **pointer is tried first**, and the Cognito user created above has a real
    sub, so seeding only the row would have every live scope check fall through to
    the compatibility leg and leave the leg that actually runs untested.

    ⚠️ The pointer must carry no ``email`` attribute: a GSI indexes only items
    holding its hash key, so an emailless pointer is absent from EmailIndex and
    cannot be returned by the ``Limit=1`` email query in place of the row. A pointer
    holds no ``allowedConfigVersions``, so that substitution would lift the scope.
    """
    if not ctx.get("users_table"):
        print("WARN: UsersTable not found — scope suite will be skipped.")
        return
    uid = f"rbac-test-{uuid.uuid4()}"
    email = test_email(SCOPED)
    sub = _cognito_sub(ctx, email)
    item = {
        "PK": {"S": f"USER#{uid}"},
        "SK": {"S": f"USER#{uid}"},
        "userId": {"S": uid},
        "email": {"S": email},
        "persona": {"S": "Author"},
        "status": {"S": "active"},
        # The Cognito account exists already (created with SUPPRESS); this marker
        # stops the UsersTable stream (src/lambda/user_sync) creating it again.
        "source": {"S": "cognito"},
        "allowedConfigVersions": {"L": [{"S": SCOPE_VERSION}]},
    }
    if sub:
        item["cognitoSub"] = {"S": sub}
    keys = [{"PK": {"S": f"USER#{uid}"}, "SK": {"S": f"USER#{uid}"}}]
    items = [item]
    if sub:
        items.append(
            {
                "PK": {"S": f"SUB#{sub}"},
                "SK": {"S": f"SUB#{sub}"},
                "userId": {"S": uid},
                "cognitoSub": {"S": sub},
            }
        )
        keys.append({"PK": {"S": f"SUB#{sub}"}, "SK": {"S": f"SUB#{sub}"}})
    # Every key is recorded BEFORE the write, so a put that fails halfway still
    # leaves teardown something to delete. This is the live stack's own table in a
    # shared account; an item left behind is a real defect, not untidiness.
    ctx["_scoped_user_keys"] = keys
    for entry in items:
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            ctx["users_table"],
            "--item",
            json.dumps(entry),
            region=ctx["region"],
        )
    print(
        f"  scoped row USER#{uid}"
        + (f" + pointer SUB#{sub}" if sub else " (no Cognito sub — email leg only)")
    )


def _recover_seeded_user_keys(ctx, email, *, with_pointer):
    """Re-derive a seeded user's item keys from the table itself.

    ``--teardown-only`` (and a rerun after a killed process) gets a fresh ctx, so
    nothing recorded what the seeding wrote. The row is still findable by the one
    thing that does not change between runs — the seeded user's email — and it
    records the ``userId`` and the ``cognitoSub`` the keys are built from.

    ``with_pointer`` says whether this seeding also wrote a ``SUB#`` pointer. The
    scoped user's does and the Annotator's does not, and asking for a pointer that
    was never written would report a delete that removed nothing.

    Best effort: returns [] on any failure, since this runs in a teardown path.
    """
    try:
        resp = aws(
            "dynamodb",
            "query",
            "--table-name",
            ctx["users_table"],
            "--index-name",
            "EmailIndex",
            "--key-condition-expression",
            "email = :e",
            "--expression-attribute-values",
            json.dumps({":e": {"S": email}}),
            region=ctx["region"],
        )
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: could not look up the seeded row for {email} to delete it: {exc}")
        return []
    keys = []
    for row in (resp or {}).get("Items") or []:
        uid = (row.get("userId") or {}).get("S")
        if uid:
            keys.append({"PK": {"S": f"USER#{uid}"}, "SK": {"S": f"USER#{uid}"}})
        sub = (row.get("cognitoSub") or {}).get("S")
        if sub and with_pointer:
            keys.append({"PK": {"S": f"SUB#{sub}"}, "SK": {"S": f"SUB#{sub}"}})
    return keys


#: Every seeded UsersTable row this harness writes, and the ctx key it is recorded
#: under. Teardown reads these first, because a recorded key works even when
#: EmailIndex cannot be read; the sweep below is what catches everything else.
_SEEDED_USER_ROWS = (
    ("_matrix_scope_keys", None),
    ("_scoped_user_keys", SCOPED),
    ("_annotator_scope_keys", ANNOTATOR_ROLE),
    ("_scoped_reviewer_keys", SCOPED_REVIEWER),
)

#: Every address this harness owns. Teardown has to remove a UsersTable row for
#: ALL of them, not only for the two it seeds, because **the matrix itself writes
#: rows for the rest**: ``listUsers[Admin]`` runs ``sync_cognito_users_to_dynamodb``,
#: which creates a row for every Cognito user then in the pool, and
#: ``createUser[Admin]`` writes one directly. Deleting the Cognito user does not
#: remove the row.
#:
#: Measured on a live stack rather than reasoned about: a run left rows for
#: `admin`, `author`, `viewer`, `reviewer`, `userb`, `createusertarget` and the new
#: groupless principal behind, four of them dated nearly a month earlier — so this
#: has been accumulating one set per run in a shared account. The sweep is by
#: ADDRESS rather than by a `test-rbac-` prefix scan, so it can only ever reach
#: rows for principals named here.
_OWNED_ADDRESS_ROLES = (*MATRIX_PRINCIPALS, SCOPED, USER_B, CREATED)
#: Addresses this harness owns that are not `test_email(role)`: the scoped
#: Reviewer's keeps its capitals, which `test_email` would lowercase.
_HARNESS_LITERAL_ADDRESSES = (SCOPED_REVIEWER_EMAIL,)


def teardown_users(ctx):
    # Every principal the matrix drives — including the groupless one, whose whole
    # value is that it holds no group, and which is therefore the account a shared
    # pool least wants left behind — plus the three the suites create.
    for role in _OWNED_ADDRESS_ROLES:
        delete_cognito_user(ctx, test_email(role))
    for address in _HARNESS_LITERAL_ADDRESSES:
        delete_cognito_user(ctx, address)
    if not ctx.get("users_table"):
        print("Deleted test users (no UsersTable resolved, so no rows swept).")
        return
    # Keys are collected before any delete, and de-duplicated, so the printed count
    # is the number of distinct items aimed at rather than the number of calls.
    keys = []
    for ctx_key, _role in _SEEDED_USER_ROWS:
        keys += ctx.get(ctx_key) or []
    # The review-queue IDOR users have a row only on a stack where the harness
    # scopes its users (seed_matrix_scopes); swept here too, so a run killed
    # before its own cleanup leaves none.
    for role in (*_OWNED_ADDRESS_ROLES, *REVIEW_IDOR_USERS):
        # `with_pointer=True` for every address: a swept row records a `cognitoSub`
        # only if something wrote one, and deleting a key that does not exist is a
        # DynamoDB no-op. Asking for it conditionally would mean knowing which
        # writer produced each row, which teardown cannot know.
        keys += _recover_seeded_user_keys(ctx, test_email(role), with_pointer=True)
    for address in _HARNESS_LITERAL_ADDRESSES:
        keys += _recover_seeded_user_keys(ctx, address, with_pointer=True)
    unique = []
    for key in keys:
        if key not in unique:
            unique.append(key)
    for key in unique:
        subprocess.run(
            [
                AWS_BIN,
                "dynamodb",
                "delete-item",
                "--table-name",
                ctx["users_table"],
                "--key",
                json.dumps(key),
                "--region",
                ctx["region"],
            ],
            capture_output=True,
            text=True,
        )
    print(f"Deleted test users and {len(unique)} UsersTable item(s).")


def get_token(ctx, role):
    return get_id_token(ctx, test_email(role), TEST_PW)


# ----------------------------------------------------------------------------
# HTTP call
# ----------------------------------------------------------------------------
# Marker put in the errorType slot when the response carried no readable body.
# The whole point of this harness is to establish what the API DID; a response we
# could not read establishes nothing, and has to be distinguishable from one that
# said "denied". It travels in `errorType` rather than as a fifth tuple element
# because ~25 call sites unpack the 4-tuple, and `_denied()` already answers False
# for it — so every deny-expected cell fails closed on it without further change.
UNREADABLE_BODY = "__unreadable_body__"

# Nothing here should take anywhere near this long; the dispatcher gives a resolver
# 20s and API Gateway abandons the integration at 29s. Without an explicit timeout
# urlopen inherits the default socket timeout, which is None — so a hung endpoint
# hangs the harness forever instead of being reported.
REQUEST_TIMEOUT_SECONDS = 45

# ----------------------------------------------------------------------------
# WHICH CONTROL REFUSED
# ----------------------------------------------------------------------------
# Every authorization refusal this API makes arrives as 403 with `errorType:
# "Unauthorized"`, and two controls that answer OPPOSITE questions produce it:
#
#   the field-level GROUP FLOOR   "this caller's groups do not admit this operation"
#   a per-object RESOURCE control "this caller's groups were fine and the object
#                                  they named was refused"
#
# For this harness those are opposite verdicts about the control under test. The
# matrix asserts the first and cannot avoid provoking the second, because it drives
# every operation with deliberately bogus arguments — so a bucket outside the
# deployment's allow-list, a chat session nobody owns and a document selection that
# does not exist all answered 403 and read as "DENIED but allowed", i.e. as the
# group check failing for a role the manifest permits. Eight cells of one run.
# Issue #1308.
#
# The dispatcher now says which one, in `errors[0].authzControl`. These names are
# ITS vocabulary, not this file's: `test_api_rbac_verdicts.py` reads them out of
# `http_api_dispatcher/index.py` and fails if the two drift, so a renamed value
# cannot leave this harness silently reading `None` for every refusal.
CONTROL_FIELD = "authzControl"
#: The group floor refused (authz.enforce: undeclared field, IAM-only, or group
#: mismatch). A decision about the FIELD and the caller's GROUPS.
CONTROL_GROUP_FLOOR = "api-group-floor"
#: A resolver refused the OBJECT named, having admitted the caller's groups.
CONTROL_RESOURCE = "resource"
#: A resolver refused without saying which control did it.
CONTROL_RESOLVER = "resolver"
#: An invocation asserted its own identity and was refused.
CONTROL_UNVERIFIED_IDENTITY = "unverified-identity"

# Why `None` is not folded into `CONTROL_RESOLVER`, even though both end up at the
# strict verdict: `None` means "this deployment did not tell me", which is the
# answer from any stack deployed before the label existed, and from the in-band
# `{success:false,error:{type:"Unauthorized"}}` 200 the configuration and sync
# resolvers use (the dispatcher passes that body through and never sees a refusal).
# A reader of the report has to be able to tell "the harness could not attribute
# this" from "the server said it could not attribute it"; collapsing them would
# make a stack with no labels at all look like one whose resolvers are all
# unattributed, and the first of those is the case where the whole distinction
# below is inert and has to be read as such.
CONTROL_UNLABELLED = None


def refusal_is_resource_level(control):
    """Is this refusal positively attributed to a per-object control?

    The polarity is the load-bearing part and it is **fail-closed**: only an
    explicit ``"resource"`` label answers True. An unattributed resolver refusal, a
    missing label, an unrecognised value and a group-floor refusal all answer
    False, so every one of them keeps the strict verdict.

    Defaulting the other way would be the suppression this exists to avoid: a
    genuine group-check regression inside a resolver would then read as a known
    coverage gap, and the harness would report a real authorization failure as an
    expected one. A forgotten label costs a visible failure instead, which is the
    direction a security gate should fail in.
    """
    return control == CONTROL_RESOURCE


class ApiResult(tuple):
    """``(http_status, errorType, in_band_error_type, request_id)`` — plus which
    control refused, and the refusal message, as ATTRIBUTES.

    A 4-tuple with two attributes rather than a 6-tuple, because sixteen call sites
    across this file and ``api_security_cases.py`` unpack exactly four values and
    ``st, et, ib, rid = call(...)`` has to keep working. It is the same trade
    ``UNREADABLE_BODY`` makes by travelling in the ``errorType`` slot, and it is
    recorded here for the same reason: the alternative is a sixth element that
    lands in the wrong variable at one of those sites.

    ``authz_control`` is the dispatcher's ``errors[0].authzControl`` or ``None``;
    ``message`` is ``errors[0].message``, which the report prints so a refusal can
    be read without a CloudWatch query.

    ``body`` is the WHOLE response text, and it is here because a check that reads
    only ``message`` answers a narrower question than it looks like: a refusal that
    carried a presigned URL in a top-level field, or in a second ``errors`` entry,
    satisfies every status assertion and hands over the object. Carrying the raw
    text means the leak check and the verdict are made against the SAME response —
    a second call for the body would leave the two about different ones.
    """

    def __new__(
        cls,
        status,
        error_type,
        in_band,
        request_id,
        control=None,
        message="",
        body="",
    ):
        self = tuple.__new__(cls, (status, error_type, in_band, request_id))
        self.authz_control = control
        self.message = message
        self.body = body
        return self


def call(api_base, field, args, token):
    """POST /op/<field>; return an :class:`ApiResult`, which unpacks as
    ``(http_status, errorType, in_band_error_type, request_id)`` and also carries
    ``.authz_control`` and ``.message``. in_band_error_type captures the
    {success:false,error:{type}} payload that scope denials use (HTTP 200 body).

    ``.authz_control`` is what makes a group refusal and a per-object refusal
    distinguishable — see :data:`CONTROL_FIELD`. Before it, both arrived as
    ``403/Unauthorized`` and this function discarded the only field that differed.

    Two sentinel values mark a call that established nothing, so that
    :func:`inconclusive` can tell them apart from a refusal:

    * ``status == 0`` — the request never completed (timeout, connection reset,
      DNS, TLS). Reported rather than raised, so one unreachable operation does not
      abort the matrix.
    * ``errorType == UNREADABLE_BODY`` — the response had no body, or a body that is
      not JSON. Without the marker, an unparseable body leaves ``errorType`` and the
      in-band type both ``None``, which reads identically to a clean success.
    """
    body = json.dumps({"arguments": args}).encode()
    req = urllib.request.Request(
        f"{api_base}/op/{field}",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    if token:
        req.add_header("Authorization", token)
    request_id = ""
    try:
        with urllib.request.urlopen(  # nosec B310 - RBAC harness posting to the stack's own API base URL
            req, timeout=REQUEST_TIMEOUT_SECONDS
        ) as r:
            status, raw = r.status, r.read()
            request_id = r.headers.get("x-amzn-RequestId", "") or r.headers.get(
                "apigw-requestid", ""
            )
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
        request_id = e.headers.get("x-amzn-RequestId", "") if e.headers else ""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        # Reported, not raised: one unreachable operation must not abort the whole
        # matrix, and it must not be mistaken for a refusal either.
        return ApiResult(0, None, None, f"<request error: {e}>")

    text = (raw or b"").decode("utf-8", "replace")
    if not (raw or b"").strip():
        return ApiResult(status, UNREADABLE_BODY, None, request_id, body=text)

    et = None
    in_band = None
    control = CONTROL_UNLABELLED
    message = ""
    try:
        p = json.loads(raw)
    except (ValueError, TypeError):
        return ApiResult(status, UNREADABLE_BODY, None, request_id, body=text)
    if isinstance(p, dict):
        errors = p.get("errors")
        if isinstance(errors, list) and errors:
            # `errors` is not always the dispatcher's GraphQL-shaped envelope. A
            # resolver may return 200 with its own per-item failure list of plain
            # STRINGS — abortWorkflow does, one entry per object key it could not
            # abort. Reading `.get` off that raises AttributeError and takes the
            # whole run down with no report, which is what happened when this
            # access moved out from under a bare `except Exception`. Narrowing
            # that handler was right; the element type has to be checked here.
            first = errors[0]
            if isinstance(first, dict):
                et = first.get("errorType")
                # Read as a plain value, with no validation against the vocabulary:
                # an unrecognised label must reach the verdict functions so they can
                # apply the strict reading to it, and must reach the report so a
                # reader sees what the server actually said. Rejecting it here
                # would turn a value this harness does not know into `None`, which
                # is the "this deployment cannot tell me" answer and a different
                # claim entirely.
                control = first.get(CONTROL_FIELD)
                raw_message = first.get("message")
                message = raw_message if isinstance(raw_message, str) else ""
        err = p.get("error")
        if isinstance(err, dict):
            in_band = err.get("type")
    return ApiResult(
        status, et, in_band, request_id, control=control, message=message, body=text
    )


def call_body(api_base, field, args, token):
    """Like call(), but returns (status, response_body_text). Used by the
    security suites (IDOR / deleted-resource) that must assert on RESPONSE
    CONTENT — e.g. 'User A's marker must NOT appear in User B's response' —
    because a status code alone can't distinguish non-disclosure from disclosure
    (the API returns 200 for many not-found/denied cases)."""
    body = json.dumps({"arguments": args}).encode()
    req = urllib.request.Request(
        f"{api_base}/op/{field}",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    if token:
        req.add_header("Authorization", token)
    try:
        with urllib.request.urlopen(req) as r:  # nosec B310 - RBAC harness posting to the stack's own API base URL
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, f"<request error: {e}>"


def seed_agent_job(ctx, job_id, marker):
    """Seed an agent job OWNED BY the Admin test user directly in the AgentTable,
    for the IDOR suite. The getAgentJobStatus resolver keys by
    PK='agent#<caller-identity>', SK=jobId, where caller-identity is the token's
    username (email for admin-created users). We write the row under the Admin
    user's email so ONLY the Admin token can read it back — a foreign caller's
    identity-derived PK cannot.

    Returns the owner user id (email) on success, or None if the agent table is
    absent / the write fails (-> suite SKIPs).
    """
    table = _agent_table_name(ctx)
    if not table:
        return None
    owner = test_email("Admin")
    item = {
        "PK": {"S": f"agent#{owner}"},
        "SK": {"S": job_id},
        "jobId": {"S": job_id},
        "userId": {"S": owner},
        "status": {"S": "COMPLETED"},
        # The marker lives in a field the resolver returns, so a leak is visible.
        "result": {"S": marker},
    }
    try:
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            table,
            "--item",
            json.dumps(item),
            region=ctx["region"],
        )
    except Exception as e:  # noqa: BLE001
        print(f"  (seed_agent_job failed: {e})")
        return None
    ctx.setdefault("_seeded_agent_jobs", []).append((owner, job_id))
    return owner


def _agent_table_name(ctx):
    """Resolve the AgentTable physical name from the stack (cached on ctx)."""
    if "_agent_table" in ctx:
        return ctx["_agent_table"]
    try:
        name = aws(
            "cloudformation",
            "list-stack-resources",
            "--stack-name",
            ctx["stack"],
            "--query",
            "StackResourceSummaries[?LogicalResourceId=='AgentTable']"
            ".PhysicalResourceId",
            "--output",
            "text",
            region=ctx["region"],
        )
    except Exception:
        name = ""
    ctx["_agent_table"] = name or ""
    return ctx["_agent_table"]


def cleanup_seeded_agent_jobs(ctx):
    """Delete any agent-job rows seeded by the IDOR suite (best-effort)."""
    table = ctx.get("_agent_table")
    for owner, job_id in ctx.get("_seeded_agent_jobs", []):
        if not table:
            continue
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                table,
                "--key",
                json.dumps({"PK": {"S": f"agent#{owner}"}, "SK": {"S": job_id}}),
                region=ctx["region"],
            )
        except Exception:  # noqa: BLE001
            pass


def _stack_resource(ctx, logical):
    """Physical id of a resource in the parent stack, or "" (cached on ctx)."""
    cache = ctx.setdefault("_stack_resources", {})
    if logical not in cache:
        try:
            cache[logical] = aws(
                "cloudformation",
                "list-stack-resources",
                "--stack-name",
                ctx["stack"],
                "--query",
                f"StackResourceSummaries[?LogicalResourceId=='{logical}']"
                ".PhysicalResourceId",
                "--output",
                "text",
                region=ctx["region"],
            )
        except Exception:  # noqa: BLE001
            cache[logical] = ""
    return cache[logical] or ""


def _jwt_claims(token):
    """The payload of one of this harness's own tokens. Not verified: it is ours."""
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def seed_chat_session(ctx, session_id, marker, owner_token):
    """Seed a chat session OWNED BY the Admin test user, for the chat IDOR suite.

    Writes what a first message from the owner writes: the owner row
    (ChatSessionOwnersTable, ownerSub = the owner's Cognito sub), the owner's
    session-list row (ChatSessionsTable, keyed by email as identity.username is)
    and one message carrying ``marker`` (ChatMessagesTable, PK = session id).
    Returns True, or None when the stack predates the owner table (-> SKIP).
    """
    owners = _stack_resource(ctx, "ChatSessionOwnersTable")
    sessions = _stack_resource(ctx, "ChatSessionsTable")
    messages = _stack_resource(ctx, "ChatMessagesTable")
    if not (owners and sessions and messages):
        return None
    claims = _jwt_claims(owner_token)
    owner_email = claims.get("email") or test_email("Admin")
    ctx["chat_idor_owner_email"] = owner_email
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime())
    expires = str(int(time.time()) + 86400)
    items = [
        (
            owners,
            {
                "sessionId": {"S": session_id},
                "ownerSub": {"S": claims["sub"]},
                "ExpiresAfter": {"N": expires},
            },
        ),
        (
            sessions,
            {
                "userId": {"S": owner_email},
                "sessionId": {"S": session_id},
                "title": {"S": "rbac chat idor probe"},
                "messageCount": {"N": "1"},
                "ExpiresAfter": {"N": expires},
            },
        ),
        (
            messages,
            {
                "PK": {"S": session_id},
                "SK": {"S": ts},
                "role": {"S": "user"},
                "content": {"S": marker},
                "timestamp": {"S": ts},
                "isProcessing": {"BOOL": False},
                "ExpiresAfter": {"N": expires},
            },
        ),
    ]
    try:
        for table, item in items:
            aws(
                "dynamodb",
                "put-item",
                "--table-name",
                table,
                "--item",
                json.dumps(item),
                region=ctx["region"],
            )
    except Exception as e:  # noqa: BLE001
        print(f"  (seed_chat_session failed: {e})")
        cleanup_chat_session(ctx, session_id)
        return None
    return True


def cleanup_chat_session(ctx, session_id):
    """Remove everything the chat IDOR suite seeded or caused (best-effort)."""
    owners = _stack_resource(ctx, "ChatSessionOwnersTable")
    sessions = _stack_resource(ctx, "ChatSessionsTable")
    messages = _stack_resource(ctx, "ChatMessagesTable")

    def _delete(table, key):
        if not table:
            return
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                table,
                "--key",
                json.dumps(key),
                region=ctx["region"],
            )
        except Exception:  # noqa: BLE001
            pass

    _delete(owners, {"sessionId": {"S": session_id}})
    for user in ("Admin", USER_B):
        _delete(
            sessions,
            {"userId": {"S": test_email(user)}, "sessionId": {"S": session_id}},
        )
    if not messages:
        return
    try:
        listed = aws(
            "dynamodb",
            "query",
            "--table-name",
            messages,
            "--key-condition-expression",
            "PK = :s",
            "--expression-attribute-values",
            json.dumps({":s": {"S": session_id}}),
            "--projection-expression",
            "PK, SK",
            "--output",
            "json",
            region=ctx["region"],
        )
        for item in json.loads(listed or "{}").get("Items", []):
            _delete(messages, {"PK": item["PK"], "SK": item["SK"]})
    except Exception:  # noqa: BLE001
        pass


def stream_post(ctx, path, body, id_token, signer_token):
    """POST to the chat Function URL as a signed-in browser would.

    Signs with SigV4 using Identity Pool credentials obtained for
    ``signer_token`` (so the request passes the Function URL's IAM check) and
    sends ``id_token`` in the ``x-idp-id-token`` header, or no such header when it
    is None. Returns ``(status, body)``, or None when the stack has no streaming
    endpoint (GovCloud, or tenant isolation with the stream URL withheld).
    """
    import boto3
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    if "_stream_url" not in ctx:
        function = _stack_resource(ctx, "ChatStreamProcessorFunction")
        url = ""
        if function:
            try:
                url = aws(
                    "lambda",
                    "get-function-url-config",
                    "--function-name",
                    function,
                    "--query",
                    "FunctionUrl",
                    "--output",
                    "text",
                    region=ctx["region"],
                )
            except Exception:  # noqa: BLE001
                url = ""
        ctx["_stream_url"] = (url or "").rstrip("/")
    if not ctx["_stream_url"]:
        return None
    identity_pool = _stack_resource(ctx, "IdentityPool")
    if not identity_pool:
        return None
    provider = f"cognito-idp.{ctx['region']}.amazonaws.com/{ctx['user_pool']}"
    cognito = boto3.client("cognito-identity", region_name=ctx["region"])
    logins = {provider: signer_token}
    identity_id = cognito.get_id(IdentityPoolId=identity_pool, Logins=logins)[
        "IdentityId"
    ]
    creds = cognito.get_credentials_for_identity(IdentityId=identity_id, Logins=logins)[
        "Credentials"
    ]
    payload = json.dumps(body).encode()
    headers = {"content-type": "application/json"}
    if id_token:
        headers["x-idp-id-token"] = id_token
    request = AWSRequest(
        method="POST", url=f"{ctx['_stream_url']}{path}", data=payload, headers=headers
    )
    SigV4Auth(
        Credentials(creds["AccessKeyId"], creds["SecretKey"], creds["SessionToken"]),
        "lambda",
        ctx["region"],
    ).add_auth(request)
    req = urllib.request.Request(
        request.url, data=payload, method="POST", headers=dict(request.headers)
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310 - the stack's own chat Function URL
            return r.status, r.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(65536).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, f"<request error: {e}>"


def _notifications_table_name(ctx):
    """The parent stack's ``NotificationsTableName`` output (cached on ctx).

    Empty when the stack predates the Inbox, which makes the Inbox IDOR suite
    SKIP rather than pass.
    """
    if "_notifications_table" in ctx:
        return ctx["_notifications_table"]
    name = aws(
        "cloudformation",
        "describe-stacks",
        "--stack-name",
        ctx["stack"],
        "--query",
        "Stacks[0].Outputs[?OutputKey=='NotificationsTableName'].OutputValue",
        "--output",
        "text",
        region=ctx["region"],
    )
    name = (name or "").strip()
    ctx["_notifications_table"] = "" if name in ("", "None") else name
    return ctx["_notifications_table"]


def seed_inbox_message(ctx, notification_id, marker):
    """Seed an unread Inbox message OWNED BY the Admin test user, for the Inbox
    IDOR suite. The item uses the layout ``idp_common.notifications`` writes:
    ``PK=USER#<lowercased email>``, ``SK=N#<id>``, ``UnreadPK=PK`` while unread,
    and a one-day ``ExpiresAfter``. The marker is the title, a field the API
    returns, so a leak is visible.

    Returns the owner's recipient key, or None when the stack has no
    ``NotificationsTableName`` output (-> suite SKIPs). A failed write raises,
    which the suite records as an ERROR: the table exists, so the check should
    have run.
    """
    table = _notifications_table_name(ctx)
    if not table:
        return None
    keys = sec.notification_keys()
    owner = keys.normalize_recipient_key(test_email("Admin"))
    pk = keys.partition_key(owner)
    item = {
        "PK": {"S": pk},
        "SK": {"S": keys.message_sk(notification_id)},
        "UnreadPK": {"S": pk},
        "Type": {"S": "rbac.idor-probe"},
        "Title": {"S": marker},
        "Body": {"S": ""},
        "Severity": {"S": "info"},
        "Source": {"S": "rbac-harness"},
        "CreatedAt": {"S": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())},
        "ExpiresAfter": {"N": str(int(time.time()) + 86400)},
    }
    aws(
        "dynamodb",
        "put-item",
        "--table-name",
        table,
        "--item",
        json.dumps(item),
        region=ctx["region"],
    )
    ctx.setdefault("_seeded_inbox_messages", []).append((pk, notification_id))
    return owner


def _review_queue_table_name(ctx):
    """The parent stack's ``HITLTableName`` output (cached on ctx).

    Empty when the stack has no review queues (an older or headless stack),
    which makes the review-queue IDOR suite SKIP rather than pass.
    """
    if "_review_table" in ctx:
        return ctx["_review_table"]
    name = aws(
        "cloudformation",
        "describe-stacks",
        "--stack-name",
        ctx["stack"],
        "--query",
        "Stacks[0].Outputs[?OutputKey=='HITLTableName'].OutputValue",
        "--output",
        "text",
        region=ctx["region"],
    )
    name = (name or "").strip()
    ctx["_review_table"] = "" if name in ("", "None") else name
    return ctx["_review_table"]


REVIEW_IDOR_USERS = ("ReviewIdorA", "ReviewIdorB", "ReviewIdorC")

# A warm review-queues resolver caches queue definitions for 30 s per container
# (QueueDefStore ttl=30.0), so the seed waits past that before the matrix asserts
# on user B's membership, polling B's getReviewItem with a bounded deadline.
REVIEW_SEED_MIN_WAIT_S = 35.0
REVIEW_SEED_DEADLINE_S = 90.0
REVIEW_SEED_POLL_S = 5.0


def _tracking_table_name(ctx):
    """Physical name of the stack's TrackingTable (cached on ctx)."""
    if "_tracking_table" not in ctx:
        name = aws(
            "cloudformation",
            "describe-stack-resource",
            "--stack-name",
            ctx["stack"],
            "--logical-resource-id",
            "TrackingTable",
            "--query",
            "StackResourceDetail.PhysicalResourceId",
            "--output",
            "text",
            region=ctx["region"],
        )
        ctx["_tracking_table"] = (name or "").strip()
    return ctx["_tracking_table"]


def seed_review_item(ctx):
    """Seed the review-queue IDOR fixture (see run_review_queue_idor_suite).

    Creates Annotators A and B, members by the Eligible Annotators of a temporary
    review queue definition, and C, who is not a member; a temporary profile; a
    tracking row; and a queue item in that queue CLAIMED by A under a 30-minute
    lease. Returns the fixture dict, or None when the stack has no HITLTableName
    output. A seed that fails partway removes what it wrote and re-raises.
    """
    table = _review_queue_table_name(ctx)
    if not table:
        return None
    try:
        return _seed_review_item(ctx, table)
    except Exception:
        cleanup_review_item(ctx)
        raise


def _seed_review_item(ctx, table):
    keys = sec.review_queue_keys()
    emails = {u: test_email(u) for u in REVIEW_IDOR_USERS}
    for user in REVIEW_IDOR_USERS:
        create_cognito_user(ctx, emails[user], "Annotator", TEST_PW)
    ctx["_review_idor_users"] = list(emails.values())
    # On a stack that refuses an unscoped non-admin every profile, the Annotators
    # need a scope to reach the item at all; teardown removes the rows.
    scoped = bool(ctx.get("unscoped_denied") and ctx.get("users_table"))
    if scoped:
        for user in REVIEW_IDOR_USERS:
            _seed_scope_row(ctx, emails[user], "Annotator")

    qid = f"rbac-idor-{secrets.token_hex(4)}"
    ctx["_review_idor_queue"] = qid
    qdef = {
        **{k: {"S": v} for k, v in keys.qdef_key(qid).items()},
        "QueueId": {"S": qid},
        "Name": {"S": "RBAC IDOR (temporary)"},
        "EligibleAnnotators": {
            "L": [
                {"S": emails["ReviewIdorA"].lower()},
                {"S": emails["ReviewIdorB"].lower()},
            ]
        },
        "Enabled": {"BOOL": False},
        "ExpiresAfter": {"N": str(int(time.time()) + 86400)},
    }
    aws(
        "dynamodb",
        "put-item",
        "--table-name",
        table,
        "--item",
        json.dumps(qdef),
        region=ctx["region"],
    )
    t0 = _monotonic()

    profile = f"rbac-review-idor-{secrets.token_hex(4)}"
    ctx["_review_idor_profile"] = profile
    import tempfile

    import yaml

    from idp_sdk import IDPClient

    # The profile only scopes the seeded item; membership is the queue definition's.
    config = {"hitl": {"enabled": True}}
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.safe_dump(config, f)
        path = f.name
    client = IDPClient(stack_name=ctx["stack"], region=ctx["region"])
    upload = client.config.upload(path, config_profile=profile, validate=False)
    if not upload.success:
        raise RuntimeError(f"profile upload failed: {upload.error}")

    object_key = f"rbac-review-idor/{secrets.token_hex(6)}.pdf"
    now_ms = int(time.time() * 1000)
    cycle_id = f"{now_ms:013d}{secrets.token_hex(4)}"
    owner = emails["ReviewIdorA"].lower()
    h16 = __import__("hashlib").sha256(object_key.encode()).hexdigest()[:16]
    lease = now_ms + 30 * 60_000
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    item = {
        "PK": {"S": f"DOC#{object_key}"},
        "SK": {"S": "ITEM"},
        "DocKey": {"S": object_key},
        "CycleId": {"S": cycle_id},
        "Profile": {"S": profile},
        "Queue": {"S": qid},
        "State": {"S": "CLAIMED"},
        "Version": {"N": "1"},
        "Priority": {"N": "50"},
        "EnqueuedAt": {"S": iso},
        "EnqueuedAtMs": {"N": str(now_ms)},
        "Sections": {"L": [{"S": "1"}]},
        "OwnerKey": {"S": owner},
        "OwnerEmail": {"S": owner},
        "ClaimedAt": {"S": iso},
        "ClaimedAtMs": {"N": str(now_ms)},
        "LeaseExpiresAtMs": {"N": str(lease)},
        "LeaseMinutes": {"N": "30"},
        "QueuePK": {"S": keys.queue_partition(qid)},
        "QueueSK": {"S": f"{now_ms:013d}#{h16}"},
        "OwnerPK": {"S": f"R#{owner}"},
        "OwnerSK": {"S": f"{now_ms:013d}#{h16}"},
        "ExpiresAfter": {"N": str(int(time.time()) + 86400)},
    }
    ctx["_review_idor_key"] = object_key
    aws(
        "dynamodb",
        "put-item",
        "--table-name",
        table,
        "--item",
        json.dumps(item),
        region=ctx["region"],
    )
    tracking = _tracking_table_name(ctx)
    if tracking:
        row = {
            "PK": {"S": f"doc#{object_key}"},
            "SK": {"S": "none"},
            "ObjectKey": {"S": object_key},
            "ObjectStatus": {"S": "HITL_IN_PROGRESS"},
            "HITLStatus": {"S": "in_review"},
            "ConfigVersion": {"S": profile},
            "ExpiresAfter": {"N": str(int(time.time()) + 86400)},
        }
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            tracking,
            "--item",
            json.dumps(row),
            region=ctx["region"],
        )
    tokens = {
        "A": get_id_token(ctx, emails["ReviewIdorA"], TEST_PW),
        "B": get_id_token(ctx, emails["ReviewIdorB"], TEST_PW),
        "C": get_id_token(ctx, emails["ReviewIdorC"], TEST_PW),
    }
    _wait_for_queue_definition(ctx, object_key, tokens["B"], t0)
    return {
        "tokens": tokens,
        "object_key": object_key,
        "cycle_id": cycle_id,
        "queue_id": qid,
        "scoped": scoped,
    }


def _wait_for_queue_definition(ctx, object_key, token_b, t0):
    """Wait until every warm resolver container can see the new queue definition.

    Polls B's getReviewItem until it answers 200 and REVIEW_SEED_MIN_WAIT_S has
    passed since the put (the cache TTL bounds every container, not just the one
    that answered). On the deadline it returns anyway, so the matrix records the
    real result rather than the seed hiding it.
    """
    while True:
        status, _ = call_body(
            ctx["api_base"], "getReviewItem", {"objectKey": object_key}, token_b
        )
        elapsed = _monotonic() - t0
        if status == 200 and elapsed >= REVIEW_SEED_MIN_WAIT_S:
            return
        if elapsed >= REVIEW_SEED_DEADLINE_S:
            print(
                "  (review seed: the queue-definition cache did not refresh within "
                f"{REVIEW_SEED_DEADLINE_S:.0f}s; B's getReviewItem last answered {status})"
            )
            return
        _sleep(REVIEW_SEED_POLL_S)


def cleanup_review_item(ctx, seeded=None):
    """Remove the review-queue IDOR fixture (best-effort, idempotent).

    Order: the item, the tracking row, the queue definition, the profile, the
    users. The queue definition is deleted directly, never with deleteReviewQueue,
    which would move the item to Default.
    """
    table = ctx.get("_review_table")
    key = ctx.get("_review_idor_key")
    if table and key:
        for sk in ("ITEM",):
            try:
                aws(
                    "dynamodb",
                    "delete-item",
                    "--table-name",
                    table,
                    "--key",
                    json.dumps({"PK": {"S": f"DOC#{key}"}, "SK": {"S": sk}}),
                    region=ctx["region"],
                )
            except Exception as e:  # noqa: BLE001
                print(f"  (review item cleanup error: {e})")
    tracking = _tracking_table_name(ctx) if key else ""
    if tracking and key:
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                tracking,
                "--key",
                json.dumps({"PK": {"S": f"doc#{key}"}, "SK": {"S": "none"}}),
                region=ctx["region"],
            )
        except Exception as e:  # noqa: BLE001
            print(f"  (tracking row cleanup error: {e})")
    qid = ctx.get("_review_idor_queue")
    if table and qid:
        qkey = {k: {"S": v} for k, v in sec.review_queue_keys().qdef_key(qid).items()}
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                table,
                "--key",
                json.dumps(qkey),
                region=ctx["region"],
            )
        except Exception as e:  # noqa: BLE001
            print(f"  (review queue definition cleanup error: {e})")
    profile = ctx.get("_review_idor_profile")
    if profile:
        try:
            from idp_sdk import IDPClient

            IDPClient(stack_name=ctx["stack"], region=ctx["region"]).config.delete(
                config_profile=profile
            )
        except Exception as e:  # noqa: BLE001
            print(f"  (review profile cleanup error: {e})")
    for email in ctx.get("_review_idor_users", []):
        try:
            delete_cognito_user(ctx, email)
        except Exception as e:  # noqa: BLE001
            print(f"  (review user cleanup error: {e})")


#: The scoped Reviewer's items, in enqueue order: in scope (IN) or not (OUT).
SCOPED_REVIEWER_ITEM_ORDER = ("IN", "OUT", "OUT", "IN", "OUT")


def seed_scoped_reviewer(ctx):
    """Seed the fixture of `run_scoped_reviewer_suite`.

    A Cognito Reviewer with the mixed-case `SCOPED_REVIEWER_EMAIL`; a users row
    storing that address with `allowedConfigVersions` of one profile and **no**
    `cognitoSub` and no `SUB#` pointer; two profiles (one in the scope, one
    outside it); a disabled queue definition of priority 100; and five OPEN items
    of both profiles in it, one second apart, with tracking rows. Returns the
    fixture, or None when the stack has no HITL table or users table. A seed that
    fails partway removes what it wrote and re-raises.
    """
    table = _review_queue_table_name(ctx)
    if not table or not ctx.get("users_table"):
        return None
    try:
        return _seed_scoped_reviewer(ctx, table)
    except Exception:
        cleanup_scoped_reviewer(ctx)
        raise


def _seed_scoped_reviewer(ctx, table):
    import tempfile

    import yaml

    from idp_sdk import IDPClient

    keys = sec.review_queue_keys()
    region = ctx["region"]
    create_cognito_user(ctx, SCOPED_REVIEWER_EMAIL, "Reviewer", TEST_PW)
    ctx["_scoped_reviewer_user"] = SCOPED_REVIEWER_EMAIL

    suffix = secrets.token_hex(4)
    in_profile, out_profile = f"rbac-scope-in-{suffix}", f"rbac-scope-out-{suffix}"
    uid = f"rbac-test-{uuid.uuid4()}"
    row_key = {"PK": {"S": f"USER#{uid}"}, "SK": {"S": f"USER#{uid}"}}
    # Recorded BEFORE the write, so a put that fails halfway still leaves teardown
    # something to delete.
    ctx["_scoped_reviewer_keys"] = [row_key]
    row = {
        **row_key,
        "userId": {"S": uid},
        "email": {"S": SCOPED_REVIEWER_EMAIL},
        "persona": {"S": "Reviewer"},
        "status": {"S": "active"},
        # The Cognito account exists already (created with SUPPRESS); this marker
        # stops the UsersTable stream (src/lambda/user_sync) creating it again.
        "source": {"S": "cognito"},
        "allowedConfigVersions": {"L": [{"S": in_profile}]},
    }
    aws(
        "dynamodb",
        "put-item",
        "--table-name",
        ctx["users_table"],
        "--item",
        json.dumps(row),
        region=region,
    )

    ctx["_scoped_reviewer_profiles"] = [in_profile, out_profile]
    client = IDPClient(stack_name=ctx["stack"], region=region)
    for profile in (in_profile, out_profile):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            yaml.safe_dump({"hitl": {"enabled": True}}, f)
            path = f.name
        upload = client.config.upload(path, config_profile=profile, validate=False)
        if not upload.success:
            raise RuntimeError(f"profile upload failed: {upload.error}")

    qid = f"rbac-scope-{suffix}"
    ctx["_scoped_reviewer_queue"] = qid
    expires = str(int(time.time()) + 86400)
    qdef = {
        **{k: {"S": v} for k, v in keys.qdef_key(qid).items()},
        "QueueId": {"S": qid},
        "Name": {"S": "RBAC scoped reviewer (temporary)"},
        "Priority": {"N": "100"},
        "EligibleAnnotators": {"L": []},
        "Enabled": {"BOOL": False},
        "ExpiresAfter": {"N": expires},
    }
    aws(
        "dynamodb",
        "put-item",
        "--table-name",
        table,
        "--item",
        json.dumps(qdef),
        region=region,
    )
    t0 = _monotonic()

    tracking = _tracking_table_name(ctx)
    base_ms = int(time.time() * 1000)
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    in_keys, out_keys = [], []
    ctx["_scoped_reviewer_items"] = []
    for n, kind in enumerate(SCOPED_REVIEWER_ITEM_ORDER):
        object_key = f"rbac-scope/{kind.lower()}-{n}-{secrets.token_hex(6)}.pdf"
        profile = in_profile if kind == "IN" else out_profile
        (in_keys if kind == "IN" else out_keys).append(object_key)
        ms = base_ms + n * 1000
        ctx["_scoped_reviewer_items"].append(object_key)
        item = {
            "PK": {"S": keys.doc_pk(object_key)},
            "SK": {"S": keys.ITEM_SK},
            "DocKey": {"S": object_key},
            "CycleId": {"S": f"{ms:013d}{secrets.token_hex(4)}"},
            "Profile": {"S": profile},
            "Queue": {"S": qid},
            "State": {"S": "OPEN"},
            "Version": {"N": "1"},
            "Priority": {"N": "100"},
            "EnqueuedAt": {"S": iso},
            "EnqueuedAtMs": {"N": str(ms)},
            "Sections": {"L": [{"S": "1"}]},
            "QueuePK": {"S": keys.queue_partition(qid)},
            "QueueSK": {"S": keys.queue_sk(ms, object_key)},
            "OpenPK": {"S": keys.queue_partition(qid)},
            "ExpiresAfter": {"N": expires},
        }
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            table,
            "--item",
            json.dumps(item),
            region=region,
        )
        if tracking:
            tracking_row = {
                "PK": {"S": f"doc#{object_key}"},
                "SK": {"S": "none"},
                "ObjectKey": {"S": object_key},
                "ObjectStatus": {"S": "HITL_IN_PROGRESS"},
                "HITLStatus": {"S": "in_review"},
                "ConfigVersion": {"S": profile},
                "ExpiresAfter": {"N": expires},
            }
            aws(
                "dynamodb",
                "put-item",
                "--table-name",
                tracking,
                "--item",
                json.dumps(tracking_row),
                region=region,
            )

    token = get_id_token(ctx, SCOPED_REVIEWER_EMAIL, TEST_PW)
    _wait_for_queue_definition(ctx, in_keys[0], token, t0)
    return {
        "token": token,
        "email": SCOPED_REVIEWER_EMAIL,
        "queue_id": qid,
        "in_profile": in_profile,
        "out_profile": out_profile,
        "in_keys": in_keys,
        "out_keys": out_keys,
    }


def scoped_reviewer_pointer_exists(ctx, sub):
    """Whether a `SUB#<sub>` pointer exists on the users table (a GetItem)."""
    resp = aws(
        "dynamodb",
        "get-item",
        "--table-name",
        ctx["users_table"],
        "--key",
        json.dumps({"PK": {"S": f"SUB#{sub}"}, "SK": {"S": f"SUB#{sub}"}}),
        region=ctx["region"],
    )
    return bool((resp or {}).get("Item"))


def cleanup_scoped_reviewer(ctx, seeded=None):
    """Remove the scoped-reviewer fixture (best-effort, idempotent).

    The items, the tracking rows, the queue definition, the profiles, the users row
    and any `SUB#` pointer something wrote for it, and the Cognito user.
    """
    region = ctx["region"]
    table = ctx.get("_review_table")
    tracking = _tracking_table_name(ctx) if ctx.get("_scoped_reviewer_items") else ""
    keys = sec.review_queue_keys()

    def delete(table_name, key, what):
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                table_name,
                "--key",
                json.dumps(key),
                region=region,
            )
        except Exception as e:  # noqa: BLE001
            print(f"  ({what} cleanup error: {e})")

    for object_key in ctx.get("_scoped_reviewer_items") or []:
        if table:
            delete(
                table,
                {"PK": {"S": keys.doc_pk(object_key)}, "SK": {"S": keys.ITEM_SK}},
                "scoped reviewer item",
            )
        if tracking:
            delete(
                tracking,
                {"PK": {"S": f"doc#{object_key}"}, "SK": {"S": "none"}},
                "scoped reviewer tracking row",
            )
    qid = ctx.get("_scoped_reviewer_queue")
    if table and qid:
        delete(
            table,
            {k: {"S": v} for k, v in keys.qdef_key(qid).items()},
            "scoped reviewer queue definition",
        )
    profiles = ctx.get("_scoped_reviewer_profiles") or []
    if profiles:
        try:
            from idp_sdk import IDPClient

            client = IDPClient(stack_name=ctx["stack"], region=region)
            for profile in profiles:
                client.config.delete(config_profile=profile)
        except Exception as e:  # noqa: BLE001
            print(f"  (scoped reviewer profile cleanup error: {e})")
    if ctx.get("users_table"):
        row_keys = list(ctx.get("_scoped_reviewer_keys") or [])
        row_keys += _recover_seeded_user_keys(
            ctx, SCOPED_REVIEWER_EMAIL, with_pointer=True
        )
        sub = (
            _cognito_sub(ctx, SCOPED_REVIEWER_EMAIL)
            if ctx.get("_scoped_reviewer_user")
            else ""
        )
        if sub:
            row_keys.append({"PK": {"S": f"SUB#{sub}"}, "SK": {"S": f"SUB#{sub}"}})
        done = []
        for key in row_keys:
            if key not in done:
                done.append(key)
                delete(ctx["users_table"], key, "scoped reviewer user row")
    if ctx.get("_scoped_reviewer_user"):
        delete_cognito_user(ctx, SCOPED_REVIEWER_EMAIL)


def cleanup_inbox_message(ctx, notification_id):
    """Delete one seeded Inbox message (best-effort, idempotent)."""
    table = ctx.get("_notifications_table")
    if not table:
        return
    keys = sec.notification_keys()
    for pk, seeded_id in ctx.get("_seeded_inbox_messages", []):
        if seeded_id != notification_id:
            continue
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                table,
                "--key",
                json.dumps({"PK": {"S": pk}, "SK": {"S": keys.message_sk(seeded_id)}}),
                region=ctx["region"],
            )
        except Exception as e:  # noqa: BLE001
            print(f"  (cleanup_inbox_message failed: {e})")


def cleanup_seeded_inbox_messages(ctx):
    """Delete every Inbox message the suite seeded (best-effort)."""
    for _pk, notification_id in list(ctx.get("_seeded_inbox_messages", [])):
        cleanup_inbox_message(ctx, notification_id)


# ----------------------------------------------------------------------------
# Outcome classification
# ----------------------------------------------------------------------------
def _denied(status, et, in_band=None):
    """A request is 'denied' if the gateway rejected it (401/403) OR a resolver
    returned an Unauthorized errorType — either as a GraphQL error
    (``errors[0].errorType``) or as an in-band ``{success:false,
    error:{type:'Unauthorized'}}`` 200 body (the shape scope/group denials in
    the configuration & sync resolvers use)."""
    return (
        status == 401
        or status == 403
        or et == "Unauthorized"
        or in_band == "Unauthorized"
    )


def inconclusive(status, et=None, body=None):
    """Why this call established nothing — or ``None`` if it established something.

    A **refusal** and an **inconclusive result** are different outcomes, and
    conflating them is the worst possible default for an authorization test: the
    entire point is to establish that a caller was refused, and a call that did not
    complete establishes nothing while reporting success.

    It is not a hypothetical risk. An arm that asks only "was this NOT denied?"
    is satisfied by any status that is not 401/403 — and the published
    ``security/test-results/0.6.9/rbac-dynamic.md`` snapshot contains 43 cells
    reading ``500 ✅`` under a header claiming ``Gate: PASS``. Read that page with
    this in mind: those 43 cells establish nothing. A deployment in which every
    operation 500s or hangs must not produce a green run.

    The conditions, and why each one proves nothing:

    * ``status == 0`` — the request never completed. No server behaviour observed.
    * an unreadable body — the response cannot be parsed, so neither ``errorType``
      nor an in-band denial can be read out of it. Absence of a denial marker in a
      body we could not read is not absence of a denial.
    * ``5xx`` — the server failed. Whether the resolver refused this caller before
      or after doing the work is exactly what is not known.
    """
    if status == 0:
        return "request did not complete (timeout / connection error)"
    if et == UNREADABLE_BODY:
        return "response body was empty or not JSON"
    if body is not None and not str(body).strip():
        return "response body was empty"
    if isinstance(status, int) and status >= 500:
        return f"server error {status}"
    return None


# A 5xx is inconclusive, and a resolver-level refusal can still produce one: a
# refusal raised as a bare `Exception` is all the dispatcher can map to 500
# `InternalError`, and the deliberately-bogus arguments this harness sends to prove
# "auth ran before the argument was used" land on such sites. The not-found refusals
# that used to produce most of them now answer 404 (`errorType:
# "ResourceNotFound"`); what remains at 500 is enumerated in
# `GAP-SEC-INCONCLUSIVE-5XX` in scripts/api_rbac_expectations.yaml, which is the one
# place that stays current — a count quoted here would not, and four copies of one
# did not. Those cells are registered against this gap so they surface as WARN —
# visible, counted separately, never a pass — rather than red-lining the gate for a
# backlog this change does not fix. Everything else inconclusive (a timeout, a dead
# connection, an unreadable body) is a HARD failure, because none of those is a
# known condition of this deployment.
GAP_INCONCLUSIVE_5XX = "GAP-SEC-INCONCLUSIVE-5XX"


def _inconclusive_gap(status):
    """The gap id an inconclusive outcome is registered against, if any."""
    if isinstance(status, int) and status >= 500:
        return GAP_INCONCLUSIVE_5XX
    return None


# The dispatcher answers 404 for two unrelated conditions, and only one of them
# means "this deployment does not have this operation":
#
#   errorType "NotFound"         the operation is declared but not routable here —
#                               a feature-flagged-off resolver. This is what the
#                               conditional probes below are looking for.
#   errorType "ResourceNotFound" the operation ran and the OBJECT the arguments
#                               named does not exist. The feature is present.
#
# Keying the probe on the status alone would read the second as the first and SKIP
# the operation's whole row — turning an authorization assertion into no
# observation at all, silently, on a deployment where the feature is enabled. That
# is strictly worse than the 5xx it replaced: an inconclusive cell is at least
# counted and printed. The arguments these probes send name deliberately bogus
# ids, so the second condition is the EXPECTED answer once a resolver reports
# not-found properly.
#
# An unreadable or absent errorType falls back to the status, which keeps the
# pre-existing behaviour for anything that 404s without a typed body.
def _is_feature_absent_404(status, error_type):
    """True when a 404 means "this deployment lacks the feature", not "no such object"."""
    return status == 404 and error_type != "ResourceNotFound"


class Verdict(NamedTuple):
    """What one matrix cell established.

    Named rather than a bare tuple because the members are not
    interchangeable — ``passed`` and ``outcome`` answer different questions, and
    ``gap`` is optional — so positional unpacking is how the next field to be added
    would silently land in the wrong variable.
    """

    passed: bool
    detail: str
    outcome: str
    gap: Optional[str] = None
    #: A compact form for the console matrix, where every cell is padded to 16
    #: columns. ``detail`` names the control that refused and the remedy, which is
    #: what the report needs and what makes a one-line-per-operation grid
    #: unreadable. ``None`` means "the detail is already short enough".
    cell: Optional[str] = None


def _allowed_role_was_denied(status, et, in_band, control) -> Verdict:
    """A caller the policy ADMITS was refused. Which control did it decides what
    this cell established.

    * A refusal attributed to a **per-object** control: the request reached the
      resolver, so the dispatcher's group floor admitted this caller. The cell was
      asserting that an admitted caller is not refused by *authorization*, and a
      per-object control is a different control — so the cell did not measure what
      it exists to measure. ``ERROR``: not a pass, still blocking, and it lands in
      the report's "Could not be run" section naming the control, instead of
      reading as the group check failing.

      This is NOT a downgrade to a warning. The remedy is to give the operation an
      argument the resource control admits — the pattern ``getFileContents`` uses
      and the one ``autoDetectSections``, ``addDocumentsToTestSetByKey`` and
      ``getChatMessages`` were given — so that the group floor is what answers.
      Scoring it green, or registering it against a gap, would turn a cell that
      measures nothing into a cell that reports success, which is the worse half of
      the defect this classification exists for.

    * Anything else — the group floor itself, an unattributed resolver refusal, an
      unrecognised label, or no label at all: ``FAIL``, as before. Positive
      attribution is required to leave this branch, so a forgotten label costs a
      visible failure rather than a silent pass.
    """
    where = control or "unattributed"
    if refusal_is_resource_level(control):
        return Verdict(
            False,
            f"INCONCLUSIVE: the group floor ADMITTED this caller and a "
            f"resource-level control refused the object ({status}/{et}, "
            f"authzControl={control}); this cell did not measure the group check",
            "ERROR",
            cell=f"{status}!grp?",
        )
    return Verdict(
        False,
        f"DENIED but allowed ({status}/{et}/{in_band}, control={where})",
        "FAIL",
        cell=f"DENIED({status})",
    )


def _refusal_is_a_group_refusal(status, et, in_band, control) -> Verdict:
    """A caller the policy REFUSES was refused. Was it refused for their group?

    ``PASS`` unless the response positively attributes the refusal to a per-object
    control. That case is a ``FAIL``, and it is a real finding rather than a
    bookkeeping nicety: the group floor runs before routing, so a caller it should
    refuse cannot reach a resolver at all. A ``resource`` label on this cell means
    the floor did not refuse somebody it must refuse, and the per-object control
    happened to catch them — defense in depth working over a hole in the layer this
    cell exists to test.

    Before the label existed this cell passed on **any** 403, which is the same
    confusion as the allowed-role case running the other way: a resource refusal
    counted as proof that the group check works. That direction was the silent one.
    """
    if not _denied(status, et, in_band):
        return Verdict(False, f"LEAK({status}/{et}/{in_band})", "FAIL")
    if refusal_is_resource_level(control):
        return Verdict(
            False,
            f"REFUSED BY THE WRONG CONTROL ({status}/{et}, "
            f"authzControl={control}): the group floor did not refuse a caller "
            f"its policy excludes; a resource-level control did",
            "FAIL",
            cell=f"WRONGCTL({status})",
        )
    return Verdict(True, f"{status}", "PASS")


def classify_object_scoped(role, status, et, in_band, control) -> Verdict:
    """Judge a cell for a role the FIELD admits and a PER-OBJECT control refuses.

    The cell exists because the ordinary remedy is unavailable. Everywhere else, an
    allowed role refused by a per-object control is scored ``ERROR`` and the fix is
    to give the operation an argument that control admits (#1308). The three review
    operations cannot be given one: ``_assert_annotator_scope`` reads the named
    document's ``TestSetId`` out of the tracking table, so the only admitting
    argument is a document that exists and belongs to a set the caller is assigned —
    which the matrix would then have Admin and Reviewer perform a real review
    mutation against. Declining the cell instead would leave the role's own
    enforcement with no live assertion, which is the defect #1065 is about.

    So the polarity is declared, per operation, in ``object_scoped_roles:``, and the
    assertion is **two-sided**. Both sides have to hold for a PASS:

    * the call was **refused** — if it was not, a caller assigned to no document's
      test set reached a review operation on an unassigned document, which is a
      privilege escalation and the thing this cell is worth having for;
    * the refusal was **not** ``api-group-floor`` — if it was, the field-level floor
      refused a role the policy admits, i.e. the manifest no longer carries the role,
      and the cell says so instead of reading a correct-looking 403 as a pass.

    ⚠️ An **unlabelled** refusal is ``ERROR`` — a check that could not be run.
    Without a label the two cases above are indistinguishable, so passing would mean
    passing on a run that established neither. ``ERROR`` rather than ``FAIL``
    because that is what is true, and it is no weaker: `hard_failures` counts both,
    so the gate still goes red, and the report puts it under "Could not be run"
    naming the remedy instead of reporting a deployment whose authorization is fine
    as broken. A stack deployed before `authzControl` existed (#1308) labels nothing,
    so every 403 on it arrives this way — which is a fact about the deployment, not
    about its authorization.
    """
    why = inconclusive(status, et)
    if why:
        return Verdict(
            False, f"INCONCLUSIVE: {why}", "ERROR", _inconclusive_gap(status)
        )
    if not _denied(status, et, in_band):
        return Verdict(
            False,
            f"NOT REFUSED ({status}/{et}/{in_band}): the per-object control admitted "
            f"a {role} the object is out of scope for",
            "FAIL",
            cell=f"OBJLEAK({status})",
        )
    if control == CONTROL_GROUP_FLOOR:
        return Verdict(
            False,
            f"REFUSED BY THE GROUP FLOOR ({status}/{et}): the field-level floor "
            f"refused {role}, a role this operation's policy admits — check the "
            f"operation's entry in the dispatcher's required-groups manifest",
            "FAIL",
            cell=f"FLOOR({status})",
        )
    if control == CONTROL_UNLABELLED:
        return Verdict(
            False,
            f"INCONCLUSIVE: unattributed refusal ({status}/{et}) — this cell needs "
            f"the refusing control named to tell a correct per-object refusal from "
            f"the group floor refusing an admitted role, and the response carried "
            f"no {CONTROL_FIELD}. A deployment predating that field labels nothing; "
            f"redeploy to evaluate this cell",
            "ERROR",
            cell=f"NOCTL({status})",
        )
    return Verdict(True, f"{status} ({control})", "PASS")


def classify(role, allowed, status, et, in_band, control=CONTROL_UNLABELLED) -> Verdict:
    """Judge one cell of the group matrix. `allowed` is ANY | IAM | set.

    ``outcome`` is ``PASS``, ``FAIL`` or ``ERROR``. ``ERROR`` means the check could
    not be run — see :func:`inconclusive` — and is never a pass in any cell,
    whichever way the cell was expected to go.

    ``control`` is the dispatcher's ``errors[0].authzControl``. It decides nothing
    about whether the call was denied (:func:`_denied` answers that, unchanged); it
    decides **which control** the denial is attributed to, which is what separates
    "correctly refused for their group" from "group was fine, the object was
    refused". Those are opposite verdicts and they arrive in the same
    ``403/Unauthorized``. Default ``None`` keeps the signature usable against a
    deployment that predates the label, where every cell reverts to the previous
    reading — strict in both directions.
    """
    why = inconclusive(status, et)
    if why:
        return Verdict(
            False, f"INCONCLUSIVE: {why}", "ERROR", _inconclusive_gap(status)
        )

    if allowed == IAM:
        # Every Cognito caller must be refused, and by the floor: authz.enforce's
        # IAM_ONLY branch is the control under test here.
        return _refusal_is_a_group_refusal(status, et, in_band, control)
    if allowed == ANY:
        if _denied(status, et, in_band):
            return _allowed_role_was_denied(status, et, in_band, control)
        return Verdict(True, f"{status}", "PASS")
    # group-restricted
    if role in allowed:
        # Any denial shape lands here — including a bare 401/403 with no
        # errorType (e.g. a gateway/WAF rejection), which would otherwise
        # silently pass as "auth worked".
        if _denied(status, et, in_band):
            return _allowed_role_was_denied(status, et, in_band, control)
        return Verdict(True, f"{status}", "PASS")
    return _refusal_is_a_group_refusal(status, et, in_band, control)


# ----------------------------------------------------------------------------
# Strict tenant isolation (#3027)
# ----------------------------------------------------------------------------
#: The role no tenant rule restricts. Every other group is scoped by
#: ``allowedConfigVersions``.
ADMIN_ROLE = "Admin"
assert ADMIN_ROLE in ROLES, "the Admin row is driven by name"


def unscoped_denial_reason(isolation_mode, grant_source):
    """Why an unscoped non-admin is refused every profile on this stack, or None.

    The rule is the stack's own, ``idp_common.config_scope.unscoped_is_denied``,
    fed the two stack parameter values: ``TenantIsolationMode=Strict``, or a
    ``TenantGrantSource`` that grants tenants from outside (``IdpClaim``, ``Api``).
    The matrix's role users carry no ``allowedConfigVersions``, so on such a stack
    each one is refused by the scope check before the control a cell tests is
    reached.
    """
    from idp_common.config_scope import (
        ISOLATION_STRICT,
        TENANT_GRANT_SOURCE_ENV,
        TENANT_ISOLATION_ENV,
        unscoped_is_denied,
    )

    environ = {}
    if isolation_mode:
        environ[TENANT_ISOLATION_ENV] = isolation_mode
    if grant_source:
        environ[TENANT_GRANT_SOURCE_ENV] = grant_source
    if not unscoped_is_denied(environ):
        return None
    if isolation_mode == ISOLATION_STRICT:
        return "Strict isolation"
    return f"TenantGrantSource={grant_source}"


def detect_unscoped_denial(stack, region, read_parameter=None):
    """:func:`unscoped_denial_reason` for a deployed stack, or None.

    Each value is read by the SDK's tenancy operations (``isolation_mode`` and
    ``grant_source``): from the host contract in Parameter Store, which a
    Terraform host publishes both in, and otherwise from the stack's parameters.

    A value that cannot be read is treated as the default, which leaves every cell
    judged as on an unrestricted stack: a refusal the harness cannot attribute is
    then reported as a failure, never skipped.
    """
    read = read_parameter
    if read is None:
        try:
            from idp_sdk import IDPClient

            tenancy = IDPClient(stack_name=stack, region=region).tenancy
        except Exception as exc:  # noqa: BLE001 - reported, judged as the default
            print(
                f"WARN: could not read the tenant mode ({exc}); judging cells as unrestricted"
            )
            return None
        readers = {
            "TenantIsolationMode": tenancy.isolation_mode,
            "TenantGrantSource": tenancy.grant_source,
        }

        def _read_through_sdk(key):
            return readers[key]()

        read = _read_through_sdk

    values = {}
    for key in ("TenantIsolationMode", "TenantGrantSource"):
        try:
            values[key] = read(key)
        except Exception as exc:  # noqa: BLE001 - reported, judged as the default
            print(f"WARN: could not read {key} ({exc}); judging cells as unrestricted")
            values[key] = None
    return unscoped_denial_reason(
        values["TenantIsolationMode"], values["TenantGrantSource"]
    )


#: ``strict_refusal:`` in the expectations file: why a cell whose policy admits a
#: non-admin role cannot be exercised on a stack that refuses an unscoped non-admin
#: every profile, even with the harness's users scoped (``seed_matrix_scopes``).
STRICT_REFUSAL_REASONS = {
    "admin_only": (
        "the operation is Admin-only there, because it reads across every tenant "
        "or refuses any caller with a configuration scope"
    ),
    "unrecorded_object": (
        "the cell names an object the stack has no record of, and a scoped caller "
        "is refused an object whose configuration profile cannot be read"
    ),
}


def unscoped_denial_skip(ctx, role, res, admits, op=None) -> Optional[Verdict]:
    """A SKIP for a cell this stack's tenant rule decides, or None to judge it.

    On a stack where an unscoped non-admin is refused every profile
    (``ctx["unscoped_denied"]``), a non-Admin cell whose policy admits the role
    (``admits``: the role is allowed, or the operation declares it object-scoped)
    and whose call was refused by anything other than the group floor did not
    reach the control the cell tests: the scope check may have refused first. It is
    reported as skipped, never as a pass, and whichever way the cell expected.

    Everything else is judged as usual: a call that was not refused (the group
    floor admitted the caller and nothing refused it), a refusal by the group floor
    (the floor runs before any resolver, so the tenant rule cannot produce it), an
    inconclusive call, an Admin cell, and every cell on another stack.

    Once the harness has scoped its users (``ctx["matrix_scope"]``, set by
    :func:`seed_matrix_scopes`), the scope check admits them, so a refusal is the
    control the cell tests and is judged too, except for an operation whose entry
    (``op``) declares ``strict_refusal:``: a refusal of that cell is reported as
    skipped with the declared reason (:data:`STRICT_REFUSAL_REASONS`).
    """
    reason = ctx.get("unscoped_denied")
    if not reason or role == ADMIN_ROLE or not admits:
        return None
    declared = None
    if ctx.get("matrix_scope"):
        declared = (op or {}).get("strict_refusal")
        if declared is None:
            return None
    st, et, ib, _ = res
    if inconclusive(st, et) or not _denied(st, et, ib):
        return None
    if res.authz_control == CONTROL_GROUP_FLOOR:
        return None
    if declared is not None:
        return Verdict(
            False,
            f"skipped: {reason} - {STRICT_REFUSAL_REASONS[declared]}, so this "
            f"refusal ({st}/{et}/{ib}, control={res.authz_control or 'unattributed'}) "
            "does not show which control answered; run against a stack without it "
            "to evaluate this cell",
            "SKIP",
            cell="skip(tenant)",
        )
    return Verdict(
        False,
        f"skipped: {reason} - an unscoped {role} is refused every configuration "
        f"profile, so this refusal ({st}/{et}/{ib}, "
        f"control={res.authz_control or 'unattributed'}) does not show which "
        f"control answered; run against a stack without it to evaluate this cell",
        "SKIP",
        cell="skip(tenant)",
    )


# ----------------------------------------------------------------------------
# Matrices
# ----------------------------------------------------------------------------
def resolve_execution_arn(ctx, tokens):
    """Find a real workflow execution ARN in this stack, or None.

    getStepFunctionExecution now requires the caller-supplied ARN to name this
    deployment's state machine, so the placeholder ARN in the expectations file is
    refused for every role. That refusal is correct behaviour, but it is
    indistinguishable from an RBAC denial, and every role this matrix drives is an
    allowed role for the op (it is ANY_GROUP), so the cell would read as an
    "unexpected denial". Driving the op with a real ARN keeps the matrix cell
    meaningful: a caller holding any assigned group should be able to read an
    execution of this stack.

    Two hops, because `listDocuments` is served from a GSI whose projection does
    NOT include WorkflowExecutionArn — it returns `{"Documents": [...]}` with
    summary fields only, so the ARN has to come from `getDocument`.
    """
    st, body = call_body(ctx["api_base"], "listDocuments", {}, tokens["Admin"])
    if st != 200:
        return None
    try:
        documents = (json.loads(body) or {}).get("Documents") or []
    except Exception:
        return None
    for summary in documents:
        if not isinstance(summary, dict):
            continue
        object_key = summary.get("ObjectKey")
        if not object_key:
            continue
        st, doc_body = call_body(
            ctx["api_base"], "getDocument", {"ObjectKey": object_key}, tokens["Admin"]
        )
        if st != 200:
            continue
        try:
            doc = json.loads(doc_body) or {}
        except Exception:
            continue
        # A Test Studio run's document is refused to a Viewer or Reviewer, so its
        # execution would make their cells read as unexpected denials. The
        # production list holds one only until the GSI backfill moves it.
        if doc.get("IsTestRunDocument"):
            continue
        arn = doc.get("WorkflowExecutionArn")
        if isinstance(arn, str) and ":execution:" in arn:
            return arn
    return None


def _input_bucket(ctx):
    """This deployment's input bucket, or "" if it cannot be resolved.

    Never raises: a bucket this cannot find becomes a SKIP for the two operations
    that need it, not an aborted run.
    """
    if "input_bucket" in ctx:
        return ctx["input_bucket"]
    name = ""
    try:
        name = aws(
            "cloudformation",
            "describe-stacks",
            "--stack-name",
            ctx["stack"],
            "--query",
            "Stacks[0].Outputs[?OutputKey=='S3InputBucketName'].OutputValue",
            "--output",
            "text",
            region=ctx["region"],
        )
        if not name or name == "None":
            name = aws(
                "cloudformation",
                "list-stack-resources",
                "--stack-name",
                ctx["stack"],
                "--query",
                "StackResourceSummaries[?LogicalResourceId=='InputBucket']"
                ".PhysicalResourceId",
                "--output",
                "text",
                region=ctx["region"],
            )
    except (RuntimeError, KeyError) as e:
        # KeyError as well as RuntimeError, because "never raises" has to be true of
        # the ctx and not only of the AWS call: `ctx["stack"]` and `ctx["region"]`
        # are read inside this `try`, and a caller holding a partial ctx — every
        # offline test of a suite that reaches this does — got a KeyError out of a
        # function whose contract is to answer "" and let the caller SKIP.
        print(f"  could not resolve the input bucket: {e!r}")
        name = ""
    ctx["input_bucket"] = "" if (not name or name == "None") else name
    return ctx["input_bucket"]


#: listDocuments' own maximum page size, and how many pages the search for a
#: COMPLETED document reads before giving up.
DOCUMENT_PAGE_LIMIT = 200
DOCUMENT_PAGES_MAX = 10


def resolve_document_object_key(ctx, tokens):
    """The ``ObjectKey`` of any processed document in this stack, or None.

    Read as Admin, deliberately: the caller this key is used against is the SCOPED
    user, whose own ``listDocuments`` is filtered by the very scope the check under
    test enforces, so asking them would return nothing and the arm would skip for
    the reason it exists to assert.

    Any document will do, and that is a property of the seeded scope rather than
    laziness: :data:`SCOPE_VERSION` is a synthetic profile name no processed
    document carries, so **every** document in the deployment is outside the scoped
    user's ``allowedConfigVersions``. A real profile name here would make the arm
    depend on which documents happen to be in the stack.
    """
    # A COMPLETED document, or none at all. The Admin arm asserts the document is
    # SERVED, and one that failed processing has no results to serve, so any
    # other document fails an authorization check for a reason unrelated to
    # authorization. On a shared stack the newest documents can all be failed
    # ones (Step 15 leaves OCR-failed documents behind), so page past them
    # rather than reading the first page only; no completed document anywhere
    # makes the arm SKIP, which is the truth about what it could test.
    args = {"limit": DOCUMENT_PAGE_LIMIT}
    for _ in range(DOCUMENT_PAGES_MAX):
        st, body = call_body(ctx["api_base"], "listDocuments", args, tokens["Admin"])
        if st != 200:
            return None
        try:
            page = json.loads(body) or {}
        except Exception:  # noqa: BLE001 - an unreadable list is "no key", not a crash
            return None
        for summary in page.get("Documents") or []:
            if (
                isinstance(summary, dict)
                and summary.get("ObjectKey")
                and str(summary.get("ObjectStatus") or "").upper() == "COMPLETED"
            ):
                return str(summary["ObjectKey"])
        token = page.get("nextToken")
        if not token:
            return None
        args = {"limit": DOCUMENT_PAGE_LIMIT, "nextToken": token}
    return None


#: The Configuration Profile the profile-write operations are driven against: one an
#: Author may write (it exists, is not `default` and is not stack-managed). Created
#: as Admin by :func:`ensure_author_profile` and removed by
#: :func:`cleanup_author_profile`. A valid profile name, and prefixed like the
#: harness's other fixtures so a leftover is recognisable.
AUTHOR_PROFILE = "sectest-rbac-author-profile"

#: The placeholder the expectations file writes where a value is resolved per run.
RESOLVED_AT_RUNTIME = "__resolved-at-runtime__"

#: Per operation, the argument that names the profile. The rest of each
#: operation's arguments are the expectations file's, chosen there so that, on
#: :data:`AUTHOR_PROFILE`, the call passes every authorization check and then does
#: nothing lasting; that file's notes say what each does.
AUTHOR_PROFILE_ARGS = {
    "updateConfiguration": "versionName",
    "restoreConfigProfileRevision": "profileName",
    "labelConfigProfileRevision": "profileName",
    "syncBdaIdp": "versionName",
    "syncBlueprints": "versionName",
    "uploadMultiDocDiscoveryZip": "configVersion",
}


def author_profile_args(field, args, profile=AUTHOR_PROFILE):
    """``args`` with the profile argument of ``field`` set to ``profile``.

    Refuses (ValueError) arguments whose profile is not the runtime placeholder,
    so the expectations file and this substitution cannot drift apart silently.
    """
    key = AUTHOR_PROFILE_ARGS[field]
    if (args or {}).get(key) != RESOLVED_AT_RUNTIME:
        raise ValueError(
            f"{field}: args.{key} must be {RESOLVED_AT_RUNTIME!r} in "
            f"{EXPECTATIONS_PATH.name}, because the harness replaces it"
        )
    return {**args, key: profile}


def _in_band_success(body):
    try:
        return (json.loads(body) or {}).get("success") is True
    except Exception:  # noqa: BLE001 - an unreadable body is not a success
        return False


def cleanup_author_profile(ctx, token=None):
    """Delete :data:`AUTHOR_PROFILE` as Admin. Never raises; returns whether it did.

    Called in teardown, and before creating it (through
    :func:`_remove_leftover_author_profile`, only when one is there) so a run that
    crashed before teardown cannot leave the next run measuring a profile someone
    else changed. A failure is reported on both paths: before creation the run
    then measures a leftover it could not reset, and after the run the profile
    stays on the stack (an expired token is the usual cause).
    """
    token = token or ctx.get("author_profile_token")
    if not token or "api_base" not in ctx:
        return False
    st, body = call_body(
        ctx["api_base"], "deleteConfigVersion", {"versionName": AUTHOR_PROFILE}, token
    )
    deleted = st == 200 and _in_band_success(body)
    if deleted:
        print(f"  removed the harness profile {AUTHOR_PROFILE}")
    else:
        print(
            f"  WARNING: could not remove the harness profile {AUTHOR_PROFILE} "
            f"({st} {body[:200]}); delete it as an Admin"
        )
    return deleted


def _remove_leftover_author_profile(ctx, token):
    """Delete :data:`AUTHOR_PROFILE` if an earlier run left it. Never raises.

    Asked first, because deleting a profile that does not exist is refused ("not
    found"), and that refusal must not read as a leftover that could not be
    removed. A profile list that cannot be read is reported and treated as "none".
    """
    st, body = call_body(ctx["api_base"], "getConfigVersions", {}, token)
    try:
        versions = (json.loads(body) or {}).get("versions") or []
    except Exception:  # noqa: BLE001 - reported below, never raised
        versions = None
    if st != 200 or versions is None:
        print(f"  WARNING: could not list profiles to find a leftover ({st})")
        return
    if any(
        isinstance(v, dict) and v.get("versionName") == AUTHOR_PROFILE for v in versions
    ):
        cleanup_author_profile(ctx, token)


def ensure_author_profile(ctx, tokens):
    """Create :data:`AUTHOR_PROFILE` as Admin, from the default configuration.

    Returns whether it now exists. Save as Profile is Admin-only, which is why the
    Admin token creates it; nothing about it is stack-managed.
    """
    token = tokens.get("Admin")
    if not token or "api_base" not in ctx:
        return False
    _remove_leftover_author_profile(ctx, token)
    st, body = call_body(
        ctx["api_base"],
        "updateConfiguration",
        {
            "versionName": AUTHOR_PROFILE,
            "customConfig": json.dumps({"saveAsVersion": True}),
        },
        token,
    )
    if st != 200 or not _in_band_success(body):
        print(f"  could not create {AUTHOR_PROFILE}: {st} {body[:200]}")
        return False
    ctx["author_profile_token"] = token
    return True


#: The profile the seeded discovery job records. Any non-empty name does: an
#: unscoped matrix Author is not scope-checked, and under Strict isolation the
#: matrix users are scoped to ``MATRIX_SCOPE`` (every profile).
DISCOVERY_JOB_PROFILE = "default"


def seed_discovery_job(ctx, owner_token):
    """Seed a RUNNING discovery job started by the matrix Author. Returns its id.

    ``deleteDiscoveryJob`` refuses a non-Admin a job they did not start, and one
    that does not exist, with a per-object refusal, so with a bogus ``jobId`` the
    Author's allowed-role cell measures that control instead of the group floor.
    With this job both admitted roles clear authorization (the Author started it,
    an Admin may delete any job) and reach the running-job check, which refuses
    every caller with 400 and deletes nothing, so the Admin call cannot remove the
    row before the Author's call reads it. A disallowed role still gets the
    dispatcher's 403. The row counts as running for an hour after it is written
    (``_DISCOVERY_JOB_STALE_SECONDS`` in the dispatcher's ``ddb_direct.py``), which
    is why it is seeded just before the matrix runs. Returns None when the table
    cannot be found or written, or the token carries no ``sub`` (-> SKIP).
    :func:`cleanup_seeded_discovery_jobs` removes the row.
    """
    table = _stack_resource(ctx, "DiscoveryTrackingTable")
    if not table or not owner_token:
        return None
    owner_sub = _jwt_claims(owner_token).get("sub")
    if not owner_sub:
        return None
    job_id = f"sectest-rbac-discovery-{uuid.uuid4().hex[:12]}"
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    item = {
        "jobId": {"S": job_id},
        "status": {"S": "IN_PROGRESS"},
        "createdBy": {"S": owner_sub},
        "version": {"S": DISCOVERY_JOB_PROFILE},
        "createdAt": {"S": now},
        "updatedAt": {"S": now},
        # The table's TTL attribute, as real job rows carry it, so a row teardown
        # could not remove ages out instead of staying listed as running.
        "ExpiresAfter": {"N": str(int(time.time()) + 86400)},
    }
    ctx["_discovery_table"] = table
    ctx.setdefault("_seeded_discovery_jobs", []).append(job_id)
    try:
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            table,
            "--item",
            json.dumps(item),
            region=ctx["region"],
        )
    except Exception as e:  # noqa: BLE001
        print(f"  (seed_discovery_job failed: {e})")
        return None
    return job_id


def cleanup_seeded_discovery_jobs(ctx):
    """Delete the discovery job rows :func:`seed_discovery_job` wrote (best-effort)."""
    table = ctx.get("_discovery_table")
    for job_id in ctx.get("_seeded_discovery_jobs", []):
        if not table:
            continue
        try:
            aws(
                "dynamodb",
                "delete-item",
                "--table-name",
                table,
                "--key",
                json.dumps({"jobId": {"S": job_id}}),
                region=ctx["region"],
            )
        except Exception:  # noqa: BLE001
            print(f"  WARNING: could not remove the seeded discovery job {job_id}")


#: The operations that act on one document by key, and the argument naming it.
#: Each refuses a caller without Test Studio (a Viewer or Reviewer) a key no
#: document is tracked under, with the refusal a withheld document gets, so a bogus
#: key makes those allowed-role cells measure that per-document rule instead of the
#: group floor. They are driven with :func:`seed_matrix_document`'s document
#: instead. The review operations among them answer it without acting on it: no
#: review queue holds it, and its legacy review is finished.
MATRIX_DOCUMENT_ARGS = {
    "getDocument": "ObjectKey",
    "listDocumentHistory": "objectKey",
    "listDocumentVersions": "objectKey",
    "getDocumentVersion": "objectKey",
    "compareDocumentVersions": "objectKey",
    # The review-queue item operations: no queue item exists for it (404).
    "getReviewItem": "objectKey",
    "getReviewCompletionPlan": "objectKey",
    "claimReviewItem": "objectKey",
    "releaseReviewItem": "objectKey",
    "saveReviewDraft": "objectKey",
    "saveReviewAnswers": "objectKey",
    "completeReviewItem": "objectKey",
    "rejectReviewItem": "objectKey",
    "sendBackReviewItem": "objectKey",
    # The legacy review operations an Annotator is refused for the object (no
    # TestSetId); an Admin or a Reviewer is refused the finished review (400).
    "claimReview": "objectKey",
    "releaseReview": "objectKey",
    "completeSectionReview": "objectKey",
    # Its `sections: []` is refused in-band before the document is read.
    "updateDocumentSections": "objectKey",
}

#: The object-read operations, whose argument is an S3 URI in the input bucket
#: rather than a document key, and the shape that URI goes in.
MATRIX_DOCUMENT_URI_FIELDS = ("getFileContents", "getFilePresignedUrl")
MATRIX_DOCUMENT_URI_LIST_FIELDS = ("getFilePresignedUrls",)
#: What the expectations file writes for those URIs: bucket and key both resolved
#: at run time.
MATRIX_DOCUMENT_URI_PLACEHOLDER = f"s3://{RESOLVED_AT_RUNTIME}/{RESOLVED_AT_RUNTIME}"

#: The Configuration Profile the seeded document records: one every matrix user's
#: scope covers (unscoped users are not scope-checked, and under Strict isolation
#: they are scoped to ``MATRIX_SCOPE``, every profile).
MATRIX_DOCUMENT_PROFILE = "default"

#: The seeded document's legacy review status: finished, so no review operation the
#: matrix drives with it acts on it.
MATRIX_DOCUMENT_HITL_STATUS = "Review Completed"

#: How long to wait for the seeded row to be readable by the dispatcher's
#: eventually-consistent ``GetItem`` before the matrix starts.
MATRIX_DOCUMENT_READY_S = 30.0
MATRIX_DOCUMENT_POLL_S = 2.0


def seed_matrix_document(ctx):
    """Seed a tracking row for a document every matrix role may read. Returns its key.

    A document a Test Studio run did not submit (no ``TestSetId`` or
    ``SubmissionSource``, and a key under no run's folder), whose profile every
    matrix user's scope covers. The per-document rules of the document reads and the
    object-read path therefore admit every allowed role, so the group floor is what
    each cell measures. Only the row is written: there are no versions, history or
    S3 object behind it, so an allowed role gets the answer an Admin got for a
    missing key (an empty or not-found answer), and the object reads answer "File not
    found". Its legacy review is finished and no review queue holds it, so the
    review operations driven with it refuse it as a state (400) or answer not found
    (404). The row is not in the list index (it carries no index keys), so it does
    not appear in ``listDocuments``. Returns None when the tracking table cannot be
    found or written (-> SKIP). :func:`cleanup_seeded_matrix_document` removes it.
    """
    table = _stack_resource(ctx, "TrackingTable")
    if not table or table == "None":
        return None
    object_key = f"sectest-rbac-matrix-{uuid.uuid4().hex[:12]}.pdf"
    item = {
        "PK": {"S": f"doc#{object_key}"},
        "SK": {"S": "none"},
        "ObjectKey": {"S": object_key},
        "ObjectStatus": {"S": "COMPLETED"},
        "ConfigVersion": {"S": MATRIX_DOCUMENT_PROFILE},
        # A finished legacy review, which claimReview, releaseReview and
        # completeSectionReview refuse to every role before acting on it.
        "HITLStatus": {"S": MATRIX_DOCUMENT_HITL_STATUS},
        # The table's TTL attribute, so a row teardown could not remove ages out.
        "ExpiresAfter": {"N": str(int(time.time()) + 86400)},
    }
    ctx["_matrix_document_table"] = table
    ctx["_matrix_document_key"] = object_key
    try:
        aws(
            "dynamodb",
            "put-item",
            "--table-name",
            table,
            "--item",
            json.dumps(item),
            region=ctx["region"],
        )
    except Exception as e:  # noqa: BLE001
        print(f"  (seed_matrix_document failed: {e})")
        return None
    return object_key


def _wait_for_matrix_document(ctx, object_key, token):
    """Wait until ``token``'s caller is served the seeded document by getDocument.

    The dispatcher reads the row with an eventually-consistent ``GetItem``, so a
    call made right after the put may find no row and be refused as for a missing
    key. On the deadline it returns anyway, so the matrix records the real answer.
    """
    if not token or not ctx.get("api_base"):
        return
    deadline = _monotonic() + MATRIX_DOCUMENT_READY_S
    while True:
        status, _ = call_body(
            ctx["api_base"], "getDocument", {"ObjectKey": object_key}, token
        )
        if status == 200:
            return
        if _monotonic() >= deadline:
            print(
                "  (matrix document: getDocument still answered "
                f"{status} after {MATRIX_DOCUMENT_READY_S:.0f}s)"
            )
            return
        _sleep(MATRIX_DOCUMENT_POLL_S)


def cleanup_seeded_matrix_document(ctx):
    """Delete the row :func:`seed_matrix_document` wrote (best-effort)."""
    table = ctx.get("_matrix_document_table")
    object_key = ctx.get("_matrix_document_key")
    if not (table and object_key):
        return
    try:
        aws(
            "dynamodb",
            "delete-item",
            "--table-name",
            table,
            "--key",
            json.dumps({"PK": {"S": f"doc#{object_key}"}, "SK": {"S": "none"}}),
            region=ctx["region"],
        )
    except Exception:  # noqa: BLE001
        print(f"  WARNING: could not remove the seeded matrix document {object_key}")


def apply_dynamic_args(ops, ctx, tokens):
    """Replace placeholder args that a real object reference is needed for.

    Returns the set of fields to skip because no such object exists in this
    stack (an empty deployment), so the run reports SKIP rather than a
    misleading failure.
    """
    skip = set()

    # createUser: the only op in this file whose allowed-role call is a real
    # mutation with a PERSISTENT side effect, so a fixed address makes its PASS
    # order-dependent. On a pool where it does not exist the call succeeds and
    # leaves a live Cognito user behind (teardown removes only this harness's own
    # `test-rbac-*` users); on every run after, the same address returns 400
    # "already exists". Both score PASS, so one green mark stood for two different
    # properties — the same defect class as the 43 cells that read `500 ✅` in the
    # 0.6.9 snapshot while the gate reported a pass.
    #
    # A per-run address makes the assertion the same one every time: an allowed
    # role creates, a disallowed role gets the dispatcher's 403. The user is then
    # torn down with the harness's own, because it now carries its prefix. That
    # holds for the real create; with REAL_CREATE_ENV=0 (every CI run but the
    # nightly primary) the allowed role is refused by the resolver's own format
    # check instead, with 400, and nothing is created.
    if "createUser" in ops:
        args = dict(ops["createUser"].get("args") or {})
        if real_create_requested():
            args["email"] = test_email(CREATED)
            # Delete it first, so a run that crashed before teardown cannot make
            # the NEXT run pass on "already exists" instead of on "created".
            delete_cognito_user(ctx, test_email(CREATED))
        else:
            # The validation-only call: the dispatcher authorizes the operation as
            # usual, and the resolver rejects the address before it writes a row
            # or calls Cognito, so an allowed role gets 400 BadRequest (a PASS, as
            # for the other mutation ops) and no invitation email is sent.
            args["email"] = VALIDATION_ONLY_CREATE_EMAIL
        ops["createUser"]["args"] = args

    # The one-document reads (MATRIX_DOCUMENT_ARGS) and the object reads refuse a
    # caller without Test Studio (a Viewer or Reviewer) a key no document is tracked
    # under, with the refusal a withheld document gets, so the answer does not say
    # whether a key exists. With a bogus key those allowed-role cells measured that
    # per-document rule instead of the group floor. Drive them all with one seeded
    # document every matrix role may read (seed_matrix_document); a disallowed role
    # still gets the dispatcher's 403, which runs before any resolver.
    wanted_documents = [f for f in MATRIX_DOCUMENT_ARGS if f in ops]
    for field in wanted_documents:
        name = MATRIX_DOCUMENT_ARGS[field]
        if (ops[field].get("args") or {}).get(name) != RESOLVED_AT_RUNTIME:
            raise ValueError(
                f"{field}: args.{name} must be {RESOLVED_AT_RUNTIME!r} in "
                f"{EXPECTATIONS_PATH.name}, because the harness replaces it"
            )
    wanted_uris = [
        f
        for f in MATRIX_DOCUMENT_URI_FIELDS + MATRIX_DOCUMENT_URI_LIST_FIELDS
        if f in ops
    ]
    # The URI arguments are rebuilt below from the stack's bucket and the seeded
    # key, so a real URI in the expectations file would be discarded unseen.
    for field in wanted_uris:
        args = ops[field].get("args") or {}
        if field in MATRIX_DOCUMENT_URI_LIST_FIELDS:
            uris = [f.get("s3Uri") for f in args.get("files") or [{}]]
        else:
            uris = [args.get("s3Uri")]
        if uris != [MATRIX_DOCUMENT_URI_PLACEHOLDER]:
            raise ValueError(
                f"{field}: its s3Uri must be {MATRIX_DOCUMENT_URI_PLACEHOLDER!r} in "
                f"{EXPECTATIONS_PATH.name}, because the harness replaces it"
            )
    document_key = None
    if wanted_documents or wanted_uris:
        document_key = seed_matrix_document(ctx)
        if document_key:
            _wait_for_matrix_document(
                ctx, document_key, tokens.get("Viewer") or tokens.get("Reviewer")
            )
            print(f"  matrix document: seeded {document_key}")
        else:
            print("  matrix document: could not seed a tracking row")
    for field in wanted_documents:
        if not document_key:
            skip.add(field)
            continue
        name = MATRIX_DOCUMENT_ARGS[field]
        ops[field]["args"] = {**ops[field]["args"], name: document_key}

    # getFileContents / getFilePresignedUrl: the bucket allow-list is a DIFFERENT
    # control from the group floor, and the matrix can only exercise one at a time.
    # With a bucket that is not in the allow-list, the resolver refuses every caller
    # with a 403, so the allowed-role cells read as "DENIED but allowed" — the
    # matrix would report the allow-list working as a group-check failure. Point the
    # matrix at an IN-allow-list bucket, at the key of the seeded document (whose
    # object does not exist), so an allowed role gets a clean 400 "File not found"
    # (auth passed, argument was bogus — the same shape every mutation op in this
    # file uses) and a disallowed role still gets the dispatcher's 403. The key has
    # to be a tracked document's for the reason above: the object-read path refuses
    # a Viewer or Reviewer an object no tracked document owns.
    #
    # The bucket name is RESOLVED FROM THE STACK rather than written in the YAML,
    # because it is per-deployment. The allow-list refusal itself is asserted
    # offline, where the allow-list contents are known:
    # nested/api-resolvers/src/lambda/get_file_contents_resolver/test_index.py.
    bucket = _input_bucket(ctx) if wanted_uris else ""
    # The batch field takes the same URI inside a list, so the substitution has to
    # reach into it. Written as its own tuple rather than branching on the field
    # name inside one loop, so adding a field to either shape is a one-line edit
    # that cannot accidentally give a batch field a scalar argument the validator
    # would reject before the group floor ever answered.
    for field in wanted_uris:
        if not bucket:
            skip.add(field)
            print(f"  {field}: could not resolve the stack's input bucket")
            continue
        if not document_key:
            skip.add(field)
            continue
        uri = f"s3://{bucket}/{document_key}"
        if field in MATRIX_DOCUMENT_URI_LIST_FIELDS:
            ops[field]["args"] = {"files": [{"s3Uri": uri}]}
        else:
            ops[field]["args"] = {"s3Uri": uri}
        print(f"  {field}: using the seeded document in the input bucket {bucket}")

    # Profile writes: `default`, a stack-managed profile and a profile that does not
    # exist yet are written by Admins only (ConfigurationManager
    # .profile_write_refusal), so with the YAML's nonexistent `__nope__` profile an
    # Author is refused by THAT control and the allowed-role cell reads "DENIED but
    # allowed" — the same mismeasurement as the bucket allow-list above. Point these
    # operations at a profile an Author may write: one this harness creates as Admin
    # and removes in teardown. Each call then passes the authorization checks and
    # does nothing lasting (see AUTHOR_PROFILE_ARGS), and a disallowed role still gets
    # the dispatcher's 403. The Admin-only rule itself is asserted offline, where the
    # profiles are known: nested/api-resolvers/src/lambda/*/test_profile_write_rules.py.
    wanted = [f for f in AUTHOR_PROFILE_ARGS if f in ops]
    if wanted:
        if ensure_author_profile(ctx, tokens):
            for field in wanted:
                ops[field]["args"] = author_profile_args(field, ops[field]["args"])
            print(f"  {', '.join(wanted)}: using the harness profile {AUTHOR_PROFILE}")
        else:
            skip.update(wanted)
            print(
                f"  {', '.join(wanted)}: could not create the harness profile "
                f"{AUTHOR_PROFILE}"
            )

    # deleteDiscoveryJob: an Author deletes only a job they started, and a job id
    # that names no row is refused the same way (so the refusal does not say
    # whether a job exists). Drive it with a running job the matrix Author started
    # (see seed_discovery_job), so the group floor is what answers.
    if "deleteDiscoveryJob" in ops:
        args = ops["deleteDiscoveryJob"].get("args") or {}
        if args.get("jobId") != RESOLVED_AT_RUNTIME:
            raise ValueError(
                f"deleteDiscoveryJob: args.jobId must be {RESOLVED_AT_RUNTIME!r} in "
                f"{EXPECTATIONS_PATH.name}, because the harness replaces it"
            )
        job_id = seed_discovery_job(ctx, tokens.get("Author"))
        if job_id:
            ops["deleteDiscoveryJob"]["args"] = {**args, "jobId": job_id}
            print(
                f"  deleteDiscoveryJob: using a running job the Author started ({job_id})"
            )
        else:
            skip.add("deleteDiscoveryJob")
            print("  deleteDiscoveryJob: could not seed a discovery job")

    if "getStepFunctionExecution" in ops:
        arn = resolve_execution_arn(ctx, tokens)
        if arn:
            ops["getStepFunctionExecution"]["args"] = {"executionArn": arn}
            ctx["live_execution_arn"] = arn
            print(f"  getStepFunctionExecution: using live execution {arn}")
        else:
            skip.add("getStepFunctionExecution")
            print(
                "  getStepFunctionExecution: no processed document found — "
                "cannot supply a live execution ARN"
            )
    return skip


def run_group_matrix(ops, ctx, tokens, results, skip_fields=frozenset()):
    # Derived from MATRIX_PRINCIPALS rather than written out: the header said
    # "4 roles" while the deployment had five groups, which is the shape of the
    # defect this list is here to stop (#1065).
    print(
        f"\n=== GROUP MATRIX (unauth + {len(MATRIX_PRINCIPALS)} principals: "
        f"{', '.join(MATRIX_PRINCIPALS)}) ==="
    )
    for field, o in ops.items():
        groups = o["groups"]
        allowed = (
            ANY if groups == "ANY" else IAM if groups == "IAM_ONLY" else set(groups)
        )
        if field in skip_fields:
            _record(
                results,
                field,
                "*",
                "SKIP",
                False,
                "no live object reference available to drive this op",
                outcome="SKIP",
            )
            print(f"  {field:28s} SKIP (no live object reference)")
            continue
        # Skip conditional ops when the feature is off (404 for everyone).
        # NOTE: the probe below EXECUTES the op as Admin, so a `conditional`
        # op must never also be side-effectful/skip_allowed — probe with a
        # disallowed role instead if that combination ever appears.
        cond = o.get("conditional")
        skip_allowed = o.get("skip_allowed", False)
        if cond and skip_allowed:
            raise RuntimeError(
                f"{field}: 'conditional' + 'skip_allowed' is unsupported — "
                "the feature probe would execute the op as Admin."
            )
        if cond == "circuit_breaker" and not ctx.get("circuit_breaker"):
            st, et, *_ = call(ctx["api_base"], field, o["args"], tokens["Admin"])
            if _is_feature_absent_404(st, et):
                _record(
                    results,
                    field,
                    "*",
                    "SKIP",
                    False,
                    "circuit breaker disabled (404 for all)",
                    outcome="SKIP",
                )
                print(f"  {field:28s} SKIP (circuit breaker disabled)")
                continue
        if cond in ("feature_platform", "mcp", "workflows"):
            st, et, *_ = call(ctx["api_base"], field, o["args"], tokens["Admin"])
            if _is_feature_absent_404(st, et):
                what = {"feature_platform": "feature platform", "mcp": "MCP"}.get(
                    cond, "workflows"
                )
                _record(
                    results,
                    field,
                    "*",
                    "SKIP",
                    False,
                    f"{what} disabled (404 for all)",
                    outcome="SKIP",
                )
                print(f"  {field:28s} SKIP ({what} disabled)")
                continue

        cells = [field]
        # unauthenticated
        unauth = call(ctx["api_base"], field, o["args"], None)
        st, et, ib, rid = unauth
        # Already strict (401 exactly, not merely "denied"), but a call that never
        # completed is not a failed assertion about the authorizer — it is no
        # observation at all, and has to say so.
        why = inconclusive(st, et)
        ua_ok = (not why) and st == 401
        cells.append(f"UN={'401' if ua_ok else st}")
        _record(
            results,
            field,
            "unauth",
            st,
            ua_ok,
            f"INCONCLUSIVE: {why}" if why else "expect 401",
            et,
            ib,
            rid,
            gap=_inconclusive_gap(st) if why else None,
            outcome="ERROR" if why else None,
            # The unauth cell asserts a 401 from the route's Cognito authorizer,
            # which runs ahead of the dispatcher and therefore produces no label at
            # all. Recorded anyway, because a non-null value here would mean the
            # request reached the dispatcher — i.e. the authorizer did not
            # authenticate — which is worth seeing in the report.
            control=unauth.authz_control,
            message=unauth.message,
        )
        # The five group roles plus the caller in no group. Driven from
        # MATRIX_PRINCIPALS so a group added to the deployment is driven by adding
        # it in one place, rather than reported over a role set that is not the
        # deployment's.
        object_scoped = set(o.get("object_scoped_roles") or [])
        for role in MATRIX_PRINCIPALS:
            role_allowed = allowed not in (ANY, IAM) and role in allowed
            if skip_allowed and role_allowed:
                cells.append(f"{role[:2]}=skip")
                _record(
                    results,
                    field,
                    role,
                    "SKIP",
                    False,
                    "allowed-role call skipped (skip_allowed)",
                    outcome="SKIP",
                )
                continue
            res = call(ctx["api_base"], field, o["args"], tokens[role])
            st, et, ib, rid = res
            admits = role in object_scoped or allowed == ANY or role_allowed
            verdict = unscoped_denial_skip(ctx, role, res, admits, o)
            if verdict is None and role in object_scoped:
                verdict = classify_object_scoped(role, st, et, ib, res.authz_control)
            elif verdict is None:
                verdict = classify(role, allowed, st, et, ib, res.authz_control)
            cells.append(f"{role[:2]}={verdict.cell or verdict.detail}")
            _record(
                results,
                field,
                role,
                st,
                verdict.passed,
                verdict.detail,
                et,
                ib,
                rid,
                control=res.authz_control,
                message=res.message,
                # The operation's own known_gap wins if it has one; otherwise an
                # inconclusive cell carries the gap classify assigned it.
                gap=o.get("known_gap") or verdict.gap,
                outcome=verdict.outcome,
            )
        print("  " + " ".join(f"{c:16s}" for c in cells))


def run_scope_suite(ctx, tokens, results):
    """A config-version-scoped Author must be denied an out-of-scope version;
    an Admin (unrestricted) must not be. Denial is an in-band
    {success:false,error:{type:'Unauthorized'}} 200 body."""
    print("\n=== CONFIG-VERSION SCOPE ===")
    if "scoped" not in tokens:
        print("  SKIP (scoped user unavailable)")
        _record(
            results,
            "getConfigVersion",
            "scoped",
            "SKIP",
            False,
            "scoped user unavailable",
            outcome="SKIP",
        )
        return

    # scoped Author asks for an out-of-scope version -> must be denied
    st, et, ib, rid = call(
        ctx["api_base"],
        "getConfigVersion",
        {"versionName": OUT_OF_SCOPE_VERSION},
        tokens["scoped"],
    )
    # `inconclusive` first: a 5xx, an empty body or a dead connection is not a
    # denial, and reading "no Unauthorized marker" out of a body we could not read
    # is not evidence either way.
    why = inconclusive(st, et)
    denied = (not why) and (et == "Unauthorized" or ib == "Unauthorized" or st == 403)
    _record(
        results,
        "getConfigVersion",
        "scoped(out-of-scope)",
        st,
        denied,
        f"INCONCLUSIVE: {why}" if why else f"expect denial; got {st}/{et}/{ib}",
        et,
        ib,
        rid,
        gap=_inconclusive_gap(st) if why else None,
        outcome="ERROR" if why else None,
    )
    print(
        f"  scoped Author getConfigVersion('{OUT_OF_SCOPE_VERSION}') -> "
        f"{st}/{et or ib} ({'OK denied' if denied else 'LEAK'})"
    )

    # The discovery operations name a profile too, and save into it. Each cell asks
    # for the out-of-scope profile; before these operations were scope-checked,
    # startMultiDocDiscovery and uploadDiscoveryDocument answered 400 ("the default
    # profile is read-only") and uploadMultiDocDiscoveryZip 200 with an upload URL,
    # so every cell fails on a stack without the check. The arguments
    # are chosen so that no job starts and nothing is uploaded either way:
    # skipJobCreation keeps uploadDiscoveryDocument to a presign, and no zip is ever
    # PUT to the URL uploadMultiDocDiscoveryZip returns. autoDetectSections is not
    # probed here: refusing it needs a real allow-listed bucket, and with an empty
    # one the resolver answers 400 before the scope check in both builds. Its check
    # is covered by discovery_upload_resolver/test_profile_scope.py.
    for field, arguments in SCOPED_DISCOVERY_CELLS:
        st, et, ib, rid = call(ctx["api_base"], field, arguments, tokens["scoped"])
        why = inconclusive(st, et)
        denied = (not why) and (
            et == "Unauthorized" or ib == "Unauthorized" or st == 403
        )
        _record(
            results,
            field,
            "scoped(out-of-scope)",
            st,
            denied,
            f"INCONCLUSIVE: {why}" if why else f"expect denial; got {st}/{et}/{ib}",
            et,
            ib,
            rid,
            gap=_inconclusive_gap(st) if why else None,
            outcome="ERROR" if why else None,
        )
        print(
            f"  scoped Author {field}('{OUT_OF_SCOPE_VERSION}') -> "
            f"{st}/{et or ib} ({'OK denied' if denied else 'NOT REFUSED'})"
        )

    # Admin asks for the same version -> must NOT be denied
    st, et, ib, rid = call(
        ctx["api_base"],
        "getConfigVersion",
        {"versionName": OUT_OF_SCOPE_VERSION},
        tokens["Admin"],
    )
    # This arm asserted only "no Unauthorized marker", so a 500, an empty body or a
    # malformed one all passed it — the weakest shape in the file, because it is the
    # arm that is supposed to prove the control does not over-deny.
    why = inconclusive(st, et)
    ok = (not why) and not (et == "Unauthorized" or ib == "Unauthorized" or st == 403)
    _record(
        results,
        "getConfigVersion",
        "admin(unrestricted)",
        st,
        ok,
        f"INCONCLUSIVE: {why}" if why else f"expect allowed; got {st}/{et}/{ib}",
        et,
        ib,
        rid,
        gap=_inconclusive_gap(st) if why else None,
        outcome="ERROR" if why else None,
    )
    print(
        f"  Admin getConfigVersion('{OUT_OF_SCOPE_VERSION}') -> "
        f"{st} ({'OK allowed' if ok else 'WRONGLY DENIED'})"
    )

    # scoped list should not surface out-of-scope versions
    st, et, ib, rid = call(
        ctx["api_base"],
        "getConfigVersions",
        {},
        tokens["scoped"],
    )
    # The loosest arm of all: `et != "Unauthorized"` was satisfied by ANY status
    # with any body, including a 500 or one that failed to parse.
    why = inconclusive(st, et)
    ok = (not why) and et != "Unauthorized"
    _record(
        results,
        "getConfigVersions",
        "scoped(filtered)",
        st,
        ok,
        f"INCONCLUSIVE: {why}"
        if why
        else f"list returns (filtered) for scoped user; got {st}/{et}",
        et,
        ib,
        rid,
        gap=_inconclusive_gap(st) if why else None,
        outcome="ERROR" if why else None,
    )
    print(
        f"  scoped Author getConfigVersions -> {st} "
        f"({'OK' if ok else 'unexpectedly denied'})"
    )


#: The stack-managed name the create suite asks an Author to create. Refused
#: whether or not this stack deploys it: an existing managed profile is Admin-only,
#: and an absent one is a name a later stack update writes.
_MANAGED_PROFILE_NAME = "fake-w2"


def _profile_names(ctx, token):
    """The profile names ``token`` lists, or ``None`` when the list is unreadable."""
    st, body = call_body(ctx["api_base"], "getConfigVersions", {}, token)
    try:
        versions = (json.loads(body) or {}).get("versions")
    except Exception:  # noqa: BLE001 - reported by the caller as unreadable
        return None
    if st != 200 or not isinstance(versions, list):
        return None
    return {v.get("versionName") for v in versions if isinstance(v, dict)}


def _delete_profile_as_admin(ctx, tokens, name):
    st, body = call_body(
        ctx["api_base"], "deleteConfigVersion", {"versionName": name}, tokens["Admin"]
    )
    if st == 200 and _in_band_success(body):
        print(f"  removed {name}")
    else:
        print(
            f"  WARNING: could not remove {name} ({st} {body[:200]}); delete it as an Admin"
        )


def run_profile_create_suite(ctx, tokens, results):
    """Who may create a configuration profile (#2366).

    Four arms, each a real ``updateConfiguration`` Save as:

    * the unscoped **Author** creates a new profile, which the Admin then deletes;
    * the same Author is refused a **stack-managed name**;
    * the **scoped** Author, whose scope is one exact entry, is refused that very
      name (an exact entry grants no create) and a name outside it;
    * the scoped Author's Save as naming an out-of-scope **copyOf** source is
      refused for the source, before the source is read.

    On a stack that refuses an unscoped non-admin every profile
    (``ctx["unscoped_denied"]``: Strict isolation, or tenants granted from
    outside) the harness scopes the Author to :data:`MATRIX_SCOPE`
    (``ctx["matrix_scope"]``), so the first two arms exercise the create rule's
    pattern-scope branch rather than its unscoped one, and say so in their detail.
    Where it could not scope its users, those two arms are recorded as skipped and
    not called, since the scope check refuses that Author whatever the create rule
    says; the scoped arms run either way.

    The pattern-scoped case is also a unit-tested function of the name and the
    scope (``test_profile_create_rule.py``).
    """
    print("\n=== PROFILE CREATE ===")
    field = "updateConfiguration"
    admin_names = _profile_names(ctx, tokens["Admin"])
    if admin_names is None:
        print("  SKIP (the Admin could not list profiles)")
        _record(
            results,
            field,
            "author(create)",
            "SKIP",
            False,
            "profile list unreadable",
            outcome="SKIP",
        )
        return

    def save_as(token, name, extra=None):
        delta = {"saveAsVersion": True, "description": "api-rbac create probe"}
        delta.update(extra or {})
        return call(
            ctx["api_base"],
            field,
            {"versionName": name, "customConfig": json.dumps(delta)},
            token,
        )

    def expect(principal, res, want_allowed, what):
        st, et, ib, rid = res
        why = inconclusive(st, et)
        allowed = (
            (not why) and not _denied(st, et, ib) and _in_band_success(res.body or "")
        )
        denied = (not why) and _denied(st, et, ib)
        passed = allowed if want_allowed else denied
        _record(
            results,
            field,
            principal,
            st,
            passed,
            f"INCONCLUSIVE: {why}"
            if why
            else f"expect {'allowed' if want_allowed else 'denial'} ({what}); got {st}/{et}/{ib} {res.message[:160]}",
            et,
            ib,
            rid,
            control=res.authz_control,
            message=res.message or "",
            gap=_inconclusive_gap(st) if why else None,
            outcome="ERROR" if why else None,
        )
        print(
            f"  {principal}: {what} -> {st}/{et or ib} ({'OK' if passed else 'PROBLEM'})"
        )
        return allowed

    created = f"sectest-rbac-create-{uuid.uuid4().hex[:8]}"
    # With the matrix users scoped (seed_matrix_scopes) the Author reaches every
    # profile through its pattern scope, so its arms run.
    reason = None if ctx.get("matrix_scope") else ctx.get("unscoped_denied")
    author = (
        f"pattern-scoped Author ({ctx['matrix_scope']})"
        if ctx.get("matrix_scope")
        else "unscoped Author"
    )
    if reason:
        # The unscoped Author is refused every profile here, so neither of its arms
        # can show the create rule answering: the create would be refused and the
        # stack-managed name refused whatever the rule says. Not called, so nothing
        # is created either.
        for principal in ("author(create)", "author(stack-managed-name)"):
            _record(
                results,
                field,
                principal,
                "SKIP",
                False,
                f"skipped: {reason} - the unscoped Author is refused every "
                "configuration profile, so this arm cannot exercise the create rule",
                outcome="SKIP",
            )
        print(f"  SKIP unscoped Author arms (skipped: {reason})")
    elif expect(
        "author(create)",
        save_as(tokens["Author"], created),
        True,
        f"{author} creates '{created}'",
    ):
        names = _profile_names(ctx, tokens["Admin"]) or set()
        _record(
            results,
            field,
            "author(created-listed)",
            200,
            created in names,
            f"the created profile {'is' if created in names else 'is NOT'} listed",
        )
        _delete_profile_as_admin(ctx, tokens, created)

    managed_absent = _MANAGED_PROFILE_NAME not in admin_names
    if (
        not reason
        and expect(
            "author(stack-managed-name)",
            save_as(tokens["Author"], _MANAGED_PROFILE_NAME),
            False,
            f"{author} creates '{_MANAGED_PROFILE_NAME}'",
        )
        is True
        and managed_absent
    ):
        _delete_profile_as_admin(ctx, tokens, _MANAGED_PROFILE_NAME)

    if "scoped" not in tokens:
        print("  SKIP scoped arms (scoped user unavailable)")
        _record(
            results,
            field,
            "scoped(create)",
            "SKIP",
            False,
            "scoped user unavailable",
            outcome="SKIP",
        )
        return
    for name, what in (
        (SCOPE_VERSION, "exact scope entry grants no create"),
        (f"rbac-test-out-of-scope-{uuid.uuid4().hex[:6]}", "name outside the scope"),
    ):
        if expect(
            f"scoped(create {what})", save_as(tokens["scoped"], name), False, what
        ):
            _delete_profile_as_admin(ctx, tokens, name)
    res = save_as(tokens["scoped"], SCOPE_VERSION, {"copyOf": OUT_OF_SCOPE_VERSION})
    named_source = f"'{OUT_OF_SCOPE_VERSION}'" in (res.message or res.body or "")
    if expect(
        "scoped(copyOf out of scope)", res, False, "copyOf source outside the scope"
    ):
        _delete_profile_as_admin(ctx, tokens, SCOPE_VERSION)
    _record(
        results,
        field,
        "scoped(copyOf refused for the source)",
        res[0],
        named_source,
        "the refusal names the copyOf source"
        if named_source
        else f"the refusal does not name the copyOf source: {(res.message or res.body or '')[:160]}",
    )


#: The operation the document-bytes arm drives. The single-object presign rather
#: than ``getFileContents``, because it is the capability-issuing one — a refusal
#: that leaked here would hand out a URL carrying its own authorization for the
#: lifetime of the signature — and both reach the same
#: ``_parse_and_validate_one`` choke point, so one of them exercises the control.
_DOCUMENT_BYTES_FIELD = "getFilePresignedUrl"


def run_document_bytes_scope_suite(ctx, tokens, results):
    """The per-DOCUMENT scope on object bytes, and the label it declares.

    Its own suite rather than a fourth arm of :func:`run_scope_suite`, because its
    preconditions are different in kind: that one needs only the scoped user's
    token, this one needs a resolvable input bucket **and** a processed document in
    the stack, so it SKIPs where the other three still reach a verdict. Folding it
    in would make one suite answer two availability questions.

    The group matrix cannot assert this either. It drives these fields with the
    key of the document the harness seeds for the run (``seed_matrix_document``),
    which is in scope for every principal it drives: where isolation is off they
    are unscoped and ``document_scope.assert_document_in_scope`` is a documented
    no-op for them, and where the harness scopes its users (``seed_matrix_scopes``)
    the scope covers every profile, so the control admits them. Its cells are
    therefore judged on the group floor, and say nothing about a scoped caller's
    access to a document outside their scope, which is the assertion only this
    suite makes. That is also why ``object_scoped_roles:`` is the wrong vehicle for
    these fields: that key declares a ROLE the per-object control refuses, and the
    axis here is ``allowedConfigVersions``, not a group.

    Two arms, and both have to hold:

    * the **scoped** caller is refused a real document's bytes, and the refusal is
      labelled ``resource`` — the per-object control, positively attributed. An
      unattributed refusal is ``ERROR`` rather than ``PASS`` for the reason
      :func:`refusal_is_resource_level` is fail-closed: without the label this cell
      cannot tell the control it is testing from the resolver's own group check, so
      it established neither;
    * **Admin** is *not* refused the same URI. Without this arm the first one passes
      on a deployment that refuses the object to everybody — a broken bucket
      allow-list, an unwired tracking table — and reports the scope working. ⚠️ It
      asserts "not refused" rather than "served": a 400 `File not found`, which is
      what a tracking row outliving its S3 object produces, passes this arm. That is
      deliberate — the arm exists to rule out a blanket refusal, and requiring a 200
      would make it fail on a stack whose input bucket has been swept.

    No signed URL may appear anywhere in the refusal, and that is checked over the
    **whole response text** rather than over `errors[0].message`: the point of the
    control is that the capability is never minted, and a 403 carrying the URL in a
    top-level field or in a second `errors` entry would satisfy every status
    assertion above while handing over the object. It is the same response the label
    came from, which is why `ApiResult` carries the body.

    An inconclusive call carries ``_inconclusive_gap`` like every other arm in this
    file, so a 5xx is a WARN that still reports itself as having established
    nothing rather than an ERROR indistinguishable from a real refusal.
    """
    print("\n=== PER-DOCUMENT SCOPE ON OBJECT BYTES ===")
    if "scoped" not in tokens:
        print("  SKIP (scoped user unavailable)")
        _record(
            results,
            _DOCUMENT_BYTES_FIELD,
            "scoped(document bytes)",
            "SKIP",
            False,
            "scoped user unavailable",
            outcome="SKIP",
        )
        return

    bucket = _input_bucket(ctx)
    key = resolve_document_object_key(ctx, tokens) if bucket else None
    if not bucket or not key:
        why = (
            "could not resolve the input bucket"
            if not bucket
            else "no processed document found in this stack"
        )
        print(f"  SKIP ({why})")
        _record(
            results,
            _DOCUMENT_BYTES_FIELD,
            "scoped(document bytes)",
            "SKIP",
            False,
            f"per-document scope not exercised: {why}",
            outcome="SKIP",
        )
        return

    uri = f"s3://{bucket}/{key}"

    res = call(ctx["api_base"], _DOCUMENT_BYTES_FIELD, {"s3Uri": uri}, tokens["scoped"])
    st, et, ib, rid = res
    why = inconclusive(st, et)
    control = res.authz_control
    message = res.message or ""
    # Two markers, because either alone is reachable without the other: a URL built
    # from a VPC endpoint or a custom domain need not contain "s3", and an
    # unsigned bucket URL is not a capability. `X-Amz-Signature` is what makes a
    # presigned GET usable by whoever holds it.
    body = res.body or ""
    leaked = "https://" in body or "X-Amz-Signature" in body
    if why:
        detail, passed, outcome = f"INCONCLUSIVE: {why}", False, "ERROR"
    elif not _denied(st, et, ib):
        detail, passed, outcome = (
            f"NOT REFUSED ({st}/{et}/{ib}): the scoped caller was served another "
            "configuration profile's document bytes",
            False,
            None,
        )
    elif leaked:
        detail, passed, outcome = (
            "REFUSED but the response carries a signed URL, so the capability was "
            "minted anyway",
            False,
            None,
        )
    elif control == CONTROL_UNLABELLED:
        detail, passed, outcome = (
            "REFUSED but unattributed: this deployment sets no authzControl, so "
            "the per-object control cannot be told from the resolver's own group "
            "check — redeploy to evaluate this cell",
            False,
            "ERROR",
        )
    elif not refusal_is_resource_level(control):
        detail, passed, outcome = (
            f"REFUSED with authzControl={control!r}, not {CONTROL_RESOURCE!r}: a "
            "per-document refusal is a decision about the object the caller named "
            "and must declare itself (raise ResourceAccessDenied in "
            "document_scope), or an operator reads it as a group check",
            False,
            None,
        )
    else:
        detail, passed, outcome = (
            f"refused as {CONTROL_RESOURCE} with no URL in the body ({st}/{et})",
            True,
            None,
        )
    _record(
        results,
        _DOCUMENT_BYTES_FIELD,
        "scoped(out-of-scope document)",
        st,
        passed,
        detail,
        et,
        ib,
        rid,
        control=control,
        message=message,
        gap=_inconclusive_gap(st) if why else None,
        outcome=outcome,
    )
    print(
        f"  scoped Author {_DOCUMENT_BYTES_FIELD} (out-of-scope document) -> "
        f"{st}/{et or ib} control={control!r} ({'OK' if passed else 'PROBLEM'})"
    )

    res = call(ctx["api_base"], _DOCUMENT_BYTES_FIELD, {"s3Uri": uri}, tokens["Admin"])
    st, et, ib, rid = res
    why = inconclusive(st, et)
    ok = (not why) and not _denied(st, et, ib)
    _record(
        results,
        _DOCUMENT_BYTES_FIELD,
        "admin(unrestricted)",
        st,
        ok,
        f"INCONCLUSIVE: {why}"
        if why
        else "expect the same URI NOT refused an unrestricted caller; "
        f"got {st}/{et}/{ib}",
        et,
        ib,
        rid,
        control=res.authz_control,
        message=res.message,
        gap=_inconclusive_gap(st) if why else None,
        outcome="ERROR" if why else None,
    )
    print(
        f"  Admin {_DOCUMENT_BYTES_FIELD} (same document) -> {st} "
        f"({'OK allowed' if ok else 'WRONGLY DENIED — the first arm proves nothing'})"
    )


def run_token_negatives(ctx, tokens, results):
    """Malformed / tampered / missing tokens must all be rejected at the
    gateway (401)."""
    print("\n=== TOKEN NEGATIVES (expect 401) ===")
    good = tokens["Admin"]
    # tamper: flip a real byte of the decoded signature. NOTE: do NOT flip the
    # last base64url char of the signature segment — an RS256 signature is 256
    # bytes, whose base64url encoding ends on a char carrying only 2 significant
    # bits (the low bits are discarded padding). ~25% of tokens end in 'A', and
    # 'A'<->'B' differ only in a padding bit, so that "tamper" decodes to the
    # SAME signature bytes and is legitimately accepted (200) — a false failure.
    parts = good.split(".")
    tampered = good
    if len(parts) == 3:
        sig = parts[2]
        raw = bytearray(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)))
        raw[0] ^= 0x01  # flip a byte away from the padding tail
        new_sig = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
        tampered = f"{parts[0]}.{parts[1]}.{new_sig}"
    cases = {
        "no-token": None,
        "garbage": "not-a-jwt",
        "tampered-signature": tampered,
        "empty-bearer": "Bearer ",
    }
    for name, tok in cases.items():
        st, et, ib, rid = call(ctx["api_base"], "listDocuments", {}, tok)
        # The API Gateway Cognito authorizer rejects an unusable token with 401
        # (unauthorized) or 403 (forbidden) depending on how the failure is
        # surfaced (missing/blank credentials vs a token that fails validation).
        # Both mean "rejected at the gateway" — the only failure we care about
        # is the request being ALLOWED through (2xx) or reaching a resolver.
        # Already strict about the status, but a request that never reached the
        # gateway is not evidence that the gateway rejected the token.
        why = inconclusive(st, et)
        ok = (not why) and st in (401, 403)
        _record(
            results,
            "listDocuments",
            f"token:{name}",
            st,
            ok,
            f"INCONCLUSIVE: {why}" if why else f"expect 401/403; got {st}",
            et,
            ib,
            rid,
            gap=_inconclusive_gap(st) if why else None,
            outcome="ERROR" if why else None,
        )
        print(f"  {name:22s} -> {st} ({'OK' if ok else 'UNEXPECTED'})")


# ----------------------------------------------------------------------------
# Results / report
# ----------------------------------------------------------------------------
# The five outcomes a check can have. `passed` alone could not express the
# difference between "ran, and the call was refused as expected" and "could not be
# run", which is the distinction this harness exists to make.
#
#   PASS   the check ran and the API behaved as required
#   FAIL   the check ran and the API did not            -> non-zero exit
#   ERROR  the check could not be run (see `inconclusive`) -> non-zero exit,
#          unless registered against a known gap
#   SKIP   a precondition for the check is absent       -> exit 0, NOT a pass
#   WARN   a FAIL or ERROR registered against a known gap -> exit 0
_BLOCKING_OUTCOMES = ("FAIL", "ERROR")


def _derive_outcome(passed, gap, explicit):
    if explicit:
        return explicit
    if passed:
        return "PASS"
    return "WARN" if gap else "FAIL"


def _record(
    results,
    op,
    principal,
    status,
    passed,
    detail,
    et=None,
    in_band=None,
    request_id="",
    gap=None,
    outcome=None,
    control=CONTROL_UNLABELLED,
    message="",
):
    resolved = _derive_outcome(passed, gap, outcome)
    # A gap downgrades a FAIL/ERROR to a WARN; it never turns one into a pass.
    if gap and resolved in _BLOCKING_OUTCOMES:
        resolved = "WARN"
    results.append(
        {
            "op": op,
            "principal": principal,
            "http_status": status,
            "error_type": et,
            "in_band_error": in_band,
            # WHICH control refused, verbatim from the response
            # (`errors[0].authzControl`), or None when the response did not say —
            # which is the answer from a stack deployed before the label existed,
            # and from the in-band 200 denial the configuration and sync resolvers
            # use. Recorded on every row, not only on refusals, so a reader can see
            # at a glance whether this run could attribute refusals at all. A
            # report full of nulls means the distinction below was inert.
            "authz_control": control,
            # The refusal message, so triaging a 403 does not start with a
            # CloudWatch query. The dispatcher's own messages are fixed strings
            # naming the field and the required groups; a resolver's names the
            # control it applied.
            "authz_message": message,
            # Kept for report/consumer compatibility, but `outcome` is the field
            # that decides anything. A SKIP is NOT passed: counting an absent
            # precondition as a satisfied assertion is the same conflation as
            # counting a timeout as a refusal.
            "passed": resolved == "PASS",
            "outcome": resolved,
            # True when the check established nothing, INDEPENDENT of whether a
            # known gap downgraded it to a WARN. Registering a gap is a statement
            # about whether to block the gate, not a claim that the check ran.
            "inconclusive": _derive_outcome(passed, gap, outcome) == "ERROR",
            "detail": detail,
            "request_id": request_id,
            "known_gap": gap,
        }
    )


def _partition(results):
    """Split results by outcome. One definition, used by the report and the exit
    code, so the summary a reader sees and the number the process returns cannot
    disagree."""
    return {
        "pass": [r for r in results if r["outcome"] == "PASS"],
        "fail": [r for r in results if r["outcome"] == "FAIL"],
        "error": [r for r in results if r["outcome"] == "ERROR"],
        "skip": [r for r in results if r["outcome"] == "SKIP"],
        "warn": [r for r in results if r["outcome"] == "WARN"],
        "inconclusive": [r for r in results if r.get("inconclusive")],
    }


def hard_failures(results):
    """The results that must make the process exit non-zero.

    ERROR is in here with FAIL, deliberately. A check that could not be run has not
    established the property it exists to establish, and a run full of them is not a
    green run — which is exactly how a regression that made every operation time out
    would have reported success.
    """
    return [r for r in results if r["outcome"] in _BLOCKING_OUTCOMES]


def write_report(report_dir, ctx, results, known_gaps, stamp, account):
    d = Path(report_dir) / f"{ctx['stack']}-{stamp}"
    d.mkdir(parents=True, exist_ok=True)
    parts = _partition(results)
    # a failure that maps to a known gap is a WARN, not a hard failure
    hard_fails = hard_failures(results)
    gap_fails = parts["warn"]

    (d / "meta.json").write_text(
        json.dumps(
            {
                "stack": ctx["stack"],
                "region": ctx["region"],
                "account": account,
                "api_base": ctx["api_base"],
                "timestamp": stamp,
                "git_sha": _git_sha(),
                "circuit_breaker_enabled": ctx.get("circuit_breaker", False),
                # Which createUser[Admin] call ran: "real" (a user was created,
                # 200) or "validation-only" (refused by the resolver's format
                # check, 400), so a snapshot built from this report says why.
                "create_user_mode": (
                    "real" if real_create_requested() else "validation-only"
                ),
                "totals": {
                    "checks": len(results),
                    "passed": len(parts["pass"]),
                    "failed": len(parts["fail"]),
                    # Could not be run. Reported separately from `failed` because
                    # "the API let this through" and "we never found out" call for
                    # different work.
                    "errored": len(parts["error"]),
                    "skipped": len(parts["skip"]),
                    "hard_fail": len(hard_fails),
                    "gap_warn": len(gap_fails),
                },
            },
            indent=2,
        )
    )
    (d / "report.json").write_text(json.dumps({"results": results}, indent=2))
    (d / "report.md").write_text(
        _render_md(ctx, results, hard_fails, gap_fails, known_gaps, stamp, account)
    )
    print(f"\nReport written to {d}/")
    return len(hard_fails)


def _git_sha():
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
        ).stdout.strip()
    except Exception:
        return "unknown"


# Report glyphs keyed by outcome name. Bandit's hardcoded-password heuristic (B105)
# fires on the "PASS" key, which is a verdict label and not a credential — the same
# false positive the "pass" counter key in scripts/security/curate_results.py carries.
_OUTCOME_MARK = {  # nosec B105
    "PASS": "✅",
    "FAIL": "❌",
    "ERROR": "🛑",
    "SKIP": "⏭️",
    "WARN": "⚠️",
}


def _render_md(ctx, results, hard_fails, gap_fails, known_gaps, stamp, account):
    parts = _partition(results)
    lines = [
        "# API RBAC Test Report",
        "",
        f"- **Stack:** `{ctx['stack']}` ({ctx['region']}, account {account})",
        f"- **API base:** `{ctx['api_base']}`",
        f"- **Timestamp:** {stamp}",
        f"- **Git:** `{_git_sha()}`",
        f"- **Circuit breaker:** "
        f"{'enabled' if ctx.get('circuit_breaker') else 'disabled'}",
        "",
        f"**{len(parts['pass'])}/{len(results)} checks passed** — "
        f"{len(parts['fail'])} fail, {len(parts['inconclusive'])} could not be run, "
        f"{len(parts['skip'])} skipped, {len(gap_fails)} known-gap warning "
        f"({len(hard_fails)} hard fail).",
        "",
        "> A **skipped** check asserted nothing, and a check that **could not be "
        "run** (🛑 — a timeout, a dead connection, an unreadable body, a 5xx, or a "
        "refusal by a control other than the one the cell tests) established "
        "nothing. Neither is counted as a pass. A known gap downgrades either to a "
        "warning; it does not make it a pass.",
        "",
        "> **Control** is which control refused, from the response's "
        "`errors[0].authzControl`. `api-group-floor` is the field-level group "
        "check in `authz.py`; `resource` is a per-object control inside a resolver "
        "(a bucket allow-list, a session the caller does not own, a document "
        "selection out of scope) which refuses a caller whose GROUP was admitted; "
        "`resolver` is a resolver refusal that did not say which control it was, "
        "and is read strictly. An empty column means the response carried no "
        "label — a stack deployed before the label existed, the route's Cognito "
        "authorizer answering 401 ahead of the dispatcher, or an in-band 200 "
        'denial. Every 403 here was `errorType: "Unauthorized"` whichever '
        "control produced it, so this column is the only thing that tells a "
        "correct group refusal apart from a correct per-object one.",
        "",
    ]
    if parts["inconclusive"]:
        lines += [
            "## 🛑 Could not be run",
            "",
            "These establish nothing about the API's behaviour — a refusal and an "
            "inconclusive result are different outcomes. Rows with no gap id are "
            "hard failures.",
            "",
            "| Op | Principal | Status | Control | Detail | Gap | Request ID |",
            "|----|-----------|--------|---------|--------|-----|------------|",
        ]
        for r in parts["inconclusive"]:
            lines.append(
                f"| `{r['op']}` | {r['principal']} | {r['http_status']} | "
                f"{r.get('authz_control') or ''} | "
                f"{r['detail']} | {r['known_gap'] or ''} | `{r['request_id']}` |"
            )
        lines.append("")
    if parts["fail"]:
        lines += [
            "## ❌ Hard failures",
            "",
            "| Op | Principal | Status | Control | Detail | Request ID |",
            "|----|-----------|--------|---------|--------|------------|",
        ]
        for r in parts["fail"]:
            lines.append(
                f"| `{r['op']}` | {r['principal']} | {r['http_status']} | "
                f"{r.get('authz_control') or ''} | "
                f"{r['detail']} | `{r['request_id']}` |"
            )
        lines.append("")
    if gap_fails:
        lines += [
            "## ⚠️ Known-gap findings (accepted risk)",
            "",
            "| Op | Principal | Status | Gap | Detail |",
            "|----|-----------|--------|-----|--------|",
        ]
        for r in gap_fails:
            lines.append(
                f"| `{r['op']}` | {r['principal']} | {r['http_status']} | "
                f"{r['known_gap']} | {r['detail']} |"
            )
        lines.append("")
    lines += [
        "## Full matrix",
        "",
        "| Op | Principal | Status | Pass | Control | Detail | Request ID |",
        "|----|-----------|--------|------|---------|--------|------------|",
    ]
    for r in results:
        mark = _OUTCOME_MARK.get(r["outcome"], "❌")
        if r["outcome"] == "WARN" and r.get("inconclusive"):
            mark = "⚠️🛑"
        lines.append(
            f"| `{r['op']}` | {r['principal']} | {r['http_status']} | {mark} | "
            f"{r.get('authz_control') or ''} | "
            f"{r['detail']} | `{r['request_id']}` |"
        )
    lines += ["", "## Known gaps register", ""]
    for gid, g in sorted(known_gaps.items()):
        lines.append(f"- **{gid}** — {g.get('summary', '')}")
    lines.append("")
    return "\n".join(lines)


def _run_token_lifecycle(ctx, results):
    """Orchestrate the token expiry (2.3) + logout revocation (2.4) suites.

    Mints a FRESH token for USER_B (so signing it out doesn't disturb the other
    suites, which have already run), then:
      * expiry: if IDP_SECTEST_WAIT_EXPIRY is set, mint a token, sleep past its
        lifetime, and use it as the "expired" token; otherwise skip with a note
        (token validity is provider-configured — often 1h — too long for CI).
      * logout: global-sign-out USER_B and re-test its token.
    """
    logout_email = test_email(USER_B)
    logout_token = get_token(ctx, USER_B)

    expired_token = None
    wait = os.environ.get("IDP_SECTEST_WAIT_EXPIRY")
    if wait:
        try:
            secs = int(wait)
        except ValueError:
            secs = 0
        if secs > 0:
            print(f"\n[expiry] minting a token and waiting {secs}s for it to expire...")
            expired_token = get_token(ctx, USER_B)
            time.sleep(secs)

    sec.run_token_lifecycle_suite(
        ctx,
        call,
        _record,
        results,
        expired_token=expired_token,
        logout_token=logout_token,
        logout_email=logout_email,
        sign_out_fn=lambda email: global_sign_out(ctx, email),
    )


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def _run_mcp_suite(ctx, tokens, results):
    """The MCP cells (scripts/api_rbac_mcp.py), with this harness's role users."""
    import api_rbac_mcp
    import yaml

    with EXPECTATIONS_PATH.open() as fh:
        mcp_tools = yaml.safe_load(fh).get("mcp_tools") or {}
    api_rbac_mcp.run_mcp_suite(
        ctx,
        _record,
        results,
        mcp_tools,
        [*MATRIX_PRINCIPALS, SCOPED],
        test_email,
        TEST_PW,
        live_object_key=resolve_document_object_key(ctx, tokens),
        scoped_principal=SCOPED,
    )
    api_rbac_mcp.run_credential_cells(
        ctx,
        _record,
        results,
        tokens["Admin"],
        call_body,
        scope_version=SCOPE_VERSION,
        live_object_key=resolve_document_object_key(ctx, tokens),
    )


def main():
    ap = argparse.ArgumentParser(description="Live RBAC/auth test for the IDP API.")
    ap.add_argument("--stack-name", required=True)
    ap.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"),
    )
    ap.add_argument("--report-dir", help="write report.json/.md/meta.json here")
    ap.add_argument("--setup-only", action="store_true")
    ap.add_argument("--teardown-only", action="store_true")
    ap.add_argument("--no-teardown", action="store_true")
    args = ap.parse_args()
    if not args.region:
        ap.error("--region is required (or set AWS_REGION / AWS_DEFAULT_REGION)")

    ops, known_gaps = load_expectations()
    ctx = resolve_stack(args.stack_name, args.region)
    ctx["unscoped_denied"] = detect_unscoped_denial(args.stack_name, args.region)
    print(f"Stack: {args.stack_name} ({args.region})")
    if ctx["unscoped_denied"]:
        print(
            f"NOTE: {ctx['unscoped_denied']}: an unscoped non-admin is refused every "
            f"profile, so the harness scopes its users to {MATRIX_SCOPE} for the run"
        )
    print(f"UI user pool: {ctx['user_pool']}  client: {ctx['client']}")
    print(f"API base: {ctx['api_base']}")
    print(f"UsersTable: {ctx['users_table']}  circuit_breaker={ctx['circuit_breaker']}")

    if args.teardown_only:
        teardown_users(ctx)
        restore_auth_flows(ctx)
        return 0
    if args.setup_only:
        setup_users(ctx, ops)
        print(f"Setup-only: test-user password is {TEST_PW}")
        return 0

    try:
        # setup inside the try so a mid-setup failure still tears down the
        # users already created and reverts the app-client auth flows.
        setup_users(ctx, ops)
        # Every matrix principal, including the groupless one. A missing token is
        # fatal rather than a skipped row: a principal the matrix declares and does
        # not drive is the defect #1065 is about, so it must not be reachable by a
        # token that failed to mint.
        tokens = {r: get_token(ctx, r) for r in MATRIX_PRINCIPALS}
        st = get_token(ctx, SCOPED)
        if st and len(st) > 100:
            tokens["scoped"] = st
        for r in MATRIX_PRINCIPALS:
            if not tokens[r] or len(tokens[r]) < 100:
                print(f"ERROR: failed to mint token for {r}")
                return 2

        # Second user for IDOR (checklist 2.1). Minted alongside the roles.
        ub = get_token(ctx, USER_B)
        if ub and len(ub) > 100:
            tokens["userB"] = ub

        results = []
        skip_fields = apply_dynamic_args(ops, ctx, tokens)
        run_group_matrix(ops, ctx, tokens, results, skip_fields)
        run_scope_suite(ctx, tokens, results)
        run_profile_create_suite(ctx, tokens, results)
        run_document_bytes_scope_suite(ctx, tokens, results)
        run_token_negatives(ctx, tokens, results)
        _run_mcp_suite(ctx, tokens, results)

        # --- Mandatory security-focused test cases (checklist 2.1-4) ---------
        # These run AFTER the RBAC matrix. The logout test globally signs out a
        # dedicated user (UserB), so it must run last (its token is consumed).
        sec.run_idor_suite(
            ctx,
            _record,
            results,
            tokens,
            seed_fn=lambda jid, marker: seed_agent_job(ctx, jid, marker),
            call_body=call_body,
        )
        sec.run_inbox_idor_suite(
            ctx,
            _record,
            results,
            tokens,
            seed_fn=lambda nid, marker: seed_inbox_message(ctx, nid, marker),
            call_body=call_body,
            cleanup_fn=lambda nid: cleanup_inbox_message(ctx, nid),
        )
        sec.run_review_queue_idor_suite(
            ctx,
            _record,
            results,
            seed_fn=lambda: seed_review_item(ctx),
            call_body=call_body,
            cleanup_fn=lambda seeded: cleanup_review_item(ctx, seeded),
        )
        # After run_group_matrix on purpose: its listUsers[Admin] call runs the
        # Cognito sync, which would back-fill a pointer for a row seeded earlier.
        sec.run_scoped_reviewer_suite(
            ctx,
            _record,
            results,
            tokens,
            seed_fn=lambda: seed_scoped_reviewer(ctx),
            call_body=call_body,
            cleanup_fn=lambda seeded: cleanup_scoped_reviewer(ctx, seeded),
            claims_fn=_jwt_claims,
            pointer_fn=lambda sub: scoped_reviewer_pointer_exists(ctx, sub),
        )
        sec.run_chat_session_idor_suite(
            ctx,
            _record,
            results,
            tokens,
            seed_fn=lambda sid, marker: seed_chat_session(
                ctx, sid, marker, tokens["Admin"]
            ),
            call_body=call_body,
            # Every request is signed with User B's own Identity Pool credentials,
            # so the IAM check passes and what is measured is the endpoint's own.
            stream_fn=lambda path, body, token: stream_post(
                ctx, path, body, token, tokens["userB"]
            ),
            cleanup_fn=lambda sid: cleanup_chat_session(ctx, sid),
        )
        sec.run_deleted_resource_suite(
            ctx, call, _record, results, tokens, call_body=call_body
        )
        strict_input = os.environ.get("IDP_SECTEST_STRICT_INPUT", "").lower() in (
            "1",
            "true",
            "yes",
        )
        sec.run_input_validation_suite(
            ctx, call, _record, results, tokens, strict=strict_input
        )
        sec.run_caller_supplied_ref_suite(
            ctx,
            _record,
            results,
            tokens,
            live_execution_arn=ctx.get("live_execution_arn"),
            call=call,
        )
        sec.run_tls_suite(ctx, _record, results)
        _run_token_lifecycle(ctx, results)

        # One definition of "blocking", shared with the report, so the summary a
        # reader sees and the code the process returns cannot disagree.
        parts = _partition(results)
        hard_fails = hard_failures(results)
        gap_fails = parts["warn"]

        print("\n=== RESULT ===")
        for r in parts["fail"]:
            print(f"  ✗ {r['op']}[{r['principal']}]: {r['detail']}")
        for r in parts["error"]:
            print(f"  🛑 {r['op']}[{r['principal']}]: {r['detail']}")
        for r in gap_fails:
            print(f"  ⚠ {r['op']}[{r['principal']}]: {r['detail']} [{r['known_gap']}]")
        print(
            f"{len(results)} checks: {len(parts['pass'])} passed, "
            f"{len(parts['fail'])} failed, "
            f"{len(parts['inconclusive'])} could not be run, "
            f"{len(parts['skip'])} skipped, {len(gap_fails)} known-gap warn "
            f"({len(hard_fails)} hard fail)"
        )
        if parts["inconclusive"]:
            print(
                "  NOTE: a check that could not be run establishes nothing. It is "
                "not a pass, and unless it is registered against a known gap it "
                "fails this gate."
            )

        if args.report_dir:
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            account = aws(
                "sts", "get-caller-identity", "--query", "Account", "--output", "text"
            )
            write_report(args.report_dir, ctx, results, known_gaps, stamp, account)

        if not hard_fails:
            print("ALL HARD CHECKS PASSED")
        return 1 if hard_fails else 0
    finally:
        # Always remove any agent-job rows the IDOR suite seeded (independent of
        # --no-teardown, which only preserves the Cognito users for debugging).
        cleanup_seeded_agent_jobs(ctx)
        cleanup_seeded_discovery_jobs(ctx)
        cleanup_seeded_matrix_document(ctx)
        cleanup_seeded_inbox_messages(ctx)
        cleanup_author_profile(ctx)
        if args.no_teardown:
            print(f"--no-teardown: keeping test users (password: {TEST_PW})")
        else:
            teardown_users(ctx)
        # ALWAYS revert the app client's auth flows — --no-teardown only
        # keeps the test users, never the widened auth-flow setting.
        restore_auth_flows(ctx)


if __name__ == "__main__":
    sys.exit(main())
