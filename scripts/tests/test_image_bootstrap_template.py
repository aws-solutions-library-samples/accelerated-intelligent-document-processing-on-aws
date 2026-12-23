# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The image bootstrap's resources in the root template.

``ImageBootstrapFunction`` is the one inline function the prebuilt-image design
keeps, and its resources carry three properties a reader cannot see by looking at
any one of them:

* **Order.** ``ImageBootstrapPreflight`` replaces the old stack-name check, which
  must fail a too-long name before the stack's KMS key (retained on delete) exists.
  So the preflight, its function, role and log group must not depend on the key or on
  the repository, and the key must depend on the preflight.
* **Least privilege.** The role can write to the stack's repository and to nothing
  else; it reads the customer's repository in verify mode; it has **no** permission
  on the stack's KMS key, because pushing to a KMS-encrypted repository needs none
  (measured in the copier spike); its only ``Resource: "*"`` grants are the two that
  have no resource-level form.
* **The code is the source.** ``Code.ZipFile`` is the publisher's token, and what the
  publisher puts there parses back to exactly ``build_inline_code()``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import gate_premises
import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = gate_premises.REPO_ROOT
sys.path.insert(0, str(REPO_ROOT / "lib" / "idp_sdk"))

from idp_sdk._core import image_bootstrap_inline  # noqa: E402

TEMPLATE = "template.yaml"
BOOTSTRAP_TYPE = "Custom::IdpImageBootstrap"
STACK_KEY_REFERENCES = ("CustomerManagedEncryptionKey", "CustomerManagedKmsKeyCheckG2")


@pytest.fixture(scope="module")
def resources() -> dict:
    return gate_premises.load_template(TEMPLATE)["Resources"]


def _refs(node) -> set[str]:
    """Every logical id ``node`` names through Ref, GetAtt or a ${...} in Sub."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "Fn::Ref" and isinstance(value, str):
                found.add(value)
            elif key == "Fn::GetAtt":
                target = value if isinstance(value, str) else value[0]
                found.add(target.split(".")[0])
            elif key == "Fn::Sub":
                text = value if isinstance(value, str) else value[0]
                for name in __import__("re").findall(r"\$\{([A-Za-z0-9]+)", text):
                    found.add(name)
                if not isinstance(value, str):
                    found |= _refs(value[1])
            else:
                found |= _refs(value)
    elif isinstance(node, list):
        for item in node:
            found |= _refs(item)
    return found


def _depends(body: dict) -> set[str]:
    depends = body.get("DependsOn") or []
    return set([depends] if isinstance(depends, str) else depends)


def _closure(resources: dict, start: str) -> set[str]:
    """Every resource ``start`` waits for, directly or transitively."""
    seen: set[str] = set()
    pending = [start]
    while pending:
        name = pending.pop()
        body = resources.get(name)
        if body is None or name in seen:
            continue
        seen.add(name)
        pending.extend((_refs(body.get("Properties", {})) | _depends(body)) - seen)
    seen.discard(start)
    return {n for n in seen if n in resources}


def _statements(role: dict) -> list:
    """Every statement of the role's inline policies, each ``Fn::If`` resolved to
    its non-empty branch."""
    out = []
    for policy in role["Properties"]["Policies"]:
        for statement in policy["PolicyDocument"]["Statement"]:
            if isinstance(statement, dict) and "Fn::If" in statement:
                out.append(statement["Fn::If"][1])
            else:
                out.append(statement)
    return out


def _policy_statements(policy: dict) -> list:
    out = []
    for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
        if isinstance(statement, dict) and "Fn::If" in statement:
            out.append(statement["Fn::If"][1])
        else:
            out.append(statement)
    return out


def _actions(statement: dict) -> list[str]:
    actions = statement["Action"]
    return [actions] if isinstance(actions, str) else list(actions)


# --------------------------------------------------------------------------- #
# Which resources exist, and that one function serves both custom resources
# --------------------------------------------------------------------------- #


def test_one_inline_function_serves_every_bootstrap_resource(resources) -> None:
    custom = {n: b for n, b in resources.items() if b.get("Type") == BOOTSTRAP_TYPE}
    assert set(custom) == {
        "ImageBootstrapPreflight",
        "CustomerManagedKmsKeyCheckG2",
        "ImageBootstrap",
    }
    tokens = {_refs(b["Properties"]["ServiceToken"]).pop() for b in custom.values()}
    assert tokens == {"ImageBootstrapFunction"}
    function = resources["ImageBootstrapFunction"]
    assert function["Type"] == "AWS::Lambda::Function"
    assert function["Properties"]["Code"] == {
        "ZipFile": image_bootstrap_inline.PLACEHOLDER
    }


def test_the_function_has_the_measured_size_and_the_house_shape(resources) -> None:
    props = resources["ImageBootstrapFunction"]["Properties"]
    assert props["Runtime"] == "python3.12"
    assert props["Handler"] == "index.handler"
    assert props["Architectures"] == ["arm64"]
    # 16 upload workers peaked at 959 MB in the copier spike; 2048 MB is the size
    # oci_ecr.RECOMMENDED_FUNCTION_MEMORY_MB records for them.
    assert props["MemorySize"] == 2048
    assert props["Timeout"] == 900
    assert props["LoggingConfig"] == {"LogGroup": {"Fn::Ref": "ImageBootstrapLogGroup"}}
    assert props["VpcConfig"]["Fn::If"][0] == "DeployInVPC"


def test_the_stack_name_check_moved_into_the_preflight(resources) -> None:
    for gone in (
        "StacknameCheckFunction",
        "StacknameCheckFunctionLogGroup",
        "IsStacknameLengthOK",
    ):
        assert gone not in resources
    props = resources["ImageBootstrapPreflight"]["Properties"]
    assert props["Mode"] == "preflight"
    assert props["StackNameMaxLength"] == 25
    assert props["StackName"] == {"Fn::Ref": "AWS::StackName"}
    # Listed by the change that changes the export's value, and only then: listed
    # early, the refusal blocks every update of a stack with an importer for nothing.
    # The feature platform's host functions became images, which changes the three
    # function-ARN exports. The workflows DMN engine became an image too, which
    # replaces the function and its live alias, whose ARN DmnEngineFunctionArn
    # exports (test_every_export_of_a_function_that_becomes_an_image_is_listed).
    assert props["ExportsChangingThisRelease"] == [
        {"Fn::Sub": "${AWS::StackName}-RegisterFeatureFunctionArn"},
        {"Fn::Sub": "${AWS::StackName}-RegisterFeatureHooksFunctionArn"},
        {"Fn::Sub": "${AWS::StackName}-ApplyFeatureConfigPresetFunctionArn"},
        {"Fn::Sub": "${AWS::StackName}-DmnEngineFunctionArn"},
    ]


def test_both_bootstrap_resources_change_on_every_release(resources) -> None:
    """A custom resource gets an Update only when its properties change, and the
    release version is the property that changes each release. Without it the
    preflight's import check would run on the first upgrade only."""
    for name in ("ImageBootstrapPreflight", "ImageBootstrap"):
        assert resources[name]["Properties"]["ReleaseVersion"] == "<VERSION>", name


def test_every_changing_export_is_one_a_template_declares() -> None:
    """A name the preflight checks but no template exports would check nothing."""
    declared = set()
    for template in (
        "feature-platform/main-stack-extensions/template.yaml",
        "nested/workflows/template.yaml",
    ):
        for output in gate_premises.load_template(template).get("Outputs", {}).values():
            name = (output.get("Export") or {}).get("Name")
            if isinstance(name, dict) and "Fn::Sub" in name:
                text = name["Fn::Sub"]
                declared.add(
                    text.replace("${MainStackName}", "${AWS::StackName}").replace(
                        "${StackName}", "${AWS::StackName}"
                    )
                )
    props = gate_premises.load_template(TEMPLATE)["Resources"][
        "ImageBootstrapPreflight"
    ]["Properties"]
    assert declared, (
        "no export was read from the two templates; the check reads nothing"
    )
    for export in props["ExportsChangingThisRelease"]:
        assert export["Fn::Sub"] in declared, export


def _latest_released_version() -> str:
    """The newest ``## [x.y.z]`` section of CHANGELOG.md that is not the release
    ``VERSION`` builds: the release an upgrade starts from. Derived, so the export
    rule below follows each release instead of holding a later release's list to
    this one's changes. A ``.dev`` or ``rc`` stamp counts as its release, so this
    reads the same on develop, at a release cut before or after ``VERSION`` is
    stamped, and at the release tag."""
    import re

    stamp = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    own = re.match(r"\d+\.\d+\.\d+", stamp)
    building = own.group(0) if own else stamp
    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for found in re.findall(r"^## \[(\d+\.\d+\.\d+)\]", text, re.MULTILINE):
        if found != building:
            return found
    raise AssertionError("CHANGELOG.md has no released section before this one")


#: The release an upgrade starts from, read from its git tag.
PREVIOUS_RELEASE_TAG = f"v{_latest_released_version()}"
#: The templates whose exports carry the main stack's name.
EXPORTING_TEMPLATES = (
    "template.yaml",
    "feature-platform/main-stack-extensions/template.yaml",
    "nested/workflows/template.yaml",
)
_FUNCTION_TYPES = ("AWS::Lambda::Function", "AWS::Serverless::Function")


def _previous_template(path: str) -> dict | None:
    """``path`` as the previous release tagged it, or None without the tag or file."""
    import subprocess

    shown = subprocess.run(
        ["git", "show", f"{PREVIOUS_RELEASE_TAG}:{path}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode != 0:
        return None
    return yaml.load(shown.stdout, Loader=gate_premises.CfnLoader) or {}  # noqa: S506


def _function_behind(value, resources: dict) -> str | None:
    """The function an export's value names: itself, or the function of its alias."""
    target = None
    if isinstance(value, dict) and "Fn::Ref" in value:
        target = value["Fn::Ref"]
    elif isinstance(value, dict) and "Fn::GetAtt" in value:
        got = value["Fn::GetAtt"]
        target = (got if isinstance(got, str) else got[0]).split(".")[0]
    resource = resources.get(target or "") or {}
    if resource.get("Type") == "AWS::Lambda::Alias":
        target = next(iter(_refs(resource["Properties"]["FunctionName"])), None)
        resource = resources.get(target or "") or {}
    return target if resource.get("Type") in _FUNCTION_TYPES else None


def _is_image(resource: dict) -> bool:
    return (resource.get("Properties") or {}).get("PackageType") == "Image"


def test_every_export_of_a_function_that_becomes_an_image_is_listed() -> None:
    """An export whose value is a function's ARN, or its alias's, changes value when
    this release turns the function from a zip file into an image: a change of
    PackageType replaces the function, so its generated name, the alias built on it
    and the ARN all change. The preflight must list every such export, or a stack
    that imports one fails the update late instead of being refused at its start.

    It sees an export whose value is a ``Ref`` or ``GetAtt`` of the function or its
    alias. An export built with ``Sub`` from a name (the three feature platform
    exports) is outside it; test_feature_stack_host_contract.py holds those."""
    listed = {
        export["Fn::Sub"]
        for export in gate_premises.load_template(TEMPLATE)["Resources"][
            "ImageBootstrapPreflight"
        ]["Properties"]["ExportsChangingThisRelease"]
    }
    checked, missing = [], []
    for template in EXPORTING_TEMPLATES:
        previous = _previous_template(template)
        if previous is None:
            continue
        current = gate_premises.load_template(template)
        now, before = current.get("Resources") or {}, previous.get("Resources") or {}
        for output in (current.get("Outputs") or {}).values():
            name = ((output.get("Export") or {}).get("Name") or {}).get("Fn::Sub")
            function = _function_behind(output.get("Value"), now)
            if not name or not function or function not in before:
                continue
            checked.append(name)
            if _is_image(now[function]) and not _is_image(before[function]):
                spelled = name.replace("${MainStackName}", "${AWS::StackName}").replace(
                    "${StackName}", "${AWS::StackName}"
                )
                if spelled not in listed:
                    missing.append(f"{template}: {spelled} ({function})")
    if not checked:
        pytest.skip(f"no {PREVIOUS_RELEASE_TAG} tag in this clone")
    assert not missing, (
        "these exports name a function this release turns into an image, so their "
        "value changes, and ImageBootstrapPreflight's ExportsChangingThisRelease does "
        f"not list them: {missing}"
    )


# --------------------------------------------------------------------------- #
# Order
# --------------------------------------------------------------------------- #


def test_the_preflight_runs_before_the_stack_key_and_the_repository(resources) -> None:
    before = _closure(resources, "ImageBootstrapPreflight")
    assert "ImageBootstrapFunction" in before, "the closure walk found nothing"
    blocked = sorted(
        before
        & {
            "CustomerManagedEncryptionKey",
            "CustomerManagedKmsKeyCheckG2",
            "ImageRepository",
            "ImageBootstrap",
        }
    )
    assert not blocked, f"the preflight waits for {blocked}, so it cannot run first"


def test_the_stack_key_waits_for_the_preflight(resources) -> None:
    assert "ImageBootstrapPreflight" in _depends(
        resources["CustomerManagedEncryptionKey"]
    )
    assert "ImageBootstrapPreflight" in _depends(resources["ImageRepository"])


def test_the_key_check_runs_on_the_bootstrap_before_either_key(resources) -> None:
    """ImageRepository is encrypted with the key the check answers for, so the check
    cannot be an image from it: it runs on the bootstrap function, and neither key
    nor the repository is in its dependency closure."""
    check = resources["CustomerManagedKmsKeyCheckG2"]
    assert check["Properties"]["Mode"] == "kms-key-check"
    assert _refs(check["Properties"]["ServiceToken"]) == {"ImageBootstrapFunction"}
    assert check["Properties"]["KeyArn"] == {"Fn::Ref": "CustomerManagedKmsKeyArn"}
    assert "Condition" not in check, "a cleared parameter must still be checked"
    before = _closure(resources, "CustomerManagedKmsKeyCheckG2")
    assert "ImageBootstrapFunction" in before, "the closure walk found nothing"
    blocked = sorted(
        before & {"CustomerManagedEncryptionKey", "ImageRepository", "ImageBootstrap"}
    )
    assert not blocked, f"the key check waits for {blocked}"
    assert "CustomerManagedKmsKeyCheckG2" in _depends(
        resources["CustomerManagedEncryptionKey"]
    )
    assert "CustomerManagedKmsKeyCheckG2" in _closure(resources, "ImageRepository")
    for gone in (
        "CustomerManagedKmsKeyCheckFunction",
        "CustomerManagedKmsKeyCheckFunctionLogGroup",
    ):
        assert gone not in resources


def test_nothing_still_waits_for_the_removed_check(resources) -> None:
    waiting = sorted(
        n for n, b in resources.items() if "IsStacknameLengthOK" in _depends(b)
    )
    assert not waiting


def test_the_copy_waits_for_the_preflight_and_its_own_grants(resources) -> None:
    depends = _depends(resources["ImageBootstrap"])
    assert {"ImageBootstrapPreflight", "ImageBootstrapCopyPolicy"} <= depends


def test_the_preflight_checks_every_index_the_tracking_table_declares(
    resources,
) -> None:
    """DynamoDB adds one index per update; the preflight refuses an update that would
    add more, and it compares the live table with this list, so a drifted list
    refuses a good update or passes one that fails at the table."""
    props = resources["ImageBootstrapPreflight"]["Properties"]
    logical = props["TrackingTableLogicalId"]
    table = resources[logical]
    assert logical == "TrackingTable" and table["Type"] == "AWS::DynamoDB::Table"
    declared = [i["IndexName"] for i in table["Properties"]["GlobalSecondaryIndexes"]]
    assert declared, "the walk read no index"
    assert props["TrackingTableIndexes"] == declared
    # The role's DescribeTable grant names <stack>-TrackingTable-<suffix>.
    assert "Condition" not in table and "TableName" not in table["Properties"]


def test_the_tracking_table_waits_for_the_preflight(resources) -> None:
    """Directly, not only through the stack's key: the key's own edge on the
    preflight is the one the Terraform translation drops."""
    assert "ImageBootstrapPreflight" in _depends(resources["TrackingTable"])
    assert "TrackingTable" not in _closure(resources, "ImageBootstrapPreflight"), (
        "the preflight waits for the table it checks: a cycle"
    )


def test_the_preflight_names_the_published_step_templates() -> None:
    """The refusal names each Region's published template of the release to update
    through, which CHANGELOG.md's ``## Templates`` list of that release records.
    (The earlier step, 0.5.16, is named without a URL: ca-central-1 has none.)"""
    import re

    from idp_sdk._core import image_bootstrap_handler as handler

    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for version in handler.INDEX_STEP_RELEASES[-1:]:
        section = re.search(
            rf"^## \[{re.escape(version)}\].*?^## Templates\n(.*?)^## \[",
            text,
            re.M | re.S,
        )
        assert section, f"no ## Templates list for {version} in CHANGELOG.md"
        listed = dict(
            re.findall(r"- ([a-z0-9-]+): `(https://[^`]+)`", section.group(1))
        )
        built = {
            region: f"https://s3.{region}.amazonaws.com/{bucket}/artifacts/genai-idp/"
            f"idp-main_{version}.yaml"
            for region, bucket in handler.PUBLISHED_BUCKETS.items()
        }
        assert built == listed, version


def test_the_preflight_links_a_published_migration_heading() -> None:
    from idp_sdk._core import image_bootstrap_handler as handler

    site = "https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/"
    assert handler.MIGRATION_PAGE.startswith(site)
    page, _, anchor = handler.MIGRATION_PAGE[len(site) :].partition("/#")
    text = (REPO_ROOT / "docs" / f"{page}.md").read_text(encoding="utf-8")
    # The link gate's own slugifier, which matches github-slugger.
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import check_markdown_links

    assert anchor in check_markdown_links.anchors(text), anchor


def test_the_closure_walk_sees_a_dependency_through_a_sub(resources) -> None:
    """The walk must follow ${X} in a Sub, or the order test could pass vacuously."""
    synthetic = {
        "A": {"Properties": {"P": {"Fn::Sub": "x-${B.Arn}"}}},
        "B": {"DependsOn": "C", "Properties": {}},
        "C": {"Properties": {}},
    }
    assert _closure(synthetic, "A") == {"B", "C"}


# --------------------------------------------------------------------------- #
# The repository and the copy resource
# --------------------------------------------------------------------------- #


def test_the_repository_is_immutable_encrypted_and_emptied_on_delete(resources) -> None:
    repo = resources["ImageRepository"]
    props = repo["Properties"]
    assert repo["Condition"] == "CreateImageRepository"
    assert props["ImageTagMutability"] == "IMMUTABLE"
    assert props["EmptyOnDelete"] is True
    assert props["EncryptionConfiguration"]["EncryptionType"] == "KMS"
    assert _refs(props["EncryptionConfiguration"]["KmsKey"]) == set(
        STACK_KEY_REFERENCES
    )
    statement = props["RepositoryPolicyText"]["Statement"][0]
    assert statement["Principal"] == {
        "Service": {"Fn::Sub": "lambda.${AWS::URLSuffix}"}
    }
    assert sorted(statement["Action"]) == [
        "ecr:BatchGetImage",
        "ecr:GetDownloadUrlForLayer",
    ]
    assert "aws:sourceArn" in statement["Condition"]["StringLike"]


def test_the_copy_resource_names_the_published_layout(resources) -> None:
    props = resources["ImageBootstrap"]["Properties"]
    assert props["ServiceTimeout"] == 3600
    assert props["Mode"] == {"Fn::If": ["UseExternalImageRepository", "verify", "copy"]}
    assert props["ManifestKey"] == "<IMAGES_MANIFEST_KEY_TOKEN>"
    assert props["ManifestSha256"] == "<IMAGES_MANIFEST_SHA256_TOKEN>"
    assert props["SourceBucket"] == "<ARTIFACT_BUCKET_TOKEN>"
    assert props["UrlSuffix"] == {"Fn::Ref": "AWS::URLSuffix"}


# --------------------------------------------------------------------------- #
# Least privilege
# --------------------------------------------------------------------------- #


def _all_statements(resources) -> list:
    return _statements(resources["ImageBootstrapRole"]) + _policy_statements(
        resources["ImageBootstrapCopyPolicy"]
    )


def _supplied_key_branch(table: dict) -> object:
    """The UseSuppliedKmsKey branch of a table's SSE key, or None."""
    key = ((table.get("Properties") or {}).get("SSESpecification") or {}).get(
        "KMSMasterKeyId"
    )
    if isinstance(key, dict) and key.get("Fn::If", [None])[0] == "UseSuppliedKmsKey":
        return key["Fn::If"][1]
    return None


def test_the_key_checks_witness_is_encrypted_with_the_supplied_key(resources) -> None:
    """On an upgrade the renamed key check is created, so it has no previous value;
    it reads the key the stack was created with from KeyWitnessLogicalId's table.
    That table must be encrypted with the supplied key, through the check, here and
    in the release an upgrade starts from (through the check under whichever name that
    release gave it), so its key is the value the stack was created with."""
    props = resources["CustomerManagedKmsKeyCheckG2"]["Properties"]
    witness = props["KeyWitnessLogicalId"]
    table = resources[witness]
    assert table["Type"] == "AWS::DynamoDB::Table"
    assert "Condition" not in table, "the witness must exist on every stack"
    assert "TableName" not in table["Properties"], (
        "the role's DescribeTable grant assumes the generated name "
        f"<stack>-{witness}-<suffix>"
    )
    assert _supplied_key_branch(table) == {
        "Fn::GetAtt": "CustomerManagedKmsKeyCheckG2.KeyArn"
    }
    previous = _previous_template(TEMPLATE)
    if previous is None:
        pytest.skip(f"no {PREVIOUS_RELEASE_TAG} tag in this clone")
    before = previous["Resources"][witness]
    assert "Condition" not in before
    # The check had its old name until 0.7.0, which renamed it.
    old_check = next(
        (
            name
            for name in ("CustomerManagedKmsKeyCheckG2", "CustomerManagedKmsKeyCheck")
            if name in previous["Resources"]
        ),
        None,
    )
    assert old_check, f"{PREVIOUS_RELEASE_TAG} declares no customer-managed key check"
    assert _supplied_key_branch(before) == {"Fn::GetAtt": f"{old_check}.KeyArn"}


def test_the_role_may_read_only_the_witness_table(resources) -> None:
    witness = resources["CustomerManagedKmsKeyCheckG2"]["Properties"][
        "KeyWitnessLogicalId"
    ]
    dynamodb = [
        s
        for s in _all_statements(resources)
        if any(a.startswith("dynamodb:") for a in _actions(s))
    ]
    assert [(_actions(s), s["Resource"]) for s in dynamodb] == [
        (
            ["dynamodb:DescribeTable"],
            {
                "Fn::Sub": "arn:${AWS::Partition}:dynamodb:${AWS::Region}:"
                f"${{AWS::AccountId}}:table/${{AWS::StackName}}-{witness}-*"
            },
        )
    ], dynamodb
    assert (
        witness
        == (
            resources["ImageBootstrapPreflight"]["Properties"]["TrackingTableLogicalId"]
        )
    )
    # The preflight reads the table on every stack, not only with a supplied key.
    raw = resources["ImageBootstrapRole"]["Properties"]["Policies"][0][
        "PolicyDocument"
    ]["Statement"]
    assert dynamodb[0] in raw, "the DescribeTable grant is behind a condition"


def test_the_role_has_no_permission_on_the_stack_key(resources) -> None:
    """S3 measured pushes to a KMS-encrypted repository with no KMS grant at all."""
    kms = [
        s
        for s in _all_statements(resources)
        if any(a.startswith("kms:") for a in _actions(s))
    ]
    granted = sorted((tuple(_actions(s)), str(s["Resource"])) for s in kms)
    assert granted == [
        # The artifacts bucket's key, to read the published layout.
        (("kms:Decrypt",), str({"Fn::Ref": "ArtifactsBucketKmsKeyArn"})),
        # The kms-key-check mode reads a supplied key's metadata, and nothing else.
        (("kms:DescribeKey",), str({"Fn::Ref": "CustomerManagedKmsKeyArn"})),
    ], kms
    for statement in _all_statements(resources):
        assert not (_refs(statement.get("Resource")) & set(STACK_KEY_REFERENCES)), (
            statement
        )


def test_no_action_is_a_wildcard(resources) -> None:
    for statement in _all_statements(resources):
        for action in _actions(statement):
            assert "*" not in action, statement


def test_resource_star_only_where_no_resource_level_form_exists(resources) -> None:
    allowed = {
        "cloudformation:ListImports",
        "ec2:CreateNetworkInterface",
        "ec2:DescribeNetworkInterfaces",
        "ec2:DeleteNetworkInterface",
        "ec2:DescribeSubnets",
        "ec2:AssignPrivateIpAddresses",
        "ec2:UnassignPrivateIpAddresses",
    }
    for statement in _all_statements(resources):
        if statement.get("Resource") == "*":
            assert set(_actions(statement)) <= allowed, statement


def test_ecr_writes_reach_only_the_stacks_own_repository(resources) -> None:
    writes = {
        "ecr:InitiateLayerUpload",
        "ecr:UploadLayerPart",
        "ecr:CompleteLayerUpload",
        "ecr:PutImage",
        "ecr:BatchDeleteImage",
    }
    found = 0
    for statement in _all_statements(resources):
        if set(_actions(statement)) & writes:
            found += 1
            assert statement["Resource"] == {"Fn::GetAtt": "ImageRepository.Arn"}
    assert found == 1


def test_verify_mode_only_reads_the_customer_repository(resources) -> None:
    external = [
        s
        for s in _all_statements(resources)
        if "ExternalImageRepositoryUri" in _refs(s.get("Resource"))
    ]
    assert len(external) == 1
    assert sorted(_actions(external[0])) == ["ecr:DescribeImages", "ecr:ListImages"]


def test_the_role_cannot_recreate_its_log_group(resources) -> None:
    denies = [
        s for s in _statements(resources["ImageBootstrapRole"]) if s["Effect"] == "Deny"
    ]
    assert denies and _actions(denies[0]) == ["logs:CreateLogGroup"]


def test_the_role_names_neither_the_repository_nor_the_function(resources) -> None:
    """Either would put the role after the preflight's function: a cycle."""
    names = _refs(resources["ImageBootstrapRole"]["Properties"])
    assert not names & {"ImageRepository", "ImageBootstrapFunction"}


def test_the_least_privilege_checks_catch_a_kms_wildcard() -> None:
    """The KMS check above must fail on the grant it exists to refuse."""
    role = {
        "Properties": {
            "Policies": [
                {
                    "PolicyDocument": {
                        "Statement": [
                            {"Effect": "Allow", "Action": "kms:*", "Resource": "*"}
                        ]
                    }
                }
            ]
        }
    }
    statements = _statements(role)
    assert any("*" in a for s in statements for a in _actions(s))


# --------------------------------------------------------------------------- #
# The inline code
# --------------------------------------------------------------------------- #


def _cfn_loader():
    return gate_premises.CfnLoader


def test_the_publisher_inlines_exactly_the_source() -> None:
    """Token substitution as the publisher does it, then the template read back."""
    from idp_sdk._core.publish import IDPPublisher

    text = (REPO_ROOT / TEMPLATE).read_text(encoding="utf-8")
    assert text.count(image_bootstrap_inline.PLACEHOLDER) == 1
    publisher = IDPPublisher.__new__(IDPPublisher)
    cwd = Path.cwd()
    try:
        import os

        os.chdir(REPO_ROOT)
        replacements = publisher.image_bootstrap_replacements(text)
    finally:
        os.chdir(cwd)
    for token, value in replacements.items():
        text = text.replace(token, value)
    document = yaml.load(text, Loader=_cfn_loader())
    code = document["Resources"]["ImageBootstrapFunction"]["Properties"]["Code"][
        "ZipFile"
    ]
    assert code == image_bootstrap_inline.build_inline_code(REPO_ROOT)
    assert "<IMAGES_MANIFEST_KEY_TOKEN>" not in text


def test_a_packaged_template_in_this_checkout_carries_the_source(request) -> None:
    """Checked when a publish has left one here; CI publishes nothing, so it skips."""
    packaged = REPO_ROOT / ".aws-sam" / "idp-main.yaml"
    if not packaged.is_file():
        pytest.skip("no packaged template in this checkout")
    document = yaml.load(packaged.read_text(encoding="utf-8"), Loader=_cfn_loader())
    function = document["Resources"].get("ImageBootstrapFunction")
    if function is None:
        pytest.skip("the packaged template predates the image bootstrap")
    assert function["Properties"]["Code"][
        "ZipFile"
    ] == image_bootstrap_inline.build_inline_code(REPO_ROOT)


# --------------------------------------------------------------------------- #
# The premise the image gate's carve-out names
# --------------------------------------------------------------------------- #


def test_the_bootstrap_premise_holds_for_the_root_bootstrap() -> None:
    holds, why = gate_premises.is_image_bootstrap(
        "template.yaml#ImageBootstrapFunction"
    )
    assert holds, why


@pytest.mark.parametrize(
    "member",
    [
        "template.yaml#CustomerManagedKmsKeyCheckG2",
        "template.yaml#ImageBootstrapRole",
        "template.yaml#NoSuchResource",
    ],
)
def test_the_bootstrap_premise_is_false_for_anything_else(member: str) -> None:
    holds, why = gate_premises.is_image_bootstrap(member)
    assert not holds and why


def test_the_bootstrap_premise_refuses_a_bootstrap_serving_another_resource(
    tmp_path: Path,
) -> None:
    (tmp_path / "t.yaml").write_text(
        "Resources:\n"
        "  Fn:\n"
        "    Type: AWS::Lambda::Function\n"
        "    Properties:\n"
        "      Code:\n"
        f"        ZipFile: {image_bootstrap_inline.PLACEHOLDER}\n"
        "  Boot:\n"
        "    Type: Custom::IdpImageBootstrap\n"
        "    Properties:\n"
        "      ServiceToken: !GetAtt Fn.Arn\n"
        "  Other:\n"
        "    Type: Custom::Something\n"
        "    Properties:\n"
        "      ServiceToken: !GetAtt Fn.Arn\n",
        encoding="utf-8",
    )
    original = gate_premises.load_template
    try:
        gate_premises.load_template = lambda rel, root=None: original(rel, tmp_path)
        holds, why = gate_premises.is_image_bootstrap("t.yaml#Fn")
    finally:
        gate_premises.load_template = original
    assert not holds and "Other" in why


def _premise_over(tmp_path: Path, mode: str) -> tuple[bool, str]:
    (tmp_path / "t.yaml").write_text(
        "Resources:\n"
        "  Fn:\n"
        "    Type: AWS::Lambda::Function\n"
        "    Properties:\n"
        "      Code:\n"
        f"        ZipFile: {image_bootstrap_inline.PLACEHOLDER}\n"
        "  Boot:\n"
        "    Type: Custom::IdpImageBootstrap\n"
        "    Properties:\n"
        "      ServiceToken: !GetAtt Fn.Arn\n"
        f"      Mode: {mode}\n",
        encoding="utf-8",
    )
    original = gate_premises.load_template
    try:
        gate_premises.load_template = lambda rel, root=None: original(rel, tmp_path)
        return gate_premises.is_image_bootstrap("t.yaml#Fn")
    finally:
        gate_premises.load_template = original


@pytest.mark.parametrize(
    "mode", ["kms-key-check", "preflight", "!If [C, verify, copy]"]
)
def test_the_bootstrap_premise_accepts_the_modes_the_handler_implements(
    tmp_path: Path, mode: str
) -> None:
    holds, why = _premise_over(tmp_path, mode)
    assert holds, why


@pytest.mark.parametrize("mode", ["send-email", "!If [C, copy, run-anything]"])
def test_the_bootstrap_premise_refuses_a_duty_the_handler_does_not_implement(
    tmp_path: Path, mode: str
) -> None:
    """The type is a label any resource can carry; the mode must be the handler's."""
    holds, why = _premise_over(tmp_path, mode)
    assert not holds and "does not implement" in why, why


def test_the_premise_reads_the_handlers_modes() -> None:
    from idp_sdk._core import image_bootstrap_handler

    assert gate_premises.image_bootstrap_modes() == image_bootstrap_handler.MODES
