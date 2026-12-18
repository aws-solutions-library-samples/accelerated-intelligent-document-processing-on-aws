# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The MCP credential manager Lambda: Admin-only routing, the scoped-Admin rule, and
the scheduled sweep.

The credential operations themselves are covered against moto in
``test_mcp_credentials.py``; here they are recorders, so what is under test is
which caller reaches them and with what arguments.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

MANAGER = Path(__file__).resolve().parent / "index.py"


class _Sent(list):
    """``(status, physical id)`` of every response the contract sent."""

    def __init__(self, harness):
        super().__init__()
        self.harness = harness

    def _rows(self):
        return [(r.status, r.physical_id) for r in self.harness.responses]

    def __eq__(self, other):
        return self._rows() == other

    def __repr__(self):
        return repr(self._rows())


@pytest.fixture
def manager(monkeypatch):
    spec = importlib.util.spec_from_file_location("mcp_manager_index", MANAGER)
    module = importlib.util.module_from_spec(spec)
    sys.modules["mcp_manager_index"] = module
    spec.loader.exec_module(module)
    calls = []

    def recorder(name):
        def fn(*args, **kwargs):
            calls.append((name, args[1:] if len(args) > 1 else (), kwargs))
            return {"ok": name}

        return fn

    for name in (
        "list_credentials",
        "create_credential",
        "update_credential",
        "rotate_credential",
        "revoke_credential",
        "set_credential_tenant",
        "sweep",
        "revoke_all",
        "run_task",
    ):
        monkeypatch.setattr(module.mc, name, recorder(name))
    rows = {}
    monkeypatch.setattr(module.mc, "get_row", lambda _t, cid: rows.get(cid))
    tenants = [
        {"tenantId": "acme", "profilePattern": "acme-*"},
        {"tenantId": "globex", "profilePattern": "globex-*"},
    ]
    built = []

    made = []

    def fake_services(**kw):
        built.append(kw)
        made.append(SimpleNamespace(table=None, tenants=lambda: tenants, **kw))
        return made[-1]

    monkeypatch.setattr(module, "services", fake_services)
    own = {"scope": None}
    monkeypatch.setattr(module, "admin_scope", lambda _claims: own["scope"])
    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    sent = _Sent(harness)
    yield SimpleNamespace(
        module=module,
        calls=calls,
        rows=rows,
        own=own,
        sent=sent,
        built=built,
        made=made,
        harness=harness,
    )
    sys.modules.pop("mcp_manager_index", None)


def event(field, groups=("Admin",), **arguments):
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "admin@example.com"}
        },
    }


@pytest.mark.parametrize(
    "field",
    [
        "listMcpCredentials",
        "createMcpCredential",
        "updateMcpCredential",
        "rotateMcpCredential",
        "revokeMcpCredential",
        "setMcpCredentialTenant",
    ],
)
@pytest.mark.parametrize("groups", [("Author",), ("Viewer",), (), ("Reviewer",)])
def test_every_operation_is_admin_only(manager, field, groups):
    with pytest.raises(PermissionError, match="Admin"):
        manager.module.handler(event(field, groups=groups, clientId="c"), None)
    assert manager.calls == []


def test_an_unknown_operation_is_refused(manager):
    with pytest.raises(ValueError, match="Unknown operation"):
        manager.module.handler(event("deleteEverything"), None)


def test_create_passes_the_request_and_the_acting_admin(manager):
    manager.module.handler(
        event(
            "createMcpCredential",
            name="nightly",
            role="Viewer",
            allowedConfigVersions=["acme-*"],
            expiresInDays=30,
        ),
        None,
    )
    ((name, _args, kwargs),) = manager.calls
    assert name == "create_credential"
    assert kwargs["actor"] == "admin@example.com"
    assert kwargs["allowed_config_versions"] == ["acme-*"]
    assert kwargs["expires_in_days"] == 30 and kwargs["write_tools"] is False


def test_the_schedule_runs_the_sweep(manager):
    manager.module.handler(
        {"source": "aws.events", "detail-type": "Scheduled Event"}, None
    )
    assert [c[0] for c in manager.calls] == ["sweep"]


def test_a_scheduled_looking_event_from_the_api_is_not_a_sweep(manager):
    """The dispatcher builds the resolver event from the request; a request body
    claiming to be a schedule still arrives as an operation, never as a sweep."""
    e = event("listMcpCredentials")
    e["arguments"] = {"source": "aws.events"}
    manager.module.handler(e, None)
    assert [c[0] for c in manager.calls] == ["list_credentials"]


# --- the scoped Admin ------------------------------------------------------------


@pytest.mark.parametrize(
    "requested,allowed",
    [
        (["acme-invoices"], True),
        (["acme-*"], True),
        (["acme-eu-*"], False),
        (["globex-w2"], False),
        (None, False),
    ],
)
def test_a_scoped_admin_grants_only_inside_their_scope(manager, requested, allowed):
    manager.own["scope"] = ["acme-*"]
    e = event(
        "createMcpCredential", name="n", role="Viewer", allowedConfigVersions=requested
    )
    if allowed:
        manager.module.handler(e, None)
        assert manager.calls
    else:
        with pytest.raises(PermissionError, match="Unauthorized"):
            manager.module.handler(e, None)
        assert manager.calls == []


def test_a_scoped_admin_cannot_create_an_admin_credential(manager):
    manager.own["scope"] = ["acme-*"]
    with pytest.raises(PermissionError):
        manager.module.handler(
            event("createMcpCredential", name="n", role="Admin"), None
        )


@pytest.mark.parametrize(
    "field", ["updateMcpCredential", "rotateMcpCredential", "revokeMcpCredential"]
)
def test_a_scoped_admin_cannot_act_on_a_credential_outside_their_scope(manager, field):
    manager.own["scope"] = ["acme-*"]
    manager.rows["c"] = {"clientId": "c", "allowedConfigVersions": ["globex-*"]}
    with pytest.raises(PermissionError):
        manager.module.handler(event(field, clientId="c"), None)
    assert manager.calls == []


def test_a_scoped_admin_cannot_widen_a_credential_by_update(manager):
    manager.own["scope"] = ["acme-*"]
    manager.rows["c"] = {"clientId": "c", "allowedConfigVersions": ["acme-*"]}
    with pytest.raises(PermissionError):
        manager.module.handler(
            event(
                "updateMcpCredential", clientId="c", allowedConfigVersions=["globex-*"]
            ),
            None,
        )
    with pytest.raises(PermissionError):
        manager.module.handler(
            event("updateMcpCredential", clientId="c", clearScope=True), None
        )


def test_require_within_reads_patterns_as_entries_not_matches(manager):
    rw = manager.module.require_within
    rw(["acme-*"], ["acme-*"])
    with pytest.raises(PermissionError):
        rw(["acme-*"], ["acme-*-eu"])
    rw(None, None)


@pytest.mark.parametrize(
    "tenant,current,allowed",
    [
        ("acme", ["acme-*"], True),
        ("globex", ["acme-*"], False),
        ("acme", ["globex-*"], False),
        (None, ["acme-*"], True),
    ],
)
def test_a_scoped_admin_grants_only_a_tenant_inside_their_scope(
    manager, tenant, current, allowed
):
    manager.own["scope"] = ["acme-*"]
    manager.rows["c"] = {"clientId": "c", "allowedConfigVersions": current}
    e = event("setMcpCredentialTenant", clientId="c", tenantId=tenant)
    if allowed:
        manager.module.handler(e, None)
        assert [c[0] for c in manager.calls] == ["set_credential_tenant"]
    else:
        with pytest.raises(PermissionError, match="Unauthorized"):
            manager.module.handler(e, None)
        assert manager.calls == []


def test_an_unscoped_admin_may_grant_any_tenant(manager):
    manager.rows["c"] = {"clientId": "c", "allowedConfigVersions": ["acme-*"]}
    manager.module.handler(
        event("setMcpCredentialTenant", clientId="c", tenantId="globex"), None
    )
    assert [c[0] for c in manager.calls] == ["set_credential_tenant"]


def test_the_acting_admin_is_recorded_by_email(manager):
    manager.module.handler(event("createMcpCredential", name="n", role="Viewer"), None)
    assert manager.calls[0][2]["actor"] == "admin@example.com"


# --- the registry-removal custom resource ------------------------------------------


def cfn(request_type, physical_id=None, stack_id=testing.STACK_ID):
    if physical_id is None and request_type != "Create":
        physical_id = "mcp-credentials-cleanup"
    return testing.event(
        request_type,
        physical_id=physical_id,
        logical_id="McpCredentialsCleanup",
        resource_type="Custom::McpCredentialsCleanup",
        stack_id=stack_id,
    )


def test_deleting_the_cleanup_resource_revokes_every_credential(manager):
    manager.module.handler(cfn("Delete"), None)
    assert [c[0] for c in manager.calls] == ["revoke_all"]
    assert manager.sent == [("SUCCESS", "mcp-credentials-cleanup")]


def test_the_cleanup_is_given_the_time_the_invocation_has_left(manager):
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 42_000)
    manager.module.handler(cfn("Delete"), context)
    seconds_left = manager.calls[0][2]["seconds_left"]
    assert seconds_left() == 42.0


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_creating_or_updating_the_cleanup_resource_changes_nothing(
    manager, request_type
):
    manager.module.handler(cfn(request_type), None)
    assert manager.calls == []
    assert manager.sent == [("SUCCESS", "mcp-credentials-cleanup")]


def test_a_failed_cleanup_still_lets_the_delete_finish(manager, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("gateway gone")

    monkeypatch.setattr(manager.module.mc, "revoke_all", boom)
    manager.module.handler(cfn("Delete"), None)
    assert manager.sent == [("SUCCESS", "mcp-credentials-cleanup")]


def test_an_api_request_naming_cloudformation_keys_is_not_a_custom_resource(manager):
    e = event("listMcpCredentials", groups=("Viewer",), **cfn("Delete"))
    with pytest.raises(PermissionError):
        manager.module.handler(e, None)
    assert manager.calls == [] and manager.sent == []


def test_a_scoped_admin_lists_only_credentials_inside_their_scope(manager, monkeypatch):
    listed = [
        {"clientId": "a", "allowedConfigVersions": ["acme-invoices"]},
        {"clientId": "g", "allowedConfigVersions": ["globex-*"]},
        {"clientId": "u"},
    ]
    monkeypatch.setattr(manager.module.mc, "list_credentials", lambda _svc: listed)
    manager.own["scope"] = ["acme-*"]
    rows = manager.module.handler(event("listMcpCredentials"), None)
    assert [r["clientId"] for r in rows] == ["a"]
    manager.own["scope"] = None
    rows = manager.module.handler(event("listMcpCredentials"), None)
    assert [r["clientId"] for r in rows] == ["a", "g", "u"]


# --- finishing work out of band ------------------------------------------------------


def task(name="finish-revocation", client_id="c"):
    return {"mcpCredentialTask": {"task": name, "clientId": client_id}}


def test_a_revoke_through_the_api_defers_its_cleanup(manager):
    manager.module.handler(event("revokeMcpCredential", clientId="c"), None)
    ((name, args, kwargs),) = manager.calls
    assert (name, args, kwargs["defer_cleanup"]) == ("revoke_credential", ("c",), True)
    # ...and the services it is given can schedule the finishing task.
    assert callable(manager.built[-1]["defer"])


@pytest.mark.parametrize("field", ["createMcpCredential", "rotateMcpCredential"])
def test_a_create_or_rotate_through_the_api_bounds_its_gateway_wait(
    manager, monkeypatch, field
):
    clock = iter([100.0, 101.0, 102.0])
    monkeypatch.setattr(manager.module.time, "monotonic", lambda: next(clock))
    manager.module.handler(
        event(field, clientId="c", name="n", role="Viewer", allowedConfigVersions=[]),
        None,
    )
    ((_name, _args, kwargs),) = manager.calls
    # Measured from the moment the handler started.
    assert kwargs["gateway_deadline"] == 100.0 + manager.module.API_GATEWAY_STEP_SECONDS
    if field == "rotateMcpCredential":
        assert kwargs["defer_cleanup"] is True


def test_the_gateway_budget_leaves_room_under_the_dispatchers_wait():
    """The dispatcher gives up on a resolver 20 seconds after invoking it, cold
    start included. After the gateway deadline, a gateway call already in flight
    and the calls the library must still make run regardless of time; every other
    call is admitted by the request budget only while it fits. The library's own
    simulated-clock tests measure that bound on the real code path."""
    import re

    dispatcher = (
        Path(__file__).resolve().parents[3]
        / "nested/api-resolvers/src/lambda/http_api_dispatcher/index.py"
    ).read_text()
    wait = int(re.search(r"_RESOLVER_READ_TIMEOUT_SECONDS = (\d+)", dispatcher)[1])
    spec = importlib.util.spec_from_file_location("mcp_manager_budget", MANAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.DISPATCHER_WAIT_SECONDS == wait
    # No retries, so no backoff: one call is one connect plus one read.
    assert module.API_MAX_ATTEMPTS == 1
    unconditional = 1 + module.mc.MANDATORY_CALLS_AFTER_GATEWAY
    worst = (
        module.API_GATEWAY_STEP_SECONDS + unconditional * module.API_CALL_WORST_SECONDS
    )
    assert worst <= module.API_RESPONSE_LIMIT_SECONDS
    assert module.API_RESPONSE_LIMIT_SECONDS <= (
        wait - module.COLD_START_ALLOWANCE_SECONDS
    )


def test_an_api_request_carries_its_response_budget(manager, monkeypatch):
    monkeypatch.setattr(manager.module.time, "monotonic", lambda: 50.0)
    manager.module.handler(event("revokeMcpCredential", clientId="c"), None)
    budget = manager.made[-1].budget
    assert isinstance(budget, manager.module.mc.RequestBudget)
    assert budget.started == 50.0
    assert budget.limit_seconds == manager.module.API_RESPONSE_LIMIT_SECONDS
    assert budget.call_worst_seconds == manager.module.API_CALL_WORST_SECONDS


def test_an_internal_task_runs_with_the_time_the_invocation_has_left(manager):
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 300_000)
    manager.module.handler(task(), context)
    ((name, args, kwargs),) = manager.calls
    assert (name, args) == ("run_task", ("finish-revocation", "c"))
    assert kwargs["deadline"] is not None


@pytest.mark.parametrize(
    "body",
    [
        {"task": "delete-everything", "clientId": "c"},
        {"task": "finish-revocation", "clientId": ""},
        {"task": "finish-revocation", "clientId": ["a", "b"]},
    ],
)
def test_a_malformed_task_does_nothing(manager, body):
    result = manager.module.handler({"mcpCredentialTask": body}, None)
    assert result["skipped"] == "malformed task" and manager.calls == []


def test_an_api_event_carrying_the_task_key_is_not_a_task(manager):
    """Every event the dispatcher sends has ``arguments`` and ``identity``, so a
    request cannot be read as a task, wherever it puts the key."""
    top = event("listMcpCredentials")
    top.update(task())
    manager.module.handler(top, None)
    nested = event("listMcpCredentials", **task())
    manager.module.handler(nested, None)
    assert [c[0] for c in manager.calls] == ["list_credentials", "list_credentials"]
    # The passthrough shape (an IAM-gated direct invoke with a null identity) is
    # not a task either, and as an operation it is refused.
    passthrough = {"arguments": {}, "identity": None, **task()}
    with pytest.raises((PermissionError, ValueError)):
        manager.module.handler(passthrough, None)
    assert [c[0] for c in manager.calls] == ["list_credentials", "list_credentials"]


def test_the_self_invoke_is_asynchronous_and_its_event_is_a_task(manager, monkeypatch):
    invoked = []
    fake = SimpleNamespace(invoke=lambda **kw: invoked.append(kw))
    monkeypatch.setitem(manager.module._clients, ("lambda", False), fake)
    context = SimpleNamespace(function_name="stk-mcp-credential-manager")
    manager.module._self_invoker(context)("finish-gateway-add", "c1")
    ((call,),) = [invoked]
    assert call["FunctionName"] == "stk-mcp-credential-manager"
    assert call["InvocationType"] == "Event"
    import json

    sent = json.loads(call["Payload"])
    assert manager.module._is_internal_task(sent)
    assert sent == task("finish-gateway-add", "c1")


def test_a_failed_self_invoke_still_lets_the_revoke_succeed(
    manager, monkeypatch, caplog
):
    """The invoker raises; the library's scheduling step logs it and the request
    returns normally, leaving the row marked for the sweep."""
    from botocore.exceptions import ClientError

    def refuse(**_kw):
        raise ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "Invoke"
        )

    monkeypatch.setitem(
        manager.module._clients, ("lambda", False), SimpleNamespace(invoke=refuse)
    )
    defer = manager.module._self_invoker(SimpleNamespace(function_name="f"))
    with pytest.raises(ClientError):
        defer("finish-revocation", "c")
    svc = SimpleNamespace(defer=defer, budget=None)
    assert manager.module.mc._defer(svc, "finish-revocation", "c") is False
    assert "daily sweep will finish it" in caplog.text


def test_without_a_function_name_the_self_invoke_refuses(manager, monkeypatch):
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    with pytest.raises(RuntimeError, match="own name"):
        manager.module._self_invoker(None)("finish-revocation", "c")


def test_the_schedule_gives_the_sweep_the_time_left(manager):
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 42_000)
    manager.module.handler({"source": "aws.events"}, context)
    ((_name, _args, kwargs),) = manager.calls
    assert kwargs["seconds_left"]() == 42.0


def test_the_api_path_uses_clients_with_short_timeouts(manager, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    manager.module.handler(event("listMcpCredentials"), None)
    assert manager.built[-1]["api"] is True
    for name in ("cognito-idp", "secretsmanager", "bedrock-agentcore-control"):
        config = manager.module._client(name, True).meta.config
        assert (config.connect_timeout, config.read_timeout) == (1, 3)
        assert config.retries["total_max_attempts"] == 1
    lam = manager.module._client("lambda", True).meta.config
    assert (lam.read_timeout, lam.retries["total_max_attempts"]) == (3, 1)
    ddb = manager.module._client("dynamodb", True).meta.client.meta.config
    assert ddb.read_timeout == 3
    # The asynchronous paths keep the defaults, waiting out a slow read.
    assert (
        manager.module._client("bedrock-agentcore-control").meta.config.read_timeout
        == 60
    )


def test_the_asynchronous_paths_do_not_use_the_api_clients(manager):
    context = SimpleNamespace(
        get_remaining_time_in_millis=lambda: 300_000, function_name="f"
    )
    manager.module.handler(task(), context)
    manager.module.handler({"source": "aws.events"}, context)
    assert [b.get("api", False) for b in manager.built] == [False, False]
    assert all(callable(b["defer"]) for b in manager.built)


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(manager, row, adopted):
    status, stack_id, kind = row
    manager.harness.status = status
    pid = cr.physical_id_with("mcp-credentials-cleanup", adopted=adopted)
    manager.module.handler(cfn("Delete", physical_id=pid, stack_id=stack_id), None)
    assert manager.sent == [("SUCCESS", pid)]
    action = testing.expected_action(
        kind, adopted, cr.DeleteAction.DESTROY_UNLESS_RENAMED
    )
    # remove_created is None: only DESTROY revokes.
    revoked = action is cr.DeleteAction.DESTROY
    assert [c[0] for c in manager.calls] == (["revoke_all"] if revoked else []), (
        kind,
        adopted,
    )


def test_the_cleanup_delete_of_a_renamed_resource_revokes_nothing(manager):
    """The audit's DESTRUCTIVE row: the old Delete revoked every credential an Admin
    had issued, and their secrets with them, when an update renamed the resource."""
    manager.harness.status = "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
    manager.module.handler(cfn("Delete"), None)
    assert manager.calls == []


def test_an_unreadable_stack_status_revokes_nothing(manager):
    manager.harness.status = None
    manager.module.handler(cfn("Delete"), None)
    assert manager.calls == [] and manager.sent == [
        ("SUCCESS", "mcp-credentials-cleanup")
    ]


@pytest.mark.parametrize(
    "resources,cleanup", testing.CLEANUP_ROWS, ids=lambda v: getattr(v, "value", None)
)
def test_a_cleanup_delete_revokes_only_when_mcp_was_removed(
    manager, monkeypatch, resources, cleanup
):
    """Switching MCP off removes the resource and revokes; a rename revokes nothing."""
    manager.harness.status = "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
    monkeypatch.setattr(cr, "classify_cleanup", lambda _event: cleanup)
    manager.module.handler(cfn("Delete"), None)
    action = testing.expected_action(
        cr.DeleteKind.UPDATE_CLEANUP,
        False,
        cr.DeleteAction.DESTROY_UNLESS_RENAMED,
        cleanup,
    )
    assert [c[0] for c in manager.calls] == (
        ["revoke_all"] if action is cr.DeleteAction.DESTROY else []
    )
