# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The review caller helper passes the email claim to the scope lookup as issued.

``EmailIndex`` matches the stored address exactly, and user management stores it
as typed. A scoped user whose stored address has capitals and whose row has no
``SUB#`` pointer keeps their scope only if the lookup receives the claim unchanged;
a lowercased lookup misses the row, which reads as unrestricted (or, under strict
isolation and external grant sources, wrongly denies the user).
"""

import boto3
import pytest
from moto import mock_aws

from idp_common import config_scope
from idp_common.review_queues import caller_scope
from idp_common.review_queues.caller_scope import review_identity_from_claims

from ..scope_tables import USERS, make_users_table
from ._table import REGION

pytestmark = pytest.mark.unit

MIXED = "Mixed.Case@Example.com"


@pytest.fixture
def users(monkeypatch):
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("USERS_TABLE_NAME", USERS)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = make_users_table(ddb)
        # Pointerless: no cognitoSub and no SUB# item, as rows written before
        # pointers existed are.
        table.put_item(
            Item={
                "PK": "USER#mixed",
                "SK": "USER#mixed",
                "email": MIXED,
                "allowedConfigVersions": ["acme-*"],
            }
        )
        yield ddb


def _claims(*groups, email=MIXED, sub="sub-mixed"):
    return {
        "cognito:groups": list(groups),
        "email": email,
        "sub": sub,
        "cognito:username": "mixed",
    }


@pytest.mark.parametrize(
    "isolation,grants",
    [("Off", "Manual"), ("Strict", "Manual"), ("Off", "IdpClaim")],
    ids=["Off-Manual", "Strict-Manual", "Off-IdpClaim"],
)
@pytest.mark.parametrize("group", ["Reviewer", "Annotator"])
def test_a_mixed_case_pointerless_scoped_user_keeps_their_scope(
    users, monkeypatch, isolation, grants, group
):
    monkeypatch.setenv(config_scope.TENANT_ISOLATION_ENV, isolation)
    monkeypatch.setenv(config_scope.TENANT_GRANT_SOURCE_ENV, grants)

    identity = review_identity_from_claims(
        _claims(group), surface="review-queue", dynamodb=users, cache={}
    )

    assert identity.allowed_versions == ["acme-*"]
    assert identity.issued_email == MIXED
    assert identity.email == MIXED.lower()
    assert identity.sub == "sub-mixed"
    assert not identity.is_admin


@pytest.mark.parametrize(
    "isolation,grants", [("Off", "Manual"), ("Strict", "Manual")], ids=["Off", "Strict"]
)
def test_a_lowercased_lookup_misses_that_row(users, monkeypatch, isolation, grants):
    """The mechanism the helper avoids: the lowercased address finds no row."""
    monkeypatch.setenv(config_scope.TENANT_ISOLATION_ENV, isolation)
    monkeypatch.setenv(config_scope.TENANT_GRANT_SOURCE_ENV, grants)

    allowed = config_scope.resolve_allowed_config_versions(
        MIXED.lower(),
        users_table_name=USERS,
        dynamodb=users,
        caller_sub="sub-mixed",
        cache={},
    )

    assert allowed != ["acme-*"]


def test_an_admin_is_never_looked_up(users, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("an Admin's scope must not be looked up")

    monkeypatch.setattr(caller_scope, "resolve_allowed_config_versions", fail)

    identity = review_identity_from_claims(
        _claims("Admin"), surface="review-queue", dynamodb=users, cache={}
    )

    assert identity.is_admin and identity.allowed_versions is None


def test_a_failed_lookup_refuses_with_out_of_scope(users, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise config_scope.ScopeLookupError("boom")

    monkeypatch.setattr(caller_scope, "resolve_allowed_config_versions", fail)

    with caplog.at_level("WARNING"):
        with pytest.raises(PermissionError, match="OUT_OF_SCOPE"):
            review_identity_from_claims(
                _claims("Reviewer"), surface="bulk review", dynamodb=users, cache={}
            )
    assert "Rejecting bulk review request code=OUT_OF_SCOPE" in caplog.text


def test_no_identity_is_refused_with_role(users):
    with pytest.raises(PermissionError, match="ROLE"):
        review_identity_from_claims(
            {"cognito:groups": ["Reviewer"]},
            surface="review-queue",
            dynamodb=users,
            cache={},
        )
