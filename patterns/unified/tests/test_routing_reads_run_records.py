# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every function that routes a document to review can read a test run's record.

``idp_common.review_queues.routing.is_test_studio_document`` recognises a Test
Studio run's document by its run's folder as well as its markers, which reads the
``testrun#<id>`` record from ``TRACKING_TABLE``. Without that variable it can judge
by the markers only, so each function that calls it is held here to having the
variable and a read of the table.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "template.yaml"

#: The functions whose code calls ``review_mode``, ``route_for_review`` or
#: ``routing_step.decide``: the two result-assembly steps and the routing step.
ROUTING_FUNCTIONS = (
    "ProcessResultsFunction",
    "BDAProcessResultsFunction",
    "RoutingFunction",
)

_READ_POLICIES = ("DynamoDBReadPolicy", "DynamoDBCrudPolicy")


class _Loader(yaml.SafeLoader):
    """Reads CloudFormation's short-form tags as ``{tag: value}``."""


def _tagged(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {suffix: value}


_Loader.add_multi_constructor("!", _tagged)


@pytest.fixture(scope="module")
def resources():
    text = TEMPLATE.read_text(encoding="utf-8")
    template = yaml.load(text, Loader=_Loader)  # nosec B506 - a SafeLoader subclass
    return template["Resources"]


def _reads_tracking_table(policy) -> bool:
    if not isinstance(policy, dict):
        return False
    for name in _READ_POLICIES:
        if name in policy and policy[name].get("TableName") == {"Ref": "TrackingTable"}:
            return True
    for statement in policy.get("Statement") or []:
        actions = statement.get("Action")
        actions = [actions] if isinstance(actions, str) else actions or []
        if "dynamodb:GetItem" in actions and "${TrackingTable}" in str(
            statement.get("Resource")
        ):
            return True
    return False


@pytest.mark.parametrize("name", ROUTING_FUNCTIONS)
def test_a_routing_function_names_and_reads_the_tracking_table(resources, name):
    properties = resources[name]["Properties"]
    variables = properties["Environment"]["Variables"]
    assert variables.get("TRACKING_TABLE") == {"Ref": "TrackingTable"}
    assert any(_reads_tracking_table(p) for p in properties["Policies"]), name
