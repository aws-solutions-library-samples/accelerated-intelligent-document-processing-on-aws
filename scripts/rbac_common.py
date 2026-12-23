#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Shared primitives for driving the IDP UI REST API against a deployed stack.

Extracted from scripts/test_api_rbac.py so more than one caller can reuse the
same stack-resolution and Cognito-token logic without drifting:

  * scripts/test_api_rbac.py         — the dynamic RBAC/authorization matrix
  * scripts/sdlc/codebuild_deployment.py::validate_zap_dast — the ZAP DAST probe

Both need to (a) resolve the UI Cognito pool/client + REST API base URL from a
CloudFormation stack, and (b) mint a real Cognito ID token by temporarily
enabling ADMIN_USER_PASSWORD_AUTH on the app client and restoring the original
auth flows afterward. Keeping that in one place means a change to the stack
shape (output key names, resource logical ids) is fixed once.

Requires: awscli v2 on PATH, boto3, and this checkout's ``idp_common`` importable
(``make setup``, or the first-party PYTHONPATH the ``make`` targets pin);
credentials with Cognito admin + CloudFormation read (the deploy-account creds
are enough).
"""

import json
import os
import subprocess
import time
from pathlib import Path

# Prefer AWS CLI v2 if installed at the standard location (the ambient `aws` on
# PATH may be a v1 shim that lacks flags like --no-cli-pager). Overridable via
# AWS_CLI_BIN.
AWS_BIN = os.environ.get("AWS_CLI_BIN") or (
    "/usr/local/bin/aws" if Path("/usr/local/bin/aws").exists() else "aws"
)

_REPO_ROOT = Path(__file__).resolve().parent.parent


def template_group_names(template_path=None):
    """Every Cognito group ``template.yaml`` creates, ``Admin`` first, then sorted.

    The one place harnesses get their role list from, so a new group joins every
    matrix and session tool without anyone editing a hardcoded list. It reuses
    ``generate_api_rbac_manifest.cognito_group_names``, the extraction the
    dispatcher's manifest is built with, loaded by path.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_rbac_manifest_generator",
        _REPO_ROOT / "scripts" / "sdlc" / "generate_api_rbac_manifest.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = Path(template_path or _REPO_ROOT / "template.yaml").read_text()
    return sorted(module.cognito_group_names(text), key=lambda n: (n != "Admin", n))


# The one auth flow the token helpers add (and always remove) on the UI app
# client so admin-initiate-auth can mint a token with just a username/password.
ADMIN_AUTH_FLOW = "ALLOW_ADMIN_USER_PASSWORD_AUTH"


# CloudFormation resource lookups go through boto3 rather than the CLI so that
# the SDK's hook can answer them for a Terraform deployment (its stack is a
# label, and the resources are in its directory); see
# lib/idp_sdk/idp_sdk/_core/terraform_stack.py. For a CloudFormation stack the
# result is the same as the CLI's.
_CFN_VIA_SDK = {
    "list-stack-resources": "list_stack_resources",
    "describe-stack-resource": "describe_stack_resource",
    "describe-stack-resources": "describe_stack_resources",
    "describe-stacks": "describe_stacks",
}


def _cfn_via_sdk(args, region):
    import boto3
    import jmespath

    try:
        # Importing the SDK attaches its Terraform-deployment hook to every
        # CloudFormation client created afterwards.
        import idp_sdk  # noqa: F401
    except ImportError:
        pass
    op = _CFN_VIA_SDK[args[1]]
    opts = dict(zip(args[2::2], args[3::2]))
    params = {"StackName": opts["--stack-name"]}
    if "--logical-resource-id" in opts:
        params["LogicalResourceId"] = opts["--logical-resource-id"]
    client = boto3.client("cloudformation", region_name=region)
    if op == "list_stack_resources":
        summaries = []
        for page in client.get_paginator(op).paginate(**params):
            summaries.extend(page["StackResourceSummaries"])
        result = {"StackResourceSummaries": summaries}
    else:
        result = getattr(client, op)(**params)
        result.pop("ResponseMetadata", None)
    # The CLI prints timestamps as ISO strings.
    result = json.loads(json.dumps(result, default=str))
    if "--query" in opts:
        result = jmespath.search(opts["--query"], result)
    if opts.get("--output") == "text":
        if result is None:
            return "None"
        if isinstance(result, list):
            return "\t".join("None" if r is None else str(r) for r in result)
        return str(result)
    return result


def aws(*args, region=None):
    """Run an AWS CLI command. Returns parsed JSON, or the raw string for
    `--output text`. Raises RuntimeError on a non-zero exit."""
    if len(args) >= 2 and args[0] == "cloudformation" and args[1] in _CFN_VIA_SDK:
        try:
            return _cfn_via_sdk(args, region)
        except Exception as exc:  # noqa: BLE001 - same contract as the CLI path
            raise RuntimeError(f"aws {' '.join(args)} failed: {exc}") from exc
    cmd = [AWS_BIN, *args]
    if region:
        cmd += ["--region", region]
    res = subprocess.run(cmd, capture_output=True, text=True)  # nosec B603
    if res.returncode != 0:
        raise RuntimeError(f"aws {' '.join(args)} failed: {res.stderr.strip()}")
    out = res.stdout.strip()
    if "--output" in args and args[args.index("--output") + 1] == "text":
        return out
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        return out


def resolve_stack(stack, region):
    """Resolve UI pool/client + REST API base URL + UsersTable from the stack.

    Returns a ctx dict:
      {stack, region, user_pool, client, api_base, users_table, circuit_breaker}

    api_base is the nested APIRESOLVERSTACK's HttpApiEndpoint output, e.g.
    https://<id>.execute-api.<region>.amazonaws.com/api — the base that the UI
    dispatcher serves POST /op/{field} under.
    """

    def phys(logical, stk=stack):
        return aws(
            "cloudformation",
            "list-stack-resources",
            "--stack-name",
            stk,
            "--query",
            f"StackResourceSummaries[?LogicalResourceId=='{logical}']"
            ".PhysicalResourceId",
            "--output",
            "text",
            region=region,
        )

    user_pool = phys("UserPool")
    client = phys("UserPoolClient")
    api_stack = phys("APIRESOLVERSTACK")
    users_table = phys("UsersTable")
    if not (user_pool and client and api_stack):
        raise RuntimeError(
            "Could not resolve UI Cognito/API resources — is this an IDP stack "
            "with the UI enabled?"
        )
    api_base = aws(
        "cloudformation",
        "describe-stacks",
        "--stack-name",
        api_stack,
        "--query",
        "Stacks[0].Outputs[?OutputKey=='HttpApiEndpoint'].OutputValue",
        "--output",
        "text",
        region=region,
    )
    # Detect feature toggles so conditional ops are handled, not mis-failed.
    cb_enabled = bool(phys("CircuitBreakerResolverFunction", api_stack))
    return {
        "stack": stack,
        "region": region,
        "user_pool": user_pool,
        "client": client,
        "api_base": api_base,
        "users_table": users_table,
        "circuit_breaker": cb_enabled,
    }


# ----------------------------------------------------------------------------
# App-client auth-flow management (capture-and-restore)
# ----------------------------------------------------------------------------
def _cognito(ctx):
    """A boto3 ``cognito-idp`` client in the stack's region.

    The app-client read and write go through boto3 rather than the CLI on
    purpose: the fields sent back to UpdateUserPoolClient are chosen from the
    SDK model that parsed the describe response, and the CLI bundles its own
    botocore whose model can differ from the Python one. Both calls therefore
    stay in one SDK. boto3 resolves credentials through the same chain the CLI
    does (environment, ``AWS_PROFILE``, shared files, instance role).
    """
    import boto3

    return boto3.client("cognito-idp", region_name=ctx["region"])


def get_auth_flows(ctx):
    try:
        client = _cognito(ctx).describe_user_pool_client(
            UserPoolId=ctx["user_pool"], ClientId=ctx["client"]
        )["UserPoolClient"]
    except Exception as exc:  # noqa: BLE001 - same contract as aws()
        raise RuntimeError(f"describe-user-pool-client failed: {exc}") from exc
    return list(client.get("ExplicitAuthFlows") or [])


def set_auth_flows(ctx, flows):
    """Change ONLY the app client's auth flows, preserving everything else.

    UpdateUserPoolClient is a full replace, not a patch: any property omitted
    from the request is cleared. Sending just the auth flows therefore wiped
    ReadAttributes, WriteAttributes, SupportedIdentityProviders, CallbackURLs,
    LogoutURLs, AllowedOAuthFlows/Scopes and the token validities off the UI
    app client every time the harness minted a token — which
    * broke the Web UI's hosted-UI login (no callback URLs, no OAuth flows),
    * broke external IdP federation (no supported providers), and
    * removed the WriteAttributes restriction that keeps end users from writing
      attributes the application never writes.
    CloudFormation does not repair it on the next deploy either: the client
    resource is unchanged in the template, so the stack update skips it and the
    out-of-band edit survives.

    So read the current client, change one field, and send back exactly the
    fields the update accepts, per the SDK model
    (``idp_common.cognito_user_pool_client``). A fixed list of read-only fields
    to drop broke when Cognito started returning ``ClientType``.
    """
    from idp_common.cognito_user_pool_client import (
        update_user_pool_client_preserving,
    )

    try:
        update_user_pool_client_preserving(
            _cognito(ctx),
            ctx["user_pool"],
            ctx["client"],
            ExplicitAuthFlows=list(flows),
        )
    except Exception as exc:  # noqa: BLE001 - same contract as aws()
        raise RuntimeError(f"update-user-pool-client failed: {exc}") from exc


def enable_admin_auth(ctx):
    """Add ALLOW_ADMIN_USER_PASSWORD_AUTH to the app client, remembering the
    client's original flows so restore_auth_flows() can put back exactly what
    the operator had (not a hardcoded guess)."""
    flows = get_auth_flows(ctx)
    ctx["orig_auth_flows"] = flows
    if ADMIN_AUTH_FLOW not in flows:
        set_auth_flows(ctx, [*flows, ADMIN_AUTH_FLOW])


def restore_auth_flows(ctx):
    """Revert the app client's auth flows. With the originals captured this
    run, restore them verbatim; otherwise strip only the flag we add, leaving
    all other flows untouched."""
    orig = ctx.get("orig_auth_flows")
    if orig:
        set_auth_flows(ctx, orig)
        return
    cur = get_auth_flows(ctx)
    if ADMIN_AUTH_FLOW in cur:
        set_auth_flows(ctx, [f for f in cur if f != ADMIN_AUTH_FLOW])


# ----------------------------------------------------------------------------
# Generic Cognito user + token helpers
# ----------------------------------------------------------------------------
def template_capability_group_names(template_path=None):
    """Every capability group ``template.yaml`` creates (``PiiRevealer``), sorted.

    A capability group grants a permission on top of a role and is no role itself,
    so :func:`template_group_names` leaves it out; this is its complement, from the
    same extraction.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_rbac_manifest_generator",
        _REPO_ROOT / "scripts" / "sdlc" / "generate_api_rbac_manifest.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = Path(template_path or _REPO_ROOT / "template.yaml").read_text()
    return sorted(module.capability_group_names(text))


def create_cognito_user(ctx, email, group, password):
    """Create a confirmed Cognito user with a permanent password and add it to
    a group. admin-create-user is tolerant of a pre-existing user: a caller with a
    random per-run email rarely meets one, and ``ux_test_session.py``'s long-lived
    setup meets one on purpose, after the stack's createUser made the user, to give
    it a known permanent password. The password and group steps are idempotent.

    ``group=None`` (or ``""``) creates the user and adds it to **no** group. That
    is a real principal this user pool produces rather than a test convenience:
    with ``AllowedSignUpEmailDomain`` set the pool permits self-service sign-up, so
    anyone at that domain holds a valid token whose ``cognito:groups`` claim is
    empty, and a half-finished onboarding leaves the same thing behind. It is the
    caller the ``ANY_GROUP`` policy exists to refuse.

    ⚠️ A groupless user is only groupless if the group add really was skipped, and
    a caller that silently acquired a group would make every refusal assertion
    about it pass for the wrong reason. Callers should read the membership back
    with :func:`cognito_groups_for_user` rather than trusting this.
    """
    subprocess.run(  # nosec B603 - admin-create-user may 'fail' if user exists
        [
            AWS_BIN,
            "cognito-idp",
            "admin-create-user",
            "--user-pool-id",
            ctx["user_pool"],
            "--username",
            email,
            "--message-action",
            "SUPPRESS",
            "--region",
            ctx["region"],
            "--user-attributes",
            f"Name=email,Value={email}",
            "Name=email_verified,Value=true",
        ],
        capture_output=True,
        text=True,
    )
    aws(
        "cognito-idp",
        "admin-set-user-password",
        "--user-pool-id",
        ctx["user_pool"],
        "--username",
        email,
        "--password",
        password,
        "--permanent",
        region=ctx["region"],
    )
    if not group:
        return
    aws(
        "cognito-idp",
        "admin-add-user-to-group",
        "--user-pool-id",
        ctx["user_pool"],
        "--username",
        email,
        "--group-name",
        group,
        region=ctx["region"],
    )


def cognito_groups_for_user(ctx, email):
    """The group names this user actually holds, read back from the pool.

    Used to verify what :func:`create_cognito_user` produced, in both directions: a
    groupless principal must hold none, and a role principal must hold exactly the
    one it was created for. ``admin-add-user-to-group`` is a separate API call from
    ``admin-create-user``, so "created" and "in the intended group" are two facts,
    and an authorization matrix that assumes the second from the first reports the
    wrong role's verdict under the right role's name.

    Raises on a failed read rather than returning an empty list: "no groups" is the
    exact answer a groupless check wants to see, so handing it back for a call that
    did not complete would be the one wrong default available here.
    """
    resp = aws(
        "cognito-idp",
        "admin-list-groups-for-user",
        "--user-pool-id",
        ctx["user_pool"],
        "--username",
        email,
        region=ctx["region"],
    )
    return sorted(
        str(g.get("GroupName") or "") for g in (resp or {}).get("Groups") or []
    )


def delete_cognito_user(ctx, email):
    """Delete a Cognito user. Best-effort (never raises) so it is safe in a
    teardown/finally path."""
    subprocess.run(  # nosec B603
        [
            AWS_BIN,
            "cognito-idp",
            "admin-delete-user",
            "--user-pool-id",
            ctx["user_pool"],
            "--username",
            email,
            "--region",
            ctx["region"],
        ],
        capture_output=True,
        text=True,
    )


# UpdateUserPoolClient is eventually consistent: the client describes with the
# new flow at once, but AdminInitiateAuth can still answer "Auth flow not
# enabled for this client" for a few seconds after enable_admin_auth. The
# nightly of 2026-10-29 failed Step 12 on exactly that, on the first token
# minted, with every authorization assertion still unrun. Only that one
# message is retried — anything else (a wrong password, a missing user) is a
# real failure and raises at once — and the wait is bounded, so a flow that
# genuinely never took effect still fails, just later.
AUTH_FLOW_NOT_PROPAGATED = "Auth flow not enabled for this client"
AUTH_FLOW_RETRY_DELAYS = (1, 2, 4, 8, 15, 30)


def _admin_initiate_auth(ctx, email, password, query, *extra):
    args = (
        "cognito-idp",
        "admin-initiate-auth",
        "--user-pool-id",
        ctx["user_pool"],
        "--client-id",
        ctx["client"],
        "--auth-flow",
        "ADMIN_USER_PASSWORD_AUTH",
        "--auth-parameters",
        f"USERNAME={email},PASSWORD={password}",
        "--query",
        query,
        *extra,
    )
    for delay in (*AUTH_FLOW_RETRY_DELAYS, None):
        try:
            return aws(*args, region=ctx["region"])
        except RuntimeError as exc:
            if delay is None or AUTH_FLOW_NOT_PROPAGATED not in str(exc):
                raise
            print(
                f"  auth flow not yet active on {ctx['client']}; retrying in {delay}s"
            )
            time.sleep(delay)
    raise AssertionError("unreachable")


def get_id_token(ctx, email, password):
    """Mint a Cognito ID token via ADMIN_USER_PASSWORD_AUTH. The app client must
    already have ALLOW_ADMIN_USER_PASSWORD_AUTH enabled (see enable_admin_auth).
    The ID token is the bearer the API Gateway COGNITO_USER_POOLS authorizer
    expects in the raw `Authorization` header (no `Bearer ` prefix)."""
    return _admin_initiate_auth(
        ctx, email, password, "AuthenticationResult.IdToken", "--output", "text"
    )


def get_auth_result(ctx, email, password):
    """Mint a full auth result (IdToken + AccessToken + RefreshToken) via
    ADMIN_USER_PASSWORD_AUTH. Used by the token-lifecycle security tests, which
    need the AccessToken (for global-sign-out revocation checks) alongside the
    IdToken (the API bearer). Returns the AuthenticationResult dict, or {} on
    failure."""
    res = _admin_initiate_auth(ctx, email, password, "AuthenticationResult")
    return res or {}


def global_sign_out(ctx, email):
    """Globally sign a user out (admin-user-global-sign-out). Revokes the user's
    refresh tokens and, per Cognito docs, marks issued access/ID tokens for
    revocation checking. Best-effort — used by the logout-revocation security
    test to observe whether previously-issued tokens remain accepted."""
    return aws(
        "cognito-idp",
        "admin-user-global-sign-out",
        "--user-pool-id",
        ctx["user_pool"],
        "--username",
        email,
        region=ctx["region"],
    )
