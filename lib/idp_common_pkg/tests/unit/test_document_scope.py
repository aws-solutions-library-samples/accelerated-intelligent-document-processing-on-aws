# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The single-document configuration-scope check shared by every operation that
acts on one document by key.

Real (moto) UsersTable and TrackingTable, because what is under test is how the
scope row and the tracking row combine — a refusal or an allowance that depends on
a stubbed lookup proves nothing about either.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common import document_scope as ds
from idp_common.api_adapter import ResourceAccessDenied
from idp_common.config_scope import TENANT_ISOLATION_ENV

ADMIN = {"cognito:groups": ["Admin"], "email": "admin@example.com", "sub": "s-admin"}
SCOPED = {"cognito:groups": ["Author"], "email": "acme@example.com", "sub": "s-acme"}
OPEN = {"cognito:groups": ["Viewer"], "email": "open@example.com", "sub": "s-open"}


@pytest.fixture
def tables(monkeypatch):
    monkeypatch.delenv(TENANT_ISOLATION_ENV, raising=False)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        users = ddb.create_table(
            TableName="users",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "email", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "EmailIndex",
                    "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        users.put_item(
            Item={
                "PK": "USER#acme",
                "SK": "USER#acme",
                "email": "acme@example.com",
                "allowedConfigVersions": ["acme-*"],
            }
        )
        users.put_item(
            Item={"PK": "USER#open", "SK": "USER#open", "email": "open@example.com"}
        )
        tracking = ddb.create_table(
            TableName="tracking",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        tracking.put_item(
            Item={"PK": "doc#a/x.pdf", "SK": "none", "ConfigVersion": "acme-invoices"}
        )
        tracking.put_item(
            Item={"PK": "doc#g/x.pdf", "SK": "none", "ConfigVersion": "globex-w2"}
        )
        tracking.put_item(
            Item={
                "PK": "doc#old/x.pdf",
                "SK": "none",
                "ConfigurationVersion": "acme-legacy",
            }
        )
        tracking.put_item(Item={"PK": "doc#bare/x.pdf", "SK": "none"})
        yield ddb, tracking


def _check(ddb, tracking, claims, *keys):
    return ds.require_document_scope(
        {"identity": {"claims": claims}},
        keys,
        users_table_name="users",
        dynamodb=ddb,
        tracking_table=tracking,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "key,allowed",
    [
        ("a/x.pdf", True),
        # The older attribute spelling is read too.
        ("old/x.pdf", True),
        ("g/x.pdf", False),
        # Unstamped and untracked are refused, with the same message.
        ("bare/x.pdf", False),
        ("missing/x.pdf", False),
    ],
)
def test_a_scoped_caller_reaches_only_documents_in_scope(tables, key, allowed):
    ddb, tracking = tables
    if allowed:
        assert _check(ddb, tracking, SCOPED, key) == ["acme-*"]
    else:
        with pytest.raises(PermissionError, match="^Unauthorized") as exc:
            _check(ddb, tracking, SCOPED, key)
        assert str(exc.value) == ds.REFUSAL


@pytest.mark.unit
def test_one_out_of_scope_key_refuses_the_whole_batch(tables):
    ddb, tracking = tables
    with pytest.raises(PermissionError):
        _check(ddb, tracking, SCOPED, "a/x.pdf", "g/x.pdf")


@pytest.mark.unit
def test_an_admin_is_never_looked_up(tables):
    _, tracking = tables

    def boom():
        raise AssertionError("an Admin must not reach the users table")

    assert (
        ds.require_document_scope(
            {"identity": {"claims": ADMIN}},
            ["g/x.pdf", "missing/x.pdf"],
            users_table_name="users",
            dynamodb=boom,
            tracking_table=tracking,
        )
        is None
    )


@pytest.mark.unit
def test_an_unscoped_caller_is_unrestricted_in_off_mode(tables):
    ddb, tracking = tables
    assert _check(ddb, tracking, OPEN, "g/x.pdf", "missing/x.pdf") is None


@pytest.mark.unit
def test_strict_mode_refuses_an_unscoped_non_admin(tables, monkeypatch):
    ddb, tracking = tables
    monkeypatch.setenv(TENANT_ISOLATION_ENV, "Strict")
    with pytest.raises(PermissionError):
        _check(ddb, tracking, OPEN, "a/x.pdf")
    # ... and leaves an Admin alone.
    assert _check(ddb, tracking, ADMIN, "a/x.pdf") is None


@pytest.mark.unit
def test_an_unevaluable_scope_is_refused(tables):
    _, tracking = tables
    with pytest.raises(PermissionError):
        ds.require_document_scope(
            {"identity": {"claims": SCOPED}},
            ["a/x.pdf"],
            users_table_name="",  # unwired: ScopeLookupError
            dynamodb=boto3.resource("dynamodb", region_name="us-east-1"),
            tracking_table=tracking,
        )


@pytest.mark.unit
@pytest.mark.parametrize("event", [None, {}, {"identity": None}, {"identity": {}}])
def test_an_event_with_no_verified_identity_is_refused(event):
    with pytest.raises(PermissionError):
        ds.caller_claims(event)


@pytest.mark.unit
def test_a_custom_lookup_is_used_instead_of_the_table():
    calls = []

    def lookup(key):
        calls.append(key)
        return "acme-x" if key == "in" else ds.ABSENT

    ds.assert_document_in_scope("in", ["acme-*"], config_version_of=lookup)
    with pytest.raises(PermissionError):
        ds.assert_document_in_scope("out", ["acme-*"], config_version_of=lookup)
    assert calls == ["in", "out"]


@pytest.mark.unit
def test_an_unrestricted_check_reads_nothing():
    # No table and no lookup: a scoped call would raise, an unrestricted one must not.
    ds.assert_document_in_scope("anything", None)
    with pytest.raises(RuntimeError):
        ds.assert_document_in_scope("anything", ["acme-*"])


@pytest.mark.unit
@pytest.mark.parametrize(
    "scope,profile,allowed",
    [
        (None, "globex-x", True),
        (["acme-*"], "acme-x", True),
        (["acme-*"], "globex-x", False),
        (["acme-*"], None, False),
    ],
)
def test_assert_profile_in_scope(scope, profile, allowed):
    if allowed:
        ds.assert_profile_in_scope(scope, profile)
    else:
        with pytest.raises(PermissionError):
            ds.assert_profile_in_scope(scope, profile)


@pytest.mark.unit
def test_refuse_if_scoped():
    ds.refuse_if_scoped(None, operation="listX")
    with pytest.raises(PermissionError, match="^Unauthorized: listX"):
        ds.refuse_if_scoped(["acme-*"], operation="listX")


def _read(ddb, tracking, claims, key):
    return ds.authorize_document_read(
        {"identity": {"claims": claims}},
        key,
        users_table_name="users",
        dynamodb=ddb,
        tracking_table=tracking,
    )


@pytest.mark.unit
def test_a_read_is_refused_the_same_way_for_every_document_withheld_or_missing(tables):
    # A caller without Test Studio gets one answer for a run's document, a missing
    # key under a run's folder and a missing key elsewhere; a scoped caller gets the
    # same answer for an out-of-scope document and a missing key.
    ddb, tracking = tables
    tracking.put_item(Item={"PK": "testrun#Set-20261224-101010", "SK": "metadata"})
    tracking.put_item(
        Item={
            "PK": "doc#Set-20261224-101010/x.pdf",
            "SK": "none",
            "ConfigVersion": "acme-invoices",
            "TestSetId": "set",
        }
    )
    refused = []
    for claims, key in (
        (OPEN, "Set-20261224-101010/x.pdf"),
        (OPEN, "Set-20261224-101010/missing.pdf"),
        (OPEN, "elsewhere/missing.pdf"),
        (SCOPED, "g/x.pdf"),
        (SCOPED, "missing/x.pdf"),
    ):
        with pytest.raises(PermissionError) as exc:
            _read(ddb, tracking, claims, key)
        refused.append(str(exc.value))
    assert set(refused) == {ds.REFUSAL}
    # What each may read is still read.
    _read(ddb, tracking, OPEN, "g/x.pdf")
    _read(ddb, tracking, SCOPED, "a/x.pdf")
    author = {**OPEN, "cognito:groups": ["Author"]}
    _read(ddb, tracking, author, "Set-20261224-101010/x.pdf")


@pytest.mark.unit
def test_an_untracked_key_is_refused_without_test_studio_unless_the_caller_opts_out(
    tables,
):
    _, tracking = tables
    with pytest.raises(PermissionError, match="^Unauthorized"):
        ds.assert_not_hidden_test_run_document(
            OPEN, "nowhere/missing.pdf", tracking_table=tracking
        )
    # A caller that hands in a key that need not be a document keeps the test-run
    # rule only.
    ds.assert_not_hidden_test_run_document(
        OPEN, "nowhere/missing.pdf", tracking_table=tracking, refuse_untracked=False
    )
    # A role with Test Studio is not refused, and nothing is read for it.
    ds.assert_not_hidden_test_run_document(
        {"cognito:groups": ["Author"]},
        "nowhere/missing.pdf",
        tracking_table=lambda: pytest.fail("read for a caller with Test Studio"),
    )


@pytest.mark.unit
def test_the_groups_form_answers_a_missing_key_as_a_withheld_document(tables):
    """``refuse_withheld_document`` is the rule for a caller who holds groups
    rather than claims (the review resolvers, MCP): one refusal for a run's
    document and for a missing key, under a run's folder or elsewhere."""
    _, tracking = tables
    tracking.put_item(Item={"PK": "testrun#run-1", "SK": "metadata"})
    tracking.put_item(Item={"PK": "doc#run-1/x.pdf", "SK": "none"})
    tracking.put_item(Item={"PK": "doc#up/x.pdf", "SK": "none"})
    for key in ("run-1/x.pdf", "run-1/missing.pdf", "up/missing.pdf"):
        with pytest.raises(ResourceAccessDenied) as exc:
            ds.refuse_withheld_document(["Reviewer"], key, tracking_table=tracking)
        assert str(exc.value) == ds.REFUSAL
    ds.refuse_withheld_document(["Reviewer"], "up/x.pdf", tracking_table=tracking)
    # A row the caller has read already, and a shared run lookup, are used rather
    # than read again.
    ds.refuse_withheld_document(
        ["Viewer"],
        "up/x.pdf",
        tracking_table=lambda: pytest.fail("read with a row in hand"),
        item={"PK": "doc#up/x.pdf"},
        run_exists=lambda _run: False,
    )
    ds.refuse_withheld_document(
        ["Annotator"],
        "up/missing.pdf",
        tracking_table=lambda: pytest.fail("read for a caller with Test Studio"),
    )


@pytest.mark.unit
def test_every_per_object_refusal_carries_the_resource_class(tables):
    """A refusal that decides about the object named is ``ResourceAccessDenied``
    (labelled ``authzControl: "resource"`` by the dispatcher), on every branch, so
    the label does not say which rule refused; one about the caller or the
    deployment stays a bare ``PermissionError`` (labelled ``resolver``)."""
    ddb, tracking = tables
    tracking.put_item(Item={"PK": "testrun#Set-20261224-101010", "SK": "metadata"})
    tracking.put_item(
        Item={
            "PK": "doc#Set-20261224-101010/x.pdf",
            "SK": "none",
            "ConfigVersion": "acme-invoices",
            "TestSetId": "set",
        }
    )
    tracking.put_item(
        Item={
            "PK": "testrun#globex-20261224-101010",
            "SK": "metadata",
            "ConfigVersion": "globex-w2",
        }
    )
    per_object = [
        # Out of scope, unstamped and untracked, for a scoped caller.
        lambda: _read(ddb, tracking, SCOPED, "g/x.pdf"),
        lambda: _read(ddb, tracking, SCOPED, "bare/x.pdf"),
        lambda: _read(ddb, tracking, SCOPED, "missing/x.pdf"),
        # A run's document and an untracked key, for a caller without Test Studio.
        lambda: _read(ddb, tracking, OPEN, "Set-20261224-101010/x.pdf"),
        lambda: _read(ddb, tracking, OPEN, "elsewhere/missing.pdf"),
        lambda: ds.assert_profile_in_scope(["acme-*"], "globex-w2"),
        # An out-of-scope test run and one with no record.
        lambda: ds.assert_test_runs_in_scope(
            ["acme-*"], ["globex-20261224-101010"], tracking_table=tracking
        ),
        lambda: ds.assert_test_runs_in_scope(
            ["acme-*"], ["missing-20261224-101010"], tracking_table=tracking
        ),
    ]
    for refuse in per_object:
        with pytest.raises(ResourceAccessDenied) as exc:
            refuse()
        assert str(exc.value) == ds.REFUSAL

    about_the_caller = [
        lambda: ds.caller_claims({}),
        lambda: ds.require_document_scope(
            {"identity": {"claims": SCOPED}},
            ["a/x.pdf"],
            users_table_name="",  # unwired: ScopeLookupError
            dynamodb=ddb,
            tracking_table=tracking,
        ),
        lambda: ds.refuse_if_scoped(["acme-*"], operation="listX"),
    ]
    for refuse in about_the_caller:
        with pytest.raises(PermissionError) as exc:
            refuse()
        assert type(exc.value) is PermissionError
