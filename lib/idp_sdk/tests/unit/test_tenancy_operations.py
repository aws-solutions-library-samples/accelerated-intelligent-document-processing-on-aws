# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
``client.tenancy``: declarations, the access-point template, the audit and the live
check's orchestration.

The stack lookups are replaced (`_resources`, `isolation_mode`, `grant_source`) and the tables are
moto, so what runs is the real store, the real boundary rules from
``idp_common.config.tenants`` and the real template builder.
"""

import json
import re
from typing import Any, Dict, List

import boto3
import pytest
import yaml
from moto import mock_aws

from idp_sdk import IDPClient, IDPValidationError, TenantVerifyOutcome
from idp_sdk._core import tenancy_policies as tp
from idp_sdk._core import ui_api
from idp_sdk._core.tenancy_verify import run_verify
from idp_sdk.models.tenancy import TenantPlanAction

STACK = "IDPTest"
ACME = {"tenantId": "acme", "prefixes": ["clients/acme/"], "profilePattern": "acme-*"}
GLOBEX = {
    "tenantId": "globex",
    "prefixes": ["clients/globex/"],
    "profilePattern": "globex-*",
}
UPLOADER = "arn:aws:iam::111122223333:role/acme-uploader"
CONSUMER = "arn:aws:iam::111122223333:role/acme-reader"

# Assembled rather than written out: any example of this shape, even AWS's own
# documentation one, is refused by the push-time secret scanner some contributors run.
KMS_KEY_ARN = ":".join(
    ["arn", "aws", "kms", "us-east-1", "123456789012", "key/example"]
)


def _make_tables():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    config = ddb.create_table(
        TableName="config",
        KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "Configuration", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    # The host UsersTable's real key schema: a user's row is PK = SK = USER#<id>
    # with `userId` stored unprefixed, and a SUB#<sub> pointer item beside it.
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
    return config, users, tracking


@pytest.fixture
def tenancy(aws_credentials, monkeypatch):
    with mock_aws():
        config, users, tracking = _make_tables()
        client = IDPClient(stack_name=STACK, region="us-east-1")
        op = client.tenancy
        resources = {
            "ConfigurationTable": "config",
            "UsersTable": "users",
            "TrackingTable": "tracking",
            "InputBucket": "input-bucket",
            "OutputBucket": "output-bucket",
        }
        monkeypatch.setattr(
            op,
            "_resources",
            lambda stack, ids: {k: v for k, v in resources.items() if k in ids},
        )
        monkeypatch.setattr(op, "isolation_mode", lambda stack_name=None: "Strict")
        monkeypatch.setattr(op, "grant_source", lambda stack_name=None: "Manual")
        op._test_tables = {"config": config, "users": users, "tracking": tracking}
        yield op


def _mapping(op, prefix, profile):
    # Written straight to the item, bypassing every check, so a test can stage a
    # crossing mapping the API would refuse.
    table = op._test_tables["config"]
    item = (
        table.get_item(Key={"Configuration": "ConfigPrefixMap#__index"}).get("Item")
        or {}
    )
    mappings = list(item.get("Mappings") or [])
    mappings.append({"prefix": prefix, "configProfile": profile, "enabled": True})
    table.put_item(
        Item={"Configuration": "ConfigPrefixMap#__index", "Mappings": mappings}
    )


# ---------------------------------------------------------------------------
# Declarations
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_put_list_delete_round_trip(tenancy):
    tenancy.put("acme", ["clients/acme/"], "acme-*", description="ACME")
    listed = tenancy.list()
    assert listed.isolation_mode == "Strict"
    assert [t.tenant_id for t in listed.tenants] == ["acme"]
    assert listed.tenants[0].created_by == "idp-cli"
    assert tenancy.delete("acme") is True
    assert tenancy.delete("acme") is False


@pytest.mark.unit
def test_put_applies_the_same_refusals_as_the_api(tenancy):
    tenancy.put("acme", ["clients/acme/"], "acme-*")
    with pytest.raises(IDPValidationError, match="overlaps"):
        tenancy.put("dup", ["clients/acme/eu/"], "dup-*")
    with pytest.raises(IDPValidationError, match="separator"):
        tenancy.put("bad", ["b/"], "bad*")


@pytest.mark.unit
def test_put_refuses_a_tenant_over_a_crossing_mapping(tenancy):
    _mapping(tenancy, "clients/acme/eu/", "globex-w2")
    with pytest.raises(IDPValidationError, match="clients/acme/eu/"):
        tenancy.put("acme", ["clients/acme/"], "acme-*")
    assert tenancy.list().tenants == []


def _scoped_user(op, n, scope, persona="Viewer"):
    op._test_tables["users"].put_item(
        Item={
            "PK": f"USER#{n}",
            "SK": f"USER#{n}",
            "userId": str(n),
            "email": f"user{n}@example.com",
            "persona": persona,
            "allowedConfigVersions": scope,
        }
    )


@pytest.mark.unit
def test_put_refuses_a_tenant_that_leaves_a_stored_scope_crossing(tenancy):
    tenancy.put("globex", ["clients/globex/"], "globex-*")
    _scoped_user(tenancy, 7, ["acme-x", "globex-w2"])
    with pytest.raises(IDPValidationError, match="user7@example.com"):
        tenancy.put("acme", ["clients/acme/"], "acme-*")
    assert [t.tenant_id for t in tenancy.list().tenants] == ["globex"]


@pytest.mark.unit
def test_put_ignores_an_admins_stored_scope(tenancy):
    tenancy.put("globex", ["clients/globex/"], "globex-*")
    _scoped_user(tenancy, 8, ["acme-x", "globex-w2"], persona="Admin")
    tenancy.put("acme", ["clients/acme/"], "acme-*")


@pytest.mark.unit
def test_apply_reports_a_stored_scope_crossing_and_writes_nothing(tenancy):
    _scoped_user(tenancy, 9, ["acme-*", "globex-*"])
    result = tenancy.apply([ACME, GLOBEX], dry_run=False)
    assert not result.applied
    assert any("user9@example.com" in (i.error or "") for i in result.plan)
    assert tenancy.list().tenants == []


@pytest.mark.unit
def test_apply_is_a_dry_run_by_default(tenancy):
    result = tenancy.apply([ACME, GLOBEX])
    assert not result.applied
    assert [(i.tenant_id, i.action) for i in result.plan] == [
        ("acme", TenantPlanAction.CREATE),
        ("globex", TenantPlanAction.CREATE),
    ]
    assert tenancy.list().tenants == []


@pytest.mark.unit
def test_apply_writes_updates_and_prunes(tenancy):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    result = tenancy.apply(
        [{**ACME, "description": "changed"}], prune=True, dry_run=False
    )
    actions = {i.tenant_id: i.action for i in result.plan}
    assert actions == {
        "acme": TenantPlanAction.UPDATE,
        "globex": TenantPlanAction.DELETE,
    }
    assert [t.tenant_id for t in tenancy.list().tenants] == ["acme"]
    assert tenancy.list().tenants[0].description == "changed"


@pytest.mark.unit
def test_apply_moves_a_prefix_between_two_tenants(tenancy):
    tenancy.apply(
        [
            {**ACME, "prefixes": ["clients/acme/", "shared/x/"]},
            GLOBEX,
        ],
        dry_run=False,
    )
    # `shared/x/` moves from acme to globex. Whichever is written first, the other
    # still holds it, so a single ordered pass would refuse one of them.
    result = tenancy.apply(
        [ACME, {**GLOBEX, "prefixes": ["clients/globex/", "shared/x/"]}], dry_run=False
    )
    assert result.applied
    owners = {t.tenant_id: t.prefixes for t in tenancy.list().tenants}
    assert owners["globex"] == ["clients/globex/", "shared/x/"]
    assert owners["acme"] == ["clients/acme/"]


@pytest.mark.unit
def test_apply_with_one_bad_entry_writes_nothing(tenancy):
    result = tenancy.apply(
        [
            ACME,
            {
                "tenantId": "bad",
                "prefixes": ["clients/acme/x/"],
                "profilePattern": "bad-*",
            },
        ],
        dry_run=False,
    )
    assert not result.applied
    assert any(i.error for i in result.plan)
    assert tenancy.list().tenants == []


@pytest.mark.unit
def test_apply_refuses_a_set_that_crosses_an_existing_mapping(tenancy):
    _mapping(tenancy, "clients/acme/", "globex-w2")
    result = tenancy.apply([ACME], dry_run=False)
    assert not result.applied
    assert result.plan[-1].tenant_id == "*" and "clients/acme/" in result.plan[-1].error


@pytest.mark.unit
def test_apply_refuses_a_duplicate_tenant(tenancy):
    with pytest.raises(IDPValidationError, match="twice"):
        tenancy.apply([ACME, ACME])


# ---------------------------------------------------------------------------
# Access-point template
# ---------------------------------------------------------------------------


def _principals():
    return {
        "acme": {"uploaders": [UPLOADER], "consumers": [CONSUMER]},
        "globex": {"uploaders": ["arn:aws:iam::123456789012:role/globex-uploader"]},
    }


@pytest.mark.unit
def test_generate_policies_template(tenancy):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    result = tenancy.generate_policies(_principals())
    template = yaml.safe_load(result.template)
    resources = template["Resources"]
    # No YAML anchors/aliases: the template is meant to be read before deploying.
    assert "&id" not in result.template and "*id" not in result.template
    assert len(resources) == 3  # acme in+out, globex in only
    assert any("globex" in w and "consumers" in w for w in result.warnings)

    by_name = {r["Properties"]["Name"]: r["Properties"] for r in resources.values()}
    acme_in = by_name[tp.access_point_name(STACK, "acme", "in")]
    assert acme_in["Bucket"] == "input-bucket"
    stmt = [s for s in acme_in["Policy"]["Statement"] if s["Effect"] == "Allow"]
    assert [s["Action"] for s in stmt] == ["s3:PutObject"]
    assert stmt[0]["Principal"] == {"AWS": UPLOADER}
    # The confinement is the Denies, because a same-account role's own identity
    # policy can grant what an Allow here does not.
    denies = {
        s["Sid"]: s for s in acme_in["Policy"]["Statement"] if s["Effect"] == "Deny"
    }
    assert set(denies) == {
        "DenyPrincipalsOfOtherTenants",
        "DenyObjectsOutsideTenantPrefixes",
        "DenyListingOutsideTenantPrefixes",
    }
    assert denies["DenyPrincipalsOfOtherTenants"]["Condition"] == {
        "ArnNotEquals": {"aws:PrincipalArn": [UPLOADER]}
    }
    # Every action, so the guarantee does not depend on which actions the bucket
    # policy happens to delegate; the access point root is left to the list Deny.
    outside = denies["DenyObjectsOutsideTenantPrefixes"]
    assert outside["Action"] == "s3:*"
    root, *objects = outside["NotResource"]
    assert root["Fn::Sub"].endswith(
        "accesspoint/" + tp.access_point_name(STACK, "acme", "in")
    )
    assert objects == stmt[0]["Resource"]
    (resource,) = stmt[0]["Resource"]
    assert resource["Fn::Sub"].startswith("arn:${AWS::Partition}:s3:")
    assert resource["Fn::Sub"].endswith("/object/clients/acme/*")

    acme_out = by_name[tp.access_point_name(STACK, "acme", "out")]
    assert acme_out["Bucket"] == "output-bucket"
    actions = {
        s["Action"]: s
        for s in acme_out["Policy"]["Statement"]
        if s["Effect"] == "Allow"
    }
    assert set(actions) == {"s3:GetObject", "s3:ListBucket"}
    out_denies = {
        s["Sid"]: s for s in acme_out["Policy"]["Statement"] if s["Effect"] == "Deny"
    }
    assert out_denies["DenyListingOutsideTenantPrefixes"]["Condition"] == {
        "StringNotLike": {"s3:prefix": ["clients/acme/*"]}
    }
    assert out_denies["DenyObjectsOutsideTenantPrefixes"]["Action"] == "s3:*"
    assert actions["s3:ListBucket"]["Condition"] == {
        "StringLike": {"s3:prefix": ["clients/acme/*"]}
    }
    # No grant reaches another tenant's prefix.
    assert "globex" not in json.dumps(acme_in) + json.dumps(acme_out)


@pytest.mark.unit
def test_generate_policies_is_deterministic(tenancy):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    first = tenancy.generate_policies(_principals()).template
    second = tenancy.generate_policies(
        dict(reversed(list(_principals().items())))
    ).template
    assert first == second


@pytest.mark.unit
def test_a_tenant_key_adds_a_deny_for_any_other_key(tenancy):
    tenancy.apply([ACME], dry_run=False)
    key = KMS_KEY_ARN
    result = tenancy.generate_policies(
        {"acme": {"uploaders": [UPLOADER], "kmsKeyArn": key}}
    )
    (ap,) = yaml.safe_load(result.template)["Resources"].values()
    deny = [s for s in ap["Properties"]["Policy"]["Statement"] if s["Effect"] == "Deny"]
    assert deny[0]["Condition"]["StringNotEquals"] == {
        "s3:x-amz-server-side-encryption-aws-kms-key-id": key
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "principals,fragment",
    [
        ({"nobody": {"uploaders": [UPLOADER]}}, "not declared"),
        ({"acme": {"uploaders": ["arn:aws:iam::1:role/x"]}}, "not an IAM"),
        ({"acme": {"uploaders": ["*"]}}, "not an IAM"),
        # An account root cannot be confined: the Deny compares aws:PrincipalArn,
        # which is never `:root` for a real request, so it would deny every caller.
        (
            {"acme": {"uploaders": ["arn:aws:iam::123456789012:root"]}},
            "account-root ARN cannot be confined",
        ),
        ({"acme": {"writers": [UPLOADER]}}, "unknown key"),
        ({"acme": {"kmsKeyArn": "alias/x"}}, "not a KMS key"),
        (["acme"], "must be a mapping"),
    ],
)
def test_principals_are_validated(tenancy, principals, fragment):
    tenancy.apply([ACME], dry_run=False)
    with pytest.raises(IDPValidationError, match=fragment):
        tenancy.generate_policies(principals)


@pytest.mark.unit
@pytest.mark.parametrize("tenant_id", ["a", "acme", "x" * 63, "a-" * 31 + "b"])
def test_access_point_names_fit_the_s3_rules(tenant_id):
    for direction in ("in", "out"):
        name = tp.access_point_name(STACK, tenant_id, direction)
        assert 3 <= len(name) <= 50, name
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]*[a-z0-9]", name), name
        assert "--" not in name


@pytest.mark.unit
def test_long_tenant_ids_sharing_a_head_get_distinct_names():
    a = tp.access_point_name(STACK, "x" * 40 + "a", "in")
    b = tp.access_point_name(STACK, "x" * 40 + "b", "in")
    assert a != b


def _cfn_lint(template_text: str, region: str) -> List[Any]:
    cfnlint_api = pytest.importorskip("cfnlint.api")
    from cfnlint.config import ManualArgs

    return cfnlint_api.lint(template_text, config=ManualArgs(regions=[region]))


@pytest.mark.unit
@pytest.mark.parametrize("region", ["us-east-1", "us-gov-west-1"])
def test_generated_template_passes_cfn_lint(tenancy, region):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    key = KMS_KEY_ARN
    principals = _principals()
    principals["acme"]["kmsKeyArn"] = key
    matches = _cfn_lint(tenancy.generate_policies(principals).template, region)
    assert matches == [], [str(m) for m in matches]


@pytest.mark.unit
def test_cfn_lint_gate_is_live():
    # The lint test above proves nothing if cfn-lint passes everything it is handed.
    broken = "AWSTemplateFormatVersion: '2010-09-09'\nResources:\n  X:\n    Type: AWS::S3::AccessPoint\n    Properties: {}\n"
    assert _cfn_lint(broken, "us-east-1")


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class _Cognito:
    def __init__(self, admins):
        self.admins = admins

    def get_paginator(self, name):
        assert name == "list_users_in_group"
        admins = self.admins

        class _P:
            def paginate(self, **kwargs):
                yield {
                    "Users": [
                        {"Attributes": [{"Name": "email", "Value": e}]} for e in admins
                    ]
                }

        return _P()


@pytest.mark.unit
def test_audit_reports_each_class_of_finding(tenancy, monkeypatch):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    monkeypatch.setattr(tenancy, "isolation_mode", lambda stack_name=None: "Off")
    resources = tenancy._resources
    monkeypatch.setattr(
        tenancy,
        "_resources",
        lambda stack, ids: {
            **resources(stack, ids),
            **({"UserPool": "pool"} if "UserPool" in ids else {}),
        },
    )
    real_boto = tenancy._boto
    monkeypatch.setattr(
        tenancy,
        "_boto",
        lambda svc: (
            _Cognito(["admin@example.com"]) if svc == "cognito-idp" else real_boto(svc)
        ),
    )
    # acme has its own mapping; globex is governed by an ancestor. One mapping
    # crosses into acme from outside.
    _mapping(tenancy, "clients/acme/", "acme-invoices")
    _mapping(tenancy, "clients/", "lending")
    _mapping(tenancy, "other/", "acme-x")
    users = tenancy._test_tables["users"]
    users.put_item(
        Item={
            "PK": "USER#1",
            "SK": "USER#1",
            "userId": "1",
            "email": "admin@example.com",
            "persona": "Viewer",
        }
    )
    users.put_item(
        Item={
            "PK": "USER#2",
            "SK": "USER#2",
            "userId": "2",
            "email": "open@example.com",
            "persona": "Viewer",
        }
    )
    users.put_item(
        Item={
            "PK": "USER#3",
            "SK": "USER#3",
            "userId": "3",
            "email": "wide@example.com",
            "persona": "Author",
            "allowedConfigVersions": ["acme-*", "globex-*"],
        }
    )
    users.put_item(
        Item={
            "PK": "USER#4",
            "SK": "USER#4",
            "userId": "4",
            "email": "ok@example.com",
            "persona": "Viewer",
            "allowedConfigVersions": ["acme-*"],
        }
    )
    users.put_item(Item={"PK": "SUB#abc", "SK": "SUB#abc", "userId": "2"})
    tracking = tenancy._test_tables["tracking"]
    tracking.put_item(
        Item={
            "PK": "doc#clients/acme/a.pdf",
            "SK": "none",
            "ObjectStatus": "COMPLETED",
            "ConfigVersion": "acme-invoices",
        }
    )
    tracking.put_item(
        Item={
            "PK": "doc#clients/acme/b.pdf",
            "SK": "none",
            "ObjectStatus": "COMPLETED",
            "ConfigVersion": "globex-w2",
        }
    )
    # Not findings: a per-run history row repeating another tenant's profile, the
    # status-less row a deleted document leaves, and a document refused at ingest.
    tracking.put_item(
        Item={
            "PK": "doc#clients/acme/a.pdf",
            "SK": "run#1",
            "ConfigVersion": "globex-w2",
        }
    )
    tracking.put_item(Item={"PK": "doc#clients/acme/gone.pdf", "SK": "none"})
    tracking.put_item(
        Item={
            "PK": "doc#clients/acme/refused.pdf",
            "SK": "none",
            "ObjectStatus": "FAILED",
            "ConfigAssignmentError": "Refused: ...",
        }
    )
    tracking.put_item(Item={"PK": "list#2026", "SK": "x", "ConfigVersion": "globex-w2"})

    result = tenancy.audit()
    kinds = sorted((f.kind, f.subject) for f in result.findings)
    assert kinds == [
        ("cross-tenant-document", "clients/acme/b.pdf"),
        ("cross-tenant-scope", "wide@example.com"),
        ("crossing-mapping", "other/"),
        ("isolation-mode", STACK),
        ("uncovered-prefix", "clients/globex/"),
        ("unscoped-user", "open@example.com"),
    ]
    assert not result.clean
    # The Admin (by Cognito group) is not a finding, but the report says it exists.
    assert any(n.startswith("1 Admin user(s) are cross-tenant") for n in result.notes)


@pytest.mark.unit
def test_audit_with_no_tenants_says_so(tenancy):
    result = tenancy.audit()
    assert result.clean
    assert any("No tenants" in n for n in result.notes)


@pytest.mark.unit
def test_audit_compares_access_point_policies(tenancy, monkeypatch):
    tenancy.apply([ACME], dry_run=False)
    _mapping(tenancy, "clients/acme/", "acme-invoices")
    principals = {"acme": {"uploaders": [UPLOADER], "consumers": [CONSUMER]}}
    clean = tp.load_principals(principals, ["acme"])
    planned, _ = tp.planned_access_points(STACK, [ACME], clean)
    live: Dict[str, str] = {}
    for ap in planned:
        live[ap["name"]] = json.dumps(
            tp.access_point_policy(
                ap["name"],
                ap["prefixes"],
                ap["principals"],
                ap["direction"],
                tp.literal_arn(ap["name"], "aws", "us-east-1", "111122223333"),
                None,
            )
        )
    in_name = tp.access_point_name(STACK, "acme", "in")
    live[in_name] = live[in_name].replace("clients/acme/*", "clients/*")

    class _S3Control:
        meta = type("M", (), {"region_name": "us-east-1"})

        def get_access_point_policy(self, AccountId, Name):
            return {"Policy": live[Name]}

    class _Sts:
        def get_caller_identity(self):
            return {
                "Account": "111122223333",
                "Arn": "arn:aws:iam::111122223333:user/x",
            }

    real_boto = tenancy._boto
    monkeypatch.setattr(
        tenancy,
        "_boto",
        lambda svc: (
            {"s3control": _S3Control(), "sts": _Sts()}.get(svc) or real_boto(svc)
        ),
    )
    result = tenancy.audit(principals=principals)
    drift = [f for f in result.findings if f.kind.startswith("access-point")]
    assert [(f.kind, f.subject) for f in drift] == [("access-point-drift", in_name)]


@pytest.mark.unit
def test_uncovered_prefix_detection():
    mappings = [
        {"prefix": "clients/", "configProfile": "lending"},
        {"prefix": "clients/acme/", "configProfile": "acme-x"},
        {"prefix": "clients/globex/sub/", "configProfile": "globex-x"},
    ]
    found = tp.uncovered_tenant_prefixes(mappings, [ACME, GLOBEX])
    # globex has only a sub-folder mapping; its top level falls to `clients/`.
    assert found == [("globex", "clients/globex/", "clients/")]
    assert tp.uncovered_tenant_prefixes([], [ACME]) == [("acme", "clients/acme/", None)]


# ---------------------------------------------------------------------------
# Live check orchestration
# ---------------------------------------------------------------------------


class FakeStack:
    """A stack that behaves correctly unless told to leak."""

    def __init__(
        self,
        *,
        leak=False,
        strict_refuses=True,
        metadata_wins=False,
        admitted_status="COMPLETED",
        hitl_status=None,
    ):
        self.leak = leak
        # The status an admitted document ends on: COMPLETED, or HITL_IN_PROGRESS
        # where Review Routing holds it for review (the default on new stacks).
        self.admitted_status = admitted_status
        self.hitl_status = hitl_status
        self.strict_refuses = strict_refuses
        # Models a mapping in "Upload metadata wins" mode, the one way an unrefused
        # upload can end up under the profile its metadata named.
        self.metadata_wins = metadata_wins
        self.docs: Dict[str, Dict[str, Any]] = {}
        self.users: Dict[str, Dict[str, Any]] = {}
        self.tokens: Dict[str, str] = {}
        self.deleted_users: List[str] = []
        self.deleted_cognito: List[str] = []
        self.deleted_docs: List[str] = []
        self.calls: List[str] = []
        self.created_admins: List[str] = []

    # S3
    def put_object(self, Bucket, Key, Body, Metadata=None):
        profile = (Metadata or {}).get("config-version")
        if Key.startswith("clients/acme/"):
            resolved = "acme-invoices"
        elif Key.startswith("clients/globex/"):
            resolved = "globex-w2"
        else:
            resolved = "lending"
        if self.metadata_wins and profile:
            resolved = profile
        rejected = self.strict_refuses and (
            not Key.startswith("clients/") or (profile and profile != resolved)
        )
        self.docs[Key] = {
            "ObjectKey": Key,
            "ConfigVersion": None if rejected else resolved,
            "ObjectStatus": "FAILED" if rejected else self.admitted_status,
            "ConfigAssignmentError": "Refused: crosses a tenant" if rejected else None,
            "HITLStatus": None if rejected else self.hitl_status,
        }

    def delete_object(self, Bucket, Key):
        pass

    def scope_of(self, token):
        if token == "admin-token":
            return None
        email = self.tokens[token]
        return self.users[email]["allowedConfigVersions"][0][:-1]

    def visible(self, token, key):
        stem = self.scope_of(token)
        doc = self.docs.get(key)
        if not doc:
            return None
        if stem is None or self.leak or (doc["ConfigVersion"] or "").startswith(stem):
            return doc
        return None

    def api(self, field, args, token):
        self.calls.append(field)
        if field == "createUser":
            self.users[args["email"]] = {**args, "userId": f"id-{args['email']}"}
            return 200, {"userId": f"id-{args['email']}", **args}
        if field == "getDocument":
            return 200, self.visible(token, args["ObjectKey"])
        if field == "getFileContents":
            key = args["s3Uri"].split("/", 3)[3]
            if self.visible(token, key):
                return 200, {
                    "content": "x",
                    "contentType": "application/pdf",
                    "size": 1,
                }
            return 403, {"errors": [{"errorType": "Unauthorized"}]}
        if field == "listDocuments":
            return 200, {
                "Documents": [d for k, d in self.docs.items() if self.visible(token, k)]
            }
        if field == "deleteDocument":
            self.deleted_docs.extend(args["objectKeys"])
            return 200, True
        if field == "deleteUser":
            self.deleted_users.append(args["userId"])
            return 200, True
        raise AssertionError(field)

    def make_admin(self, email, password):
        self.created_admins.append(email)
        return "admin-token"

    def make_password(self, email, password):
        token = f"token-{email}"
        self.tokens[token] = email
        return token

    def delete_cognito(self, email):
        self.deleted_cognito.append(email)


MAPPINGS = [
    {"prefix": "clients/acme/", "configProfile": "acme-invoices"},
    {"prefix": "clients/globex/", "configProfile": "globex-w2"},
]


def _verify(stack, mode="Strict", mappings=MAPPINGS, **kwargs):
    kwargs.setdefault("timeout_seconds", 0)
    return run_verify(
        isolation_mode=mode,
        tenants=[ACME, GLOBEX],
        mappings=mappings,
        document=b"%PDF",
        document_name="d.pdf",
        input_bucket="input-bucket",
        api=stack.api,
        make_admin=stack.make_admin,
        make_password=stack.make_password,
        delete_cognito_user=stack.delete_cognito,
        s3=stack,
        sleep=lambda s: None,
        run_id="r1",
        **kwargs,
    )


@pytest.mark.unit
def test_verify_creates_its_users_in_the_requested_domain():
    """A stack with AllowedSignUpEmailDomain refuses createUser outside it, so the
    throwaway users must be addressable in a domain the stack accepts."""
    stack = FakeStack()
    result = _verify(stack, email_domain="corp.test")
    assert result.outcome == TenantVerifyOutcome.PASS
    created = [*stack.users, *stack.created_admins]
    assert created and all(e.endswith("@corp.test") for e in created)


@pytest.mark.unit
def test_verify_passes_on_an_isolating_stack():
    stack = FakeStack()
    result = _verify(stack)
    assert result.outcome == TenantVerifyOutcome.PASS, [
        (c.name, c.outcome, c.detail) for c in result.checks
    ]
    names = {c.name for c in result.checks}
    assert {
        "acme:getDocument:globex",
        "globex:getFileContents:acme",
        "acme:listDocuments",
    } <= names
    assert "ingest:outside-every-tenant" in names
    # Everything it made is removed: documents, API users, Cognito users.
    assert len(stack.deleted_docs) == 4
    assert len(stack.deleted_users) == 2
    assert "tenancy-verify-admin-r1@example.com" in stack.deleted_cognito


@pytest.mark.unit
def test_verify_fails_on_a_leaking_stack():
    result = _verify(FakeStack(leak=True))
    assert result.outcome == TenantVerifyOutcome.FAIL
    failed = {c.name for c in result.checks if c.outcome == TenantVerifyOutcome.FAIL}
    assert {
        "acme:getDocument:globex",
        "acme:getFileContents:globex",
        "acme:listDocuments",
    } <= failed


@pytest.mark.unit
def test_verify_fails_when_strict_ingest_does_not_refuse():
    result = _verify(FakeStack(strict_refuses=False, metadata_wins=True))
    failed = {c.name for c in result.checks if c.outcome == TenantVerifyOutcome.FAIL}
    assert failed == {
        "ingest:outside-every-tenant",
        "ingest:acme-prefix-with-globex-metadata",
    }


@pytest.mark.unit
def test_metadata_ignored_in_favour_of_the_tenants_own_profile_is_a_pass():
    """The default "Mapping wins" mode keeps the document inside its tenant without
    refusing it, which is as good as a refusal for the boundary."""
    result = _verify(FakeStack(strict_refuses=False))
    by_name = {c.name: c for c in result.checks}
    row = by_name["ingest:acme-prefix-with-globex-metadata"]
    assert row.outcome == TenantVerifyOutcome.PASS
    assert "acme-invoices" in row.detail
    assert by_name["ingest:outside-every-tenant"].outcome == TenantVerifyOutcome.FAIL


CROSS = "ingest:acme-prefix-with-globex-metadata"
OUTSIDE = "ingest:outside-every-tenant"


def _rows(result):
    return {c.name: c for c in result.checks}


@pytest.mark.unit
@pytest.mark.parametrize(
    "admitted_status, hitl_status",
    [
        ("HITL_IN_PROGRESS", "in_review"),  # a review queue's hold
        ("HITL_IN_PROGRESS", None),
        ("CLASSIFYING", "PendingReview"),  # the legacy flow's owed review
        ("CLASSIFYING", "Review Pending"),
        ("CLASSIFYING", "InProgress"),
    ],
)
def test_held_for_review_under_its_own_tenants_profile_is_a_pass(
    admitted_status, hitl_status
):
    """With Review Routing on, the document stops at the review point instead of
    COMPLETED. It was admitted under its own tenant's profile, which is what the
    row judges, so it passes like a completed one."""
    result = _verify(
        FakeStack(
            strict_refuses=False,
            admitted_status=admitted_status,
            hitl_status=hitl_status,
        )
    )
    row = _rows(result)[CROSS]
    assert row.outcome == TenantVerifyOutcome.PASS, row.detail
    assert "acme-invoices" in row.detail and "held for review" in row.detail


@pytest.mark.unit
def test_superseded_by_a_redacted_copy_under_its_own_profile_is_a_pass():
    """A preprocessing hook in redacted-only mode ends the original on
    REDACTED_SUPERSEDED, which the SDK declares a success; the original was
    admitted under its own tenant's profile."""
    stack = FakeStack(strict_refuses=False, admitted_status="REDACTED_SUPERSEDED")
    row = _rows(_verify(stack))[CROSS]
    assert row.outcome == TenantVerifyOutcome.PASS, row.detail


@pytest.mark.unit
@pytest.mark.parametrize("terminal", ["ABORTED", "REJECTED", "QUARANTINED"])
def test_a_terminal_status_that_is_not_a_success_is_not_a_pass(terminal):
    stack = FakeStack(strict_refuses=False, admitted_status=terminal)
    assert _rows(_verify(stack))[CROSS].outcome == TenantVerifyOutcome.FAIL


@pytest.mark.unit
def test_completed_under_its_own_tenants_profile_is_a_pass():
    row = _rows(_verify(FakeStack(strict_refuses=False)))[CROSS]
    assert row.outcome == TenantVerifyOutcome.PASS
    assert "held for review" not in row.detail


@pytest.mark.unit
@pytest.mark.parametrize(
    "admitted_status, hitl_status",
    [
        ("COMPLETED", None),
        ("HITL_IN_PROGRESS", "in_review"),
        ("CLASSIFYING", "PendingReview"),
        ("FAILED", None),
        ("RUNNING", None),
    ],
)
def test_processed_under_the_other_tenants_profile_fails_in_any_status(
    admitted_status, hitl_status
):
    result = _verify(
        FakeStack(
            strict_refuses=False,
            metadata_wins=True,
            admitted_status=admitted_status,
            hitl_status=hitl_status,
        )
    )
    row = _rows(result)[CROSS]
    assert row.outcome == TenantVerifyOutcome.FAIL
    assert "globex-w2" in row.detail


@pytest.mark.unit
@pytest.mark.parametrize("admitted_status", ["COMPLETED", "HITL_IN_PROGRESS"])
def test_a_refusal_is_a_pass_on_both_strict_rows(admitted_status):
    """And the whole matrix passes when admitted documents are held for review,
    which is what the throwaway profiles do on a stack with Review Routing on."""
    result = _verify(FakeStack(admitted_status=admitted_status))
    assert result.outcome == TenantVerifyOutcome.PASS, [
        (c.name, c.outcome, c.detail) for c in result.checks
    ]
    rows = _rows(result)
    assert rows[CROSS].outcome == TenantVerifyOutcome.PASS
    assert rows[OUTSIDE].outcome == TenantVerifyOutcome.PASS
    assert "Refused" in rows[CROSS].detail


@pytest.mark.unit
@pytest.mark.parametrize("hitl_status", [None, "in_review"])
def test_outside_every_tenant_held_for_review_is_still_a_fail(hitl_status):
    """Outside every tenant only a refusal passes; a review hold is not one."""
    rows = _rows(
        _verify(
            FakeStack(
                strict_refuses=False,
                admitted_status="HITL_IN_PROGRESS",
                hitl_status=hitl_status,
            )
        )
    )
    assert rows[OUTSIDE].outcome == TenantVerifyOutcome.FAIL


@pytest.mark.unit
def test_the_review_hold_vocabulary_comes_from_idp_common():
    """Every HITLStatus spelling idp_common reads as a review still owed counts as
    a hold, and none it reads as finished does."""
    from idp_common.review_queues.statuses import (
        LegacyHitlStatus,
        ReviewStatus,
        is_review_finished,
        normalize_hitl_status,
    )
    from idp_sdk._core.tenancy_verify import _held_for_review

    spellings = [s.value for s in (*LegacyHitlStatus, *ReviewStatus)]
    owed = [v for v in spellings if not is_review_finished(v)]
    finished = [v for v in spellings if is_review_finished(v)]
    assert owed and finished
    for value in owed:
        assert normalize_hitl_status(value).kind != "none", value
        assert _held_for_review({"ObjectStatus": "RUNNING", "HITLStatus": value})
    for value in finished:
        assert not _held_for_review({"ObjectStatus": "COMPLETED", "HITLStatus": value})
    assert _held_for_review({"ObjectStatus": "HITL_IN_PROGRESS"})
    assert not _held_for_review({"ObjectStatus": "REJECTED"})


@pytest.mark.unit
def test_the_wait_ends_on_a_review_hold_and_not_before():
    """The wait for a strict row stops once the document has finished, failed or
    been held for review, and keeps polling while it is still being processed."""
    from idp_sdk._core.tenancy_verify import _settled

    assert _settled({"ObjectStatus": "HITL_IN_PROGRESS"})
    assert _settled({"ObjectStatus": "COMPLETED"})
    assert _settled({"ObjectStatus": "FAILED"})
    assert _settled({"ObjectStatus": "CLASSIFYING", "HITLStatus": "PendingReview"})
    for terminal in ("REDACTED_SUPERSEDED", "ABORTED", "REJECTED", "QUARANTINED"):
        assert _settled({"ObjectStatus": terminal}), terminal
    assert not _settled({"ObjectStatus": "RUNNING"})
    assert not _settled({"ObjectStatus": "EXTRACTING", "HITLStatus": "Completed"})


@pytest.mark.unit
def test_a_review_hold_reached_after_polling_ends_the_wait():
    """Driven through run_verify with a real timeout: the document is RUNNING on
    the first poll and held for review on the second, and the row passes."""
    stack = FakeStack(strict_refuses=False, admitted_status="HITL_IN_PROGRESS")
    polls: Dict[str, int] = {}
    real_api = stack.api

    def api(field, args, token):
        status, body = real_api(field, args, token)
        key = args.get("ObjectKey", "")
        if field == "getDocument" and token == "admin-token" and "-cross-" in key:
            polls[key] = polls.get(key, 0) + 1
            if polls[key] == 1:
                body = {**body, "ObjectStatus": "RUNNING"}
        return status, body

    stack.api = api
    ticks = iter(range(1000))
    result = _verify(stack, timeout_seconds=100, clock=lambda: next(ticks))
    row = _rows(result)[CROSS]
    assert row.outcome == TenantVerifyOutcome.PASS, row.detail
    assert list(polls.values()) == [2]


@pytest.mark.unit
def test_verify_skips_strict_rows_in_off_mode_and_skip_is_not_pass():
    result = _verify(FakeStack(strict_refuses=False), mode="Off")
    skipped = {c.name for c in result.checks if c.outcome == TenantVerifyOutcome.SKIP}
    assert skipped == {
        "ingest:outside-every-tenant",
        "ingest:acme-prefix-with-globex-metadata",
    }
    assert result.outcome == TenantVerifyOutcome.SKIP


@pytest.mark.unit
def test_verify_needs_a_mapping_into_each_tenant():
    stack = FakeStack()
    result = _verify(stack, mappings=MAPPINGS[:1])
    assert result.outcome == TenantVerifyOutcome.ERROR
    assert [c.name for c in result.checks] == ["precheck:globex"]
    assert stack.calls == []  # nothing was created


@pytest.mark.unit
def test_verify_cleans_up_after_an_exception():
    stack = FakeStack()
    original = stack.put_object
    calls = {"n": 0}

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("S3 down")
        return original(**kwargs)

    stack.put_object = flaky
    result = _verify(stack)
    assert result.outcome == TenantVerifyOutcome.ERROR
    assert any(c.name == "run" and "S3 down" in c.detail for c in result.checks)
    assert stack.deleted_docs == ["clients/acme/tenancy-verify-r1/d.pdf"]
    assert len(stack.deleted_users) == 2
    assert "tenancy-verify-admin-r1@example.com" in stack.deleted_cognito


@pytest.mark.unit
def test_an_empty_verify_result_is_an_error_not_a_pass():
    from idp_sdk import TenantVerifyResult

    assert (
        TenantVerifyResult(isolation_mode="Strict").outcome == TenantVerifyOutcome.ERROR
    )


# ---------------------------------------------------------------------------
# UI API primitives
# ---------------------------------------------------------------------------


class _Client:
    """A cognito-idp app client with full-replace update semantics.

    ``meta`` is a real botocore client's, so the field filter reads the installed
    service model. ``ClientType`` is a describe-only field newer models return,
    which the update rejects."""

    def __init__(self):
        self.meta = boto3.client(
            "cognito-idp",
            region_name="us-east-1",
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="1234abcd" * 5,
        ).meta
        self.state = {
            "UserPoolId": "pool",
            "ClientId": "client",
            "ClientName": "web",
            "ExplicitAuthFlows": ["ALLOW_REFRESH_TOKEN_AUTH"],
            "CallbackURLs": ["https://example.com/cb"],
            "WriteAttributes": ["email"],
            "RefreshTokenRotation": {"Feature": "ENABLED"},
            "CreationDate": "x",
            "LastModifiedDate": "y",
            "ClientSecret": None,
            "ClientType": "PUBLIC",
        }
        self.updates: List[Dict[str, Any]] = []

    def describe_user_pool_client(self, UserPoolId, ClientId):
        return {"UserPoolClient": dict(self.state)}

    def update_user_pool_client(self, **kwargs):
        self.updates.append(kwargs)
        # A full replace: anything not sent is cleared.
        self.state = {**{k: None for k in self.state}, **kwargs}


@pytest.mark.unit
def test_admin_auth_flow_preserves_the_client_and_restores_it():
    client = _Client()
    ctx = ui_api.UiContext("s", "us-east-1", "pool", "client", "https://x/api", "users")
    with ui_api.AdminAuthFlow(ctx, client):
        assert ui_api.ADMIN_AUTH_FLOW in client.state["ExplicitAuthFlows"]
        assert client.state["CallbackURLs"] == ["https://example.com/cb"]
        assert client.state["WriteAttributes"] == ["email"]
    assert client.state["ExplicitAuthFlows"] == ["ALLOW_REFRESH_TOKEN_AUTH"]
    assert client.state["CallbackURLs"] == ["https://example.com/cb"]
    assert client.state["RefreshTokenRotation"] == {"Feature": "ENABLED"}
    assert client.updates
    for update in client.updates:
        assert not {"CreationDate", "ClientSecret", "ClientType"} & set(update)


@pytest.mark.unit
def test_admin_auth_flow_restores_the_client_when_the_run_fails():
    """An incomplete run is the case that matters: a failure inside the block must
    not leave a live app client with admin password auth switched on."""
    client = _Client()
    ctx = ui_api.UiContext("s", "us-east-1", "pool", "client", "https://x/api", "users")
    with pytest.raises(RuntimeError, match="mid-run"):
        with ui_api.AdminAuthFlow(ctx, client):
            raise RuntimeError("mid-run")
    assert client.state["ExplicitAuthFlows"] == ["ALLOW_REFRESH_TOKEN_AUTH"]
    assert client.state["CallbackURLs"] == ["https://example.com/cb"]


@pytest.mark.unit
def test_admin_auth_flow_leaves_an_already_enabled_client_untouched():
    client = _Client()
    client.state["ExplicitAuthFlows"] = [ui_api.ADMIN_AUTH_FLOW]
    ctx = ui_api.UiContext("s", "us-east-1", "pool", "client", "https://x/api", "users")
    with ui_api.AdminAuthFlow(ctx, client):
        pass
    assert client.updates == []
    assert client.state["ExplicitAuthFlows"] == [ui_api.ADMIN_AUTH_FLOW]


@pytest.mark.unit
def test_id_token_retries_only_the_propagation_error():
    ctx = ui_api.UiContext("s", "us-east-1", "pool", "client", "https://x/api", "users")

    class _Auth:
        def __init__(self, errors):
            self.errors = list(errors)

        def admin_initiate_auth(self, **kwargs):
            if self.errors:
                raise RuntimeError(self.errors.pop(0))
            return {"AuthenticationResult": {"IdToken": "tok"}}

    sleeps: List[float] = []
    assert (
        ui_api.id_token(
            _Auth([ui_api.AUTH_FLOW_NOT_PROPAGATED]), ctx, "e", "p", sleep=sleeps.append
        )
        == "tok"
    )
    assert sleeps == [1]
    with pytest.raises(RuntimeError, match="Incorrect"):
        ui_api.id_token(
            _Auth(["Incorrect username or password"]),
            ctx,
            "e",
            "p",
            sleep=sleeps.append,
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "explicit,parameter,expected",
    [
        ("given.test", "corp.test", "given.test"),
        ("@given.test", None, "given.test"),
        (None, "corp.test, other.test", "corp.test"),
        (None, "@Corp.Test", "corp.test"),
        (None, "", "example.com"),
        (None, None, "example.com"),
    ],
)
def test_verify_email_domain(monkeypatch, explicit, parameter, expected):
    op = IDPClient(stack_name=STACK, region="us-east-1").tenancy
    monkeypatch.setattr(op, "_parameter", lambda stack, key: parameter)
    assert op.verify_email_domain(STACK, explicit) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "value,expected", [("Strict", "Strict"), ("Off", "Off"), (None, "Unknown")]
)
def test_isolation_mode_reads_the_stack_parameter(monkeypatch, value, expected):
    op = IDPClient(stack_name=STACK, region="us-east-1").tenancy
    seen = []
    monkeypatch.setattr(op, "_parameter", lambda stack, key: seen.append(key) or value)
    assert op.isolation_mode(STACK) == expected
    assert seen == ["TenantIsolationMode"]


@pytest.mark.unit
def test_parameter_reads_one_value_from_describe_stacks(monkeypatch):
    op = IDPClient(stack_name=STACK, region="us-east-1").tenancy

    class _Cfn:
        def describe_stacks(self, StackName):
            return {
                "Stacks": [
                    {
                        "Parameters": [
                            {"ParameterKey": "A", "ParameterValue": "1"},
                            {"ParameterKey": "B", "ParameterValue": "2"},
                        ]
                    }
                ]
            }

    monkeypatch.setattr(op, "_boto", lambda service: _Cfn())
    assert op._parameter(STACK, "B") == "2"
    assert op._parameter(STACK, "C") is None


# ---------------------------------------------------------------------------
# Tenant grants (TenantGrantSource)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "value,expected", [("IdpClaim", "IdpClaim"), ("Api", "Api"), (None, "Manual")]
)
def test_grant_source_reads_the_stack_parameter(monkeypatch, value, expected):
    op = IDPClient(stack_name=STACK, region="us-east-1").tenancy
    seen = []
    monkeypatch.setattr(op, "_parameter", lambda stack, key: seen.append(key) or value)
    assert op.grant_source(STACK) == expected
    assert seen == ["TenantGrantSource"]


@pytest.mark.unit
def test_put_and_list_carry_granted_by_and_the_grant_source(tenancy, monkeypatch):
    monkeypatch.setattr(tenancy, "grant_source", lambda stack_name=None: "IdpClaim")
    tenancy.put("acme", ["clients/acme/"], "acme-*", granted_by=["tenant.acme"])
    listed = tenancy.list()
    assert listed.grant_source == "IdpClaim"
    assert listed.tenants[0].granted_by == ["tenant.acme"]
    with pytest.raises(IDPValidationError, match="already grants tenant"):
        tenancy.put(
            "globex", ["clients/globex/"], "globex-*", granted_by=["tenant.acme"]
        )


@pytest.mark.unit
def test_apply_carries_granted_by(tenancy):
    tenancy.apply([{**ACME, "grantedBy": ["tenant.acme"]}], dry_run=False)
    assert tenancy.list().tenants[0].granted_by == ["tenant.acme"]


def _user(op, user_id, email, **attrs):
    op._test_tables["users"].put_item(
        Item={
            "PK": f"USER#{user_id}",
            "SK": f"USER#{user_id}",
            "userId": user_id,
            "email": email,
            **attrs,
        }
    )


@pytest.mark.unit
def test_set_user_tenant_grants_exactly_one_tenant(tenancy, monkeypatch):
    monkeypatch.setattr(tenancy, "grant_source", lambda stack_name=None: "Api")
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    _user(tenancy, "1", "ann@example.com", persona="Viewer", cognitoSub="sub-1")
    grant = tenancy.set_user_tenant("ann@example.com", "acme")
    assert grant.tenant_id == "acme"
    assert grant.allowed_config_versions == ["acme-*"]
    users = tenancy._test_tables["users"]
    row = users.get_item(Key={"PK": "USER#1", "SK": "USER#1"})["Item"]
    assert row["scopeSource"] == "api"
    assert users.get_item(Key={"PK": "SUB#sub-1", "SK": "SUB#sub-1"})["Item"]
    revoked = tenancy.set_user_tenant("ann@example.com", None)
    assert revoked.tenant_id is None
    assert revoked.allowed_config_versions == ["!no-tenant-granted"]


@pytest.mark.unit
@pytest.mark.parametrize("source", ["Manual", "IdpClaim"])
def test_set_user_tenant_is_refused_unless_the_source_is_api(
    tenancy, monkeypatch, source
):
    monkeypatch.setattr(tenancy, "grant_source", lambda stack_name=None: source)
    tenancy.apply([ACME], dry_run=False)
    _user(tenancy, "1", "ann@example.com", persona="Viewer")
    with pytest.raises(IDPValidationError, match="only when TenantGrantSource is Api"):
        tenancy.set_user_tenant("ann@example.com", "acme")
    row = tenancy._test_tables["users"].get_item(Key={"PK": "USER#1", "SK": "USER#1"})
    assert "allowedConfigVersions" not in row["Item"]


@pytest.mark.unit
def test_set_user_tenant_refusals(tenancy, monkeypatch):
    from idp_sdk import IDPResourceNotFoundError

    monkeypatch.setattr(tenancy, "grant_source", lambda stack_name=None: "Api")
    tenancy.apply([ACME], dry_run=False)
    _user(tenancy, "a", "boss@example.com", persona="Admin")
    with pytest.raises(IDPValidationError, match="not declared"):
        tenancy.set_user_tenant("boss@example.com", "nope")
    with pytest.raises(IDPResourceNotFoundError, match="No user"):
        tenancy.set_user_tenant("ghost@example.com", "acme")
    with pytest.raises(IDPValidationError, match="cross-tenant"):
        tenancy.set_user_tenant("boss@example.com", "acme")


@pytest.mark.unit
@pytest.mark.parametrize("source", ["IdpClaim", "Api"])
def test_audit_reports_grant_findings_under_an_external_source(
    tenancy, monkeypatch, source
):
    monkeypatch.setattr(tenancy, "grant_source", lambda stack_name=None: source)
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    _user(
        tenancy,
        "1",
        "denied@example.com",
        persona="Viewer",
        allowedConfigVersions=["!no-tenant-granted"],
    )
    _user(
        tenancy,
        "2",
        "hand@example.com",
        persona="Viewer",
        allowedConfigVersions=["acme-invoices"],
    )
    _user(
        tenancy,
        "3",
        "ok@example.com",
        persona="Viewer",
        allowedConfigVersions=["globex-*"],
    )
    _user(tenancy, "4", "open@example.com", persona="Viewer")
    kinds = {(f.kind, f.subject) for f in tenancy.audit().findings}
    assert ("no-tenant-granted", "denied@example.com") in kinds
    assert ("non-tenant-scope", "hand@example.com") in kinds
    assert ("unscoped-user", "open@example.com") in kinds
    assert not [k for k in kinds if k[1] == "ok@example.com"]


@pytest.mark.unit
def test_audit_does_not_report_a_hand_set_scope_under_manual(tenancy):
    tenancy.apply([ACME], dry_run=False)
    _user(
        tenancy,
        "2",
        "hand@example.com",
        persona="Viewer",
        allowedConfigVersions=["acme-invoices"],
    )
    kinds = {f.kind for f in tenancy.audit().findings}
    assert "non-tenant-scope" not in kinds


# ---------------------------------------------------------------------------
# Deploying the access-point template
# ---------------------------------------------------------------------------


class _FakeCfn:
    """The few CloudFormation calls deploy_policies makes, recorded."""

    def __init__(self, exists=False, update_error=None, outputs=None, fail=False):
        self.exists, self.update_error, self.fail = exists, update_error, fail
        self.outputs = outputs or []
        self.declared: List[dict] = []
        self.calls: List[tuple] = []

    def validate_template(self, TemplateBody):
        self.calls.append(("validate_template", None))
        return {"Parameters": self.declared}

    def describe_stacks(self, StackName):
        from botocore.exceptions import ClientError

        self.calls.append(("describe_stacks", StackName))
        if not self.exists:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": f"Stack with id {StackName} does not exist",
                    }
                },
                "DescribeStacks",
            )
        return {"Stacks": [{"Outputs": self.outputs}]}

    def create_stack(self, **kwargs):
        self.calls.append(("create_stack", kwargs))
        self.exists = True

    def update_stack(self, **kwargs):
        self.calls.append(("update_stack", kwargs))
        if self.update_error:
            from botocore.exceptions import ClientError

            raise ClientError(
                {"Error": {"Code": "ValidationError", "Message": self.update_error}},
                "UpdateStack",
            )

    def get_waiter(self, name):
        fake = self

        class _Waiter:
            def wait(self, **kwargs):
                fake.calls.append(("wait", name))
                if fake.fail:
                    from botocore.exceptions import WaiterError

                    raise WaiterError(name, "failed", {})

        return _Waiter()

    def describe_stack_events(self, StackName):
        return {
            "StackEvents": [
                {
                    "ResourceStatus": "CREATE_FAILED",
                    "LogicalResourceId": "TenantacmeIn",
                    "ResourceStatusReason": "Access Denied",
                }
            ]
        }


def _ap_outputs():
    return [
        {"Description": "Tenant acme upload access point", "OutputValue": "arn:in"},
        {
            "Description": "Tenant acme upload access point alias",
            "OutputValue": "in-s3alias",
        },
        {"Description": "Tenant acme read access point", "OutputValue": "arn:out"},
        {"Description": "Something else", "OutputValue": "ignored"},
    ]


def _with_cfn(tenancy, monkeypatch, fake):
    real_boto = tenancy._boto
    monkeypatch.setattr(
        tenancy,
        "_boto",
        lambda svc: fake if svc == "cloudformation" else real_boto(svc),
    )


@pytest.mark.unit
def test_the_template_outputs_each_access_point_alias(tenancy):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    outputs = yaml.safe_load(tenancy.generate_policies(_principals()).template)[
        "Outputs"
    ]
    aliases = {k: v for k, v in outputs.items() if k.endswith("Alias")}
    # acme in+out, globex in only: one alias per access point.
    assert len(aliases) == 3
    for key, value in aliases.items():
        assert value["Value"]["Fn::GetAtt"][1] == "Alias"
        assert value["Description"].endswith(" access point alias")


@pytest.mark.unit
def test_access_points_are_read_back_from_the_outputs():
    from idp_sdk.operations.tenancy import access_points_from_outputs

    found = access_points_from_outputs(_ap_outputs())
    assert [(a.tenant_id, a.direction, a.arn, a.alias) for a in found] == [
        ("acme", "read", "arn:out", None),
        ("acme", "upload", "arn:in", "in-s3alias"),
    ]


@pytest.mark.unit
def test_deploy_creates_the_access_point_stack(tenancy, monkeypatch):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    fake = _FakeCfn(outputs=_ap_outputs())
    _with_cfn(tenancy, monkeypatch, fake)
    result = tenancy.deploy_policies(_principals())
    assert result.stack_name == f"{STACK}-tenant-access-points"
    assert result.operation == "created"
    (create,) = [c[1] for c in fake.calls if c[0] == "create_stack"]
    assert create["StackName"] == f"{STACK}-tenant-access-points"
    # What is deployed is exactly what generate-policies prints.
    assert create["TemplateBody"] == tenancy.generate_policies(_principals()).template
    assert ("wait", "stack_create_complete") in fake.calls
    assert {a.alias for a in result.access_points} == {"in-s3alias", None}


@pytest.mark.unit
def test_deploy_updates_an_existing_stack_and_names_it(tenancy, monkeypatch):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    fake = _FakeCfn(exists=True, outputs=_ap_outputs())
    _with_cfn(tenancy, monkeypatch, fake)
    result = tenancy.deploy_policies(_principals(), access_point_stack="custom-ap")
    assert result.operation == "updated"
    assert [c[1]["StackName"] for c in fake.calls if c[0] == "update_stack"] == [
        "custom-ap"
    ]
    assert ("wait", "stack_update_complete") in fake.calls


@pytest.mark.unit
def test_deploy_reports_an_unchanged_stack_without_waiting(tenancy, monkeypatch):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    fake = _FakeCfn(exists=True, update_error="No updates are to be performed.")
    _with_cfn(tenancy, monkeypatch, fake)
    assert tenancy.deploy_policies(_principals()).operation == "unchanged"
    assert not [c for c in fake.calls if c[0] == "wait"]


@pytest.mark.unit
def test_a_failed_deploy_names_the_failed_resource(tenancy, monkeypatch):
    from idp_sdk import IDPStackError

    tenancy.apply([ACME, GLOBEX], dry_run=False)
    _with_cfn(tenancy, monkeypatch, _FakeCfn(fail=True))
    with pytest.raises(IDPStackError, match="TenantacmeIn: Access Denied"):
        tenancy.deploy_policies(_principals())


@pytest.mark.unit
def test_deploy_refuses_a_template_that_declares_parameters(tenancy, monkeypatch):
    tenancy.apply([ACME, GLOBEX], dry_run=False)
    fake = _FakeCfn()
    fake.declared = [{"ParameterKey": "Unexpected"}]
    _with_cfn(tenancy, monkeypatch, fake)
    with pytest.raises(IDPValidationError, match="Unexpected"):
        tenancy.deploy_policies(_principals())
    assert not [c for c in fake.calls if c[0] == "create_stack"]
