# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The custom resource that attaches the MCP caller interceptor to the gateway, and
detaches it on Delete, so a rollback or a downgrade never leaves the gateway naming
a deleted function. The gateway is the same model-validated fake the
``idp_common.mcp_gateway`` suite uses: moto has no AgentCore Gateway."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ParamValidationError
from botocore.validate import ParamValidator

from idp_common import mcp_gateway
from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

REGION = "us-east-1"
ARN = "arn:aws:lambda:us-east-1:111122223333:function:interceptor"
ATTACH = Path(__file__).resolve().parent / "index.py"


class FakeGateway:
    """Keeps one configuration; UpdateGateway replaces it (measured behaviour)."""

    def __init__(self):
        real = boto3.client("bedrock-agentcore-control", region_name=REGION)
        self.meta = real.meta
        self.exceptions = real.exceptions
        self._model = real.meta.service_model.operation_model("UpdateGateway")
        self.state = {
            "gatewayId": "gw-1",
            "status": "READY",
            "name": "gw",
            "roleArn": "arn:aws:iam::111122223333:role/r",
            "protocolType": "MCP",
            "protocolConfiguration": {"mcp": {"searchType": "SEMANTIC"}},
            "authorizerType": "CUSTOM_JWT",
            "authorizerConfiguration": {
                "customJWTAuthorizer": {
                    "discoveryUrl": "https://example/.well-known/openid-configuration",
                    "allowedClients": ["a"],
                }
            },
        }
        self.updates = []
        self.seen = []

    def get_gateway(self, gatewayIdentifier):
        self.seen.append(gatewayIdentifier)
        return json.loads(json.dumps(self.state))

    def update_gateway(self, **request):
        report = ParamValidator().validate(request, self._model.input_shape)
        if report.has_errors():
            raise ParamValidationError(report=report.generate_report())
        keep = {k: self.state[k] for k in ("gatewayId", "status")}
        self.state = {
            **keep,
            **{k: v for k, v in request.items() if k != "gatewayIdentifier"},
        }
        self.updates.append(request)
        return {}


class _Sent(list):
    """``(status, physical id, reason)`` of every response, from the harness."""

    def __init__(self, harness):
        super().__init__()
        self.harness = harness

    def _rows(self):
        return [(r.status, r.physical_id, r.reason) for r in self.harness.responses]

    def __getitem__(self, index):
        return self._rows()[index]

    def __eq__(self, other):
        return self._rows() == other

    def __len__(self):
        return len(self.harness.responses)


@pytest.fixture
def attach(monkeypatch):
    spec = importlib.util.spec_from_file_location("mcp_attach_index", ATTACH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    gw = FakeGateway()
    monkeypatch.setattr(module, "_control", lambda _props: gw)
    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    return SimpleNamespace(module=module, gw=gw, sent=_Sent(harness), harness=harness)


def event(
    kind, gateway_id="gw-1", arn=ARN, physical_id=None, stack_id=testing.STACK_ID
):
    if physical_id is None and kind != "Create":
        physical_id = f"{gateway_id}|interceptor"
    return testing.event(
        kind,
        {"GatewayId": gateway_id, "InterceptorArn": arn},
        physical_id=physical_id,
        stack_id=stack_id,
    )


@pytest.mark.parametrize("kind", ["Create", "Update"])
def test_create_and_update_attach(attach, kind):
    attach.module.handler(event(kind), None)
    assert attach.sent[0][0] == "SUCCESS"
    assert cr.split_physical_id(attach.sent[0][1])[0] == "gw-1|interceptor"
    assert attach.gw.state[
        "interceptorConfigurations"
    ] == mcp_gateway.desired_interceptors(ARN)


def test_a_failed_attach_fails_the_stack_operation(attach, monkeypatch):
    def boom(*_a):
        raise RuntimeError("AccessDenied")

    monkeypatch.setattr(attach.module.mcp_gateway, "ensure_interceptor", boom)
    attach.module.handler(event("Update"), None)
    assert attach.sent[0][0] == "FAILED" and "AccessDenied" in attach.sent[0][2]


def test_delete_detaches(attach):
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    attach.module.handler(event("Delete"), None)
    assert attach.sent[0][0] == "SUCCESS"
    assert "interceptorConfigurations" not in attach.gw.state


def test_a_failed_detach_never_blocks_a_delete_or_rollback(attach, monkeypatch):
    def boom(*_a):
        raise RuntimeError("throttled")

    monkeypatch.setattr(attach.module.mcp_gateway, "detach_interceptor", boom)
    attach.module.handler(event("Delete"), None)
    assert attach.sent[0][0] == "SUCCESS"


def test_no_gateway_in_the_region_has_nothing_to_attach(attach):
    attach.module.handler(event("Create", gateway_id="N/A"), None)
    assert attach.sent[0][0] == "SUCCESS" and attach.gw.updates == []


def test_delete_detaches_from_the_gateway_its_physical_id_names(attach):
    """Not the one its properties name: after a gateway replacement the properties
    name the new gateway, and detaching there would strip the live one."""
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    e = event("Delete", gateway_id="gw-new", physical_id="gw-old|interceptor")
    attach.module.handler(e, None)
    assert set(attach.gw.seen) == {"gw-old"}
    assert attach.sent[0][:2] == ("SUCCESS", "gw-old|interceptor")


def test_attaching_from_an_unsuccessful_update_is_attempted(attach):
    """A gateway an earlier update left UPDATE_UNSUCCESSFUL still takes an update;
    refusing to try would fail every later stack operation."""
    attach.gw.state["status"] = "UPDATE_UNSUCCESSFUL"
    statuses = iter(["UPDATE_UNSUCCESSFUL"] + ["READY"] * 5)
    real = attach.gw.get_gateway

    def get(gatewayIdentifier):
        state = real(gatewayIdentifier)
        state["status"] = next(statuses)
        return state

    attach.gw.get_gateway = get
    attach.module.handler(event("Update"), None)
    assert attach.sent[0][0] == "SUCCESS" and attach.gw.updates


# --- the custom-resource contract: adoption, the previous list, the Delete table ---

OLD_ARN = "arn:aws:lambda:us-east-1:111122223333:function:old-interceptor"


def test_create_adopts_a_gateway_already_carrying_the_interceptor(attach):
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    attach.module.handler(event("Create"), None)
    assert attach.sent[0][1] == testing.adopted_id("gw-1|interceptor")
    assert attach.gw.updates == []


def test_create_records_the_previous_interceptor_list(attach):
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(
        OLD_ARN
    )
    attach.module.handler(event("Create"), None)
    base, record = cr.split_physical_id(attach.sent[0][1])
    assert base == "gw-1|interceptor" and record == {"previous": [OLD_ARN]}


def test_an_update_to_another_gateway_reports_a_replacement(attach):
    attach.module.handler(
        event("Update", gateway_id="gw-2", physical_id="gw-1|interceptor"), None
    )
    assert attach.sent[0][1] == "gw-2|interceptor"


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(attach, row, adopted):
    status, stack_id, kind = row
    attach.harness.status = status
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    pid = cr.physical_id_with(
        "gw-1|interceptor",
        adopted=adopted,
        companion=None if adopted else {"previous": [OLD_ARN]},
    )
    attach.module.handler(event("Delete", physical_id=pid, stack_id=stack_id), None)
    assert attach.sent[0][0] == "SUCCESS"
    action = testing.expected_action(kind, adopted)
    current = attach.gw.state.get("interceptorConfigurations")
    expected = {
        cr.DeleteAction.DESTROY: None,
        cr.DeleteAction.REMOVE_CREATED: mcp_gateway.desired_interceptors(OLD_ARN),
        cr.DeleteAction.KEEP: mcp_gateway.desired_interceptors(ARN),
    }[action]
    assert current == expected, (kind, adopted, action)


def test_the_rollback_delete_restores_the_previous_interceptor(attach):
    """Design 7.6: emptying the list would leave the rolled-back release, whose own
    attachment is not re-run, with no interceptor at all."""
    attach.harness.status = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    pid = cr.physical_id_with("gw-1|interceptor", companion={"previous": [OLD_ARN]})
    attach.module.handler(event("Delete", physical_id=pid), None)
    assert attach.gw.state[
        "interceptorConfigurations"
    ] == mcp_gateway.desired_interceptors(OLD_ARN)


def test_a_rollback_with_an_empty_previous_list_detaches(attach):
    attach.harness.status = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    pid = cr.physical_id_with("gw-1|interceptor", companion={"previous": []})
    attach.module.handler(event("Delete", physical_id=pid), None)
    assert "interceptorConfigurations" not in attach.gw.state


def test_the_control_client_is_made_in_the_property_region(monkeypatch):
    spec = importlib.util.spec_from_file_location("mcp_attach_index_region", ATTACH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    made = []
    monkeypatch.setattr(
        module.boto3,
        "client",
        lambda service, region_name=None, **k: made.append((service, region_name)),
    )
    module._control({"Region": "eu-central-1"})
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    module._control({})
    assert made == [
        ("bedrock-agentcore-control", "eu-central-1"),
        ("bedrock-agentcore-control", "us-west-2"),
    ]


@pytest.mark.parametrize("physical_id", ["unrelated-id", "N/A|interceptor"])
def test_a_delete_with_no_gateway_in_its_id_detaches_nothing(attach, physical_id):
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    attach.module.handler(event("Delete", physical_id=physical_id), None)
    assert attach.sent[0][0] == "SUCCESS"
    assert attach.gw.updates == []


def test_a_rollback_with_no_recorded_list_restores_nothing(attach):
    attach.harness.status = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    attach.gw.state["interceptorConfigurations"] = mcp_gateway.desired_interceptors(ARN)
    attach.module.handler(event("Delete", physical_id="gw-1|interceptor"), None)
    assert "nothing restored" in attach.sent[0][2]
    assert attach.gw.updates == []


def test_a_restore_that_fails_still_lets_the_rollback_finish(attach, monkeypatch):
    attach.harness.status = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"

    def broken(*_a, **_k):
        raise RuntimeError("gateway gone")

    monkeypatch.setattr(attach.module.mcp_gateway, "wait_until_ready", broken)
    pid = cr.physical_id_with("gw-1|interceptor", companion={"previous": [OLD_ARN]})
    attach.module.handler(event("Delete", physical_id=pid), None)
    status, _pid, reason = attach.sent[0]
    assert status == "SUCCESS" and "could not restore" in reason
