# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``deploy-vpc-endpoints.py`` follows a change of the IDP stack's Lambda security group.

An upgrade of a PRIVATE stack from 0.6.18 or earlier moves every function onto the
``LambdaSecurityGroupId`` the deployer supplied, and the ``LambdaVpcSecurityGroupId``
output changes with it. The endpoints stack's ``VpcEndpointSecurityGroup`` admits HTTPS
from whatever group it was last deployed with, so after such an upgrade it still names
``<stack>-lambda-sg``. The documented remedy is to re-run the script; before this test
existed, the script saw that every endpoint already existed, printed "Nothing to deploy"
and exited without touching the endpoints stack.

boto3 is replaced by an in-memory fake, so nothing here reaches AWS.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import types
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-vpc-endpoints.py"

IDP_STACK = "IDP-PRIVATE"
ENDPOINTS_STACK = f"{IDP_STACK}-VPCEndpoints"
OLD_SG = "sg-0old0lambda0sg"  # the 0.6.18 <stack>-lambda-sg
SUPPLIED_SG = "sg-0supplied0group"


class FakeCloudFormation:
    def __init__(self, world):
        self.world = world

    def describe_stacks(self, StackName):
        if StackName == IDP_STACK:
            return {
                "Stacks": [
                    {
                        "StackStatus": "UPDATE_COMPLETE",
                        "Outputs": [
                            {
                                "OutputKey": "LambdaVpcSecurityGroupId",
                                "OutputValue": self.world["lambda_sg"],
                            }
                        ],
                        "Parameters": [
                            {
                                "ParameterKey": "LambdaSubnetIds",
                                "ParameterValue": "subnet-a,subnet-b",
                            }
                        ],
                    }
                ]
            }
        stack = self.world["endpoints_stack"]
        if StackName != ENDPOINTS_STACK or stack is None:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": f"Stack with id {StackName} does not exist",
                    }
                },
                "DescribeStacks",
            )
        return {
            "Stacks": [
                {
                    "StackStatus": stack["status"],
                    "Parameters": [
                        {"ParameterKey": k, "ParameterValue": v}
                        for k, v in stack["params"].items()
                    ],
                }
            ]
        }

    @staticmethod
    def _refuse_duplicate_parameters(kwargs):
        # CloudFormation rejects a request that names a parameter twice.
        keys = [p["ParameterKey"] for p in kwargs["Parameters"]]
        assert len(keys) == len(set(keys)), f"duplicate parameters: {keys}"

    def update_stack(self, **kwargs):
        self.world["writes"].append(("update_stack", kwargs))
        self._refuse_duplicate_parameters(kwargs)
        self.world["endpoints_stack"]["status"] = "UPDATE_COMPLETE"
        return {}

    def create_stack(self, **kwargs):
        self.world["writes"].append(("create_stack", kwargs))
        self._refuse_duplicate_parameters(kwargs)
        self.world["endpoints_stack"] = {
            "status": "CREATE_COMPLETE",
            "params": {
                p["ParameterKey"]: p["ParameterValue"]
                for p in kwargs["Parameters"]
                if "ParameterValue" in p
            },
        }
        return {}

    def delete_stack(self, **kwargs):
        self.world["writes"].append(("delete_stack", kwargs))
        self.world["endpoints_stack"] = None
        return {}


class FakeEC2:
    def __init__(self, world):
        self.world = world

    def describe_vpcs(self, VpcIds):
        return {"Vpcs": [{"CidrBlock": "10.1.0.0/16"}]}

    def describe_vpc_endpoints(self, Filters):
        service = next(f["Values"][0] for f in Filters if f["Name"] == "service-name")
        suffix = service.split(".", 3)[3]
        if suffix in self.world["present_endpoints"]:
            return {"VpcEndpoints": [{"VpcEndpointId": "vpce-1", "State": "available"}]}
        return {"VpcEndpoints": []}

    def describe_security_groups(self, GroupIds):  # noqa: N803
        # The default outbound rule a new security group gets; the script reads
        # it to choose LambdaSecurityGroupEgressRule.
        return {
            "SecurityGroups": [
                {
                    "GroupId": GroupIds[0],
                    "IpPermissionsEgress": [
                        {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}
                    ],
                }
            ]
        }


def _load_script(monkeypatch, world):
    fake_boto3 = types.ModuleType("boto3")

    class Session:
        region_name = "us-east-1"

        def __init__(self, **kwargs):
            pass

        def client(self, name, region_name=None):
            return (
                FakeCloudFormation(world)
                if name == "cloudformation"
                else FakeEC2(world)
            )

    fake_boto3.Session = Session
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    spec = importlib.util.spec_from_file_location(
        "deploy_vpc_endpoints_under_test", _SCRIPT
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


def _run(monkeypatch, world, *extra_args):
    module = _load_script(monkeypatch, world)
    monkeypatch.chdir(_REPO)  # the script reads scripts/vpc-endpoints.yaml relatively
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "deploy-vpc-endpoints.py",
            "--vpc-id",
            "vpc-1",
            "--stack-name",
            IDP_STACK,
            *extra_args,
        ],
    )
    code = 0
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code
    return module, code


def _world(
    module_endpoints, *, endpoints_stack_params, lambda_sg=SUPPLIED_SG, present=None
):
    return {
        "lambda_sg": lambda_sg,
        "present_endpoints": set(module_endpoints if present is None else present),
        "endpoints_stack": (
            None
            if endpoints_stack_params is None
            else {"status": "CREATE_COMPLETE", "params": dict(endpoints_stack_params)}
        ),
        "writes": [],
    }


def _required_services():
    """``REQUIRED_ENDPOINTS`` read from the script's source, so this test follows it."""
    tree = ast.parse(_SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "REQUIRED_ENDPOINTS"
            for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("REQUIRED_ENDPOINTS not found in deploy-vpc-endpoints.py")


REQUIRED = _required_services()


def _stack_params_0618(lambda_sg):
    """The endpoints stack as a 0.6.18 run of the script left it: every flag recorded."""
    params = {
        "IDPStackName": IDP_STACK,
        "VpcId": "vpc-1",
        "SubnetIds": "subnet-a,subnet-b",
        "LambdaSecurityGroupId": lambda_sg,
        "VpcCidr": "10.1.0.0/16",
        "RouteTableIds": "rtb-1",
        "EnvironmentTag": "private",
        "CreateAppSyncApiEndpoint": "false",
        "CreateAppSyncControlEndpoint": "false",
    }
    params.update({flag: "true" for flag in REQUIRED})
    return params


def _by_key(parameters):
    return {p["ParameterKey"]: p for p in parameters}


def test_upgrade_from_0618_updates_the_endpoint_security_group_source(
    monkeypatch, capsys
):
    world = _world(REQUIRED.values(), endpoints_stack_params=_stack_params_0618(OLD_SG))
    _, code = _run(monkeypatch, world)

    assert code in (0, None)
    assert [w[0] for w in world["writes"]] == ["update_stack"]
    params = _by_key(world["writes"][0][1]["Parameters"])
    assert params["LambdaSecurityGroupId"] == {
        "ParameterKey": "LambdaSecurityGroupId",
        "ParameterValue": SUPPLIED_SG,
    }
    # No endpoint is deleted: every endpoint flag keeps its previous value.
    for flag in REQUIRED:
        assert params[flag] == {"ParameterKey": flag, "UsePreviousValue": True}
    # Parameters this run does not set keep their previous value rather than the
    # template default; RouteTableIds="" would delete the gateway endpoints.
    for key in ("RouteTableIds", "EnvironmentTag", "CreateAppSyncApiEndpoint"):
        assert params[key] == {"ParameterKey": key, "UsePreviousValue": True}
    assert "Nothing to deploy" not in capsys.readouterr().out


def test_rerun_after_the_update_is_a_no_op(monkeypatch, capsys):
    world = _world(
        REQUIRED.values(), endpoints_stack_params=_stack_params_0618(SUPPLIED_SG)
    )
    _, code = _run(monkeypatch, world)

    assert code == 0
    assert world["writes"] == []
    assert "Nothing to deploy" in capsys.readouterr().out


def test_two_runs_converge(monkeypatch):
    world = _world(REQUIRED.values(), endpoints_stack_params=_stack_params_0618(OLD_SG))
    _run(monkeypatch, world)
    # CloudFormation applied the update: the stack now records the new group.
    world["endpoints_stack"]["params"]["LambdaSecurityGroupId"] = SUPPLIED_SG
    world["writes"].clear()
    _, code = _run(monkeypatch, world)
    assert code == 0
    assert world["writes"] == []


def test_dry_run_reports_the_update_without_writing(monkeypatch, capsys):
    world = _world(REQUIRED.values(), endpoints_stack_params=_stack_params_0618(OLD_SG))
    _, code = _run(monkeypatch, world, "--dry-run")

    assert code == 0
    assert world["writes"] == []
    out = capsys.readouterr().out
    assert f"LambdaSecurityGroupId={SUPPLIED_SG}" in out
    assert OLD_SG in out


def test_endpoints_created_elsewhere_are_not_updated_but_named(monkeypatch, capsys):
    world = _world(REQUIRED.values(), endpoints_stack_params=None)
    _, code = _run(monkeypatch, world)

    assert code == 0
    assert world["writes"] == []
    out = capsys.readouterr().out
    assert SUPPLIED_SG in out
    assert "created elsewhere" in out


def test_a_missing_endpoint_is_created_even_if_its_flag_was_recorded_false(monkeypatch):
    params = _stack_params_0618(SUPPLIED_SG)
    params["CreateTextractEndpoint"] = "false"  # existed at the last run, deleted since
    present = [
        svc for flag, svc in REQUIRED.items() if flag != "CreateTextractEndpoint"
    ]
    world = _world(REQUIRED.values(), endpoints_stack_params=params, present=present)
    _run(monkeypatch, world)

    assert [w[0] for w in world["writes"]] == ["update_stack"]
    sent = _by_key(world["writes"][0][1]["Parameters"])
    assert sent["CreateTextractEndpoint"] == {
        "ParameterKey": "CreateTextractEndpoint",
        "ParameterValue": "true",
    }


def test_an_update_keeps_the_subnets_the_endpoints_were_deployed_in(monkeypatch):
    """First run with dedicated endpoint subnets, then the 0.6.18 upgrade's re-run
    for the security group alone: the endpoints must not move to LambdaSubnetIds."""
    world = _world([], endpoints_stack_params=None, lambda_sg=OLD_SG)
    _run(monkeypatch, world, "--subnet-ids", "subnet-ENDPOINT1,subnet-ENDPOINT2")
    assert [w[0] for w in world["writes"]] == ["create_stack"]
    assert (
        world["endpoints_stack"]["params"]["SubnetIds"]
        == "subnet-ENDPOINT1,subnet-ENDPOINT2"
    )

    world["writes"].clear()
    world["present_endpoints"] = set(REQUIRED.values())
    world["lambda_sg"] = SUPPLIED_SG
    _run(monkeypatch, world)

    assert [w[0] for w in world["writes"]] == ["update_stack"]
    sent = _by_key(world["writes"][0][1]["Parameters"])
    assert sent["SubnetIds"] == {"ParameterKey": "SubnetIds", "UsePreviousValue": True}
    assert sent["LambdaSecurityGroupId"]["ParameterValue"] == SUPPLIED_SG


def test_subnet_ids_given_again_on_an_update_are_sent(monkeypatch):
    world = _world(REQUIRED.values(), endpoints_stack_params=_stack_params_0618(OLD_SG))
    _run(monkeypatch, world, "--subnet-ids", "subnet-NEW1,subnet-NEW2")
    sent = _by_key(world["writes"][0][1]["Parameters"])
    assert sent["SubnetIds"] == {
        "ParameterKey": "SubnetIds",
        "ParameterValue": "subnet-NEW1,subnet-NEW2",
    }


def test_a_rolled_back_stack_is_replaced_without_a_failure_message(monkeypatch, capsys):
    params = _stack_params_0618(SUPPLIED_SG)
    present = [
        svc for flag, svc in REQUIRED.items() if flag != "CreateTextractEndpoint"
    ]
    world = _world(REQUIRED.values(), endpoints_stack_params=params, present=present)
    world["endpoints_stack"]["status"] = "ROLLBACK_COMPLETE"
    _, code = _run(monkeypatch, world)

    assert code in (0, None)
    assert [w[0] for w in world["writes"]] == ["delete_stack", "create_stack"]
    assert "❌" not in capsys.readouterr().out


def test_a_rolled_back_stack_with_nothing_missing_gets_the_hint(monkeypatch, capsys):
    world = _world(REQUIRED.values(), endpoints_stack_params=_stack_params_0618(OLD_SG))
    world["endpoints_stack"]["status"] = "ROLLBACK_COMPLETE"
    _, code = _run(monkeypatch, world)

    assert code == 0
    assert world["writes"] == []
    out = capsys.readouterr().out
    assert "created elsewhere" in out and SUPPLIED_SG in out


def test_an_update_reports_the_subnets_it_keeps(monkeypatch, capsys):
    params = _stack_params_0618(OLD_SG)
    params["SubnetIds"] = "subnet-ENDPOINT1,subnet-ENDPOINT2"
    world = _world(REQUIRED.values(), endpoints_stack_params=params)
    _run(monkeypatch, world)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "Subnets:" in ln]
    assert lines and all("subnet-ENDPOINT1,subnet-ENDPOINT2" in ln for ln in lines)
    assert not [ln for ln in lines if "subnet-a,subnet-b" in ln]
