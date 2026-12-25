# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which stacks ``OrphanedResourceCleanup`` treats as IDP stacks.

Every sweep in ``idp_sdk._core.cleanup_orphaned`` attributes a resource to a
stack and deletes it when ``get_stack_state`` answers ``DELETED``, so the
discovery step decides what ``idp-cli remove-deleted-stack-resources`` may
destroy. A stack counts as an IDP stack only when its template's Description
begins with the solution's marker; its name is never consulted. A live stack of
any other solution still protects the resources named after it.

The deletion tests run against ``moto`` and read the fake service back, as the
companion file ``test_cleanup_orphaned_resources.py`` does, so that a kept
table is shown to still exist rather than a delete call merely not recorded.
"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core.cleanup_orphaned import (
    IDP_DESCRIPTION_MARKER,
    OrphanedResourceCleanup,
    is_idp_stack_summary,
)

REGION = "us-east-1"


def template(description: str | None) -> str:
    body = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Resources": {"Queue": {"Type": "AWS::SQS::Queue", "Properties": {}}},
    }
    if description is not None:
        body["Description"] = description
    return json.dumps(body)


IDP_TEMPLATE = template(f"{IDP_DESCRIPTION_MARKER} (uksb-test) (v0.7.1)")
OTHER_TEMPLATE = template("Somebody else's application")


def deploy(name: str, body: str, delete: bool = False) -> None:
    cfn = boto3.client("cloudformation", region_name=REGION)
    cfn.create_stack(StackName=name, TemplateBody=body)
    if delete:
        cfn.delete_stack(StackName=name)


def create_table(name: str) -> None:
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


def surviving_tables() -> set:
    ddb = boto3.client("dynamodb", region_name=REGION)
    return set(ddb.list_tables()["TableNames"])


def discovered() -> OrphanedResourceCleanup:
    cleanup = OrphanedResourceCleanup(region=REGION)
    cleanup.discover_idp_stacks(regions=[REGION])
    return cleanup


@pytest.fixture
def aws(aws_credentials):
    with mock_aws():
        yield aws_credentials


@pytest.mark.unit
@pytest.mark.parametrize(
    "summary",
    [
        # The old fallback accepted every one of these by name alone.
        {"StackName": "IDP-other", "TemplateDescription": "Another solution"},
        {"StackName": "IDP-x-PATTERN2STACK-ABC", "TemplateDescription": "Other"},
        {"StackName": "IDP-p1-x", "TemplateDescription": ""},
        {"StackName": "IDP-nodesc"},
        # The marker somewhere other than the start is not the solution's own.
        {
            "StackName": "copycat",
            "TemplateDescription": f"Built on the {IDP_DESCRIPTION_MARKER}",
        },
        {"StackName": "IDP-none", "TemplateDescription": None},
    ],
)
def test_a_stack_is_not_idp_because_of_its_name(summary):
    assert is_idp_stack_summary(summary) is False


@pytest.mark.unit
@pytest.mark.parametrize(
    "description",
    [
        "AWS GenAI IDP Accelerator (uksb-r8evguc4p9) (SO9027) (v0.7.1)",
        "AWS GenAI IDP Accelerator (uksb-r8evguc4p9) (SO9027) (v0.7.1) (Headless)",
        "AWS GenAI IDP Accelerator - Unified Pattern (BDA + Bedrock FMs Pipeline)",
        "AWS GenAI IDP Accelerator - Bedrock Knowledge Base setup\n",
        "  AWS GenAI IDP Accelerator - leading whitespace from a folded scalar",
    ],
)
def test_every_shape_of_the_solutions_own_description_is_idp(description):
    # Any name: the name plays no part.
    assert is_idp_stack_summary(
        {"StackName": "my-docs", "TemplateDescription": description}
    )


@pytest.mark.unit
def test_a_deleted_stack_named_like_idp_but_from_another_template_is_not_swept(aws):
    """``IDP-other`` was accepted by name alone, and its table deleted."""
    deploy("IDP-other", OTHER_TEMPLATE, delete=True)
    create_table("IDP-other-TrackingTable-1AB")

    cleanup = discovered()
    assert cleanup.get_stack_state("IDP-other")[0] == "UNKNOWN"

    results = cleanup.cleanup_dynamodb_tables(auto_approve=True)

    assert results["deleted"] == []
    assert "IDP-other-TrackingTable-1AB" in surviving_tables()


@pytest.mark.unit
def test_a_deleted_idp_stack_is_found_whatever_it_is_called(aws):
    deploy("acme-docs", IDP_TEMPLATE, delete=True)
    create_table("acme-docs-TrackingTable-1AB")

    cleanup = discovered()
    assert cleanup.get_stack_state("acme-docs")[0] == "DELETED"

    results = cleanup.cleanup_dynamodb_tables(auto_approve=True)

    assert results["deleted"] == ["acme-docs-TrackingTable-1AB (stack: acme-docs)"]
    assert "acme-docs-TrackingTable-1AB" not in surviving_tables()


@pytest.mark.unit
def test_a_live_stack_of_another_solution_protects_a_deleted_idp_stacks_name(aws):
    """A deleted IDP stack's name now held by a live stack of something else.

    The table is named after the stack and so cannot be told apart by name; it
    has to be kept, because a live stack of that name exists. Before this was
    recorded, the live stack was ignored for not being an IDP stack, and the
    name read as DELETED.
    """
    deploy("acme-docs", IDP_TEMPLATE, delete=True)
    deploy("acme-docs", OTHER_TEMPLATE)
    create_table("acme-docs-TrackingTable-1AB")

    cleanup = discovered()
    # Not reported as an IDP stack, and not as a deleted one.
    assert cleanup.get_stack_state("acme-docs") == ("UNKNOWN", None)
    assert "acme-docs" not in cleanup._deleted_stacks

    results = cleanup.cleanup_dynamodb_tables(auto_approve=True)

    assert results["deleted"] == []
    assert "acme-docs-TrackingTable-1AB" in surviving_tables()
    # The deleted IDP instance is still recorded, for the id-matched sweep.
    assert [i["name"] for i in cleanup._deleted_stack_instances] == ["acme-docs"]


@pytest.mark.unit
def test_only_idp_stacks_are_reported_as_active_idp_stacks(aws):
    """A live stack of another solution is not counted or reported as IDP."""
    deploy("acme-docs", IDP_TEMPLATE)
    deploy("IDP-other", OTHER_TEMPLATE)

    found = OrphanedResourceCleanup(region=REGION).discover_idp_stacks(regions=[REGION])

    assert set(found["active_stacks"]) == {"acme-docs"}
    assert found["deleted_stacks"] == {}
