# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publisher role grants exactly what the publish calls.

``iam-roles/publisher/IDP-Publisher-Role.yaml`` is a least-privilege role for
``idp-cli publish``. A role written by hand drifts: the code gains a call and the
role refuses it in somebody's release, or the code drops one and the role keeps a
grant nothing uses. So this test derives the calls from the code and compares:

1. it reads every module on the publish path and collects each method call whose
   name is an operation of an AWS service the publish uses (and, in the ECR push,
   each ECR operation it names), failing on any it cannot map to an IAM action, so
   a new call cannot be missed by the mapping either;
2. it adds the actions the publish needs that no ``boto3`` call in this repository
   makes: ``sam package`` and ``aws s3 sync`` upload with their own clients, and some
   calls need a second action (``CreateRole`` with tags needs ``TagRole``);
3. it asserts the template grants every one, and grants nothing else, with every
   statement except ``ValidateTemplates`` on a named resource.

A call that the publish never makes but a module on its path does (the ECR
copier's garbage collection, run by the stack's image bootstrap) is excluded by
name, with the reason.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
from botocore import xform_name
from botocore.session import get_session

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "iam-roles" / "publisher" / "IDP-Publisher-Role.yaml"
SDK = REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk"

#: Every module the publish runs AWS calls from.
PUBLISH_MODULES = (
    SDK / "_core" / "publish.py",
    SDK / "operations" / "publish.py",
    SDK / "_core" / "oci_ecr.py",
    SDK / "_core" / "s3_security.py",
    SDK / "_core" / "remote_arm64_builder.py",
)
#: Services whose operation names are looked for in those modules.
SERVICES = ("s3", "cloudformation", "sts", "codebuild", "iam", "logs", "kms", "ecr")

#: boto3 method -> the IAM actions it needs. ``None`` needs none.
METHOD_ACTIONS: dict[str, tuple[str, ...] | None] = {
    # The artifacts bucket and its objects.
    "create_bucket": ("s3:CreateBucket",),
    "head_bucket": ("s3:ListBucket",),
    "put_bucket_versioning": ("s3:PutBucketVersioning",),
    "get_bucket_policy": ("s3:GetBucketPolicy",),
    "put_bucket_policy": ("s3:PutBucketPolicy",),
    "get_bucket_encryption": ("s3:GetEncryptionConfiguration",),
    "list_objects_v2": ("s3:ListBucket",),
    "list_multipart_uploads": ("s3:ListBucketMultipartUploads",),
    "abort_multipart_upload": ("s3:AbortMultipartUpload",),
    "head_object": ("s3:GetObject",),
    "get_object": ("s3:GetObject",),
    "download_file": ("s3:GetObject",),
    "put_object": ("s3:PutObject",),
    "upload_file": ("s3:PutObject", "s3:AbortMultipartUpload"),
    "put_object_acl": ("s3:PutObjectAcl",),
    "delete_objects": ("s3:DeleteObject",),
    "validate_template": ("cloudformation:ValidateTemplate",),
    "get_caller_identity": None,
    # The remote arm64 builder.
    "batch_get_projects": ("codebuild:BatchGetProjects",),
    "create_project": ("codebuild:CreateProject", "iam:PassRole"),
    "update_project": ("codebuild:UpdateProject", "iam:PassRole"),
    "delete_project": ("codebuild:DeleteProject",),
    "start_build": ("codebuild:StartBuild",),
    "batch_get_builds": ("codebuild:BatchGetBuilds",),
    "stop_build": ("codebuild:StopBuild",),
    "get_role": ("iam:GetRole",),
    "create_role": ("iam:CreateRole", "iam:TagRole"),
    "update_assume_role_policy": ("iam:UpdateAssumeRolePolicy",),
    "put_role_policy": ("iam:PutRolePolicy",),
    "put_role_permissions_boundary": ("iam:PutRolePermissionsBoundary",),
    "list_role_policies": ("iam:ListRolePolicies",),
    "delete_role_policy": ("iam:DeleteRolePolicy",),
    "delete_role": ("iam:DeleteRole",),
    "create_log_group": ("logs:CreateLogGroup", "logs:TagResource"),
    "list_tags_for_resource": ("logs:ListTagsForResource",),
    "put_retention_policy": ("logs:PutRetentionPolicy",),
    "filter_log_events": ("logs:FilterLogEvents",),
    "delete_log_group": ("logs:DeleteLogGroup",),
    "describe_key": ("kms:DescribeKey",),
    # The ECR copier's own method, which pages ECR ListImages (named below too).
    "list_images": ("ecr:ListImages",),
    # The ECR copier's own method, which reads DescribeImages; not KMS Verify.
    "verify": ("ecr:DescribeImages",),
}
#: ECR operations the push names as strings (``self._ecr("PutImage", ...)``).
ECR_PUSH = {
    "BatchCheckLayerAvailability",
    "InitiateLayerUpload",
    "UploadLayerPart",
    "CompleteLayerUpload",
    "PutImage",
    "ListImages",
    "DescribeImages",
}
#: Named in a publish-path module but never called by the publish.
NOT_CALLED_BY_PUBLISH = {
    "BatchDeleteImage": "oci_ecr.garbage_collect, run by the stack's image bootstrap "
    "to drop old generations; the publish push never deletes an image",
}
#: Needed by the publish but made by no boto3 call in these modules.
IMPLIED = {
    "s3:PutObject": "sam package and aws s3 sync upload with their own clients",
    "s3:ListBucket": "aws s3 sync lists the destination before it uploads",
    "s3:GetObject": "sam package checks for an existing object; ValidateTemplate "
    "reads a template by URL with the caller's permissions",
    "kms:Decrypt": "S3 decrypts objects of a bucket encrypted with a customer key",
    "kms:GenerateDataKey": "S3 encrypts uploads to a bucket with a customer key",
}


def _operation_names() -> set[str]:
    session = get_session()
    names: set[str] = set()
    for service in SERVICES:
        names |= {
            xform_name(op) for op in session.get_service_model(service).operation_names
        }
    return names | {"upload_file", "download_file"}


def code_actions() -> set[str]:
    """IAM actions the publish path's code needs; fails on an unmapped call."""
    operations = _operation_names()
    ecr_operations = set(get_session().get_service_model("ecr").operation_names)
    actions: set[str] = set()
    unmapped: list[str] = []
    for path in PUBLISH_MODULES:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                method = node.func.attr
                if method == "get_paginator" and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        method = arg.value
                if method not in operations:
                    continue
                if method not in METHOD_ACTIONS:
                    unmapped.append(f"{path.name}:{node.lineno} {method}")
                    continue
                actions |= set(METHOD_ACTIONS[method] or ())
            elif (
                path.name == "oci_ecr.py"
                and isinstance(node, ast.Constant)
                and node.value in ecr_operations
            ):
                if node.value in ECR_PUSH:
                    actions.add(f"ecr:{node.value}")
                elif node.value not in NOT_CALLED_BY_PUBLISH:
                    unmapped.append(f"{path.name}:{node.lineno} ecr {node.value}")
    assert not unmapped, (
        "calls on the publish path with no IAM mapping in this test (add each to "
        f"METHOD_ACTIONS and to the template, or exclude it with a reason): {unmapped}"
    )
    return actions


class _Loader(yaml.SafeLoader):
    pass


def _intrinsic(loader, _suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_Loader.add_multi_constructor("!", _intrinsic)


def statements() -> list[dict]:
    template = yaml.load(TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - SafeLoader subclass
    document = template["Resources"]["PublisherPolicy"]["Properties"]["PolicyDocument"]
    found: list[dict] = []

    def walk(value):
        if isinstance(value, dict):
            if "Action" in value and "Effect" in value:
                found.append(value)
                return
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(document["Statement"])
    return found


def granted() -> set[str]:
    actions: set[str] = set()
    for statement in statements():
        assert statement["Effect"] == "Allow"
        value = statement["Action"]
        actions |= {value} if isinstance(value, str) else set(value)
    return actions


def test_the_template_grants_every_action_the_publish_calls():
    missing = (code_actions() | set(IMPLIED)) - granted()
    assert not missing, f"the publisher role lacks {sorted(missing)}"


def test_the_template_grants_nothing_the_publish_does_not_call():
    unused = granted() - code_actions() - set(IMPLIED)
    assert not unused, (
        f"the publisher role grants {sorted(unused)}, which nothing calls"
    )


def test_only_template_validation_is_on_every_resource():
    wide = [s["Sid"] for s in statements() if s.get("Resource") == "*"]
    assert wide == ["ValidateTemplates"]
    for statement in statements():
        assert "*" not in str(statement["Action"]), statement["Sid"]


def test_the_builders_role_may_be_passed_only_to_codebuild():
    (statement,) = [s for s in statements() if "iam:PassRole" in str(s["Action"])]
    assert statement["Condition"] == {
        "StringEquals": {"iam:PassedToService": "codebuild.${AWS::URLSuffix}"}
    }


@pytest.mark.parametrize(
    "call", ["create_function", "put_bucket_lifecycle_configuration"]
)
def test_an_unmapped_call_on_the_publish_path_fails(call, monkeypatch, tmp_path):
    """The drift check fails on a call it cannot map, rather than missing it."""
    module = tmp_path / "publish.py"
    module.write_text(f"def f(client):\n    client.{call}(Name='x')\n")
    monkeypatch.setattr("test_publisher_role.PUBLISH_MODULES", (module,), raising=True)
    if call == "create_function":  # lambda is not a publish service: not looked for
        code_actions()
        return
    with pytest.raises(AssertionError, match=call):
        code_actions()


def test_every_publish_module_exists():
    for path in PUBLISH_MODULES:
        assert path.is_file(), path
