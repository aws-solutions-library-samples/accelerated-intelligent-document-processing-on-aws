# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Service-role registrations: the store, its cache bound, and the Admin operations."""

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.service_roles import (
    CACHE_SECONDS,
    ServiceRoleError,
    ServiceRoleStore,
    key_of,
    parse_role_arn,
)

pytestmark = pytest.mark.unit

ACCOUNT = "111122223333"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/designer-role"
SESSION = f"arn:aws:sts::{ACCOUNT}:assumed-role/designer-role/s-1"
ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
SERVICE = wf.Principal("service", "aws:1:r", roles=frozenset(wf.SERVICE_ROLES))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def tables(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        workflows = resource.create_table(
            TableName="workflows",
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
        features = resource.create_table(
            TableName="installed",
            KeySchema=[{"AttributeName": "featureId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "featureId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield workflows, features


@pytest.fixture
def store(tables):
    workflows, features = tables
    return ServiceRoleStore(workflows, features, account=ACCOUNT, clock=Clock())


def _feature(table, feature_id="designer-ext", status="pending", principals=None):
    table.put_item(
        Item={
            "featureId": feature_id,
            "workflowServicePrincipals": principals or {ROLE: ["designer"]},
            "workflowServiceRolesStatus": status,
        }
    )


def _api(store):
    return wf.Api(
        cases=CaseStore(store.workflows),
        definitions=DefinitionStore(store.workflows),
        service_roles=store,
    )


# --- role ARNs ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "arn",
    [
        f"arn:aws:iam::{ACCOUNT}:role/*",
        f"arn:aws:iam::{ACCOUNT}:role/designer-*",
        SESSION,
        f"arn:aws:iam::{ACCOUNT}:user/alice",
        "arn:aws:iam::12345:role/r",
        "",
        None,
        42,
    ],
)
def test_only_a_plain_role_arn_is_accepted(arn):
    with pytest.raises(ServiceRoleError):
        parse_role_arn(arn)


def test_a_role_arn_and_its_sessions_share_one_key():
    pathed = f"arn:aws:iam::{ACCOUNT}:role/team/sub/designer-role"
    assert key_of(ROLE) == key_of(pathed) == wf.role_key(SESSION)
    assert key_of("arn:aws-us-gov:iam::111122223333:role/r") == (
        "aws-us-gov:111122223333:r"
    )


def test_a_role_in_another_account_is_refused_when_the_account_is_known():
    with pytest.raises(ServiceRoleError, match="account"):
        parse_role_arn("arn:aws:iam::999999999999:role/r", account=ACCOUNT)


# --- the lookup ---------------------------------------------------------------------


def test_only_an_approved_feature_registration_grants_roles(store, tables):
    _, features = tables
    _feature(features)
    key = wf.role_key(SESSION)
    assert store.roles_for(key) == frozenset()
    store.approve_feature("designer-ext", by=ADMIN.actor())
    assert store.roles_for(key) == {"designer"}


def test_both_registrations_are_unioned(store, tables):
    _, features = tables
    _feature(features, status="approved", principals={ROLE: ["designer"]})
    store.put_principal(ROLE, ["case-starter"], by=ADMIN.actor())
    assert store.roles_for(key_of(ROLE)) == {"designer", "case-starter"}


def test_a_stored_role_outside_the_four_is_never_granted(store, tables):
    _, features = tables
    _feature(features, status="approved", principals={ROLE: ["designer", "root"]})
    assert store.roles_for(key_of(ROLE)) == {"designer"}


def test_the_cache_bounds_a_revocation_to_sixty_seconds(store, tables):
    workflows, features = tables
    _feature(features, status="approved")
    key = key_of(ROLE)
    assert store.roles_for(key) == {"designer"}
    features.delete_item(Key={"featureId": "designer-ext"})
    # Within the bound the cached answer stands...
    store._clock.now += CACHE_SECONDS - 1
    assert store.roles_for(key) == {"designer"}
    # ...and after it the revocation is seen.
    store._clock.now += 2
    assert store.roles_for(key) == frozenset()


def test_the_cache_cannot_be_configured_beyond_the_bound(tables):
    workflows, features = tables
    clock = Clock()
    store = ServiceRoleStore(workflows, features, clock=clock, cache_seconds=3600)
    store.put_principal(ROLE, ["designer"], by=ADMIN.actor())
    assert store.roles_for(key_of(ROLE)) == {"designer"}
    workflows.delete_item(Key={"PK": f"SVC#{key_of(ROLE)}", "SK": "SVC"})
    clock.now += CACHE_SECONDS + 1
    assert store.roles_for(key_of(ROLE)) == frozenset()


def test_a_read_error_grants_nothing_and_is_not_cached(store, tables, caplog):
    _, features = tables
    _feature(features, status="approved")

    class Broken:
        def scan(self, **kwargs):
            raise RuntimeError("throttled")

    real = store.installed_features
    store.installed_features = Broken()
    assert store.roles_for(key_of(ROLE)) == frozenset()
    assert "Denied" in caplog.text
    store.installed_features = real
    assert store.roles_for(key_of(ROLE)) == {"designer"}


def test_the_feature_scan_pages(store, tables):
    _, features = tables
    calls = []
    real_scan = features.scan

    def paged_scan(**kwargs):
        calls.append(kwargs)
        page = real_scan(**{**kwargs, "Limit": 1})
        return page

    for n in range(3):
        _feature(
            features,
            feature_id=f"ext-{n}",
            status="approved",
            principals={f"arn:aws:iam::{ACCOUNT}:role/r{n}": ["designer"]},
        )

    class Paged:
        scan = staticmethod(paged_scan)

    store.installed_features = Paged()
    assert store.roles_for(f"aws:{ACCOUNT}:r2") == {"designer"}
    assert len(calls) >= 3


def test_without_the_feature_platform_only_direct_registrations_count(tables):
    workflows, _ = tables
    store = ServiceRoleStore(workflows, None, clock=Clock())
    store.put_principal(ROLE, ["verdict-confirmer"], by=ADMIN.actor())
    assert store.roles_for(key_of(ROLE)) == {"verdict-confirmer"}
    with pytest.raises(wf.Conflict):
        _api(store).call(ADMIN, "approveFeatureServiceRoles", {"featureId": "x"})


# --- the operations -----------------------------------------------------------------


def test_approval_records_the_approver_and_needs_a_pending_registration(store, tables):
    _, features = tables
    api = _api(store)
    with pytest.raises(wf.Conflict):
        api.call(ADMIN, "approveFeatureServiceRoles", {"featureId": "designer-ext"})
    _feature(features)
    out = api.call(ADMIN, "approveFeatureServiceRoles", {"featureId": "designer-ext"})
    assert out["status"] == "approved"
    assert out["approvedBy"] == ADMIN.actor() and out["approvedAt"]
    assert out["principals"][0]["roleArn"] == ROLE
    row = features.get_item(Key={"featureId": "designer-ext"})["Item"]
    assert row["workflowServiceRolesApprovedBy"] == ADMIN.actor()
    # Approving again is a conflict: nothing is pending any more.
    with pytest.raises(wf.Conflict):
        api.call(ADMIN, "approveFeatureServiceRoles", {"featureId": "designer-ext"})


def test_a_feature_row_with_no_registration_cannot_be_approved(store, tables):
    _, features = tables
    features.put_item(
        Item={"featureId": "plain-ext", "workflowServiceRolesStatus": "pending"}
    )
    with pytest.raises(wf.Conflict):
        _api(store).call(
            ADMIN, "approveFeatureServiceRoles", {"featureId": "plain-ext"}
        )


def test_an_admin_registers_lists_and_deletes_a_principal(store, tables):
    _, features = tables
    _feature(features)
    api = _api(store)
    put = api.call(
        ADMIN,
        "putServicePrincipal",
        {"roleArn": ROLE, "roles": ["verdict-confirmer", "case-starter"]},
    )
    assert put["roles"] == ["case-starter", "verdict-confirmer"]
    assert put["registeredBy"] == ADMIN.actor()
    listed = api.call(ADMIN, "listServicePrincipals", {})["items"]
    assert [(e["kind"], e["status"]) for e in listed] == [
        ("feature", "pending"),
        ("principal", "approved"),
    ]
    assert listed[0]["featureId"] == "designer-ext"
    assert store.roles_for(key_of(ROLE)) == {"case-starter", "verdict-confirmer"}
    deleted = api.call(ADMIN, "deleteServicePrincipal", {"roleArn": ROLE})
    assert deleted["deleted"] is True
    # The store drops its own cached entry on delete.
    assert store.roles_for(key_of(ROLE)) == frozenset()
    assert api.call(ADMIN, "deleteServicePrincipal", {"roleArn": ROLE})["deleted"] is (
        False
    )


@pytest.mark.parametrize(
    "args",
    [
        {"roleArn": ROLE, "roles": []},
        {"roleArn": ROLE, "roles": ["designer", "designer"]},
        {"roleArn": ROLE, "roles": ["approver"]},
        {"roleArn": ROLE, "roles": "designer"},
        {"roleArn": f"arn:aws:iam::{ACCOUNT}:role/*", "roles": ["designer"]},
        {"roleArn": SESSION, "roles": ["designer"]},
        {"roleArn": "arn:aws:iam::999999999999:role/r", "roles": ["designer"]},
        {"roles": ["designer"]},
    ],
)
def test_an_invalid_principal_registration_is_a_bad_request(store, args):
    with pytest.raises(wf.BadRequest):
        _api(store).call(ADMIN, "putServicePrincipal", args)


@pytest.mark.parametrize(
    "op",
    [
        "approveFeatureServiceRoles",
        "putServicePrincipal",
        "deleteServicePrincipal",
        "listServicePrincipals",
    ],
)
def test_only_an_admin_person_registers_or_reads_registrations(store, op):
    api = _api(store)
    for principal in (AUTHOR, SERVICE):
        with pytest.raises(wf.Unauthorized):
            api.call(principal, op, {})


@pytest.mark.parametrize(
    "op",
    [
        "listCalibrationCases",
        "putCalibrationCase",
        "updateCalibrationCase",
        "deleteCalibrationCase",
        "startCalibrationRun",
        "listCalibrationRuns",
        "getCalibrationRun",
        "listCalibrationSetVersions",
        "diffCalibrationSet",
    ],
)
def test_calibration_operations_admit_authors_and_designers_only(store, op):
    api = _api(store)
    designer = wf.Principal("service", "aws:1:d", roles=frozenset({"designer"}))
    for principal in (AUTHOR, designer):
        # Admitted: the handler runs and refuses the empty request.
        with pytest.raises(wf.BadRequest):
            api.call(principal, op, {})
    starter = wf.Principal(
        "service", "aws:1:s", roles=frozenset(wf.SERVICE_ROLES - {"designer"})
    )
    for principal in (wf.Principal("user", "v", frozenset({"Viewer"})), starter):
        with pytest.raises(wf.Unauthorized):
            api.call(principal, op, {})


def test_without_a_store_the_operations_are_unknown(tables):
    workflows, _ = tables
    api = wf.Api(cases=CaseStore(workflows), definitions=DefinitionStore(workflows))
    with pytest.raises(wf.UnknownOperation):
        api.call(ADMIN, "listServicePrincipals", {})
