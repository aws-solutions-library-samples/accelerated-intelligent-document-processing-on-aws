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
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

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


@pytest.fixture(autouse=True)
def _fresh_invocation(rollup: Any) -> Any:
    """Reset the rollup's per-invocation state before each test.

    ⚠️ The module is loaded once for the whole file, so its module-level caches
    outlive a test. ``handler`` clears them at the start of every real
    invocation, and each test here stands for one invocation — without this, the
    first test's memoised feature-stack result answers every later test and they
    pass or fail for reasons that have nothing to do with their own setup.
    """
    rollup._feature_names_memo = None
    rollup._feature_name_keys = {}
    rollup._stack_tree_cache = None
    rollup._feature_stack_cache = None
    rollup._data_plane_arn_cache = None
    rollup._resource_tags_cache.clear()
    return rollup


def _tag_page(
    *stack_names: str,
    token: str | None = None,
    key: str = "aws:cloudformation:stack-name",
) -> dict:
    """One ``get_resources`` page, one Lambda per stack name, tagged ``key``."""
    return {
        "ResourceTagMappingList": [
            {
                "ResourceARN": f"arn:aws:lambda:us-east-1:1:function:{name}-fn",
                "Tags": [{"Key": key, "Value": name}],
            }
            for name in stack_names
        ],
        **({"PaginationToken": token} if token else {}),
    }


@pytest.mark.unit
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
            # The second key's scan (idp:stack-name) finds nothing.
            _tag_page(key="idp:stack-name"),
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

    def test_a_throttle_is_re_raised_rather_than_degraded(self, rollup: Any) -> None:
        """⚠️ A throttle must replay the rollup, not quietly drop the feature.

        Degrading on one writes a SUCCESSFUL but incomplete hour, and the
        partition-exists check then stops any later pass re-filling it — so the
        under-count is permanent for that hour. Re-raising lets Lambda's async
        retry replay after a back-off, which is what clears a throttle.

        ⚠️ One concrete code, not a loop over the constant. Iterating
        ``_RETRYABLE_AWS_ERROR_CODES`` to check membership in that same constant
        asserts nothing, and the memo makes it worse: the first iteration stores
        the failure, so every later one is answered from the memo without the
        client being called at all. Six of seven codes could be deleted from the
        set and such a loop would still pass. The pair that does carry weight is
        this test plus ``test_a_non_retryable_client_error_still_degrades``.
        """
        client = MagicMock()
        client.get_resources.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "slow down"}},
            "GetResources",
        )
        with patch.object(rollup, "tagging_client", client):
            with pytest.raises(ClientError):
                rollup._feature_stack_names("idp-dev-qs1")

        assert client.get_resources.call_count == 1

    def test_a_non_retryable_client_error_still_degrades(self, rollup: Any) -> None:
        """Non-vacuity: AccessDenied is the case the degradation is FOR.

        A role without the tag grant must still price the core stack rather
        than lose the hour for every component.
        """
        client = MagicMock()
        client.get_resources.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "nope"}},
            "GetResources",
        )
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

        The name is the only signal this path can reach: a feature stack
        carries no tags of its own, and its Lambdas carry only the
        CloudFormation-injected ones. The authoritative source is the feature
        platform's ``InstalledFeatures`` table, which records each install's
        real ``stackName`` and needs only a DynamoDB read — two grants this
        role lacks, plus a fallback for ``EnableFeaturePlatform=false``. That
        registry, not a tag, is where this gap closes.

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


@pytest.mark.unit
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


@pytest.mark.unit
class TestTagFilterBatching:
    """``GetResources`` rejects a TagFilter with more than 25 Values.

    ⚠️ Overflow used to be unreachable: the list was the root plus its nested
    stacks, fixed by this repo's topology. Feature discovery makes it
    operator-controlled — one entry per installed feature AND one per nested
    stack inside each, since a feature's own nested stacks carry a tag value
    that starts with the same prefix. Past the cap the API answers
    ``ValidationException``, which nothing on this path catches, so the hour's
    rollup fails to the DLQ — worse than the silence discovery removes.
    """

    @staticmethod
    def _client(pages_per_call: int = 1) -> MagicMock:
        client = MagicMock()
        client.get_resources.side_effect = lambda **kw: {
            "ResourceTagMappingList": [
                {"ResourceARN": f"arn:aws:lambda:us-east-1:1:function:{v}-fn"}
                for v in kw["TagFilters"][0]["Values"]
            ]
        }
        return client

    def test_a_long_value_list_is_split_into_capped_batches(self, rollup: Any) -> None:
        names = [f"stack-{i}" for i in range(60)]
        client = self._client()
        with patch.object(rollup, "tagging_client", client):
            arns = rollup._get_resources_by_tag({rollup._STACK_NAME_TAG: names})

        sent = [
            c.kwargs["TagFilters"][0]["Values"]
            for c in client.get_resources.call_args_list
        ]
        assert all(len(b) <= rollup._MAX_TAG_FILTER_VALUES for b in sent), (
            f"a batch exceeded the cap: {[len(b) for b in sent]}"
        )
        # Every name was asked for, exactly once, and every ARN came back.
        assert sorted(v for b in sent for v in b) == sorted(names)
        assert len(arns) == len(names)

    def test_results_are_unioned_without_duplicates(self, rollup: Any) -> None:
        """Batching must not multiply a Lambda that matches in two batches."""
        client = MagicMock()
        client.get_resources.return_value = {
            "ResourceTagMappingList": [
                {"ResourceARN": "arn:aws:lambda:us-east-1:1:function:shared"}
            ]
        }
        names = [f"stack-{i}" for i in range(30)]  # forces two batches
        with patch.object(rollup, "tagging_client", client):
            arns = rollup._get_resources_by_tag({rollup._STACK_NAME_TAG: names})
        assert arns == ["arn:aws:lambda:us-east-1:1:function:shared"]

    def test_the_longest_key_is_the_one_batched(self, rollup: Any) -> None:
        """⚠️ Not the first key dict iteration happens to yield.

        The data-plane query sends ``{stack-name: [...many...], idp:plane:
        ["data"]}``. Batching ``idp:plane`` and AND-ing the long stack list
        sends exactly the over-cap filter the batching exists to prevent, while
        looking fixed — so the choice of key is asserted, not assumed.
        """
        names = [f"stack-{i}" for i in range(40)]
        client = self._client()
        with patch.object(rollup, "tagging_client", client):
            rollup._get_resources_by_tag(
                {"idp:plane": ["data"], rollup._STACK_NAME_TAG: names}
            )

        for call in client.get_resources.call_args_list:
            for f in call.kwargs["TagFilters"]:
                assert len(f["Values"]) <= rollup._MAX_TAG_FILTER_VALUES, (
                    f"key {f['Key']!r} was sent {len(f['Values'])} values"
                )

    def test_a_short_list_still_makes_exactly_one_request(self, rollup: Any) -> None:
        """Non-vacuity: today's six-name tree must not become six requests."""
        client = self._client()
        with patch.object(rollup, "tagging_client", client):
            rollup._get_resources_by_tag({rollup._STACK_NAME_TAG: ["a", "b", "c"]})
        assert client.get_resources.call_count == 1


@pytest.mark.unit
class TestComponentFromDeclaredTag:
    """A resource's component comes from what its template declared.

    ⚠️ The rules match the function NAME, which a feature chooses. The IDP
    Monitor names its resolver ``<stack>-idp-monitor-dashboard-resolver``,
    matching no rule and landing in ``other-control`` — while its
    CloudFormation logical id would have matched. Any feature can do that and
    the failure is silent, which is why the declared tag outranks the rules,
    exactly as ``idp:plane=data`` does for the plane.

    What this attributes is LAMBDA COMPUTE, which dominates control-plane cost
    for most of the fleet but not for the agent Lambdas, where Bedrock tokens
    do, and not where Athena's per-query floor binds. Measure the split per
    stack rather than assuming one: a ratio taken before that floor was
    applied understated Athena by orders of magnitude and is void. Compute
    cannot come from the emitted ``Component`` at all, because
    ``Duration``/``Invocations`` are AWS-native metrics with no custom
    dimensions.
    """

    def test_the_feature_tag_wins_over_the_name_rules(self, rollup: Any) -> None:
        # A name that WOULD match a host rule, so this cannot pass by accident.
        assert (
            rollup._component_for_function("idp-dev-qs1-DashboardResolverFunction-A")
            == "monitor-dashboard"
        )
        assert (
            rollup._component_for_lambda(
                "idp-dev-qs1-DashboardResolverFunction-A",
                {"idp:feature-id": "idp-auto-optimizer"},
            )
            == "feature:idp-auto-optimizer"
        )

    def test_the_monitors_real_resolver_is_attributed_once_tagged(
        self, rollup: Any
    ) -> None:
        """The live case: unmatched by any rule, so the tag is the only signal."""
        fn = "idp-dev-qs1-idp-monitor-dashboard-resolver"
        assert rollup._component_for_lambda(fn, None) == "other-control"
        assert (
            rollup._component_for_lambda(fn, {"idp:feature-id": "idp-monitor"})
            == "feature:idp-monitor"
        )

    def test_an_untagged_lambda_still_reaches_the_rules(self, rollup: Any) -> None:
        """Non-vacuity: the tag must not become the only path.

        Host Lambdas carry no feature tag and must keep their rule-derived
        component, or this change would relabel the entire host fleet.
        """
        for fn, expected in [
            ("idp-dev-qs1-DataMartRollupFunction-A", "rollup-lambda"),
            ("idp-dev-qs1-TestResultsResolverFunction-A", "test-results"),
            ("idp-dev-qs1-SomethingUnknown-A", "other-control"),
        ]:
            assert rollup._component_for_lambda(fn, {}) == expected
            assert rollup._component_for_lambda(fn, None) == expected

    def test_a_blank_or_whitespace_tag_is_not_a_feature(self, rollup: Any) -> None:
        """An empty tag value must not produce ``feature:``.

        A CloudFormation parameter left unset renders as an empty string, so
        this is the shape a misconfigured template actually produces.
        """
        for value in ["", "   "]:
            assert (
                rollup._component_for_lambda(
                    "idp-dev-qs1-DataMartRollupFunction-A",
                    {"idp:feature-id": value},
                )
                == "rollup-lambda"
            )

    def test_the_prefix_keeps_a_feature_from_colliding_with_a_host_component(
        self, rollup: Any
    ) -> None:
        """⚠️ ``feature:`` is load-bearing, not decoration.

        A feature id may be anything, including an existing host component
        name. Without the prefix, a feature called ``test-results`` would merge
        into Test Studio's row silently.
        """
        assert (
            rollup._component_for_lambda("fn", {"idp:feature-id": "test-results"})
            == "feature:test-results"
        )


@pytest.mark.unit
class TestDiscoveryRetainsTags:
    """The tags arrive in the discovery response and must not be dropped.

    They are in the same ``ResourceTagMappingList`` page as the ARN, so this
    costs no extra call — the previous code read ``ResourceARN`` and discarded
    the rest, which is why attribution had to be inferred from the name.
    """

    def test_tags_are_cached_per_arn(self, rollup: Any) -> None:
        arn = "arn:aws:lambda:us-east-1:1:function:feature-fn"
        client = MagicMock()
        client.get_resources.return_value = {
            "ResourceTagMappingList": [
                {
                    "ResourceARN": arn,
                    "Tags": [
                        {"Key": "aws:cloudformation:stack-name", "Value": "s"},
                        {"Key": "idp:feature-id", "Value": "idp-monitor"},
                    ],
                }
            ]
        }
        rollup._resource_tags_cache.clear()
        with patch.object(rollup, "tagging_client", client):
            arns = rollup._get_resources_by_tag({rollup._STACK_NAME_TAG: ["s"]})

        assert arns == [arn]
        assert rollup._resource_tags_cache[arn]["idp:feature-id"] == "idp-monitor"
        # And the component resolves from it end to end.
        assert (
            rollup._component_for_lambda("feature-fn", rollup._resource_tags_cache[arn])
            == "feature:idp-monitor"
        )
        rollup._resource_tags_cache.clear()

    def test_a_resource_with_no_tags_is_recorded_as_empty_not_absent(
        self, rollup: Any
    ) -> None:
        """``Tags`` may be missing from a mapping; that must not raise."""
        arn = "arn:aws:lambda:us-east-1:1:function:bare"
        client = MagicMock()
        client.get_resources.return_value = {
            "ResourceTagMappingList": [{"ResourceARN": arn}]
        }
        rollup._resource_tags_cache.clear()
        with patch.object(rollup, "tagging_client", client):
            rollup._get_resources_by_tag({rollup._STACK_NAME_TAG: ["s"]})
        assert rollup._resource_tags_cache[arn] == {}
        rollup._resource_tags_cache.clear()


@pytest.mark.unit
class TestTerraformDeployment:
    """A feature's Lambdas must be found on a Terraform deployment too.

    ⚠️ Two key spaces. A Terraform deployment tags its own functions
    ``idp:stack-name``, because CloudFormation's key is reserved — but a Feature
    Platform extension installs as its own CloudFormation stack even beside
    that deployment, so its resources carry ``aws:cloudformation:stack-name``.
    Following the host's key for feature discovery would match nothing there,
    leaving every extension's cost unreported on the deployment type a large
    share of customers run.
    """

    @staticmethod
    def _tf_module() -> Any:
        """Load the rollup as a Terraform deployment configures it."""
        import importlib.util
        import os as _os

        spec = importlib.util.spec_from_file_location("dmr_tf", ROLLUP)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        with (
            patch.dict(
                _os.environ,
                {
                    "REPORTING_DATABASE": "d",
                    "REPORTING_BUCKET": "b",
                    "STACK_NAME": "tfidp",
                    "ATHENA_WORKGROUP": "primary",
                    "IDP_TF_RESOURCE_DIRECTORY": "/tmp/tf",
                },
            ),
            patch("boto3.client"),
        ):
            spec.loader.exec_module(module)
        return module

    def test_the_two_keys_differ_under_terraform(self) -> None:
        m = self._tf_module()
        assert m._STACK_NAME_TAG == "idp:stack-name"
        assert m._CFN_STACK_NAME_TAG == "aws:cloudformation:stack-name"

    def test_feature_discovery_queries_the_cloudformation_key(self) -> None:
        """A CloudFormation-installed feature is CFN-tagged whatever the host is,
        so that key is scanned first; the Terraform key follows."""
        m = self._tf_module()
        client = MagicMock()
        client.get_resources.return_value = {
            "ResourceTagMappingList": [
                {
                    "ResourceARN": "arn:aws:lambda:us-east-1:1:function:f",
                    "Tags": [
                        {
                            "Key": "aws:cloudformation:stack-name",
                            "Value": "tfidp-feature-idp-monitor",
                        }
                    ],
                }
            ]
        }
        with patch.object(m, "tagging_client", client):
            assert m._feature_stack_names("tfidp") == ["tfidp-feature-idp-monitor"]

        keys = [
            c.kwargs["TagFilters"][0]["Key"]
            for c in client.get_resources.call_args_list
        ]
        assert keys == ["aws:cloudformation:stack-name", "idp:stack-name"], (
            f"feature discovery queried {keys!r}; without the CloudFormation key a "
            "CloudFormation-installed extension stays unpriced"
        )

    def test_both_key_spaces_are_queried_for_arns(self) -> None:
        """Host stacks under the host's key, feature stacks under the CFN key."""
        m = self._tf_module()
        m._stack_tree_cache = ["tfidp", "tfidp-PATTERNSTACK"]
        m._feature_stack_cache = ["tfidp-feature-idp-monitor"]
        try:
            queries = m._stack_tag_queries()
        finally:
            m._stack_tree_cache = None
            m._feature_stack_cache = None

        assert queries == [
            ("idp:stack-name", ["tfidp", "tfidp-PATTERNSTACK"]),
            ("aws:cloudformation:stack-name", ["tfidp-feature-idp-monitor"]),
        ]

    def test_cloudformation_still_makes_a_single_query(self, rollup: Any) -> None:
        """Non-vacuity: the common path must not pay for a second call.

        Both keys are the same string there, so the pairs collapse to one.
        """
        rollup._stack_tree_cache = ["idp-dev-qs1", "idp-dev-qs1-NESTED"]
        rollup._feature_stack_cache = ["idp-dev-qs1-feature-idp-monitor"]
        try:
            queries = rollup._stack_tag_queries()
        finally:
            rollup._stack_tree_cache = None
            rollup._feature_stack_cache = None

        assert queries == [
            (
                "aws:cloudformation:stack-name",
                [
                    "idp-dev-qs1",
                    "idp-dev-qs1-NESTED",
                    "idp-dev-qs1-feature-idp-monitor",
                ],
            )
        ]


@pytest.mark.unit
class TestFeatureScanIsMemoised:
    """One invocation scans the account for feature stacks at most once.

    ⚠️ The scan is a key-only tag query over every CloudFormation-created
    Lambda in the account, so in a large account it is many paginated calls.
    Both outcomes are memoised, and the failure matters more than the success:
    a throttle re-raises by design, so ``_cached_stack_tree`` never assigns its
    cache, and the next arm of the same invocation would re-enter and scan the
    whole account again before the hour finally fails.
    """

    def test_a_second_call_does_not_rescan(self, rollup: Any) -> None:
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-qs1", "idp-dev-qs1-feature-idp-monitor"
        )
        with patch.object(rollup, "tagging_client", client):
            first = rollup._feature_stack_names("idp-dev-qs1")
            second = rollup._feature_stack_names("idp-dev-qs1")

        assert first == second == ["idp-dev-qs1-feature-idp-monitor"]
        # One scan per stack-name key, and none again.
        assert client.get_resources.call_count == 2

    def test_a_throttle_is_re_raised_without_rescanning(self, rollup: Any) -> None:
        client = MagicMock()
        client.get_resources.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "slow down"}},
            "GetResources",
        )
        with patch.object(rollup, "tagging_client", client):
            for _ in range(3):
                with pytest.raises(ClientError):
                    rollup._feature_stack_names("idp-dev-qs1")

        assert client.get_resources.call_count == 1, (
            "the account was scanned again after a throttle; a multi-arm "
            "invocation would repeat the whole scan before failing the hour"
        )

    def test_the_scan_asks_for_the_largest_page(self, rollup: Any) -> None:
        """The default page is 50; a key-only filter pages the whole account."""
        client = MagicMock()
        client.get_resources.return_value = _tag_page("idp-dev-qs1")
        with patch.object(rollup, "tagging_client", client):
            rollup._feature_stack_names("idp-dev-qs1")
        assert client.get_resources.call_args.kwargs["ResourcesPerPage"] == 100


@pytest.mark.unit
class TestScanIsSkippedWithoutTheFeaturePlatform:
    """No feature platform, no scan.

    ⚠️ The scan is a key-only tag query over every CloudFormation-created
    Lambda in the ACCOUNT. With ``EnableFeaturePlatform=false`` there can be no
    feature stack, so it can only return empty — and in a shared account those
    pages are paid every hour by every deployment, each one another chance of
    the throttle that fails the hour.
    """

    def test_a_disabled_platform_makes_no_call(self, rollup: Any) -> None:
        client = MagicMock()
        # ⚠️ A TERMINATING page, even though the gate means it is never read.
        # A bare MagicMock answers every `get("PaginationToken")` truthily, so
        # if the gate were ever removed the paginator would spin forever and
        # this test would HANG rather than fail — and a hanging test reports
        # nothing at all. With a real page, removing the gate makes the
        # assertion below fail in milliseconds.
        client.get_resources.return_value = _tag_page("idp-dev-qs1")
        with (
            patch.dict(os.environ, {"FEATURE_PLATFORM_ENABLED": "false"}),
            patch.object(rollup, "tagging_client", client),
        ):
            assert rollup._feature_stack_names("idp-dev-qs1") == []
        client.get_resources.assert_not_called()

    def test_an_enabled_platform_still_scans(self, rollup: Any) -> None:
        """Non-vacuity: the gate must not switch discovery off for everyone."""
        client = MagicMock()
        client.get_resources.return_value = _tag_page(
            "idp-dev-qs1", "idp-dev-qs1-feature-idp-monitor"
        )
        with (
            patch.dict(os.environ, {"FEATURE_PLATFORM_ENABLED": "true"}),
            patch.object(rollup, "tagging_client", client),
        ):
            assert rollup._feature_stack_names("idp-dev-qs1") == [
                "idp-dev-qs1-feature-idp-monitor"
            ]
        assert client.get_resources.call_count == 2

    def test_an_absent_variable_means_enabled(self, rollup: Any) -> None:
        """⚠️ A stack deployed before this variable existed must keep scanning.

        Defaulting to off would silently stop pricing extensions on every
        already-deployed stack at the moment this code shipped — the same class
        of silent regression the whole change exists to remove.
        """
        client = MagicMock()
        client.get_resources.return_value = _tag_page("idp-dev-qs1")
        env = {k: v for k, v in os.environ.items() if k != "FEATURE_PLATFORM_ENABLED"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(rollup, "tagging_client", client),
        ):
            rollup._feature_stack_names("idp-dev-qs1")
        assert client.get_resources.call_count == 2


@pytest.mark.unit
class TestTerraformInstalledExtension:
    """An extension installed with ``idp-feature-cli deploy --terraform`` is a
    Terraform module, so its functions carry ``idp:stack-name`` with the same
    ``<host>-feature-<id>`` value, beside a CloudFormation host as beside a
    Terraform one. Found only under the CloudFormation key it would never be
    priced, and read as costing nothing."""

    @staticmethod
    def _client() -> MagicMock:
        client = MagicMock()

        def pages(**kwargs: Any) -> dict:
            key = kwargs["TagFilters"][0]["Key"]
            if key == "idp:stack-name":
                return _tag_page("idp-dev-qs1-feature-tf", key=key)
            return _tag_page("idp-dev-qs1-feature-cfn")

        client.get_resources.side_effect = pages
        return client

    def test_it_is_found_and_queried_under_its_own_key(self, rollup: Any) -> None:
        with patch.object(rollup, "tagging_client", self._client()):
            names = rollup._feature_stack_names("idp-dev-qs1")
        assert names == ["idp-dev-qs1-feature-cfn", "idp-dev-qs1-feature-tf"]
        rollup._stack_tree_cache = ["idp-dev-qs1", *names]
        rollup._feature_stack_cache = names
        try:
            queries = rollup._stack_tag_queries()
        finally:
            rollup._stack_tree_cache = None
            rollup._feature_stack_cache = None
        assert queries == [
            (
                "aws:cloudformation:stack-name",
                ["idp-dev-qs1", "idp-dev-qs1-feature-cfn"],
            ),
            ("idp:stack-name", ["idp-dev-qs1-feature-tf"]),
        ]

    def test_a_value_under_the_terraform_key_must_still_name_a_feature(
        self, rollup: Any
    ) -> None:
        """The host's own Terraform functions carry the key too, with the root and
        nested-module names; those are not features."""
        client = MagicMock()
        client.get_resources.side_effect = lambda **kw: _tag_page(
            "idp-dev-qs1", "idp-dev-qs1-PATTERNSTACK", key=kw["TagFilters"][0]["Key"]
        )
        with patch.object(rollup, "tagging_client", client):
            assert rollup._feature_stack_names("idp-dev-qs1") == []
