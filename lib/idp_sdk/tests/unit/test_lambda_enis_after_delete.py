# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``delete_stack`` removes the Lambda network interfaces the stack delete leaves.

A stack delete removes each VPC function's role seconds after the function, and
Lambda releases the function's Hyperplane interface only later, with that role, so
the interface was left behind (#3071). The functions are read before the delete,
and only interfaces whose description names one of them exactly are touched.
"""

from __future__ import annotations

import sys
from typing import Any, Dict, List, Optional

import pytest

from idp_sdk._core import lambda_enis
from idp_sdk._core import stack as stack_mod
from idp_sdk._core.lambda_enis import release_stack_enis, stack_functions

pytestmark = pytest.mark.unit

UUID = "0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7"


class _ClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeCfn:
    """list_stack_resources and describe_stack_events over a tree, paginated one
    row per page. ``events`` holds each stack's events; a stack with none has
    one row per resource it holds, as a stack whose resources were never
    replaced does, plus the stack's own row."""

    def __init__(
        self,
        tree: Dict[str, List[Dict[str, str]]],
        broken=(),
        events: Optional[Dict[str, List[Dict[str, str]]]] = None,
        broken_events=(),
    ):
        self.tree = tree
        self.broken = set(broken)
        self.events = events or {}
        self.broken_events = set(broken_events)
        self.calls: List[str] = []

    def describe_stack_events(self, StackName: str, NextToken: Optional[str] = None):  # noqa: N803
        self.calls.append(f"events:{StackName}")
        if StackName in self.broken_events:
            raise _ClientError("Throttling")
        rows = self.events.get(StackName)
        if rows is None:
            rows = [
                {
                    "ResourceType": "AWS::CloudFormation::Stack",
                    "PhysicalResourceId": StackName,
                }
            ] + list(self.tree.get(StackName, []))
        index = int(NextToken or 0)
        page: Dict[str, Any] = {"StackEvents": rows[index : index + 1]}
        if index + 1 < len(rows):
            page["NextToken"] = str(index + 1)
        return page

    def list_stack_resources(self, StackName: str, NextToken: Optional[str] = None):  # noqa: N803
        self.calls.append(f"list:{StackName}")
        if StackName in self.broken:
            raise _ClientError("AccessDenied")
        resources = self.tree.get(StackName, [])
        index = int(NextToken or 0)
        page: Dict[str, Any] = {"StackResourceSummaries": resources[index : index + 1]}
        if index + 1 < len(resources):
            page["NextToken"] = str(index + 1)
        return page


def _fn(name: str) -> Dict[str, str]:
    return {"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": name}


def _nested(arn: str) -> Dict[str, str]:
    return {"ResourceType": "AWS::CloudFormation::Stack", "PhysicalResourceId": arn}


TREE = {
    "arn:S1": [
        _fn("S1-ImageBootstrapFunction-AAA"),
        {"ResourceType": "AWS::IAM::Role", "PhysicalResourceId": "S1-Role"},
        _nested("arn:S1-PATTERN"),
    ],
    "arn:S1-PATTERN": [_fn("S1-PATTERN-OcrFunction-BBB"), _nested("arn:S1-DEEP")],
    "arn:S1-DEEP": [_fn("S1-DEEP-Fn-CCC")],
}


class FakeEc2:
    """Interfaces that detach after ``detach_after`` reads, then delete on request.

    ``enis`` maps an id to ``[description, status, reads_until_available]``; a
    negative count never detaches.
    """

    def __init__(self, enis: Dict[str, List[Any]], refuse=(), vanish=()):
        self.enis = {k: list(v) for k, v in enis.items()}
        self.refuse = set(refuse)
        self.vanish = set(vanish)
        self.deleted: List[str] = []
        self.reads = 0

    def describe_network_interfaces(self, Filters, NextToken=None):  # noqa: N803
        assert Filters == [{"Name": "description", "Values": ["AWS Lambda VPC ENI-*"]}]
        self.reads += 1
        out = []
        for eni_id, state in sorted(self.enis.items()):
            description, status, left = state
            if status == "in-use" and left == 0:
                state[1] = status = "available"
            elif status == "in-use" and left > 0:
                state[2] = left - 1
            out.append(
                {
                    "NetworkInterfaceId": eni_id,
                    "Description": description,
                    "Status": status,
                    "InterfaceType": "lambda" if status == "in-use" else "interface",
                }
            )
        # Two pages, so pagination is exercised.
        half = len(out) // 2
        if NextToken is None and half:
            return {"NetworkInterfaces": out[:half], "NextToken": "p2"}
        return {"NetworkInterfaces": out[half:] if NextToken else out}

    def delete_network_interface(self, NetworkInterfaceId: str) -> None:  # noqa: N803
        if NetworkInterfaceId in self.refuse:
            raise _ClientError("UnauthorizedOperation")
        if NetworkInterfaceId in self.vanish:
            del self.enis[NetworkInterfaceId]
            raise _ClientError("InvalidNetworkInterfaceID.NotFound")
        assert self.enis[NetworkInterfaceId][1] == "available", "forced an attached ENI"
        del self.enis[NetworkInterfaceId]
        self.deleted.append(NetworkInterfaceId)


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = 0

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1

    def __call__(self) -> float:
        return self.now


def _release(ec2, functions, wait=lambda_enis.DEFAULT_WAIT_SECONDS):
    clock = Clock()
    findings = release_stack_enis(
        ec2, "S1", functions, wait_seconds=wait, sleep=clock.sleep, clock=clock
    )
    return findings, clock


def test_functions_are_read_from_the_stack_and_every_nested_stack():
    functions, findings = stack_functions(FakeCfn(TREE), "arn:S1")
    assert findings == []
    assert functions == [
        "S1-ImageBootstrapFunction-AAA",
        "S1-PATTERN-OcrFunction-BBB",
        "S1-DEEP-Fn-CCC",
    ]


def test_functions_an_update_replaced_are_read_from_the_events():
    """An upgrade replaces a function while the others keep using the interface it
    created, which is then named for a function the stack no longer holds; so is
    a function of a nested stack an update removed."""
    events = {
        "arn:S1": [
            {
                "ResourceType": "AWS::CloudFormation::Stack",
                "PhysicalResourceId": "arn:S1",
            },
            _fn("S1-OldQueueSender-ZZZ"),
            _fn(""),  # a CREATE_IN_PROGRESS row has no physical id yet
            _nested("arn:S1-OLDPATTERN"),
            _fn("S1-ImageBootstrapFunction-AAA"),
        ],
    }
    tree = dict(TREE, **{"arn:S1-OLDPATTERN": [_fn("S1-OLDPATTERN-Fn-YYY")]})
    functions, findings = stack_functions(FakeCfn(tree, events=events), "arn:S1")
    assert findings == []
    assert functions == [
        "S1-ImageBootstrapFunction-AAA",
        "S1-OldQueueSender-ZZZ",
        "S1-PATTERN-OcrFunction-BBB",
        "S1-OLDPATTERN-Fn-YYY",
        "S1-DEEP-Fn-CCC",
    ]


def test_unreadable_events_are_a_finding_and_the_current_functions_are_kept():
    cfn = FakeCfn(TREE, broken_events={"arn:S1"})
    functions, findings = stack_functions(cfn, "arn:S1")
    assert functions == [
        "S1-ImageBootstrapFunction-AAA",
        "S1-PATTERN-OcrFunction-BBB",
        "S1-DEEP-Fn-CCC",
    ]
    assert len(findings) == 1 and "arn:S1" in findings[0]


def test_a_nested_stack_an_update_removed_long_ago_is_named_as_what_may_be_missed():
    class Gone(FakeCfn):
        def list_stack_resources(self, StackName, NextToken=None):  # noqa: N803
            if StackName == "arn:S1-ANCIENT":
                raise _ClientError("Stack with id arn:S1-ANCIENT does not exist")
            return super().list_stack_resources(StackName, NextToken)

    events = {"arn:S1": [_nested("arn:S1-ANCIENT")]}
    functions, findings = stack_functions(Gone(TREE, events=events), "arn:S1")
    (finding,) = findings
    assert "arn:S1-ANCIENT" in finding and "no longer answered for" in finding
    assert "S1-DEEP-Fn-CCC" in functions


def test_an_unreadable_nested_stack_is_a_finding_and_the_rest_is_read():
    functions, findings = stack_functions(
        FakeCfn(TREE, broken={"arn:S1-PATTERN"}), "arn:S1"
    )
    assert functions == ["S1-ImageBootstrapFunction-AAA"]
    assert len(findings) == 1 and "arn:S1-PATTERN" in findings[0]


def test_only_interfaces_naming_a_function_exactly_are_deleted():
    ec2 = FakeEc2(
        {
            "eni-own": ["AWS Lambda VPC ENI-S1-Fn-AAA", "available", 0],
            "eni-own-uuid": [f"AWS Lambda VPC ENI-S1-Fn-AAA-{UUID}", "available", 0],
            # Another stack whose name and function name start with this one's.
            "eni-prefix": ["AWS Lambda VPC ENI-S1-Fn-AAA2", "available", 0],
            "eni-longer": ["AWS Lambda VPC ENI-S1-Fn-AAA-extra", "available", 0],
            "eni-other": ["AWS Lambda VPC ENI-S10-Fn-AAA", "available", 0],
        }
    )
    findings, clock = _release(ec2, ["S1-Fn-AAA"])
    assert findings == []
    assert sorted(ec2.deleted) == ["eni-own", "eni-own-uuid"]
    assert set(ec2.enis) == {"eni-prefix", "eni-longer", "eni-other"}
    assert clock.sleeps == 0


def test_an_attached_interface_is_waited_for_and_deleted_once_free():
    ec2 = FakeEc2({"eni-1": ["AWS Lambda VPC ENI-S1-Fn-AAA", "in-use", 3]})
    findings, clock = _release(ec2, ["S1-Fn-AAA"])
    assert findings == []
    assert ec2.deleted == ["eni-1"]
    assert 1 <= clock.sleeps <= 4


def test_an_interface_lambda_deletes_itself_is_not_a_finding():
    ec2 = FakeEc2(
        {"eni-1": ["AWS Lambda VPC ENI-S1-Fn-AAA", "available", 0]}, vanish={"eni-1"}
    )
    findings, _ = _release(ec2, ["S1-Fn-AAA"])
    assert findings == [] and ec2.enis == {}


def test_an_interface_still_attached_at_the_deadline_is_reported_not_forced():
    ec2 = FakeEc2({"eni-1": ["AWS Lambda VPC ENI-S1-Fn-AAA", "in-use", -1]})
    findings, clock = _release(ec2, ["S1-Fn-AAA"])
    assert "eni-1" in ec2.enis and ec2.deleted == []
    assert len(findings) == 1 and "eni-1" in findings[0]
    assert "still attached" in findings[0]
    assert clock.now >= lambda_enis.DEFAULT_WAIT_SECONDS


def test_a_refused_delete_is_one_finding_and_the_wait_is_not_spent_on_it():
    ec2 = FakeEc2(
        {"eni-1": ["AWS Lambda VPC ENI-S1-Fn-AAA", "available", 0]}, refuse={"eni-1"}
    )
    findings, clock = _release(ec2, ["S1-Fn-AAA"])
    assert len(findings) == 1 and "eni-1" in findings[0]
    assert clock.sleeps == 0


def test_a_single_pass_does_not_wait():
    ec2 = FakeEc2(
        {
            "eni-free": ["AWS Lambda VPC ENI-S1-Fn-AAA", "available", 0],
            "eni-held": ["AWS Lambda VPC ENI-S1-Fn-BBB", "in-use", -1],
        }
    )
    findings, clock = _release(ec2, ["S1-Fn-AAA", "S1-Fn-BBB"], wait=0)
    assert ec2.deleted == ["eni-free"]
    assert clock.sleeps == 0
    assert len(findings) == 1 and "eni-held" in findings[0]


def test_no_functions_reads_nothing():
    ec2 = FakeEc2({})
    assert _release(ec2, [])[0] == [] and ec2.reads == 0


def test_an_unreadable_interface_list_is_a_finding_not_an_error():
    class Broken:
        def describe_network_interfaces(self, **kw):
            raise _ClientError("UnauthorizedOperation")

    findings, _ = _release(Broken(), ["S1-Fn-AAA"])
    assert len(findings) == 1 and "UnauthorizedOperation" in findings[0]


# --- through the real delete_stack -------------------------------------------


def _deployer(
    monkeypatch, delete_status: str, ec2: FakeEc2, in_vpc: Optional[bool] = True
):
    """``in_vpc=None``: the stack cannot be described, so its DeployInVPC is unknown
    and the stack is read by its name."""
    events: List[str] = []
    tree = {k: list(v) for k, v in TREE.items()}
    tree["S1"] = tree["arn:S1"]

    class Cfn(FakeCfn):
        def describe_stacks(self, StackName: str):  # noqa: N803
            if in_vpc is None:
                raise _ClientError("Throttling")
            return {
                "Stacks": [
                    {
                        "StackId": "arn:S1",
                        "StackStatus": "CREATE_COMPLETE",
                        "Parameters": [
                            {
                                "ParameterKey": "DeployInVPC",
                                "ParameterValue": "true" if in_vpc else "false",
                            }
                        ],
                    }
                ]
            }

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            events.append("delete_stack")
            # The record was taken before this point; whatever is read now is not
            # used.
            self.tree["arn:S1"] = []
            self.tree["S1"] = []

    class Glue:
        def get_crawler(self, Name):  # noqa: N803
            return {"Crawler": {"State": "READY"}}

    deployer = stack_mod.StackDeployer.__new__(stack_mod.StackDeployer)
    deployer.region = "us-west-2"
    deployer.cfn = Cfn(tree)
    monkeypatch.setattr(deployer, "_stack_exists", lambda *a, **k: True)
    monkeypatch.setattr(deployer, "_get_stack_buckets", lambda name: [])
    monkeypatch.setattr(deployer, "_cleanup_additional_resources", lambda sid: None)

    def _wait(name):
        events.append(f"waited:{delete_status}")
        return {"stack_name": name, "status": delete_status, "success": True}

    monkeypatch.setattr(deployer, "_wait_for_deletion", _wait)
    clients = {"ec2": ec2, "glue": Glue()}

    def _client(service, **kw):
        if service not in clients:
            raise RuntimeError(f"no {service} client in this test")
        return clients[service]

    monkeypatch.setattr(stack_mod.boto3, "client", _client)
    clock = Clock()
    monkeypatch.setattr(lambda_enis.time, "sleep", clock.sleep)
    monkeypatch.setattr(lambda_enis.time, "monotonic", clock)
    return deployer, events, clock


def _world() -> FakeEc2:
    return FakeEc2(
        {
            "eni-root": [
                "AWS Lambda VPC ENI-S1-ImageBootstrapFunction-AAA",
                "in-use",
                2,
            ],
            "eni-nested": [
                f"AWS Lambda VPC ENI-S1-DEEP-Fn-CCC-{UUID}",
                "available",
                0,
            ],
            "eni-neighbour": ["AWS Lambda VPC ENI-S1-2-Fn-DDD", "available", 0],
        }
    )


def test_delete_stack_removes_the_stacks_left_interfaces_after_the_delete(
    monkeypatch,
):
    ec2 = _world()
    deployer, events, clock = _deployer(monkeypatch, "DELETE_COMPLETE", ec2)
    result = deployer.delete_stack("S1", wait=True)
    assert events == ["delete_stack", "waited:DELETE_COMPLETE"]
    assert sorted(ec2.deleted) == ["eni-nested", "eni-root"]
    assert set(ec2.enis) == {"eni-neighbour"}
    assert clock.sleeps >= 1
    assert not result.get("warnings")


def test_a_failed_delete_makes_one_pass_without_waiting(monkeypatch):
    ec2 = _world()
    deployer, _events, clock = _deployer(monkeypatch, "DELETE_FAILED", ec2)
    result = deployer.delete_stack("S1", wait=True)
    assert ec2.deleted == ["eni-nested"]
    assert clock.sleeps == 0
    # Held by the functions the failed delete left, not shared with another
    # deployment, and the warning says so.
    (warning,) = [w for w in result["warnings"] if "eni-root" in w]
    assert "ended DELETE_FAILED" in warning and "shared" not in warning


def test_a_delete_not_waited_for_touches_no_interface_and_says_so(monkeypatch, caplog):
    ec2 = _world()
    deployer, _events, _clock = _deployer(monkeypatch, "DELETE_COMPLETE", ec2)
    with caplog.at_level("WARNING"):
        deployer.delete_stack("S1", wait=False)
    assert ec2.reads == 0 and ec2.deleted == []
    assert any(
        "Network interfaces after a delete" in r.getMessage() for r in caplog.records
    )


def test_a_stack_outside_a_vpc_is_not_warned_about(monkeypatch, caplog):
    ec2 = FakeEc2({})
    deployer, _events, _clock = _deployer(
        monkeypatch, "DELETE_COMPLETE", ec2, in_vpc=False
    )
    with caplog.at_level("WARNING"):
        deployer.delete_stack("S1", wait=False)
    assert not any("network interface" in r.getMessage() for r in caplog.records)


def test_an_ec2_client_that_cannot_be_built_leaves_the_delete_as_it_was(
    monkeypatch,
):
    deployer, events, _clock = _deployer(monkeypatch, "DELETE_COMPLETE", FakeEc2({}))

    def _client(service, **kw):
        if service == "ec2":
            raise RuntimeError("no ec2")
        return type("G", (), {"get_crawler": lambda self, Name: {"Crawler": {}}})()

    monkeypatch.setattr(stack_mod.boto3, "client", _client)
    result = deployer.delete_stack("S1", wait=True)
    assert result["status"] == "DELETE_COMPLETE"
    assert events == ["delete_stack", "waited:DELETE_COMPLETE"]
    assert any("not checked: no ec2" in w for w in result["warnings"])


def test_what_the_function_list_may_lack_reaches_the_result_warnings(monkeypatch):
    ec2 = _world()
    deployer, _events, _clock = _deployer(monkeypatch, "DELETE_COMPLETE", ec2)
    deployer.cfn.broken_events = {"arn:S1-PATTERN"}
    result = deployer.delete_stack("S1", wait=True)
    assert any("arn:S1-PATTERN" in w for w in result["warnings"])
    assert sorted(ec2.deleted) == ["eni-nested", "eni-root"]


def test_the_interface_wait_still_runs_when_the_force_delete_cleanup_raises(
    monkeypatch,
):
    from idp_sdk.exceptions import IDPStackError
    from idp_sdk.operations.stack import StackOperation

    ec2 = _world()
    deployer, _events, _clock = _deployer(monkeypatch, "DELETE_COMPLETE", ec2)

    def _boom(sid):
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(deployer, "cleanup_retained_resources", _boom)
    monkeypatch.setattr(stack_mod, "StackDeployer", lambda region: deployer)

    class Client:
        _region = "us-west-2"

        def _require_stack(self, name):
            return name

    with pytest.raises(IDPStackError):
        StackOperation(Client()).delete("S1", force_delete_all=True)
    assert sorted(ec2.deleted) == ["eni-nested", "eni-root"]


def test_a_waited_delete_outside_a_vpc_reads_no_function_and_no_interface(
    monkeypatch, caplog
):
    ec2 = _world()
    deployer, _events, _clock = _deployer(
        monkeypatch, "DELETE_COMPLETE", ec2, in_vpc=False
    )
    with caplog.at_level("WARNING"):
        result = deployer.delete_stack("S1", wait=True)
    assert ec2.reads == 0 and ec2.deleted == []
    assert not any(c.startswith("list:") for c in deployer.cfn.calls)
    assert not result.get("warnings")
    assert not any("network interface" in r.getMessage() for r in caplog.records)


def test_a_stack_whose_vpc_setting_cannot_be_read_is_still_swept(monkeypatch):
    ec2 = _world()
    deployer, _events, _clock = _deployer(
        monkeypatch, "DELETE_COMPLETE", ec2, in_vpc=None
    )
    deployer.delete_stack("S1", wait=True)
    assert sorted(ec2.deleted) == ["eni-nested", "eni-root"]


def test_the_interface_wait_runs_after_the_force_delete_cleanup(monkeypatch):
    """The sweep can wait 25 minutes; the retained-resource cleanup takes seconds,
    so it runs first, and the deferred sweep runs exactly once."""
    from idp_sdk.operations.stack import StackOperation

    ec2 = _world()
    deployer, events, _clock = _deployer(monkeypatch, "DELETE_COMPLETE", ec2)
    original = deployer.release_lambda_enis

    def _release(stack_name, result):
        events.append("release_enis")
        return original(stack_name, result)

    monkeypatch.setattr(deployer, "release_lambda_enis", _release)
    monkeypatch.setattr(
        deployer,
        "cleanup_retained_resources",
        lambda sid: events.append("cleanup_retained") or {},
    )
    monkeypatch.setattr(stack_mod, "StackDeployer", lambda region: deployer)

    class Client:
        _region = "us-west-2"

        def _require_stack(self, name):
            return name

    result = StackOperation(Client()).delete("S1", force_delete_all=True)
    assert events == [
        "delete_stack",
        "waited:DELETE_COMPLETE",
        "cleanup_retained",
        "release_enis",
    ]
    assert sorted(ec2.deleted) == ["eni-nested", "eni-root"]
    assert result.success and result.warnings == []


def test_the_sdk_result_carries_the_warnings(monkeypatch):
    from idp_sdk.operations.stack import StackOperation

    class Client:
        _region = "us-west-2"

        def _require_stack(self, name):
            return name

    def _delete_stack(self, stack_name, empty_buckets, wait, defer_eni_release):
        assert defer_eni_release is True
        return {
            "stack_name": stack_name,
            "stack_id": "arn:S1",
            "status": "DELETE_COMPLETE",
            "success": True,
            "warnings": ["network interface eni-1 not deleted: refused"],
        }

    monkeypatch.setattr(stack_mod.StackDeployer, "__init__", lambda self, region: None)
    monkeypatch.setattr(stack_mod.StackDeployer, "delete_stack", _delete_stack)
    result = StackOperation(Client()).delete("S1", wait=True)
    assert result.success
    assert result.warnings == ["network interface eni-1 not deleted: refused"]


def test_the_harness_copy_of_the_sweep_selects_and_waits_the_same_way(monkeypatch):
    """scripts/sdlc/teardown_sweeps.py cannot import this package, so its pattern
    and bounds are separate literals; a pattern that once required the UUID
    matched none of the image bootstrap function's interfaces there."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[4] / "scripts/sdlc/teardown_sweeps.py"
    spec = importlib.util.spec_from_file_location("_teardown_sweeps", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses resolve their annotations through sys.modules.
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    assert (
        module.LAMBDA_ENI_DESCRIPTION_RE.pattern == lambda_enis.DESCRIPTION_RE.pattern
    )
    assert module.DEFAULT_ENI_WAIT_SECONDS == lambda_enis.DEFAULT_WAIT_SECONDS
    assert module.ENI_POLL_SECONDS == lambda_enis.POLL_SECONDS


def test_what_the_cleanup_must_tell_the_user_reaches_the_result(monkeypatch):
    """A waited delete hands the cleanup's notes (the API Gateway logging role
    kept because the Region's setting names it, #3135) to ``result["warnings"]``,
    which ``idp-cli delete`` prints, and once only."""
    ec2 = _world()
    deployer, _events, _clock = _deployer(
        monkeypatch, "DELETE_COMPLETE", ec2, in_vpc=False
    )
    note = "Kept the retained role r: it is the API Gateway CloudWatch Logs role"
    monkeypatch.setattr(
        deployer,
        "_cleanup_additional_resources",
        lambda sid: deployer.__dict__.setdefault("_delete_notes", []).append(note),
    )
    result = deployer.delete_stack("S1", wait=True)
    assert result.get("warnings") == [note]
    assert "_delete_notes" not in deployer.__dict__
