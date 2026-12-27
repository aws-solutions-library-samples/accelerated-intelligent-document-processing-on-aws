# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``remove-deleted-stack-resources`` removes the Lambda network interfaces a
deleted stack left in its VPC.

``idp-cli delete --wait`` removes them as part of the delete (#3071), but a
stack deleted from the console, without ``--wait``, or before that existed
leaves them ``available`` with nothing to remove them. The sweep applies the
same rule as the delete: an interface goes only when its description names
exactly a function the deleted stack (or a nested stack) held, read from
CloudFormation by the stack's id, only while it is ``available``, and only when
that function no longer exists. Everything here runs against fakes that record
what was deleted, so each test asserts on the interfaces left as well as on the
ones removed.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core.cleanup_orphaned import OrphanedResourceCleanup

pytestmark = pytest.mark.unit

UUID = "0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7"
REGION = "us-west-2"


class _ClientError(Exception):
    pass


def _fn(name: str) -> Dict[str, str]:
    return {"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": name}


def _nested(arn: str) -> Dict[str, str]:
    return {"ResourceType": "AWS::CloudFormation::Stack", "PhysicalResourceId": arn}


class FakeCfn:
    """A deleted stack tree: resources per stack id, events per stack id."""

    def __init__(self, tree, events=None, broken=(), throttled=()):
        self.throttled = set(throttled)
        self.tree = tree
        self.events = events or {}
        self.broken = set(broken)
        self.reads: List[str] = []

    def list_stack_resources(self, StackName, NextToken=None):  # noqa: N803
        self.reads.append(StackName)
        if StackName in self.broken:
            raise _ClientError("AccessDenied: not authorized")
        if StackName in self.throttled:
            raise _ClientError("Throttling: Rate exceeded")
        return {"StackResourceSummaries": list(self.tree.get(StackName, []))}

    def describe_stack_events(self, StackName, NextToken=None):  # noqa: N803
        return {"StackEvents": list(self.events.get(StackName, []))}


class FakeEc2:
    def __init__(self, enis: Dict[str, List[str]], refuse=()):
        #: id -> [description, status]
        self.enis = {k: list(v) for k, v in enis.items()}
        self.refuse = set(refuse)
        self.deleted: List[str] = []
        self.reads = 0

    def describe_network_interfaces(self, Filters, NextToken=None):  # noqa: N803
        assert Filters == [{"Name": "description", "Values": ["AWS Lambda VPC ENI-*"]}]
        self.reads += 1
        return {
            "NetworkInterfaces": [
                {"NetworkInterfaceId": k, "Description": d, "Status": st}
                for k, (d, st) in sorted(self.enis.items())
            ]
        }

    def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
        if NetworkInterfaceId in self.refuse:
            raise _ClientError("UnauthorizedOperation")
        assert self.enis[NetworkInterfaceId][1] == "available", "forced an attached ENI"
        del self.enis[NetworkInterfaceId]
        self.deleted.append(NetworkInterfaceId)


class FakeLambda:
    def __init__(self, live=(), unreadable=()):
        self.live = set(live)
        self.unreadable = set(unreadable)

    def get_function(self, FunctionName):  # noqa: N803
        if FunctionName in self.unreadable:
            raise _ClientError("AccessDeniedException: no")
        if FunctionName in self.live:
            return {}
        raise _ClientError(
            f"ResourceNotFoundException: Function not found: {FunctionName}"
        )


class FakeSession:
    def __init__(self, ec2, lam):
        self.ec2, self.lam = ec2, lam

    def client(self, service, region_name=None, config=None):
        return {"ec2": self.ec2, "lambda": self.lam}[service]


def _desc(function: str, uuid: bool = True) -> str:
    return f"AWS Lambda VPC ENI-{function}" + (f"-{UUID}" if uuid else "")


def _cleanup(cfn, ec2, lam, deleted_names, instances) -> OrphanedResourceCleanup:
    c = OrphanedResourceCleanup.__new__(OrphanedResourceCleanup)
    c.region = REGION
    c.session = FakeSession(ec2, lam)
    c._cfn_clients = {REGION: cfn}
    c._deleted_stacks = {
        n: {"id": f"arn:{n}", "region": REGION, "status": "DELETE_COMPLETE"}
        for n in deleted_names
    }
    c._deleted_stack_instances = instances
    c._active_stacks = {}
    c._yes_to_all, c._no_to_all = {}, {}
    c._max_workers = 4
    c._discovery_complete = True
    c._regions_scanned = {REGION}
    c._regions_incomplete = {}
    # The one Region scanned is the only one enabled, so discovery covered it all.
    c._regions_limited = False
    c._enabled_regions_cache = [REGION]
    c._enabled_regions_error = ""
    return c


def _instance(name, stack_id, deleted="2026-12-01T00:00:00Z"):
    return {"name": name, "id": stack_id, "region": REGION, "deleted": deleted}


TREE = {
    "arn:IDP-A": [_fn("IDP-A-QueueSender-AAA"), _nested("arn:IDP-A-PATTERN")],
    "arn:IDP-A-PATTERN": [_fn("IDP-A-PATTERN-OcrFunction-BBB")],
}
EVENTS = {
    # An update replaced the original OCR function; its interface is named for it.
    "arn:IDP-A-PATTERN": [_fn("IDP-A-PATTERN-OcrFunction-OLD")],
}


def _world():
    return FakeEc2(
        {
            "eni-root": [_desc("IDP-A-QueueSender-AAA"), "available"],
            "eni-nested": [
                _desc("IDP-A-PATTERN-OcrFunction-BBB", uuid=False),
                "available",
            ],
            "eni-replaced": [_desc("IDP-A-PATTERN-OcrFunction-OLD"), "available"],
            # Another stack whose name starts with this one's: never by prefix.
            "eni-prefix": [_desc("IDP-AB-QueueSender-ZZZ"), "available"],
            "eni-attached": [_desc("IDP-A-QueueSender-AAA"), "in-use"],
        }
    )


def test_only_available_interfaces_named_for_the_deleted_stacks_functions_go():
    ec2 = _world()
    cfn = FakeCfn(TREE, EVENTS)
    c = _cleanup(cfn, ec2, FakeLambda(), ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")])

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert sorted(ec2.deleted) == ["eni-nested", "eni-replaced", "eni-root"]
    assert set(ec2.enis) == {"eni-prefix", "eni-attached"}
    assert result["errors"] == []
    assert any("eni-attached" in s and "still attached" in s for s in result["skipped"])
    # The interface named for another stack's function is reported, not deleted.
    assert any("eni-prefix" in w for w in result["warnings"])


def test_a_dry_run_deletes_nothing_and_names_what_would_go():
    ec2 = _world()
    c = _cleanup(
        FakeCfn(TREE, EVENTS),
        ec2,
        FakeLambda(),
        ["IDP-A"],
        [_instance("IDP-A", "arn:IDP-A")],
    )

    result = c.cleanup_lambda_enis(dry_run=True)

    assert ec2.deleted == []
    assert sorted(r.split(" ")[0] for r in result["deleted"]) == [
        "eni-nested",
        "eni-replaced",
        "eni-root",
    ]
    assert all("[DRY RUN]" in r for r in result["deleted"])


def test_an_interface_whose_function_still_exists_is_left_to_lambda():
    ec2 = _world()
    lam = FakeLambda(
        live={"IDP-A-QueueSender-AAA"}, unreadable={"IDP-A-PATTERN-OcrFunction-OLD"}
    )
    c = _cleanup(
        FakeCfn(TREE, EVENTS), ec2, lam, ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")]
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-nested"]
    assert "eni-root" in ec2.enis and "eni-replaced" in ec2.enis
    assert any(
        "eni-replaced" in w and "could not be checked" in w for w in result["warnings"]
    )


def test_a_deleted_deployment_of_a_name_a_live_stack_holds_again_is_swept():
    """Redeploying under the same name is the commonest way to be left with these
    interfaces. The deleted deployment is read by its id; the live one keeps its
    interfaces, attached ones and one named for a pinned function name it holds."""
    tree = {
        "arn:IDP-A/old": [
            _fn("IDP-A-QueueSender-AAA"),
            _fn("IDP-A-Pinned"),
        ],
    }
    ec2 = FakeEc2(
        {
            "eni-old": [_desc("IDP-A-QueueSender-AAA"), "available"],
            "eni-pinned": [_desc("IDP-A-Pinned"), "available"],
            "eni-live": [_desc("IDP-A-QueueSender-NEW"), "in-use"],
        }
    )
    cfn = FakeCfn(tree)
    # discover_idp_stacks drops the name from _deleted_stacks: a live stack has it.
    c = _cleanup(
        cfn,
        ec2,
        FakeLambda(live={"IDP-A-Pinned", "IDP-A-QueueSender-NEW"}),
        [],
        [_instance("IDP-A", "arn:IDP-A/old")],
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-old"]
    assert set(ec2.enis) == {"eni-pinned", "eni-live"}
    assert result["errors"] == []


def test_a_throttled_function_check_is_an_error():
    ec2 = FakeEc2({"eni-root": [_desc("IDP-A-QueueSender-AAA"), "available"]})

    class Throttled(FakeLambda):
        def get_function(self, FunctionName):  # noqa: N803
            raise _ClientError("ThrottlingException: Rate exceeded")

    c = _cleanup(
        FakeCfn(TREE, EVENTS),
        ec2,
        Throttled(),
        ["IDP-A"],
        [_instance("IDP-A", "arn:IDP-A")],
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == []
    assert len(result["errors"]) == 1 and "re-run" in result["errors"][0]
    assert result["warnings"] == []


def test_an_older_deployment_of_the_same_name_is_read_too():
    """A name deleted and redeployed has one id per deployment; the interfaces the
    older one left are named for its functions, not the newer one's."""
    tree = {
        "arn:IDP-A/new": [_fn("IDP-A-QueueSender-NEW")],
        "arn:IDP-A/old": [_fn("IDP-A-QueueSender-AAA")],
    }
    ec2 = FakeEc2({"eni-old": [_desc("IDP-A-QueueSender-AAA"), "available"]})
    cfn = FakeCfn(tree)
    c = _cleanup(
        cfn,
        ec2,
        FakeLambda(),
        ["IDP-A"],
        [
            _instance("IDP-A", "arn:IDP-A/old", "2026-11-01T00:00:00Z"),
            _instance("IDP-A", "arn:IDP-A/new", "2026-12-01T00:00:00Z"),
        ],
    )

    c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-old"]
    assert cfn.reads == ["arn:IDP-A/new", "arn:IDP-A/old"], "newest first"


def test_reading_stops_once_every_interface_is_attributed():
    tree = {
        "arn:IDP-A/new": [_fn("IDP-A-QueueSender-NEW")],
        "arn:IDP-A/old": [_fn("IDP-A-QueueSender-AAA")],
    }
    ec2 = FakeEc2({"eni-new": [_desc("IDP-A-QueueSender-NEW"), "available"]})
    cfn = FakeCfn(tree)
    c = _cleanup(
        cfn,
        ec2,
        FakeLambda(),
        ["IDP-A"],
        [
            _instance("IDP-A", "arn:IDP-A/old", "2026-11-01T00:00:00Z"),
            _instance("IDP-A", "arn:IDP-A/new", "2026-12-01T00:00:00Z"),
        ],
    )

    c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-new"] and cfn.reads == ["arn:IDP-A/new"]


def test_a_region_with_no_orphaned_interface_reads_no_stack():
    ec2 = FakeEc2({"eni-attached": [_desc("IDP-A-QueueSender-AAA"), "in-use"]})
    cfn = FakeCfn(TREE, EVENTS)
    c = _cleanup(cfn, ec2, FakeLambda(), ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")])

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert cfn.reads == [] and ec2.deleted == []
    assert result == {"deleted": [], "skipped": [], "errors": [], "warnings": []}


def test_a_stack_that_cannot_be_read_is_a_warning_and_nothing_of_it_is_deleted():
    ec2 = _world()
    cfn = FakeCfn(TREE, EVENTS, broken={"arn:IDP-A-PATTERN"})
    c = _cleanup(cfn, ec2, FakeLambda(), ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")])

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-root"]
    assert result["errors"] == []
    assert any("arn:IDP-A-PATTERN" in w and "not read" in w for w in result["warnings"])
    assert any("eni-nested" in w and "eni-replaced" in w for w in result["warnings"])


def test_a_refused_delete_is_an_error():
    ec2 = FakeEc2(
        {"eni-root": [_desc("IDP-A-QueueSender-AAA"), "available"]}, refuse={"eni-root"}
    )
    c = _cleanup(
        FakeCfn(TREE, EVENTS),
        ec2,
        FakeLambda(),
        ["IDP-A"],
        [_instance("IDP-A", "arn:IDP-A")],
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert len(result["errors"]) == 1 and "eni-root" in result["errors"][0]


IDP_TEMPLATE = json.dumps(
    {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "AWS GenAI IDP Accelerator - test fixture",
        "Resources": {"Queue": {"Type": "AWS::SQS::Queue", "Properties": {}}},
    }
)


def test_discovery_records_every_deleted_deployment_of_a_name(aws_credentials):
    with mock_aws():
        cfn = boto3.client("cloudformation", region_name="us-east-1")
        ids: List[Optional[Any]] = []
        for _ in range(2):
            ids.append(
                cfn.create_stack(StackName="IDP-again", TemplateBody=IDP_TEMPLATE)[
                    "StackId"
                ]
            )
            cfn.delete_stack(StackName="IDP-again")
        c = OrphanedResourceCleanup(region="us-east-1")
        c.discover_idp_stacks(regions=["us-east-1"])

    assert sorted(i["id"] for i in c._deleted_stack_instances) == sorted(ids)
    assert len(c._deleted_stacks) == 1


def test_a_nested_stack_listed_as_a_deleted_stack_of_its_own_is_read_once():
    """list_stacks names a deleted nested stack beside its root; the sweep reads it
    once, under the root, which is the stack it is attributed to."""
    ec2 = FakeEc2(
        {
            "eni-nested": [_desc("IDP-A-PATTERN-OcrFunction-BBB"), "available"],
            # Attributed to no stack, so every deleted stack is read.
            "eni-stranger": [_desc("OTHER-Fn-XYZ"), "available"],
        }
    )
    cfn = FakeCfn(TREE)
    c = _cleanup(
        cfn,
        ec2,
        FakeLambda(),
        ["IDP-A", "IDP-A-PATTERN"],
        [
            _instance("IDP-A-PATTERN", "arn:IDP-A-PATTERN", "2026-12-01T00:00:00Z"),
            _instance("IDP-A", "arn:IDP-A", "2026-12-01T00:00:01Z"),
        ],
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-nested"]
    assert cfn.reads == ["arn:IDP-A", "arn:IDP-A-PATTERN"]
    assert "stack: IDP-A," in result["deleted"][0]


def test_an_interface_list_that_cannot_be_read_is_an_error():
    class Unreadable(FakeEc2):
        def describe_network_interfaces(self, Filters, NextToken=None):  # noqa: N803
            raise _ClientError("UnauthorizedOperation")

    cfn = FakeCfn(TREE, EVENTS)
    c = _cleanup(
        cfn, Unreadable({}), FakeLambda(), ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")]
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert len(result["errors"]) == 1 and REGION in result["errors"][0]
    assert cfn.reads == []


def test_an_interface_lambda_deleted_first_is_not_an_error():
    class Vanishing(FakeEc2):
        def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
            raise _ClientError("InvalidNetworkInterfaceID.NotFound")

    ec2 = Vanishing({"eni-root": [_desc("IDP-A-QueueSender-AAA"), "available"]})
    c = _cleanup(
        FakeCfn(TREE, EVENTS),
        ec2,
        FakeLambda(),
        ["IDP-A"],
        [_instance("IDP-A", "arn:IDP-A")],
    )

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert result["errors"] == []
    assert result["deleted"] == ["eni-root (stack: IDP-A, already gone)"]


def test_a_region_whose_orphans_all_have_live_functions_reads_no_stack():
    ec2 = FakeEc2({"eni-root": [_desc("IDP-A-QueueSender-AAA"), "available"]})
    cfn = FakeCfn(TREE, EVENTS)
    lam = FakeLambda(live={"IDP-A-QueueSender-AAA"})
    c = _cleanup(cfn, ec2, lam, ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")])

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert cfn.reads == [] and ec2.deleted == [] and result["warnings"] == []


def test_a_throttled_stack_read_is_an_error_so_the_command_fails_and_can_be_rerun():
    ec2 = _world()
    cfn = FakeCfn(TREE, EVENTS, throttled={"arn:IDP-A-PATTERN"})
    c = _cleanup(cfn, ec2, FakeLambda(), ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")])

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == ["eni-root"]
    assert len(result["errors"]) == 1
    assert "arn:IDP-A-PATTERN" in result["errors"][0]
    assert "re-run" in result["errors"][0]


def test_called_before_discovery_it_discovers_first(monkeypatch):
    c = _cleanup(FakeCfn({}), FakeEc2({}), FakeLambda(), [], [])
    c._discovery_complete = False
    calls = []

    def discover(regions=None):
        calls.append(regions)
        c._discovery_complete = True

    monkeypatch.setattr(c, "discover_idp_stacks", discover)

    c.cleanup_lambda_enis(dry_run=True)

    assert calls == [None]


def test_no_interface_is_deleted_in_a_region_whose_stack_listing_failed_part_way():
    """A partial ListStacks may lack a live stack; nothing of that Region goes."""
    ec2 = _world()
    cfn = FakeCfn(TREE, EVENTS)
    c = _cleanup(cfn, ec2, FakeLambda(), ["IDP-A"], [_instance("IDP-A", "arn:IDP-A")])
    c._regions_incomplete = {REGION: "Throttling: Rate exceeded"}

    result = c.cleanup_lambda_enis(auto_approve=True)

    assert ec2.deleted == []
    assert result["deleted"] == []
    # Refused before any stack is read, so nothing of that Region is read.
    assert cfn.reads == []
    [error] = result["errors"]
    assert "could not all be listed" in error
    assert error.endswith("eni-nested, eni-prefix, eni-replaced, eni-root")


def test_run_cleanup_sweeps_interfaces_when_every_deleted_name_is_live_again(
    monkeypatch,
):
    """Discovery drops every deleted name a live stack holds again, which used to
    end run_cleanup with "nothing to clean up" before the interface sweep ran."""
    ec2 = FakeEc2({"eni-old": [_desc("IDP-A-QueueSender-AAA"), "available"]})
    c = _cleanup(
        FakeCfn({"arn:IDP-A/old": [_fn("IDP-A-QueueSender-AAA")]}),
        ec2,
        FakeLambda(),
        [],
        [_instance("IDP-A", "arn:IDP-A/old")],
    )
    c.account_id = "123456789012"
    monkeypatch.setattr(c, "discover_idp_stacks", lambda regions=None: None)

    results = c.run_cleanup(auto_approve=True)

    assert list(results) == ["lambda_network_interfaces"]
    assert ec2.deleted == ["eni-old"]
