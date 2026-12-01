# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The rollup must price the Lambdas of separately-installed feature stacks.

⚠️ The failure this guards is silence, not an error. ``_enumerate_stack_tree``
walks ``AWS::CloudFormation::Stack`` resources, so it reaches every NESTED
stack — but a feature installed by ``idp-feature-cli`` is its own ROOT stack
(``<root>-feature-<id>``, ``ParentId: null``). Its Lambdas carry a
``aws:cloudformation:stack-name`` tag naming the feature stack, the tag query
never asks for that value, and the functions are simply never enumerated.
``control_plane_hourly`` then has no row for the feature and every cost figure
reads as though it spent nothing.

Measured on a live stack: the IDP Monitor feature was the only emitter of
``BedrockInputTokens``/``BedrockOutputTokens`` in the account, so the
dashboard's Bedrock column read ``$0.00`` everywhere — which presents as a
pricing bug and is a discovery one.

These tests are offline: the tag client is stubbed, so nothing reaches an
account.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

ROLLUP = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "lambda"
    / "data_mart_rollup"
    / "index.py"
)


def _load() -> Any:
    """Load the rollup Lambda by path, with boto3 stubbed.

    Neither ``scripts/`` nor the Lambda's directory is on ``sys.path``, and the
    module builds its clients at import time — which raises ``NoRegionError``
    on a machine with no default region. Same pattern as
    ``test_data_plane_component_labels.py``.
    """
    spec = importlib.util.spec_from_file_location("data_mart_rollup_fsd", ROLLUP)
    assert spec and spec.loader, f"Could not load {ROLLUP}"
    module = importlib.util.module_from_spec(spec)
    with patch("boto3.client"):
        spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rollup() -> Any:
    return _load()


def _tag_page(*stack_names: str, token: str | None = None) -> dict:
    """One ``get_resources`` page, one Lambda per stack name."""
    return {
        "ResourceTagMappingList": [
            {
                "ResourceARN": f"arn:aws:lambda:us-east-1:1:function:{name}-fn",
                "Tags": [{"Key": "aws:cloudformation:stack-name", "Value": name}],
            }
            for name in stack_names
        ],
        **({"PaginationToken": token} if token else {}),
    }


class TestFeatureStackNames:
    def test_finds_a_feature_stack(self, rollup: Any) -> None:
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-qs1",
            "idp-dev-qs1-feature-idp-monitor",
            "idp-dev-qs1-APIRESOLVERSTACK-ABC123",
        )
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == [
                "idp-dev-qs1-feature-idp-monitor"
            ]

    def test_ignores_the_root_and_its_nested_stacks(self, rollup: Any) -> None:
        """⚠️ Matched on ``-feature-``, not on the root prefix.

        The BFS already returns nested stacks; matching ``<root>-`` would
        duplicate them and would also claim an unrelated stack that happens to
        share the prefix.
        """
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-qs1",
            "idp-dev-qs1-APIRESOLVERSTACK-ABC123",
            "idp-dev-qs1-PATTERNSTACK-DEF456",
            "idp-dev-qs1-something-else",
        )
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == []

    def test_does_not_claim_another_deployment(self, rollup: Any) -> None:
        """A different stack's feature must not be priced against this one."""
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-other-feature-idp-monitor",
            "idp-dev-qs1-feature-idp-monitor",
        )
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == [
                "idp-dev-qs1-feature-idp-monitor"
            ]

    def test_paginates(self, rollup: Any) -> None:
        client = MagicMock()
        client.get_resources.side_effect = [
            _tag_page("idp-dev-qs1-feature-a", token="more"),
            _tag_page("idp-dev-qs1-feature-b"),
        ]
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == [
                "idp-dev-qs1-feature-a",
                "idp-dev-qs1-feature-b",
            ]

    def test_deduplicates_many_lambdas_in_one_feature(self, rollup: Any) -> None:
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-qs1-feature-idp-monitor",
            "idp-dev-qs1-feature-idp-monitor",
        )
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == [
                "idp-dev-qs1-feature-idp-monitor"
            ]

    def test_a_tag_api_failure_does_not_fail_the_rollup(self, rollup: Any) -> None:
        """⚠️ Returns [] rather than raising.

        A rollup that dies because an OPTIONAL feature could not be enumerated
        is worse than one that prices the core stack and logs the gap: the
        former loses the hour for every component.
        """
        client = MagicMock()
        client.get_resources.side_effect = RuntimeError("AccessDenied")
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == []

    def test_no_features_installed_is_empty_not_an_error(self, rollup: Any) -> None:
        client = MagicMock()
        client.get_resources.return_value = _tag_page("idp-dev-qs1")
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == []

    def test_a_feature_installed_under_a_custom_stack_name_is_not_found(
        self, rollup: Any
    ) -> None:
        """⚠️ Records the known gap, so it is a measured bound and not a surprise.

        ``idp-feature-cli`` derives the stack name as ``stack_name or
        f"{host}-feature-{feature_id}"``, so ``--stack-name`` puts a feature
        outside this pattern and its Lambdas go unpriced — the same silence this
        function removes for a default install.

        The name is the only signal available: a feature stack carries no tags
        of its own, and its Lambdas carry only the CloudFormation-injected ones.
        Closing this needs either a tag the feature platform does not yet write
        or ``cloudformation:ListStacks``, which this role is not granted.

        If this test starts failing because such a stack IS found, the gap has
        been closed and this test should be replaced by one asserting the new
        signal rather than deleted.
        """
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-qs1",
            "my-optimizer-stack",  # installed with --stack-name
        )
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == []


class TestStackTreeIncludesFeatures:
    def test_the_cached_tree_appends_feature_stacks(self, rollup: Any) -> None:
        rollup._stack_tree_cache = None
        with (
            patch.object(rollup, "STACK_NAME", "idp-dev-qs1"),
            patch.object(
                rollup,
                "_enumerate_stack_tree",
                return_value=["idp-dev-qs1", "idp-dev-qs1-APIRESOLVERSTACK-ABC"],
            ),
            patch.object(
                rollup,
                "_feature_stack_names",
                return_value=["idp-dev-qs1-feature-idp-monitor"],
            ),
        ):
            tree = rollup._cached_stack_tree()
        rollup._stack_tree_cache = None

        assert "idp-dev-qs1-feature-idp-monitor" in tree, (
            "a feature stack is absent from the tree, so its Lambdas are never "
            "priced and the feature reads as costing nothing"
        )
        # The nested stacks must still be there — this adds, never replaces.
        assert "idp-dev-qs1-APIRESOLVERSTACK-ABC" in tree
        assert tree[0] == "idp-dev-qs1"

    def test_a_stack_in_both_lists_appears_once(self, rollup: Any) -> None:
        """The tag query and the BFS can both return the same name.

        A duplicate would make the tag query ask for it twice and double-count
        that stack's Lambdas into the hour.
        """
        rollup._stack_tree_cache = None
        with (
            patch.object(rollup, "STACK_NAME", "idp-dev-qs1"),
            patch.object(
                rollup,
                "_enumerate_stack_tree",
                return_value=["idp-dev-qs1", "idp-dev-qs1-feature-idp-monitor"],
            ),
            patch.object(
                rollup,
                "_feature_stack_names",
                return_value=["idp-dev-qs1-feature-idp-monitor"],
            ),
        ):
            tree = rollup._cached_stack_tree()
        rollup._stack_tree_cache = None

        assert tree.count("idp-dev-qs1-feature-idp-monitor") == 1
