# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``CustomerManagedKmsKeyArn``: a supplied key for a new deployment (#2016).

When the parameter is empty (its default) the main template must deploy exactly
what it deployed before the parameter existed, so an existing stack updated
without it replaces and re-encrypts nothing. When it is set, the stack creates no
key and every reference to the deployment's key is the supplied ARN.

Both halves are asserted structurally over ``template.yaml``:

- every reference to ``CustomerManagedEncryptionKey`` is the one
  ``Fn::If [UseSuppliedKmsKey, !GetAtt CustomerManagedKmsKeyCheckG2.KeyArn, <the old
  reference>]`` form (``scripts/tests/deployment_key.py``), so the empty case
  resolves to the reference the template always had, and a supplied key is only
  used once the check has accepted it;
- collapsing every such ``Fn::If`` to its default branch and removing the check
  (``CustomerManagedKmsKeyCheckG2``, a mode of the image bootstrap function, whose
  role's one ``UseSuppliedKmsKey`` statement collapses away) leaves a template
  that names neither the parameter, its conditions nor the check anywhere — which
  is the statement "the default render is the template without the feature";
- collapsing to the supplied branch leaves nothing naming the stack's key or alias.

These are properties of the source template, not a comparison with an earlier
revision of it; the comparison with the base the feature was written against was
measured once and is recorded in the pull request.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import deployment_key as dk
import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECK = "CustomerManagedKmsKeyCheckG2"
# The check is a mode of the image bootstrap function: ImageRepository is encrypted
# with the key it answers for, so it cannot be an image of its own.
CHECK_FUNCTION = "ImageBootstrapFunction"
CHECK_ROLE = "ImageBootstrapRole"
CHECK_LOG_GROUP = "ImageBootstrapLogGroup"
ALIAS = "CustomerManagedEncryptionKeyAlias"
# Exists only with a supplied key (#2626), served by an image function of its own
# that runs after the distribution, long after the key exists.
GRANT_CHECK = "CustomerManagedKmsKeyCloudFrontGrantCheck"
GRANT_CHECK_FUNCTION = "CustomerManagedKmsKeyGrantCheckFunction"
GRANT_CHECK_LOG_GROUP = "CustomerManagedKmsKeyGrantCheckFunctionLogGroup"
GRANT_CHECK_TRIO = {GRANT_CHECK, GRANT_CHECK_FUNCTION, GRANT_CHECK_LOG_GROUP}
# The one UseSuppliedKmsKey choice that is not a key reference: it orders the
# UI deployment after the grant check, and is "" on the default branch.
GRANT_CHECK_ORDERING = "Resources/WebUIDeployment/Properties/KmsKeyCloudFrontGrantCheck"
# The upgrade neutraliser is ordered after every conditional resource with
# ``!If [<that resource's condition>, !Ref <resource>, !Ref AWS::NoValue]``, a list
# scripts/upgrade_neutraliser_targets.py generates. For the grant check's three
# resources the condition is UseSuppliedKmsKey, which decides whether the resource
# exists, not which key anything uses.
NEUTRALISER_ORDERING = "Resources/UpgradeNeutraliser/Properties/OrderAfter["


@pytest.fixture(scope="module")
def template() -> dict:
    from idp_sdk._core.cfn_yaml import load_cfn_template

    return load_cfn_template(str(REPO_ROOT / "template.yaml"))


def _names_key(node: Any) -> bool:
    return dk.is_key_arn(node) or dk.is_key_id(node)


def _ref_target(node: Any) -> Any:
    if not isinstance(node, dict) or len(node) != 1:
        return None
    ((key, value),) = node.items()
    return value if key in ("Ref", "!Ref", "Fn::Ref") else None


def _is_neutraliser_ordering(node: Any, path: str) -> bool:
    """One entry of the neutraliser's ordering list naming a grant-check resource:
    the supplied-key branch is a ``Ref`` to it, the other branch is no value."""
    if not path.startswith(NEUTRALISER_ORDERING):
        return False
    supplied, default = dk.branches(node)
    return (
        _ref_target(supplied) in GRANT_CHECK_TRIO
        and _ref_target(default) == "AWS::NoValue"
    )


def _walk(node: Any, path: str, out: list[tuple[str, Any]]) -> None:
    """Every node naming the stack key (Ref, GetAtt or Sub) outside a
    deployment-key ``Fn::If``, and every other ``UseSuppliedKmsKey`` choice
    outside the check's own policies, with its path; deployment-key forms are
    recorded as ``("ok", path)``."""
    if dk.is_deployment_key_arn(node) or dk.is_deployment_key_id(node):
        out.append(("ok", path))
        return
    if (
        dk.branches(node) is not None
        and not path.startswith(f"Resources/{CHECK_ROLE}/")
        and path != GRANT_CHECK_ORDERING
        and not _is_neutraliser_ordering(node, path)
    ):
        # Any other UseSuppliedKmsKey choice would change what the default
        # branch deploys, or what a supplied key replaces.
        out.append(("bare", path))
        return
    if _names_key(node):
        out.append(("bare", path))
        return
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("Fn::Sub", "!Sub"):
                text = v[0] if isinstance(v, list) else v
                if isinstance(text, str) and re.search(
                    r"\$\{" + dk.KEY + r"[.}]", text
                ):
                    out.append(("bare", f"{path}/{k}"))
            _walk(v, f"{path}/{k}", out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk(v, f"{path}[{i}]", out)


def _references(template: dict) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for section in ("Resources", "Outputs"):
        for lid, body in (template.get(section) or {}).items():
            if section == "Resources" and lid == ALIAS:
                # The alias is the one bare reference: it exists only with the key
                # (asserted below), so it may name the key directly.
                continue
            _walk(body, f"{section}/{lid}", out)
    return out


def _collapse(node: Any, branch: int) -> Any:
    """``branch`` 1 is the supplied-key branch, 2 the default."""
    b = dk.branches(node)
    if b is not None:
        return _collapse(b[branch - 1], branch)
    if isinstance(node, dict):
        return {k: _collapse(v, branch) for k, v in node.items()}
    if isinstance(node, list):
        return [_collapse(v, branch) for v in node]
    return node


def test_every_reference_to_the_stack_key_is_the_deployment_key_form(template):
    refs = _references(template)
    bare = [p for kind, p in refs if kind == "bare"]
    ok = [p for kind, p in refs if kind == "ok"]
    assert ok, "no deployment-key reference found; the walk reads nothing"
    assert not bare, (
        "these name CustomerManagedEncryptionKey directly, so with "
        "CustomerManagedKmsKeyArn set they would name a resource that is not "
        f"created. Write `!If [UseSuppliedKmsKey, !GetAtt "
        f"CustomerManagedKmsKeyCheckG2.KeyArn, <reference>]` instead: {bare}"
    )


# What each property's default branch names: the key's ARN (``!GetAtt .Arn``)
# or its id (``!Ref``). The default branch is what an existing stack deploys, so
# it must stay the form each property had before CustomerManagedKmsKeyArn
# existed; a flip from id to ARN would update every such resource on upgrade.
# IAM resources, log groups and the nested stacks' ``...Arn`` parameters need an
# ARN; the rest have always taken the id. A property not listed here fails, so a
# new kind of reference is decided once, here, rather than copied by accident.
DEFAULT_FORM_BY_PROPERTY = {
    ("AWS::Logs::LogGroup", "/KmsKeyId"): "arn",
    ("AWS::Serverless::Function", "/Policies[]/Statement[]/Resource"): "arn",
    ("AWS::Serverless::Function", "/Policies[]/Statement[]/Resource[]"): "arn",
    ("AWS::Serverless::Function", "/Environment/Variables/KMS_KEY_ID"): "arn",
    (
        "AWS::Serverless::Function",
        "/Environment/Variables/PAGE_TOKEN_KMS_KEY_ARN",
    ): "arn",
    # A statement present only under another condition.
    ("AWS::Serverless::Function", "/Policies[]/!If[]/Statement[]/Resource"): "arn",
    # New with section vector search (#2176), so no stack has an earlier form; the
    # S3 Vectors API accepts only a key ARN here.
    ("AWS::S3Vectors::VectorBucket", "/EncryptionConfiguration/KmsKeyArn"): "arn",
    (
        "AWS::Glue::SecurityConfiguration",
        "/EncryptionConfiguration/S3Encryptions[]/KmsKeyArn",
    ): "arn",
    ("AWS::IAM::Role", "/Policies[]/PolicyDocument/Statement[]/Resource"): "arn",
    ("AWS::IAM::Role", "/Policies[]/PolicyDocument/Statement[]/Resource[]"): "arn",
    ("AWS::IAM::Policy", "/PolicyDocument/Statement[]/Resource"): "arn",
    ("AWS::IAM::Policy", "/PolicyDocument/Statement[]/Resource[]"): "arn",
    ("AWS::IAM::ManagedPolicy", "/PolicyDocument/Statement[]/Resource"): "arn",
    ("AWS::IAM::ManagedPolicy", "/PolicyDocument/Statement[]/Resource[]"): "arn",
    (
        "AWS::CloudFormation::Stack",
        "/Parameters/CustomerManagedEncryptionKeyArn",
    ): "arn",
    (
        "AWS::CloudFormation::Stack",
        "/Parameters/pCustomerManagedEncryptionKeyArn",
    ): "arn",
    # The key of the bucket the stack creates, passed to the Feature Platform stack
    # with the existing bucket's key on the other branch (#3129). New, so no stack
    # has an earlier form; an ARN, because it is published as the host value
    # ReportingBucketKmsKeyArn that extensions name in a policy's Resource.
    (
        "AWS::CloudFormation::Stack",
        "/Parameters/ReportingBucketKmsKeyArn/!If[]",
    ): "arn",
    # ImageRepository is new with the prebuilt images, so no stack has an earlier
    # form; the ARN is what the unified stack's repository has always been given.
    ("AWS::ECR::Repository", "/EncryptionConfiguration/KmsKey"): "arn",
    # The key the UI deployer writes and re-encrypts the Web UI under, new with the
    # deployer: an ARN, because HeadObject reports SSEKMSKeyId as one and the
    # handler compares the two.
    ("Custom::IdpWebUIDeployment", "/KmsKeyArn"): "arn",
    ("AWS::SQS::Queue", "/KmsMasterKeyId"): "id",
    ("AWS::SNS::Topic", "/KmsMasterKeyId"): "id",
    ("AWS::DynamoDB::Table", "/SSESpecification/KMSMasterKeyId"): "id",
    ("AWS::SecretsManager::Secret", "/KmsKeyId"): "id",
    (
        "AWS::S3::Bucket",
        "/BucketEncryption/ServerSideEncryptionConfiguration[]"
        "/ServerSideEncryptionByDefault/KMSMasterKeyID",
    ): "id",
}


def _default_forms(template: dict) -> list[tuple[str, str, str, str]]:
    """``(logical id, type, property path, "arn" | "id")`` per reference."""
    out: list[tuple[str, str, str, str]] = []

    def walk(node: Any, lid: str, rtype: str, path: str) -> None:
        if dk.is_deployment_key_arn(node) or dk.is_deployment_key_id(node):
            form = "arn" if dk.is_deployment_key_arn(node) else "id"
            out.append((lid, rtype, re.sub(r"\[\d+\]", "[]", path), form))
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(v, lid, rtype, f"{path}/{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, lid, rtype, f"{path}[{i}]")

    for lid, body in (template.get("Resources") or {}).items():
        walk(body.get("Properties") or {}, lid, body.get("Type", ""), "")
    return out


def test_each_default_branch_keeps_the_form_its_property_always_had(template):
    forms = _default_forms(template)
    assert forms, "no deployment-key reference found; the walk reads nothing"
    wrong = [f for f in forms if DEFAULT_FORM_BY_PROPERTY.get((f[1], f[2])) != f[3]]
    assert not wrong, (
        "these default branches name the key in a form their property has not "
        "used (or a property this test has not decided); an existing stack would "
        f"see the change on upgrade: {wrong}"
    )


def test_the_documented_key_policy_grants_every_service_the_stacks_own_does(
    template,
):
    """docs/customer-managed-kms-key.md gives the policy a supplied key needs;
    a service principal the stack grants its own key and the page omits is a
    deployment that fails (the S3 Vectors index is the measured case)."""
    page = (REPO_ROOT / "docs" / "customer-managed-kms-key.md").read_text()
    doc = json.loads(re.search(r"```json\n(.*?)```", page, re.S).group(1))
    documented = {
        s["Principal"]["Service"].removesuffix(".amazonaws.com")
        for s in doc["Statement"]
        if "Service" in s.get("Principal", {})
    }
    granted: set[str] = set()

    def services(node: Any) -> None:
        if isinstance(node, dict):
            svc = node.get("Service")
            text = (
                svc.get("!Sub") or svc.get("Fn::Sub") if isinstance(svc, dict) else None
            )
            if isinstance(text, str):
                granted.add(text.removesuffix(".${AWS::URLSuffix}"))
            for v in node.values():
                services(v)
        elif isinstance(node, list):
            for v in node:
                services(v)

    services(template["Resources"][dk.KEY]["Properties"]["KeyPolicy"])
    assert granted, (
        "no service principal found in the key policy; the walk reads nothing"
    )
    assert documented == granted


def test_the_branches_are_complementary(template):
    assert dk.complementary(template) == []
    alias = template["Resources"][ALIAS]
    assert alias.get("Condition") == dk.CREATE_OWN
    assert alias["Properties"]["TargetKeyId"] in ({"!Ref": dk.KEY}, {"Ref": dk.KEY})


def test_the_default_branch_is_the_template_without_the_feature(template):
    """Collapse to the empty-parameter branch, remove the check, and nothing of
    the feature is left: the default render is the template without it."""
    t = copy.deepcopy(template)
    resources = _collapse(t["Resources"], 2)
    outputs = _collapse(t.get("Outputs") or {}, 2)
    assert CHECK in resources, f"{CHECK} is gone; revisit this test"
    del resources[CHECK]
    # The grant check, its function and its log group exist only with a supplied
    # key, so the one property that orders the UI deployment after it is "" in the
    # default render.
    for lid in GRANT_CHECK_TRIO:
        assert lid in resources, f"{lid} is gone; revisit this test"
        assert resources[lid]["Condition"] == dk.USE_SUPPLIED
        del resources[lid]
    deployment = resources["WebUIDeployment"]["Properties"]
    assert deployment.pop("KmsKeyCloudFrontGrantCheck") == ""
    key = resources[dk.KEY]
    assert key.pop("Condition") == dk.CREATE_OWN
    assert resources[ALIAS].pop("Condition") == dk.CREATE_OWN
    deps = key["DependsOn"]
    assert CHECK in deps
    key["DependsOn"] = [d for d in deps if d != CHECK]
    text = json.dumps({"Resources": resources, "Outputs": outputs}, default=str)
    for name in (dk.PARAMETER, dk.USE_SUPPLIED, dk.CREATE_OWN, CHECK):
        # A whole identifier: the upgrade neutraliser names the previous releases'
        # CustomerManagedKmsKeyCheckFunction, a different resource that this name is a
        # prefix of.
        assert not re.search(rf"\b{re.escape(name)}\b", text), (
            f"{name} survives in the default branch, so an existing stack updated "
            f"without CustomerManagedKmsKeyArn would see a changed resource"
        )


def test_the_supplied_branch_never_names_the_stack_key(template):
    resources = _collapse(copy.deepcopy(template["Resources"]), 1)
    outputs = _collapse(copy.deepcopy(template.get("Outputs") or {}), 1)
    live = {
        lid: body
        for lid, body in resources.items()
        if body.get("Condition") != dk.CREATE_OWN
    }
    assert dk.KEY not in live and ALIAS not in live
    out: list[tuple[str, Any]] = []
    for lid, body in {**live, **outputs}.items():
        _walk(body, lid, out)
    assert not out, f"named with the supplied key in force: {out}"


def test_the_check_runs_first_and_is_unconditional(template):
    resources = template["Resources"]
    check = resources[CHECK]
    assert "Condition" not in check, (
        "the check must exist in every stack: clearing the parameter on a stack "
        "created with one is the case it refuses, and a conditional check would "
        "already be gone then"
    )
    assert check["Properties"]["KeyArn"] in (
        {"!Ref": dk.PARAMETER},
        {"Ref": dk.PARAMETER},
    )
    assert CHECK in resources[dk.KEY]["DependsOn"]
    token = check["Properties"]["ServiceToken"]
    assert CHECK_FUNCTION in str(token), token
    # The check's log group cannot use the key the check orders.
    assert "KmsKeyId" not in resources[CHECK_LOG_GROUP]["Properties"]


def test_the_cloudfront_grant_check_exists_exactly_where_it_is_needed(template):
    """With a supplied key only; it reads the key as the first check accepted
    it, for this stack's distribution when there is one, and the UI deployment
    waits for it (#2626)."""
    resources = template["Resources"]
    check = resources[GRANT_CHECK]
    assert check["Condition"] == dk.USE_SUPPLIED
    props = check["Properties"]
    assert props["ServiceToken"] == {"!GetAtt": f"{GRANT_CHECK_FUNCTION}.Arn"}
    assert props["Check"] == "CloudFrontDecryptGrant"
    assert dk.is_checked_supplied_key(props["KeyArn"])
    hosting, cloudfront, apigateway = props["DistributionArn"]["!If"]
    assert hosting == "UseCloudFrontHosting" and apigateway == ""
    assert "${CloudFrontDistribution}" in cloudfront["!Sub"]
    deployment = resources["WebUIDeployment"]["Properties"]
    ordering = deployment["KmsKeyCloudFrontGrantCheck"]
    assert ordering == {"!If": [dk.USE_SUPPLIED, {"!Ref": GRANT_CHECK}, ""]}
    # The deployer writes the UI under the deployment key.
    assert dk.is_deployment_key_arn(deployment["KmsKeyArn"])


def test_the_cloudfront_grant_check_function_reads_only_the_key_policy(template):
    """Its own image function, not the bootstrap (whose inline size is budgeted):
    it exists only with a supplied key, its log group is encrypted with that key
    (it runs long after the key exists), and it is granted the stack's status for
    the custom-resource contract and the supplied key's policy, nothing else."""
    resources = template["Resources"]
    function = resources[GRANT_CHECK_FUNCTION]
    assert function["Condition"] == dk.USE_SUPPLIED
    props = function["Properties"]
    assert props["PackageType"] == "Image"
    assert props["LoggingConfig"]["LogGroup"] == {"!Ref": GRANT_CHECK_LOG_GROUP}
    group = resources[GRANT_CHECK_LOG_GROUP]
    assert group["Condition"] == dk.USE_SUPPLIED
    # The group exists only with a supplied key, and names it with the same
    # deployment-key expression as every other log group.
    assert dk.is_deployment_key_arn(group["Properties"]["KmsKeyId"])
    allows: list[tuple[Any, Any]] = []
    for policy in props["Policies"]:
        for s in policy["Statement"]:
            if s["Effect"] == "Allow":
                allows.append((s["Action"], s["Resource"]))
    assert sorted(map(str, allows)) == sorted(
        map(
            str,
            [
                ("cloudformation:DescribeStacks", {"!Ref": "AWS::StackId"}),
                ("kms:GetKeyPolicy", {"!GetAtt": f"{CHECK}.KeyArn"}),
            ],
        )
    )


def test_the_stack_key_lets_cloudfront_read_the_web_ui(template):
    """WebUIBucket is encrypted with the key, so CloudFront hosting needs a
    decrypt grant for this account's distributions (#2626)."""
    statements = template["Resources"][dk.KEY]["Properties"]["KeyPolicy"]["Statement"]
    found = [
        s["!If"]
        for s in statements
        if isinstance(s, dict) and "!If" in s and s["!If"][0] == "UseCloudFrontHosting"
    ]
    assert len(found) == 1, "no CloudFront statement in the key policy"
    statement = found[0][1]
    assert statement["Principal"] == {
        "Service": {"!Sub": "cloudfront.${AWS::URLSuffix}"}
    }
    assert statement["Action"] == "kms:Decrypt"
    assert statement["Condition"] == {
        "ArnLike": {
            "AWS:SourceArn": {
                "!Sub": "arn:${AWS::Partition}:cloudfront::${AWS::AccountId}:distribution/*"
            }
        }
    }


def test_the_check_is_granted_only_what_it_calls(template):
    """The bootstrap role's one statement conditioned on a supplied key is the
    check's read of that key's metadata. The tracking table's description, which the
    check reads on an upgrade for the table's key and the pre-flight for its indexes,
    is granted unconditionally, on the table's generated name only.
    Its other permissions are the bootstrap's,
    asserted in test_image_bootstrap_template.py, and include
    cloudformation:DescribeStacks on the stack, which the check also uses, and
    cloudformation:ListStackResources on it, which tells a key added to a stack holding
    its own from a check renamed by an upgrade of a stack created with the key."""
    policies = template["Resources"][CHECK_ROLE]["Properties"]["Policies"]
    guarded: list[tuple[Any, Any]] = []
    describes_stack = False
    lists_resources = False
    table_reads: list[Any] = []
    for policy in policies:
        for s in policy["PolicyDocument"]["Statement"]:
            inner = s.get("!If") or s.get("Fn::If") if isinstance(s, dict) else None
            if inner is not None and inner[0] == dk.USE_SUPPLIED:
                assert inner[2] in ({"!Ref": "AWS::NoValue"}, {"Ref": "AWS::NoValue"})
                guarded.append((inner[1]["Action"], inner[1]["Resource"]))
            elif isinstance(s, dict) and s.get("Action") == "dynamodb:DescribeTable":
                table_reads.append(s.get("Resource"))
            elif isinstance(s, dict) and s.get("Resource") in (
                {"!Ref": "AWS::StackId"},
                {"Ref": "AWS::StackId"},
            ):
                actions = s.get("Action")
                actions = [actions] if isinstance(actions, str) else list(actions or [])
                describes_stack |= "cloudformation:DescribeStacks" in actions
                lists_resources |= "cloudformation:ListStackResources" in actions
    assert guarded == [("kms:DescribeKey", {"!Ref": dk.PARAMETER})], guarded
    # The read of the stack's tracking table (the check's KeyWitnessLogicalId, and
    # the pre-flight's TrackingTableLogicalId), on its generated name only.
    assert table_reads == [
        {
            "!Sub": "arn:${AWS::Partition}:dynamodb:${AWS::Region}:"
            "${AWS::AccountId}:table/${AWS::StackName}-TrackingTable-*"
        }
    ], table_reads
    assert describes_stack, (
        "the check reads the stack status to tell create from update"
    )
    assert lists_resources, "the check reads whether the stack holds its own key"


@pytest.mark.parametrize(
    "value,accepted",
    [
        ("", True),
        (
            "arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
            True,
        ),
        (
            "arn:aws-us-gov:kms:us-gov-west-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
            True,
        ),
        (
            "arn:aws-cn:kms:cn-north-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
            True,
        ),
        (
            "arn:aws:kms:eu-west-1:111122223333:key/mrk-1234abcd12ab34cd56ef1234567890ab",
            True,
        ),
        ("1234abcd-12ab-34cd-56ef-1234567890ab", False),
        (
            "arn:foo:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
            False,
        ),
        ("arn:aws:kms:us-east-1:111122223333:alias/my-key", False),
        # An alias name shaped like a key id: only the `key/` prefix rejects it.
        (
            "arn:aws:kms:us-east-1:111122223333:alias/1234abcd-12ab-34cd-56ef-1234567890ab",
            False,
        ),
        (
            "arn:aws:s3:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
            False,
        ),
        (
            "arn:aws:kms:us-east-1:11112222333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
            False,
        ),
        (
            "arn:aws:kms:us-east-1:111122223333:key/1234ABCD-12ab-34cd-56ef-1234567890ab",
            False,
        ),
        (
            "arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab ",
            False,
        ),
    ],
)
def test_the_allowed_pattern_is_a_partition_agnostic_key_arn(template, value, accepted):
    pattern = template["Parameters"][dk.PARAMETER]["AllowedPattern"]
    # CloudFormation anchors AllowedPattern on the whole value.
    assert bool(re.fullmatch(pattern, value)) is accepted
