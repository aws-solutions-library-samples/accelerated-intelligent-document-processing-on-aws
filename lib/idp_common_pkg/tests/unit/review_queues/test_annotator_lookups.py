# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Cognito reads behind assignment and the bulk job role re-check (stub client)."""

from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.annotators import (
    annotator_candidates,
    cognito_groups_lookup,
)

pytestmark = pytest.mark.unit

POOL = "us-east-1_pool"


def _user(username, email, *, sub="s", enabled=True):
    return {
        "Username": username,
        "Enabled": enabled,
        "Attributes": [
            {"Name": "email", "Value": email},
            {"Name": "sub", "Value": sub},
        ],
    }


class TestCognitoGroupsLookup:
    def test_it_reads_the_groups_of_the_recorded_username(self):
        client = MagicMock()
        client.list_users.return_value = {"Users": [_user("rev", "Rev@x")]}
        client.admin_list_groups_for_user.side_effect = [
            {"Groups": [{"GroupName": "Reviewer"}], "NextToken": "t"},
            {"Groups": [{"GroupName": "Viewer"}]},
        ]
        lookup = cognito_groups_lookup(POOL, lambda: client)
        assert lookup("rev", "Rev@x") == frozenset({"Reviewer", "Viewer"})
        assert client.list_users.call_args.kwargs["Filter"] == 'username = "rev"'
        assert client.admin_list_groups_for_user.call_args.kwargs["NextToken"] == "t"

    def test_without_a_username_it_reads_by_the_issued_address(self):
        client = MagicMock()
        client.list_users.return_value = {"Users": [_user("u1", "Rev@x")]}
        client.admin_list_groups_for_user.return_value = {"Groups": []}
        assert cognito_groups_lookup(POOL, lambda: client)("", "Rev@x") == frozenset()
        assert client.list_users.call_args.kwargs["Filter"] == 'email = "Rev@x"'

    @pytest.mark.parametrize(
        "users",
        [
            [],
            [_user("rev", "r@x", enabled=False)],
            [_user("a", "r@x"), _user("b", "r@x")],
        ],
        ids=["gone", "disabled", "ambiguous"],
    )
    def test_no_single_enabled_account_reads_as_no_role(self, users):
        client = MagicMock()
        client.list_users.return_value = {"Users": users}
        assert cognito_groups_lookup(POOL, lambda: client)("rev", "r@x") is None
        client.admin_list_groups_for_user.assert_not_called()

    def test_nothing_to_look_up_by_reads_as_no_role(self):
        client = MagicMock()
        assert cognito_groups_lookup(POOL, lambda: client)("", "") is None
        client.list_users.assert_not_called()


class TestAnnotatorCandidates:
    def test_each_enabled_annotator_with_their_admin_membership(self):
        client = MagicMock()

        def members(**kwargs):
            if kwargs["GroupName"] == "Admin":
                return {"Users": [_user("boss", "Boss@x", sub="s-boss")]}
            if kwargs.get("NextToken"):
                return {"Users": [_user("boss", "Boss@x", sub="s-boss")]}
            return {
                "Users": [
                    _user("ann", "Ann@x", sub="s-ann"),
                    _user("off", "off@x", enabled=False),
                ],
                "NextToken": "t",
            }

        client.list_users_in_group.side_effect = members
        candidates = annotator_candidates(POOL, lambda: client)
        assert [
            (c.email, c.issued_email, c.sub, sorted(c.groups)) for c in candidates
        ] == [
            ("ann@x", "Ann@x", "s-ann", ["Annotator"]),
            ("boss@x", "Boss@x", "s-boss", ["Admin", "Annotator"]),
        ]
