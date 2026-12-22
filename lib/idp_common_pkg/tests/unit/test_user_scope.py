# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
The UsersTable scope writer: what a tenant grant from an identity provider's claim
or an entitlement push leaves on a user's row, and the readers' answer afterwards.

Each assertion is read back through ``resolve_allowed_config_versions`` as well as
off the row, because the row being right is only the means: what matters is the
scope every consumer computes from it.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common import user_scope as us
from idp_common.config import tenants as t
from idp_common.config_scope import (
    STRICT_UNSCOPED_DENY,
    TENANT_GRANT_SOURCE_ENV,
    TENANT_ISOLATION_ENV,
    grants_are_external,
    resolve_allowed_config_versions,
    scope_allows,
    sub_pointer_key,
    unscoped_is_denied,
    user_row_key,
)

ACME = {
    "tenantId": "acme",
    "prefixes": ["clients/acme/"],
    "profilePattern": "acme-*",
    "grantedBy": ["tenant.acme"],
}
GLOBEX = {
    "tenantId": "globex",
    "prefixes": ["clients/globex/"],
    "profilePattern": "globex_*",
    "grantedBy": ["tenant.globex"],
}
TENANTS = [ACME, GLOBEX]


def _users_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    table = ddb.create_table(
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
    return ddb, table


def _row(table, user_id, **attrs):
    item = {**user_row_key(user_id), "userId": user_id, **attrs}
    table.put_item(Item=item)
    return item


def _resolve(ddb, email, sub=""):
    return resolve_allowed_config_versions(
        email, users_table_name="users", dynamodb=ddb, caller_sub=sub
    )


def _grant(table, values, **kwargs):
    return us.apply_tenant_grant(
        table,
        resolution=t.resolve_grants(values, TENANTS),
        source=kwargs.pop("source", us.SCOPE_SOURCE_IDP),
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _modes(monkeypatch):
    monkeypatch.delenv(TENANT_ISOLATION_ENV, raising=False)
    monkeypatch.delenv(TENANT_GRANT_SOURCE_ENV, raising=False)


# ---------------------------------------------------------------------------
# Grant source and the unscoped rule
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "Manual"),
        ("Manual", "Manual"),
        ("IdpClaim", "IdpClaim"),
        ("Api", "Api"),
        # Not the enum: read as today's behaviour, never as an external source.
        ("idpclaim", "Manual"),
        ("", "Manual"),
    ],
)
def test_tenant_grant_source(value, expected):
    env = {} if value is None else {TENANT_GRANT_SOURCE_ENV: value}
    assert us.tenant_grant_source(env) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "isolation,source,denied",
    [
        (None, None, False),
        ("Off", "Manual", False),
        ("Strict", "Manual", True),
        ("Off", "IdpClaim", True),
        ("Off", "Api", True),
        ("Off", "api", False),
    ],
)
def test_unscoped_is_denied(isolation, source, denied):
    env = {}
    if isolation is not None:
        env[TENANT_ISOLATION_ENV] = isolation
    if source is not None:
        env[TENANT_GRANT_SOURCE_ENV] = source
    assert unscoped_is_denied(env) is denied
    assert grants_are_external(env) is (source in ("IdpClaim", "Api"))


@pytest.mark.unit
@mock_aws
@pytest.mark.parametrize("source", ["IdpClaim", "Api"])
def test_an_unscoped_user_is_denied_under_an_external_grant_source(monkeypatch, source):
    # A federated user who signed in before any push, or a row an Admin created
    # with no scope: outside strict isolation an empty scope means unrestricted,
    # which under an external grant source would be every tenant's data.
    ddb, table = _users_table()
    _row(table, "u1", email="open@example.com")
    assert _resolve(ddb, "open@example.com") is None
    monkeypatch.setenv(TENANT_GRANT_SOURCE_ENV, source)
    assert _resolve(ddb, "open@example.com") == [STRICT_UNSCOPED_DENY]
    assert _resolve(ddb, "nobody@example.com") == [STRICT_UNSCOPED_DENY]


@pytest.mark.unit
@pytest.mark.parametrize("profile", ["acme-x", "default", "", None, "!no-tenant-*"])
def test_the_no_tenant_marker_matches_no_profile(profile):
    assert not scope_allows([us.NO_TENANT_GRANTED], profile)


@pytest.mark.unit
def test_the_no_tenant_marker_cannot_be_a_profile_name():
    # Profile names are [A-Za-z0-9._-]; the marker leads with '!'.
    assert not us.NO_TENANT_GRANTED[0].isalnum()
    assert us.NO_TENANT_GRANTED[0] not in "._-*?["


# ---------------------------------------------------------------------------
# apply_tenant_grant
# ---------------------------------------------------------------------------


@pytest.mark.unit
@mock_aws
def test_clearing_removes_only_a_scope_the_source_wrote():
    ddb, table = _users_table()
    _row(
        table,
        "u1",
        email="ann@example.com",
        cognitoSub="sub-1",
        allowedConfigVersions=["acme-*"],
        scopeTenant="acme",
        scopeSource=us.SCOPE_SOURCE_IDP,
    )
    table.put_item(Item={**us.sub_pointer_key("sub-1"), "userId": "u1"})
    _row(table, "u2", email="bob@example.com", allowedConfigVersions=["globex_*"])
    assert (
        us.clear_granted_scope(
            table, email="bob@example.com", source=us.SCOPE_SOURCE_IDP
        )
        is None
    )
    assert (
        us.clear_granted_scope(table, email="nobody@example.com", source="idp") is None
    )
    assert (
        us.clear_granted_scope(
            table, email="ann@example.com", cognito_sub="sub-1", source="idp"
        )
        == "u1"
    )
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert not {"allowedConfigVersions", "scopeTenant", "scopeSource"} & set(row)
    assert "Item" not in table.get_item(Key=us.sub_pointer_key("sub-1"))
    bob = table.get_item(Key=user_row_key("u2"))["Item"]
    assert bob["allowedConfigVersions"] == ["globex_*"]


@pytest.mark.unit
@mock_aws
def test_clearing_raises_when_the_pointer_cannot_be_removed(monkeypatch):
    ddb, table = _users_table()
    _row(
        table,
        "u1",
        email="ann@example.com",
        cognitoSub="sub-1",
        allowedConfigVersions=["acme-*"],
        scopeSource=us.SCOPE_SOURCE_IDP,
    )
    monkeypatch.setattr(us, "record_cognito_sub", lambda *a, **k: False)
    with pytest.raises(RuntimeError, match="pointer could not be"):
        us.clear_granted_scope(table, email="ann@example.com", source="idp")


@pytest.mark.unit
@mock_aws
def test_a_grant_by_email_alone_refuses_an_ambiguous_address():
    """An API push knows only the email. With two rows for it, the one not chosen
    may hold the pointer resolution reads first, so the push is refused rather
    than reported as applied. A claim grant carries the sub, so it is unaffected."""
    ddb, table = _users_table()
    _row(table, "u1", email="ann@example.com", persona="Viewer")
    _row(
        table,
        "u2",
        email="ann@example.com",
        persona="Viewer",
        cognitoSub="sub-1",
        allowedConfigVersions=["globex_*"],
    )
    with pytest.raises(ValueError, match="More than one user record"):
        _grant(table, ["IdP-Viewers", "tenant.acme"], email="ann@example.com")
    assert (
        table.get_item(Key=user_row_key("u1"))["Item"].get("allowedConfigVersions")
        is None
    )
    result = _grant(
        table,
        ["IdP-Viewers", "tenant.acme"],
        email="ann@example.com",
        cognito_sub="sub-1",
    )
    assert result["action"] == "updated"


@pytest.mark.unit
def test_find_user_row_reads_every_email_page():
    """A second row for the address on a later page still makes the address
    ambiguous, and still loses to the row recording the caller's sub."""

    class Paged:
        def __init__(self, pages):
            self.pages = pages
            self.calls = []

        def get_item(self, Key):  # noqa: N803 - boto3's keyword
            return {}

        def query(self, **kwargs):
            self.calls.append(kwargs)
            index = (kwargs.get("ExclusiveStartKey") or {}).get("page", 0)
            response = {"Items": list(self.pages[index])}
            if index + 1 < len(self.pages):
                response["LastEvaluatedKey"] = {"page": index + 1}
            return response

    first = {"PK": "USER#u1", "SK": "USER#u1", "userId": "u1", "email": "a@x"}
    second = dict(first, PK="USER#u2", SK="USER#u2", userId="u2", cognitoSub="s-2")

    with pytest.raises(ValueError, match="More than one user record"):
        us.find_user_row(Paged([[first], [second]]), email="a@x", unique=True)
    table = Paged([[first], [second]])
    assert us.find_user_row(table, email="a@x", cognito_sub="s-2") == second
    assert len(table.calls) == 2


@pytest.mark.unit
@mock_aws
def test_a_grant_whose_pointer_cannot_be_written_raises(monkeypatch):
    """The pointer decides resolution ahead of the email join, so a grant whose
    pointer write failed must not report success: the sign-in or push fails."""
    ddb, table = _users_table()
    _row(table, "u1", email="ann@example.com", persona="Viewer", cognitoSub="sub-1")
    monkeypatch.setattr(us, "record_cognito_sub", lambda *a, **k: False)
    with pytest.raises(RuntimeError, match="pointer could not be"):
        _grant(
            table,
            ["IdP-Viewers", "tenant.acme"],
            email="ann@example.com",
            cognito_sub="sub-1",
        )


@pytest.mark.unit
@mock_aws
def test_a_grant_scopes_an_existing_row_to_exactly_one_tenant():
    ddb, table = _users_table()
    _row(
        table,
        "u1",
        email="ann@example.com",
        persona="Viewer",
        cognitoSub="sub-1",
        allowedConfigVersions=["globex_*", "default"],
    )
    result = _grant(
        table,
        ["IdP-Viewers", "tenant.acme"],
        email="ann@example.com",
        cognito_sub="sub-1",
    )
    assert result == {
        "action": "updated",
        "userId": "u1",
        "allowedConfigVersions": ["acme-*"],
        "tenant": "acme",
    }
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    # Replaced, not merged: the grant is the whole scope.
    assert row["allowedConfigVersions"] == ["acme-*"]
    assert row["scopeSource"] == "idp"
    assert row["scopeTenant"] == "acme"
    assert table.get_item(Key=sub_pointer_key("sub-1"))["Item"]["userId"] == "u1"
    assert _resolve(ddb, "ann@example.com", "sub-1") == ["acme-*"]


@pytest.mark.unit
@mock_aws
@pytest.mark.parametrize(
    "values", [[], ["IdP-Viewers"], ["tenant.acme", "tenant.globex"]]
)
def test_no_tenant_or_several_writes_the_deny_marker(values):
    ddb, table = _users_table()
    _row(
        table,
        "u1",
        email="ann@example.com",
        persona="Viewer",
        allowedConfigVersions=["acme-*"],
        scopeTenant="acme",
    )
    result = _grant(table, values, email="ann@example.com", cognito_sub="sub-1")
    assert result["allowedConfigVersions"] == [us.NO_TENANT_GRANTED]
    assert result["tenant"] is None
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert row["allowedConfigVersions"] == [us.NO_TENANT_GRANTED]
    # The tenant the user no longer holds is not left recorded on the row.
    assert "scopeTenant" not in row
    # Never empty: an empty scope reads as unrestricted with the modes off.
    scope = _resolve(ddb, "ann@example.com", "sub-1")
    assert scope == [us.NO_TENANT_GRANTED]
    assert not scope_allows(scope, "acme-x")
    assert not scope_allows(scope, "globex_x")


@pytest.mark.unit
@mock_aws
def test_an_admin_row_is_left_unchanged():
    ddb, table = _users_table()
    _row(table, "a1", email="boss@example.com", persona="Admin")
    result = _grant(table, ["tenant.acme"], email="boss@example.com", cognito_sub="s")
    assert result["action"] == "admin-unchanged"
    row = table.get_item(Key=user_row_key("a1"))["Item"]
    assert "allowedConfigVersions" not in row
    assert "Item" not in table.get_item(Key=sub_pointer_key("s"))


@pytest.mark.unit
@mock_aws
def test_no_row_is_created_for_a_new_admin():
    _, table = _users_table()
    result = _grant(
        table,
        ["tenant.acme"],
        email="boss@example.com",
        cognito_sub="s",
        persona_for_new_row="Admin",
    )
    assert result["action"] == "admin-unchanged"
    assert table.scan()["Items"] == []


@pytest.mark.unit
@mock_aws
def test_a_missing_row_is_created_marked_as_already_in_cognito():
    ddb, table = _users_table()
    result = _grant(
        table,
        ["tenant.globex"],
        email="new@example.com",
        cognito_sub="sub-9",
        persona_for_new_row="Author",
    )
    assert result["action"] == "created"
    row = table.get_item(Key=user_row_key(result["userId"]))["Item"]
    assert row["email"] == "new@example.com"
    assert row["persona"] == "Author"
    # src/lambda/user_sync skips a row with this marker; without it the stream
    # would create a second Cognito account and email the user an invitation.
    assert row["source"] == "cognito"
    assert row["cognitoSub"] == "sub-9"
    assert row["allowedConfigVersions"] == ["globex_*"]
    assert row["scopeTenant"] == "globex"
    assert _resolve(ddb, "other@example.com", "sub-9") == ["globex_*"]


@pytest.mark.unit
@mock_aws
def test_a_row_is_not_created_without_an_email():
    """Rows are found through EmailIndex and DynamoDB refuses an empty index key, so
    a provider sending no email claim must be fixed rather than half-recorded."""
    _, table = _users_table()
    with pytest.raises(ValueError, match="no email claim"):
        _grant(table, ["tenant.acme"], email="", cognito_sub="sub-x")
    assert table.scan()["Items"] == []


@pytest.mark.unit
@mock_aws
def test_a_missing_row_is_reported_when_creation_is_off():
    _, table = _users_table()
    result = _grant(
        table, ["tenant.acme"], email="ghost@example.com", create_missing=False
    )
    assert result["action"] == "missing"
    assert table.scan()["Items"] == []


@pytest.mark.unit
@mock_aws
def test_an_api_push_uses_the_sub_already_recorded_on_the_row():
    # An entitlement push knows only the email; the pointer must still be written,
    # or the scope detaches from the account when its address diverges.
    ddb, table = _users_table()
    _row(table, "u1", email="ann@example.com", persona="Viewer", cognitoSub="sub-1")
    _grant(table, ["tenant.acme"], email="ann@example.com", source=us.SCOPE_SOURCE_API)
    assert table.get_item(Key=sub_pointer_key("sub-1"))["Item"]["userId"] == "u1"
    assert table.get_item(Key=user_row_key("u1"))["Item"]["scopeSource"] == "api"
    assert _resolve(ddb, "renamed@example.com", "sub-1") == ["acme-*"]


@pytest.mark.unit
@mock_aws
def test_the_row_is_found_through_the_pointer_before_the_email():
    ddb, table = _users_table()
    _row(table, "u1", email="old@example.com", persona="Viewer", cognitoSub="sub-1")
    table.put_item(Item={**sub_pointer_key("sub-1"), "userId": "u1"})
    result = _grant(
        table, ["tenant.acme"], email="new@example.com", cognito_sub="sub-1"
    )
    assert result["action"] == "updated"
    assert result["userId"] == "u1"
    assert len(table.scan()["Items"]) == 2  # the row and its pointer, no new row


@pytest.mark.unit
@mock_aws
def test_a_write_failure_raises():
    _, table = _users_table()
    _row(table, "u1", email="ann@example.com", persona="Viewer")

    class Broken:
        def __getattr__(self, name):
            return getattr(table, name)

        def update_item(self, **kwargs):
            raise RuntimeError("throttled")

    with pytest.raises(RuntimeError, match="throttled"):
        _grant(Broken(), ["tenant.acme"], email="ann@example.com")


# ---------------------------------------------------------------------------
# TenantSelection=UserSelect: a user granted several tenants chooses one
# ---------------------------------------------------------------------------

BOTH = ["IdP-Viewers", "tenant.acme", "tenant.globex"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "selection,source,expected",
    [
        ("UserSelect", "IdpClaim", True),
        # The list a user chooses from is written from the claim, so any other grant
        # source has nothing to choose from.
        ("UserSelect", "Manual", False),
        ("UserSelect", "Api", False),
        ("UserSelect", None, False),
        ("Disabled", "IdpClaim", False),
        ("", "IdpClaim", False),
        (None, "IdpClaim", False),
        ("userselect", "IdpClaim", False),
    ],
)
def test_tenant_selection_enabled(selection, source, expected):
    env = {}
    if selection is not None:
        env[us.TENANT_SELECTION_ENV] = selection
    if source is not None:
        env[TENANT_GRANT_SOURCE_ENV] = source
    assert us.tenant_selection_enabled(env) is expected


@pytest.mark.unit
def test_eligible_tenant_ids_lists_every_tenant_the_values_grant():
    assert t.eligible_tenant_ids(BOTH, TENANTS) == ["acme", "globex"]
    assert t.eligible_tenant_ids(["IdP-Viewers", "tenant.acme"], TENANTS) == ["acme"]
    assert t.eligible_tenant_ids(["IdP-Viewers"], TENANTS) == []
    assert t.eligible_tenant_ids([], TENANTS) == []


@pytest.mark.unit
@mock_aws
def test_a_grant_records_the_eligible_tenants_and_clears_them():
    _, table = _users_table()
    _row(table, "u1", email="ann@example.com", persona="Viewer", cognitoSub="sub-1")
    _grant(
        table,
        BOTH,
        email="ann@example.com",
        cognito_sub="sub-1",
        eligible_tenants=["acme", "globex"],
    )
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    # Granted none until the user chooses.
    assert row["allowedConfigVersions"] == [us.NO_TENANT_GRANTED]
    assert row["eligibleTenants"] == ["acme", "globex"]

    # None leaves the list alone (an API push, or a selection).
    _grant(table, BOTH, email="ann@example.com", cognito_sub="sub-1")
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert row["eligibleTenants"] == ["acme", "globex"]

    # An empty list removes it, which is how a user who drops to one tenant stops
    # being offered a choice.
    _grant(
        table,
        ["IdP-Viewers", "tenant.acme"],
        email="ann@example.com",
        cognito_sub="sub-1",
        eligible_tenants=[],
    )
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert "eligibleTenants" not in row
    assert row["allowedConfigVersions"] == ["acme-*"]


@pytest.mark.unit
@mock_aws
def test_a_created_row_carries_the_eligible_tenants():
    _, table = _users_table()
    _grant(
        table,
        BOTH,
        email="new@example.com",
        cognito_sub="sub-9",
        eligible_tenants=["acme", "globex"],
    )
    row = table.query(
        IndexName="EmailIndex",
        KeyConditionExpression=boto3.dynamodb.conditions.Key("email").eq(
            "new@example.com"
        ),
    )["Items"][0]
    assert row["eligibleTenants"] == ["acme", "globex"]


def _chosen_user(table, **attrs):
    _row(
        table,
        "u1",
        email="ann@example.com",
        persona=attrs.pop("persona", "Viewer"),
        cognitoSub="sub-1",
        allowedConfigVersions=[us.NO_TENANT_GRANTED],
        scopeSource="idp",
        eligibleTenants=attrs.pop("eligibleTenants", ["acme", "globex"]),
        **attrs,
    )


@pytest.mark.unit
@mock_aws
def test_selecting_an_eligible_tenant_scopes_the_user_to_it():
    ddb, table = _users_table()
    _chosen_user(table)
    result = us.select_active_tenant(
        table, email="ann@example.com", cognito_sub="sub-1", tenant=GLOBEX
    )
    assert result["action"] == "updated"
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert row["allowedConfigVersions"] == ["globex_*"]
    assert row["scopeTenant"] == "globex"
    assert row["scopeSource"] == "idp"
    # The list is untouched, so the user can switch again.
    assert row["eligibleTenants"] == ["acme", "globex"]
    # What every scope reader sees.
    assert _resolve(ddb, "ann@example.com", "sub-1") == ["globex_*"]

    us.select_active_tenant(
        table, email="ann@example.com", cognito_sub="sub-1", tenant=ACME
    )
    assert _resolve(ddb, "ann@example.com", "sub-1") == ["acme-*"]


@pytest.mark.unit
@mock_aws
def test_a_tenant_outside_the_eligible_list_is_refused_and_nothing_is_written():
    _, table = _users_table()
    _chosen_user(table, eligibleTenants=["acme", "initech"])
    with pytest.raises(PermissionError):
        us.select_active_tenant(
            table, email="ann@example.com", cognito_sub="sub-1", tenant=GLOBEX
        )
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert row["allowedConfigVersions"] == [us.NO_TENANT_GRANTED]


@pytest.mark.unit
@mock_aws
def test_a_user_with_no_eligible_list_cannot_select_a_tenant():
    _, table = _users_table()
    _row(
        table,
        "u1",
        email="ann@example.com",
        persona="Viewer",
        cognitoSub="sub-1",
        allowedConfigVersions=["acme-*"],
    )
    with pytest.raises(PermissionError):
        us.select_active_tenant(
            table, email="ann@example.com", cognito_sub="sub-1", tenant=GLOBEX
        )
    assert table.get_item(Key=user_row_key("u1"))["Item"]["allowedConfigVersions"] == [
        "acme-*"
    ]


@pytest.mark.unit
@mock_aws
def test_an_admin_cannot_select_a_tenant():
    _, table = _users_table()
    _chosen_user(table, persona="Admin")
    with pytest.raises(PermissionError):
        us.select_active_tenant(
            table, email="ann@example.com", cognito_sub="sub-1", tenant=ACME
        )
    assert table.get_item(Key=user_row_key("u1"))["Item"]["allowedConfigVersions"] == [
        us.NO_TENANT_GRANTED
    ]


@pytest.mark.unit
@mock_aws
def test_a_selection_needs_the_callers_sub():
    """Without a sub the row would be found by address, which Cognito does not keep
    unique, so a selection could land on another account's record."""
    _, table = _users_table()
    _chosen_user(table)
    with pytest.raises(ValueError):
        us.select_active_tenant(
            table, email="ann@example.com", cognito_sub="", tenant=ACME
        )


@pytest.mark.unit
@mock_aws
def test_a_selection_never_reaches_another_accounts_row():
    """Two accounts share an address; the one whose sub the row does not record gets
    no record of its own from a selection."""
    _, table = _users_table()
    _chosen_user(table)
    with pytest.raises(ValueError):
        us.select_active_tenant(
            table, email="ann@example.com", cognito_sub="sub-other", tenant=ACME
        )
    assert table.get_item(Key=user_row_key("u1"))["Item"]["allowedConfigVersions"] == [
        us.NO_TENANT_GRANTED
    ]


@pytest.mark.unit
@mock_aws
def test_an_undeclared_tenant_is_refused():
    _, table = _users_table()
    _chosen_user(table)
    with pytest.raises(ValueError):
        us.select_active_tenant(
            table,
            email="ann@example.com",
            cognito_sub="sub-1",
            tenant={"tenantId": "acme"},
        )


@pytest.mark.unit
@mock_aws
def test_the_write_repeats_the_eligibility_check():
    """The list is read, then written to. If the trigger rewrites the list between the
    two, the condition on the write refuses the selection."""
    _, table = _users_table()
    _chosen_user(table, eligibleTenants=["acme", "globex"])
    with pytest.raises(PermissionError):
        us.apply_tenant_grant(
            table,
            email="ann@example.com",
            cognito_sub="sub-1",
            resolution={"tenant": GLOBEX},
            source=us.SCOPE_SOURCE_IDP,
            create_missing=False,
            require_eligible_tenant="initech",
        )
    assert table.get_item(Key=user_row_key("u1"))["Item"]["allowedConfigVersions"] == [
        us.NO_TENANT_GRANTED
    ]


@pytest.mark.unit
@mock_aws
def test_clearing_an_admins_granted_scope_also_clears_the_eligible_list():
    _, table = _users_table()
    _chosen_user(table, persona="Admin")
    us.clear_granted_scope(
        table, email="ann@example.com", cognito_sub="sub-1", source="idp"
    )
    row = table.get_item(Key=user_row_key("u1"))["Item"]
    assert "eligibleTenants" not in row
    assert "allowedConfigVersions" not in row
