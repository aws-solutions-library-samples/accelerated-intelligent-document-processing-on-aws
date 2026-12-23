"""Unit tests for the register_feature Lambda."""

from __future__ import annotations

import boto3
import pytest
from _helpers import make_appsync_event


def _preload(monkeypatch, table_name: str, load_lambda):
    monkeypatch.setenv("INSTALLED_FEATURES_TABLE", table_name)
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    return load_lambda("register_feature")


VALID_INPUT = {
    "featureId": "docs-by-status",
    "displayName": "Sample: Document Status (feature add-on)",
    "installedVersion": "1.0.4",
    "stackName": "idp-feature-docs-by-status",
    "stackId": "arn:aws:cloudformation:us-east-1:111:stack/idp-feature-docs-by-status/abc",
    "stackRegion": "us-east-1",
    "uiBundlePath": "features/docs-by-status/v1.0.4/",
    "featureApiEndpoint": "https://abc.execute-api.us-east-1.amazonaws.com",
    "installedBy": "admin@example.com",
    "productCode": "prod-docs-by-status",
    "marketplaceListingUrl": "https://aws.amazon.com/marketplace/pp/prodview-abc",
}


def test_register_feature_happy_path(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)

    event = make_appsync_event("registerFeature", {"input": VALID_INPUT})
    result = mod.handler(event, None)

    assert result["featureId"] == "docs-by-status"
    assert result["installedVersion"] == "1.0.4"
    assert result["updateAvailable"] is False
    assert result["installedAt"]

    # Row persisted
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    row = ddb.Table(installed_features_table).get_item(
        Key={"featureId": "docs-by-status"}
    )["Item"]
    assert row["displayName"] == "Sample: Document Status (feature add-on)"
    assert row["featureApiEndpoint"] == VALID_INPUT["featureApiEndpoint"]
    # Marketplace identity is persisted so subscribe/check can read it.
    assert row["productCode"] == "prod-docs-by-status"
    assert row["marketplaceListingUrl"] == VALID_INPUT["marketplaceListingUrl"]


def test_register_feature_omits_absent_marketplace_fields(
    monkeypatch, installed_features_table, load_lambda
):
    """A feature with no marketplace identity (empty tokens omitted by the
    ui-deployer) persists no productCode / marketplaceListingUrl attributes."""
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    minimal = {
        k: v
        for k, v in VALID_INPUT.items()
        if k not in ("productCode", "marketplaceListingUrl")
    }
    mod.handler(make_appsync_event("registerFeature", {"input": minimal}), None)
    row = (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(installed_features_table)
        .get_item(Key={"featureId": "docs-by-status"})["Item"]
    )
    assert "productCode" not in row
    assert "marketplaceListingUrl" not in row


def test_register_feature_is_idempotent_overwrite(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)

    mod.handler(make_appsync_event("registerFeature", {"input": VALID_INPUT}), None)
    updated = {
        **VALID_INPUT,
        "installedVersion": "1.0.5",
        "displayName": "Docs By Status (renamed)",
    }
    mod.handler(make_appsync_event("registerFeature", {"input": updated}), None)

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    row = ddb.Table(installed_features_table).get_item(
        Key={"featureId": "docs-by-status"}
    )["Item"]
    assert row["installedVersion"] == "1.0.5"
    assert row["displayName"] == "Docs By Status (renamed)"


def test_register_feature_rejects_missing_required_fields(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    bad = {k: v for k, v in VALID_INPUT.items() if k != "stackId"}

    with pytest.raises(ValueError, match="missing required fields"):
        mod.handler(make_appsync_event("registerFeature", {"input": bad}), None)


def test_register_feature_rejects_invalid_featureId(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)

    for bad_id in ["Docs_By_Status", "docs.by.status", "Docs-By-Status", "x" * 64]:
        bad = {**VALID_INPUT, "featureId": bad_id}
        with pytest.raises(ValueError, match="Invalid featureId"):
            mod.handler(make_appsync_event("registerFeature", {"input": bad}), None)


def test_unregister_feature_removes_row(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    mod.handler(make_appsync_event("registerFeature", {"input": VALID_INPUT}), None)

    result = mod.handler(
        make_appsync_event("unregisterFeature", {"featureId": "docs-by-status"}), None
    )
    assert result is True

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    assert "Item" not in ddb.Table(installed_features_table).get_item(
        Key={"featureId": "docs-by-status"}
    )


def test_unregister_feature_is_idempotent_when_missing(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)

    # Deleting a non-existent featureId should still succeed (retry-safety).
    result = mod.handler(
        make_appsync_event("unregisterFeature", {"featureId": "nonexistent"}), None
    )
    assert result is True


def test_unknown_field_raises(monkeypatch, installed_features_table, load_lambda):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)

    with pytest.raises(ValueError, match="Unknown field"):
        mod.handler(make_appsync_event("frobnicate", {}), None)


# ---------------------------------------------------------------------------
# licenseMode — what the EXTENSION declares it enforces against.
#
# This is what makes the host's catalog entry verifiable rather than aspirational:
# checkFeatureEntitlement prefers this value, so the host checks the authority the
# extension actually honours, and can report a mismatch when its own catalog
# disagrees. Without propagation there is no way to detect that recurring.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["none", "simulated", "marketplace-live"])
def test_license_mode_is_persisted(
    monkeypatch, installed_features_table, load_lambda, mode
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    payload = dict(VALID_INPUT, licenseMode=mode)
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)

    row = (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(installed_features_table)
        .get_item(Key={"featureId": "docs-by-status"})["Item"]
    )
    assert row["licenseMode"] == mode


def test_unrecognised_license_mode_is_dropped_not_persisted(
    monkeypatch, installed_features_table, load_lambda
):
    """A typo must not silently pick an authority.

    The install row is the HIGHEST-priority input to the host's authority
    resolution, so persisting garbage would win over both the catalog and the
    stack default. Dropping it falls back to the catalog, which is the safe
    direction.
    """
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    payload = dict(VALID_INPUT, licenseMode="marketplace_live")  # underscore typo
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)

    row = (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(installed_features_table)
        .get_item(Key={"featureId": "docs-by-status"})["Item"]
    )
    assert "licenseMode" not in row


def test_absent_license_mode_persists_nothing(
    monkeypatch, installed_features_table, load_lambda
):
    """An extension published before the field existed installs unchanged.

    Absent (not "none") so the host can tell "this extension said nothing" from
    "this extension said check nothing" and fall through to the catalog.
    """
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    mod.handler(make_appsync_event("registerFeature", {"input": VALID_INPUT}), None)

    row = (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(installed_features_table)
        .get_item(Key={"featureId": "docs-by-status"})["Item"]
    )
    assert "licenseMode" not in row


# ---------------------------------------------------------------------------
# workflowServicePrincipals — an extension's Workflow API service-role registration
# (docs/workflows-api.md, "Who the caller is"). Every failure rejects the whole
# registration; nothing is dropped silently.
# ---------------------------------------------------------------------------

ACCOUNT = "111122223333"
DESIGNER_ROLE = f"arn:aws:iam::{ACCOUNT}:role/feature/docs-designer"
STARTER_ROLE = f"arn:aws:iam::{ACCOUNT}:role/docs-starter"


class _Context:
    invoked_function_arn = (
        f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:host-RegisterFeatureFunction"
    )


class _FakeCloudFormation:
    """ListStackResources over a fixed stack, two summaries per page."""

    def __init__(self, resources, fail=False):
        self.resources = resources
        self.fail = fail
        self.calls = []

    def list_stack_resources(self, StackName, NextToken=None):  # noqa: N803
        from botocore.exceptions import ClientError

        self.calls.append((StackName, NextToken))
        if self.fail:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "no"}},
                "ListStackResources",
            )
        start = int(NextToken or 0)
        page = {"StackResourceSummaries": self.resources[start : start + 2]}
        if start + 2 < len(self.resources):
            page["NextToken"] = str(start + 2)
        return page


def _stack(*role_names, extra=()):
    resources = [
        {"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": "fn"},
        *(
            {"ResourceType": "AWS::IAM::Role", "PhysicalResourceId": name}
            for name in role_names
        ),
        *extra,
    ]
    return _FakeCloudFormation(resources)


def _load_with_catalog(monkeypatch, table, load_lambda, catalog_roles="absent"):
    """Load the lambda with a ConfigurationBucket holding a catalog entry for the
    feature: with `catalog_roles` as its workflowServiceRoles, without the list
    ("no-list"), with no entry for the feature ("no-entry") or with no catalog."""
    import json

    bucket = "test-configuration-bucket"
    if catalog_roles != "absent":
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=bucket)
        entry = {"featureId": "docs-by-status", "displayName": "Docs"}
        if isinstance(catalog_roles, list):
            entry["workflowServiceRoles"] = catalog_roles
        features = [] if catalog_roles == "no-entry" else [entry]
        s3.put_object(
            Bucket=bucket,
            Key="config_library/catalog.json",
            Body=json.dumps({"schemaVersion": "1.1", "features": features}),
        )
    monkeypatch.setenv("CONFIGURATION_BUCKET", bucket)
    return _preload(monkeypatch, table, load_lambda)


def _register(mod, principals, context=_Context()):
    payload = dict(VALID_INPUT, workflowServicePrincipals=principals)
    return mod.handler(
        make_appsync_event("registerFeature", {"input": payload}), context
    )


def _row(table):
    return (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(table)
        .get_item(Key={"featureId": "docs-by-status"})
        .get("Item")
    )


def test_a_catalog_declared_registration_is_stored_approved(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer", "case-starter"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer", "docs-starter"))
    out = _register(mod, {DESIGNER_ROLE: ["designer"], STARTER_ROLE: ["case-starter"]})
    assert out["workflowServiceRolesStatus"] == "approved"
    row = _row(installed_features_table)
    assert row["workflowServicePrincipals"] == {
        DESIGNER_ROLE: ["designer"],
        STARTER_ROLE: ["case-starter"],
    }
    assert row["workflowServiceRolesStatus"] == "approved"
    assert row["workflowServiceRolesApprovedBy"] == {
        "kind": "catalog",
        "id": "docs-by-status",
    }
    assert row["workflowServiceRolesApprovedAt"]
    # The stack checked was the registering one, read past its first page.
    assert {name for name, _ in mod._cloudformation.calls} == {VALID_INPUT["stackId"]}
    assert len(mod._cloudformation.calls) == 2


@pytest.mark.parametrize("catalog", ["absent", "no-entry", "no-list"])
def test_without_a_declared_list_the_registration_is_pending(
    monkeypatch, installed_features_table, load_lambda, catalog
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, catalog
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer"))
    _register(mod, {DESIGNER_ROLE: ["designer"]})
    row = _row(installed_features_table)
    assert row["workflowServiceRolesStatus"] == "pending"
    assert "workflowServiceRolesApprovedBy" not in row


def test_a_role_beyond_the_declared_set_rejects_the_registration(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer"))
    with pytest.raises(ValueError, match="does not declare: case-starter"):
        _register(mod, {DESIGNER_ROLE: ["designer", "case-starter"]})
    assert _row(installed_features_table) is None


@pytest.mark.parametrize(
    ("principals", "reason"),
    [
        ({}, "non-empty map"),
        ([DESIGNER_ROLE], "non-empty map"),
        ({f"arn:aws:iam::{ACCOUNT}:role/*": ["designer"]}, "not a plain IAM role"),
        ({f"arn:aws:iam::{ACCOUNT}:role/docs-*": ["designer"]}, "not a plain IAM role"),
        (
            {f"arn:aws:sts::{ACCOUNT}:assumed-role/docs-designer/s": ["designer"]},
            "not a plain IAM role",
        ),
        ({f"arn:aws:iam::{ACCOUNT}:user/alice": ["designer"]}, "not a plain IAM role"),
        (
            {"arn:aws:iam::999999999999:role/docs-designer": ["designer"]},
            "not in this account",
        ),
        ({DESIGNER_ROLE: []}, "non-empty list"),
        ({DESIGNER_ROLE: ["designer", "designer"]}, "non-empty list"),
        ({DESIGNER_ROLE: ["approver"]}, "non-empty list"),
        ({DESIGNER_ROLE: "designer"}, "non-empty list"),
    ],
)
def test_an_invalid_map_rejects_the_whole_registration(
    monkeypatch, installed_features_table, load_lambda, principals, reason
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer"))
    with pytest.raises(ValueError, match=reason):
        _register(mod, principals)
    assert _row(installed_features_table) is None


def test_a_role_that_is_not_a_resource_of_the_stack_is_rejected(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    # A role of that NAME exists only as some other resource type.
    monkeypatch.setattr(
        mod,
        "_cloudformation",
        _stack(
            "other-role",
            extra=[
                {
                    "ResourceType": "AWS::IAM::InstanceProfile",
                    "PhysicalResourceId": "docs-designer",
                }
            ],
        ),
    )
    with pytest.raises(ValueError, match="not AWS::IAM::Role resources"):
        _register(mod, {DESIGNER_ROLE: ["designer"]})
    assert _row(installed_features_table) is None


def test_an_unlistable_stack_rejects_the_registration(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _FakeCloudFormation([], fail=True))
    with pytest.raises(ValueError, match="cannot list the resources"):
        _register(mod, {DESIGNER_ROLE: ["designer"]})


def test_an_unknown_own_account_rejects_the_registration(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer"))
    with pytest.raises(ValueError, match="own account"):
        _register(mod, {DESIGNER_ROLE: ["designer"]}, context=None)


def _approve_row(table):
    boto3.resource("dynamodb", region_name="us-east-1").Table(table).update_item(
        Key={"featureId": "docs-by-status"},
        UpdateExpression=(
            "SET workflowServiceRolesStatus = :a, workflowServiceRolesApprovedBy = :b, "
            "workflowServiceRolesApprovedAt = :t"
        ),
        ExpressionAttributeValues={
            ":a": "approved",
            ":b": {"kind": "user", "id": "sub-admin"},
            ":t": "2026-12-05T00:00:00Z",
        },
    )


def test_an_identical_or_narrower_re_registration_keeps_its_approval(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(monkeypatch, installed_features_table, load_lambda)
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer", "docs-starter"))
    both = {DESIGNER_ROLE: ["designer", "policy-librarian"]}
    _register(mod, both)
    _approve_row(installed_features_table)
    _register(mod, both)
    row = _row(installed_features_table)
    assert row["workflowServiceRolesStatus"] == "approved"
    assert row["workflowServiceRolesApprovedBy"] == {"kind": "user", "id": "sub-admin"}
    _register(mod, {DESIGNER_ROLE: ["designer"]})
    assert _row(installed_features_table)["workflowServiceRolesStatus"] == "approved"


@pytest.mark.parametrize(
    "wider",
    [
        {DESIGNER_ROLE: ["designer", "case-starter"]},
        {DESIGNER_ROLE: ["designer"], STARTER_ROLE: ["case-starter"]},
    ],
)
def test_a_re_registration_that_adds_a_role_or_principal_goes_back_to_pending(
    monkeypatch, installed_features_table, load_lambda, wider
):
    mod = _load_with_catalog(monkeypatch, installed_features_table, load_lambda)
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer", "docs-starter"))
    _register(mod, {DESIGNER_ROLE: ["designer"]})
    _approve_row(installed_features_table)
    _register(mod, wider)
    row = _row(installed_features_table)
    assert row["workflowServiceRolesStatus"] == "pending"
    assert "workflowServiceRolesApprovedBy" not in row


def test_a_registration_without_principals_stores_none_and_calls_nothing(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(monkeypatch, installed_features_table, load_lambda)
    fake = _stack()
    monkeypatch.setattr(mod, "_cloudformation", fake)
    mod.handler(make_appsync_event("registerFeature", {"input": VALID_INPUT}), None)
    row = _row(installed_features_table)
    assert "workflowServicePrincipals" not in row
    assert "workflowServiceRolesStatus" not in row
    assert fake.calls == []


def test_unregister_removes_the_service_role_registration(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack("docs-designer"))
    _register(mod, {DESIGNER_ROLE: ["designer"]})
    assert _row(installed_features_table)["workflowServiceRolesStatus"] == "approved"
    mod.handler(
        make_appsync_event("unregisterFeature", {"featureId": "docs-by-status"}), None
    )
    assert _row(installed_features_table) is None


# --------------------------------------------------------------------------- #
# A Terraform install has no stack: the bridge sends .../stack/<name>/terraform.
# On a Terraform host the deployment must be <MainStackName>-feature-<featureId>
# and each role must have the name its own module generates.
# --------------------------------------------------------------------------- #

HOST = "host"
TF_NAME = f"{HOST}-feature-docs-by-status"
TF_STACK_ID = f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/{TF_NAME}/terraform"
# Names Terraform itself evaluated from the translator's expressions
# (aws_mappers.default_name and IamRoleMapper._retained_name) in us-east-1:
#   "${substr("<pair>", 0, 55)}-${substr(md5("<pair>-us-east-1"), 0, 8)}"
# for <pair> = host-feature-docs-by-status-DesignerRole, a full logical id, with a
# template Path; one cut short at 55 characters; and a retained role, cut at 44
# and followed by its creation time.
TF_DESIGNER = f"arn:aws:iam::{ACCOUNT}:role/{TF_NAME}-DesignerRole-6c9e5cdc"
TF_STARTER = f"arn:aws:iam::{ACCOUNT}:role/workflows/{TF_NAME}-StarterRole-56095db4"
TF_LONG = f"arn:aws:iam::{ACCOUNT}:role/{TF_NAME}-CaseStarterFunctionExecutio-da496fe1"
TF_RETAINED = (
    f"arn:aws:iam::{ACCOUNT}:role/{TF_NAME}-CaseStarterFunct-da496fe1-1766440000"
)


def _load_on_host(monkeypatch, table, load_lambda, tool, catalog_roles):
    monkeypatch.setenv("HOST_DEPLOYMENT_TOOL", tool)
    monkeypatch.setenv("MAIN_STACK_NAME", HOST)
    mod = _load_with_catalog(monkeypatch, table, load_lambda, catalog_roles)
    assert mod._HOST_DEPLOYMENT_TOOL == tool
    # Nothing may ask CloudFormation about a stack id that names no stack.
    fake = _stack()
    monkeypatch.setattr(mod, "_cloudformation", fake)
    return mod, fake


def _register_tf(mod, principals, **overrides):
    payload = {
        **VALID_INPUT,
        "stackName": TF_NAME,
        "stackId": TF_STACK_ID,
        "workflowServicePrincipals": principals,
        **overrides,
    }
    return mod.handler(
        make_appsync_event("registerFeature", {"input": payload}), _Context()
    )


def test_a_terraform_install_on_a_terraform_host_registers_its_own_roles(
    monkeypatch, installed_features_table, load_lambda
):
    mod, fake = _load_on_host(
        monkeypatch,
        installed_features_table,
        load_lambda,
        "terraform",
        ["designer", "case-starter"],
    )
    principals = {
        TF_DESIGNER: ["designer"],
        TF_STARTER: ["case-starter"],
        TF_LONG: ["case-starter"],
        TF_RETAINED: ["designer"],
    }
    out = _register_tf(mod, principals)
    assert out["workflowServiceRolesStatus"] == "approved"
    row = _row(installed_features_table)
    assert row["workflowServicePrincipals"] == principals
    assert row["stackId"] == TF_STACK_ID
    assert row["workflowServiceRolesApprovedBy"] == {
        "kind": "catalog",
        "id": "docs-by-status",
    }
    assert fake.calls == []


def test_a_terraform_install_without_a_declared_list_is_pending(
    monkeypatch, installed_features_table, load_lambda
):
    mod, _ = _load_on_host(
        monkeypatch, installed_features_table, load_lambda, "terraform", "no-list"
    )
    _register_tf(mod, {TF_DESIGNER: ["designer"]})
    assert _row(installed_features_table)["workflowServiceRolesStatus"] == "pending"


def _role(name):
    return f"arn:aws:iam::{ACCOUNT}:role/{name}"


@pytest.mark.parametrize(
    "role",
    [
        # A role of another workload: any name not under the deployment's.
        _role("Admin"),
        _role(TF_NAME),
        _role(f"{TF_NAME}-"),
        # The host's own roles.
        _role(f"{HOST}-RegisterFeatureFunctionRole-0a1b2c3d"),
        # The deployment's name only in the path.
        _role(f"{TF_NAME}-x/Admin"),
        # A RoleName under the deployment's name, but not a generated one.
        _role(f"{TF_NAME}-designer"),
        _role(f"{TF_NAME}-prod-admin-0a1b2c3d"),
        # The generated shape with a hash that is not this deployment's, or not
        # this Region's.
        _role(f"{TF_NAME}-DesignerRole-0a1b2c3d"),
        _role(f"{TF_NAME}-DesignerRole-6c9e5cdd"),
        # A role of a nested module of the deployment, as a nested stack's role
        # is not found by the stack check.
        _role(f"{TF_NAME}-NESTEDSTACK-DesignerRole-6c9e5cdc"),
        # Another deployment whose name starts with the registering one's: the
        # extension docs-by-status-x, and the extension docs-by.
        _role(f"{TF_NAME}-x-DesignerRole-0a1b2c3d"),
        _role(f"{HOST}-feature-docs-by-status-DesignerRole-6c9e5cdc-x"),
        # The same two, in a name cut at 55 characters, whose hash cannot be
        # checked: the text after the deployment's name still holds a hyphen.
        _role(
            f"{(TF_NAME + '-x-DesignerRoleForTheCaseStarterFunction')[:55]}-0a1b2c3d"
        ),
        _role(f"{(TF_NAME + '-NESTED-DesignerRoleForTheCaseStarter')[:55]}-0a1b2c3d"),
        # The same extension on another host.
        _role("other-feature-docs-by-status-DesignerRole-6c9e5cdc"),
        # The registering deployment's name in the wrong partition.
        f"arn:aws-us-gov:iam::{ACCOUNT}:role/{TF_NAME}-DesignerRole-6c9e5cdc",
    ],
)
def test_a_role_that_is_not_the_terraform_deployment_s_is_rejected(
    monkeypatch, installed_features_table, load_lambda, role
):
    mod, fake = _load_on_host(
        monkeypatch, installed_features_table, load_lambda, "terraform", ["designer"]
    )
    with pytest.raises(ValueError, match="not roles of the registering Terraform"):
        _register_tf(mod, {TF_DESIGNER: ["designer"], role: ["designer"]})
    assert _row(installed_features_table) is None
    assert fake.calls == []


@pytest.mark.parametrize(
    "name",
    [
        # Longer than any name the translator generates: a <head> over 55 (44)
        # characters, which an IAM role name (64) cannot reach, checked directly.
        f"{TF_NAME}-{'A' * 28}-0a1b2c3d",
        f"{TF_NAME}-{'A' * 17}-0a1b2c3d-1766440000",
    ],
)
def test_a_name_longer_than_the_generated_form_is_not_generated(
    monkeypatch, installed_features_table, load_lambda, name
):
    mod, _ = _load_on_host(
        monkeypatch, installed_features_table, load_lambda, "terraform", ["designer"]
    )
    assert not mod._is_generated_role_name(name, TF_NAME, "us-east-1")
    # The same shape at the generated length is accepted on its shape.
    assert mod._is_generated_role_name(
        f"{TF_NAME}-{'A' * 27}-0a1b2c3d", TF_NAME, "us-east-1"
    )


def test_the_rejection_names_the_role_and_the_remedy(
    monkeypatch, installed_features_table, load_lambda
):
    mod, _ = _load_on_host(
        monkeypatch, installed_features_table, load_lambda, "terraform", ["designer"]
    )
    other = _role("designer-backend")
    with pytest.raises(ValueError) as exc:
        _register_tf(mod, {other: ["designer"]})
    message = str(exc.value)
    assert other in message
    assert f"'{TF_NAME}-<LogicalId>-<hash>'" in message
    assert "Leave RoleName unset" in message
    assert "not a nested one" in message


@pytest.mark.parametrize(
    ("stack_id", "reason"),
    [
        # Another account, Region or partition than the host function's.
        (
            f"arn:aws:cloudformation:us-east-1:999999999999:stack/{TF_NAME}/terraform",
            "not in this function's partition, Region and account",
        ),
        (
            f"arn:aws:cloudformation:us-west-2:{ACCOUNT}:stack/{TF_NAME}/terraform",
            "not in this function's partition, Region and account",
        ),
        (
            f"arn:aws-us-gov:cloudformation:us-east-1:{ACCOUNT}:stack/{TF_NAME}/terraform",
            "not in this function's partition, Region and account",
        ),
        # Not the bridge's shape.
        (f"{TF_NAME}/terraform", "not the one the Terraform"),
        (
            f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/a/b/terraform",
            "not the one the Terraform",
        ),
        (
            f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack//terraform",
            "not the one the Terraform",
        ),
        # A deployment other than the one an install of this extension on this
        # host takes: a name of the installer's choosing, or another host's.
        (
            f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/{HOST}/terraform",
            "is not named 'host-feature-docs-by-status'",
        ),
        (
            f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/my-docs/terraform",
            "without --stack-name",
        ),
        (
            f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/"
            "other-feature-docs-by-status/terraform",
            "is not named",
        ),
    ],
)
def test_a_terraform_stack_id_that_is_not_this_install_s_is_rejected(
    monkeypatch, installed_features_table, load_lambda, stack_id, reason
):
    mod, fake = _load_on_host(
        monkeypatch, installed_features_table, load_lambda, "terraform", ["designer"]
    )
    with pytest.raises(ValueError, match=reason):
        _register_tf(mod, {TF_DESIGNER: ["designer"]}, stackId=stack_id)
    assert _row(installed_features_table) is None
    assert fake.calls == []


def test_a_terraform_host_that_does_not_know_its_name_rejects(
    monkeypatch, installed_features_table, load_lambda
):
    monkeypatch.setenv("HOST_DEPLOYMENT_TOOL", "terraform")
    monkeypatch.delenv("MAIN_STACK_NAME", raising=False)
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    with pytest.raises(ValueError, match="is not named"):
        _register_tf(mod, {TF_DESIGNER: ["designer"]})
    assert _row(installed_features_table) is None


@pytest.mark.parametrize("tool", ["cloudformation", None])
def test_a_cloudformation_host_rejects_a_terraform_install_s_principals(
    monkeypatch, installed_features_table, load_lambda, tool
):
    """A CloudFormation host holds every registration to the stack check, so a
    `/terraform` stack id is no way around it; the message names the remedy."""
    if tool is None:
        monkeypatch.delenv("HOST_DEPLOYMENT_TOOL", raising=False)
        mod = _load_with_catalog(
            monkeypatch, installed_features_table, load_lambda, ["designer"]
        )
        fake = _stack()
        monkeypatch.setattr(mod, "_cloudformation", fake)
    else:
        mod, fake = _load_on_host(
            monkeypatch, installed_features_table, load_lambda, tool, ["designer"]
        )
    with pytest.raises(ValueError) as exc:
        _register_tf(mod, {TF_DESIGNER: ["designer"]})
    assert "deployed with CloudFormation" in str(exc.value)
    assert "Install the extension with CloudFormation" in str(exc.value)
    assert _row(installed_features_table) is None
    assert fake.calls == []


@pytest.mark.parametrize("tool", ["cloudformation", "terraform"])
def test_a_terraform_install_without_principals_needs_no_check_on_either_host(
    monkeypatch, installed_features_table, load_lambda, tool
):
    mod, fake = _load_on_host(
        monkeypatch, installed_features_table, load_lambda, tool, ["designer"]
    )
    payload = dict(VALID_INPUT, stackName=TF_NAME, stackId=TF_STACK_ID)
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)
    assert _row(installed_features_table)["stackId"] == TF_STACK_ID
    assert fake.calls == []


@pytest.mark.parametrize(
    "stack_id",
    [
        VALID_INPUT["stackId"],
        # A CloudFormation stack whose name holds "terraform" is still a stack.
        f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/terraform-docs/abc",
        f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/docs/terraform-1",
    ],
)
@pytest.mark.parametrize(
    ("roles", "accepted"),
    [(("docs-designer",), True), (("other-role",), False)],
)
def test_a_cloudformation_install_on_a_terraform_host_keeps_the_stack_check(
    monkeypatch, installed_features_table, load_lambda, roles, accepted, stack_id
):
    """The stack check is unchanged for a CloudFormation stack id, whatever the
    host: a role is accepted only as an AWS::IAM::Role of the registering stack,
    and a generated-looking name does not stand in for that."""
    monkeypatch.setenv("HOST_DEPLOYMENT_TOOL", "terraform")
    monkeypatch.setenv("MAIN_STACK_NAME", HOST)
    mod = _load_with_catalog(
        monkeypatch, installed_features_table, load_lambda, ["designer"]
    )
    monkeypatch.setattr(mod, "_cloudformation", _stack(*roles))
    payload = {**VALID_INPUT, "stackId": stack_id}
    if accepted:
        payload["workflowServicePrincipals"] = {DESIGNER_ROLE: ["designer"]}
        mod.handler(
            make_appsync_event("registerFeature", {"input": payload}), _Context()
        )
        assert _row(installed_features_table)["workflowServiceRolesStatus"] == (
            "approved"
        )
    else:
        payload["workflowServicePrincipals"] = {TF_DESIGNER: ["designer"]}
        with pytest.raises(ValueError, match="not AWS::IAM::Role resources"):
            mod.handler(
                make_appsync_event("registerFeature", {"input": payload}), _Context()
            )
        assert _row(installed_features_table) is None
    assert {name for name, _ in mod._cloudformation.calls} == {stack_id}


# --------------------------------------------------------------------------- #
# hostValues and artifact: what an installer needs after a host update
# --------------------------------------------------------------------------- #

_ARTIFACT = {
    "bucket": "idp-artifacts-us-east-1",
    "prefix": "idp/0.7.0/extensions/docs-by-status",
    "version": "0.2.6",
    "parameters": {
        "values": {"MainStackName": "IDP", "HostValueSource": "ssm"},
        "noEcho": ["ApiKey"],
    },
}


def test_the_host_values_and_artifact_are_recorded(
    monkeypatch, installed_features_table, load_lambda
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    payload = {
        **VALID_INPUT,
        "hostValues": ["WebUIBucketName", "UserPoolId", "WebUIBucketName"],
        "artifact": _ARTIFACT,
    }
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)
    row = _row(installed_features_table)
    assert row["hostValues"] == ["UserPoolId", "WebUIBucketName"]
    assert row["artifact"] == {
        "bucket": "idp-artifacts-us-east-1",
        "prefix": "idp/0.7.0/extensions/docs-by-status",
        "version": "0.2.6",
        "templateKey": "idp/0.7.0/extensions/docs-by-status/template.yaml",
        "parameters": {
            "values": {"MainStackName": "IDP", "HostValueSource": "ssm"},
            "noEcho": ["ApiKey"],
        },
    }


def test_a_registration_without_them_records_neither(
    monkeypatch, installed_features_table, load_lambda
):
    """An extension published before 0.7.0 sends neither, and the row then holds
    neither: absent means "did not say", which a later check must not read as
    "reads nothing"."""
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    mod.handler(make_appsync_event("registerFeature", {"input": VALID_INPUT}), None)
    row = _row(installed_features_table)
    assert "hostValues" not in row and "artifact" not in row


@pytest.mark.parametrize(
    "field, value, fragment",
    [
        ("hostValues", "WebUIBucketName", "must be a list"),
        ("hostValues", ["Web UI"], "not host value names"),
        ("hostValues", ["x"] * 65, "at most 64"),
        ("artifact", "s3://b/k", "must be a map"),
        ("artifact", {**_ARTIFACT, "bucket": ""}, "artifact.bucket"),
        ("artifact", {**_ARTIFACT, "version": "1 2"}, "artifact.version"),
        ("artifact", {**_ARTIFACT, "deployer": "sam"}, "artifact.deployer"),
        (
            "artifact",
            {**_ARTIFACT, "parameters": {"values": {"K": 1}}},
            "parameters.values",
        ),
        (
            "artifact",
            {**_ARTIFACT, "parameters": {"values": {"K": "****"}}},
            "masked values",
        ),
        (
            "artifact",
            {**_ARTIFACT, "parameters": {"values": {"K": "v" * 4097}}},
            "longer than 4096",
        ),
        (
            "artifact",
            {
                **_ARTIFACT,
                "parameters": {"values": {f"K{i}": "v" * 4000 for i in range(20)}},
            },
            "at most 65536",
        ),
        (
            "artifact",
            {**_ARTIFACT, "parameters": {"values": {}, "noEcho": "K"}},
            "parameters.noEcho",
        ),
        (
            "artifact",
            {**_ARTIFACT, "parameters": {"values": {}, "omitted": "K"}},
            "parameters.omitted",
        ),
        (
            "artifact",
            {**_ARTIFACT, "parameters": {"values": {"K": "v"}, "omitted": ["K"]}},
            "as omitted and records a value",
        ),
    ],
)
def test_a_malformed_record_rejects_the_registration(
    monkeypatch, installed_features_table, load_lambda, field, value, fragment
):
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    payload = {**VALID_INPUT, field: value}
    with pytest.raises(ValueError, match=fragment):
        mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)
    assert _row(installed_features_table) is None


def test_the_values_an_extension_omitted_are_recorded_by_key(
    monkeypatch, installed_features_table, load_lambda
):
    """A value left out to keep the record within the bound is named, so a consumer
    applying the stack again from the row can tell it has no value for it."""
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    parameters = {"values": {"MainStackName": "IDP"}, "noEcho": [], "omitted": ["Big"]}
    payload = {**VALID_INPUT, "artifact": {**_ARTIFACT, "parameters": parameters}}
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)
    assert _row(installed_features_table)["artifact"]["parameters"] == parameters


def test_the_librarys_bounded_record_is_always_accepted(
    monkeypatch, installed_features_table, load_lambda
):
    """The extension side bounds what it sends (idp_common.cfn.registration), so a
    stack with as many long parameters as CloudFormation allows still registers."""
    from idp_common.cfn import registration

    class Cfn:
        def describe_stacks(self, StackName):  # noqa: N803 - boto3's keyword
            return {
                "Stacks": [
                    {
                        "Parameters": [
                            {"ParameterKey": f"P{i}", "ParameterValue": "v" * 4096}
                            for i in range(200)
                        ]
                    }
                ]
            }

    record = registration.stack_parameters(
        "arn:aws:cloudformation:us-east-1:123456789012:stack/s/1", Cfn()
    )
    assert record is not None and record["omitted"]
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    payload = {**VALID_INPUT, "artifact": {**_ARTIFACT, "parameters": record}}
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)
    stored = _row(installed_features_table)["artifact"]["parameters"]
    assert set(stored["values"]) | set(stored["omitted"]) == {
        f"P{i}" for i in range(200)
    }
    assert not set(stored["values"]) & set(stored["omitted"])


def test_a_terraform_install_records_its_deployer(
    monkeypatch, installed_features_table, load_lambda
):
    """An extension installed with Terraform says so and sends no parameters,
    which are in its Terraform root configuration rather than in a stack."""
    mod = _preload(monkeypatch, installed_features_table, load_lambda)
    artifact = {k: v for k, v in _ARTIFACT.items() if k != "parameters"}
    payload = {**VALID_INPUT, "artifact": {**artifact, "deployer": "terraform"}}
    mod.handler(make_appsync_event("registerFeature", {"input": payload}), None)
    row = _row(installed_features_table)
    assert row["artifact"]["deployer"] == "terraform"
    assert "parameters" not in row["artifact"]
