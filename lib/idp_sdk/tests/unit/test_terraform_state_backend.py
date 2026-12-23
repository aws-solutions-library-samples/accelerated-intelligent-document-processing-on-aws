# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`deploy --terraform --terraform-state s3` keeps the state in an S3 backend.

The bucket is created once per account, Region and deployment with a public
access block, versioning, SSE-S3 default encryption and a policy denying
non-TLS requests, and is reused (never recreated or emptied) afterwards; the
DynamoDB lock table likewise. ``local``, the default, writes exactly the files
it wrote before the option existed. Offline: S3, STS and DynamoDB are moto, and
the binary is replaced at ``subprocess.run`` as in the other deploy tests.
"""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk import IDPClient
from idp_sdk._core import terraform_deploy as tf
from idp_sdk.exceptions import IDPConfigurationError

pytestmark = pytest.mark.unit

REGION = "us-west-2"
ACCOUNT = "123456789012"  # moto's account
STACK = "tfidp"
BUCKET = f"idp-tf-{STACK}-{ACCOUNT}-{REGION}"
MODULE_URL = "https://s3.us-west-2.amazonaws.com/b/p/2/terraform/m.zip"
MODULE = {
    "formatVersion": 1,
    "version": "0.6.16",
    "parameters": {
        "AdminEmail": {
            "variable": "admin_email",
            "type": "String",
            "required": True,
            "sensitive": False,
        }
    },
}

#: S3 operations that remove data or a bucket, or replace a protective setting.
DESTRUCTIVE_S3 = {
    "DeleteObject",
    "DeleteObjects",
    "DeleteBucket",
    "DeleteBucketPolicy",
    "DeleteBucketEncryption",
    "DeletePublicAccessBlock",
    "PutBucketLifecycleConfiguration",
}


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    # moto evaluates a bucket policy without its Condition block, so the TLS
    # deny would refuse every request; real S3 sees TLS and allows them.
    from moto.iam.access_control import PermissionResult
    from moto.s3.models import FakeBucket

    monkeypatch.setattr(
        FakeBucket, "get_permission", lambda self, a, r: PermissionResult.NEUTRAL
    )
    with mock_aws():
        yield


def _recording(service):
    client = boto3.client(service, region_name=REGION)
    calls = []
    client.meta.events.register(
        f"before-call.{service}.*",
        lambda model, **kw: calls.append(model.name),
    )
    return client, calls


def _ensure():
    s3, s3_calls = _recording("s3")
    ddb, ddb_calls = _recording("dynamodb")
    backend = tf.ensure_state_backend(
        REGION, STACK, s3=s3, dynamodb=ddb, sts=boto3.client("sts", REGION)
    )
    return backend, s3_calls, ddb_calls


class TestNames:
    def test_the_bucket_is_named_from_account_region_and_stack(self):
        assert (
            tf.state_bucket_name("111122223333", "eu-central-1", "My-IDP")
            == "idp-tf-my-idp-111122223333-eu-central-1"
        )

    def test_the_key_keeps_the_stacks_case(self):
        assert tf.state_key("My-IDP") == "My-IDP/terraform.tfstate"

    def test_a_stack_name_ending_in_a_hyphen_still_makes_a_valid_name(self):
        name = tf.state_bucket_name("111122223333", "us-east-1", "idp-")
        assert name == "idp-tf-idp--111122223333-us-east-1"

    def test_the_longest_names_fit(self):
        # A label stack name is at most 25 characters.
        name = tf.state_bucket_name("111122223333", "ap-southeast-2", "a" * 25)
        assert len(name) <= 63

    def test_an_invalid_name_is_refused(self):
        with pytest.raises(IDPConfigurationError, match="not a valid S3 bucket"):
            tf.state_bucket_name("111122223333", "us-east-1", "a" * 40)

    def test_the_choice_is_checked(self):
        assert tf.check_terraform_state(None) == "local"
        assert tf.check_terraform_state("S3") == "s3"
        with pytest.raises(IDPConfigurationError, match="must be one of"):
            tf.check_terraform_state("gcs")


class TestEnsureStateBackend:
    def test_a_new_bucket_gets_every_protective_setting(self, aws):
        backend, s3_calls, _ = _ensure()
        assert backend["created_bucket"] is True
        assert backend["state_exists"] is False
        assert "CreateBucket" in s3_calls
        s3 = boto3.client("s3", region_name=REGION)
        assert s3.get_public_access_block(Bucket=BUCKET)[
            "PublicAccessBlockConfiguration"
        ] == {
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        }
        assert s3.get_bucket_versioning(Bucket=BUCKET)["Status"] == "Enabled"
        rule = s3.get_bucket_encryption(Bucket=BUCKET)[
            "ServerSideEncryptionConfiguration"
        ]["Rules"][0]
        assert rule["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"
        policy = json.loads(s3.get_bucket_policy(Bucket=BUCKET)["Policy"])
        (statement,) = policy["Statement"]
        assert statement["Effect"] == "Deny"
        assert statement["Principal"] == "*"
        assert statement["Action"] == "s3:*"
        assert statement["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
        assert set(statement["Resource"]) == {
            f"arn:aws:s3:::{BUCKET}",
            f"arn:aws:s3:::{BUCKET}/*",
        }
        assert s3.get_bucket_location(Bucket=BUCKET)["LocationConstraint"] == REGION

    def test_the_lock_table_is_created_with_the_key_the_backend_uses(self, aws):
        backend, _, ddb_calls = _ensure()
        assert backend["created_table"] is True
        table = boto3.client("dynamodb", region_name=REGION).describe_table(
            TableName=f"idp-tf-lock-{STACK}"
        )["Table"]
        assert table["KeySchema"] == [{"AttributeName": "LockID", "KeyType": "HASH"}]
        assert table["BillingModeSummary"]["BillingMode"] == "PAY_PER_REQUEST"

    def test_a_second_deploy_reuses_the_bucket_and_writes_nothing(self, aws):
        _ensure()
        boto3.client("s3", region_name=REGION).put_object(
            Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate", Body=b"{}"
        )
        backend, s3_calls, ddb_calls = _ensure()
        assert backend["created_bucket"] is False
        assert backend["created_table"] is False
        assert backend["state_exists"] is True
        # Reads only: no create, no setting replaced, nothing deleted.
        assert not [c for c in s3_calls if c.startswith(("Create", "Put", "Delete"))]
        assert not DESTRUCTIVE_S3 & set(s3_calls)
        assert "CreateTable" not in ddb_calls
        assert (
            boto3.client("s3", region_name=REGION)
            .get_object(Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate")["Body"]
            .read()
            == b"{}"
        )

    def test_a_reused_bucket_without_the_state_object_is_a_create(self, aws):
        _ensure()
        backend, _, _ = _ensure()
        assert backend["created_bucket"] is False
        assert backend["state_exists"] is False

    @pytest.mark.parametrize(
        "getter",
        [
            "get_public_access_block",
            "get_bucket_versioning",
            "get_bucket_encryption",
            "get_bucket_policy",
            "head_object",
        ],
    )
    def test_an_unreadable_setting_fails_instead_of_being_replaced(self, getter):
        s3 = MagicMock()
        s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        s3.get_bucket_policy.return_value = {
            "Policy": json.dumps(tf.state_bucket_policy(BUCKET, "aws"))
        }
        getattr(s3, getter).side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "x"}}, getter
        )
        sts = MagicMock()
        sts.get_caller_identity.return_value = {
            "Account": ACCOUNT,
            "Arn": f"arn:aws:iam::{ACCOUNT}:user/x",
        }
        with pytest.raises(ClientError):
            tf.ensure_state_backend(REGION, STACK, s3=s3, sts=sts, dynamodb=MagicMock())
        assert not [c for c in s3.method_calls if c[0].startswith(("put_", "create_"))]

    def test_an_unreadable_lock_table_fails_instead_of_being_created(self, aws):
        ddb = MagicMock()
        ddb.describe_table.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "x"}},
            "DescribeTable",
        )
        with pytest.raises(ClientError):
            tf.ensure_state_backend(
                REGION,
                STACK,
                s3=boto3.client("s3", region_name=REGION),
                sts=boto3.client("sts", region_name=REGION),
                dynamodb=ddb,
            )
        ddb.create_table.assert_not_called()

    def test_a_create_race_lost_to_the_same_account_reuses_the_bucket(self, aws):
        s3, s3_calls = _recording("s3")
        s3.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        real_head = s3.head_bucket
        heads = []

        def head_bucket(**kw):
            heads.append(kw)
            if len(heads) == 1:  # the other deploy has not created it yet
                raise ClientError({"Error": {"Code": "404"}}, "HeadBucket")
            return real_head(**kw)

        s3.head_bucket = head_bucket
        backend = tf.ensure_state_backend(
            REGION,
            STACK,
            s3=s3,
            dynamodb=boto3.client("dynamodb", region_name=REGION),
            sts=boto3.client("sts", region_name=REGION),
        )
        assert "CreateBucket" in s3_calls  # tried, got BucketAlreadyOwnedByYou
        assert backend["created_bucket"] is False
        assert "HeadObject" in s3_calls
        assert s3.get_bucket_versioning(Bucket=BUCKET)["Status"] == "Enabled"

    def test_every_call_on_a_reused_bucket_names_the_owner(self):
        s3 = MagicMock()
        s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        s3.get_public_access_block.return_value = {
            "PublicAccessBlockConfiguration": dict.fromkeys(
                tf._PUBLIC_ACCESS_BLOCK, True
            )
        }
        s3.get_bucket_policy.return_value = {
            "Policy": json.dumps(tf.state_bucket_policy(BUCKET, "aws"))
        }
        sts = MagicMock()
        sts.get_caller_identity.return_value = {
            "Account": ACCOUNT,
            "Arn": f"arn:aws:iam::{ACCOUNT}:user/x",
        }
        tf.ensure_state_backend(REGION, STACK, s3=s3, sts=sts, dynamodb=MagicMock())
        calls = [c for c in s3.method_calls if c[0] != "get_waiter"]
        assert calls
        for name, _, kwargs in calls:
            assert kwargs.get("ExpectedBucketOwner") == ACCOUNT, name

    def test_a_weakened_public_access_block_is_warned_about(self, aws, caplog):
        _ensure()
        boto3.client("s3", region_name=REGION).put_public_access_block(
            Bucket=BUCKET,
            PublicAccessBlockConfiguration={
                **tf._PUBLIC_ACCESS_BLOCK,
                "RestrictPublicBuckets": False,
            },
        )
        _, s3_calls, _ = _ensure()
        assert "PutPublicAccessBlock" not in s3_calls
        assert "has RestrictPublicBuckets off" in caplog.text

    def test_an_interrupted_creation_is_finished_on_reuse(self, aws):
        boto3.client("s3", region_name=REGION).create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        backend, s3_calls, _ = _ensure()
        assert backend["created_bucket"] is False
        assert "CreateBucket" not in s3_calls
        assert {
            "PutPublicAccessBlock",
            "PutBucketVersioning",
            "PutBucketPolicy",
        } <= set(s3_calls)
        s3 = boto3.client("s3", region_name=REGION)
        assert s3.get_bucket_versioning(Bucket=BUCKET)["Status"] == "Enabled"

    def test_a_changed_setting_is_left_alone_with_a_warning(self, aws, caplog):
        _ensure()
        s3 = boto3.client("s3", region_name=REGION)
        s3.put_bucket_versioning(
            Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"}
        )
        s3.put_bucket_policy(
            Bucket=BUCKET,
            Policy=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"},
                            "Action": "s3:GetObject",
                            "Resource": f"arn:aws:s3:::{BUCKET}/*",
                        }
                    ],
                }
            ),
        )
        _, s3_calls, _ = _ensure()
        assert "PutBucketVersioning" not in s3_calls
        assert "PutBucketPolicy" not in s3_calls
        assert "Versioning on state bucket" in caplog.text
        assert "without a deny on non-TLS" in caplog.text

    def test_a_us_east_1_bucket_has_no_location_constraint(self, aws):
        s3 = boto3.client("s3", region_name="us-east-1")
        tf.ensure_state_backend(
            "us-east-1",
            STACK,
            s3=s3,
            dynamodb=boto3.client("dynamodb", region_name="us-east-1"),
            sts=boto3.client("sts", region_name="us-east-1"),
        )
        bucket = f"idp-tf-{STACK}-{ACCOUNT}-us-east-1"
        assert s3.get_bucket_location(Bucket=bucket)["LocationConstraint"] is None

    @pytest.mark.parametrize("code", ["403", "AccessDenied"])
    def test_a_bucket_of_another_account_is_refused_untouched(self, code):
        s3 = MagicMock()
        s3.head_bucket.side_effect = ClientError(
            {"Error": {"Code": code, "Message": "Forbidden"}}, "HeadBucket"
        )
        sts = MagicMock()
        sts.get_caller_identity.return_value = {
            "Account": ACCOUNT,
            "Arn": f"arn:aws:iam::{ACCOUNT}:user/x",
        }
        with pytest.raises(IDPConfigurationError, match="another account"):
            tf.ensure_state_backend(REGION, STACK, s3=s3, sts=sts, dynamodb=MagicMock())
        assert s3.head_bucket.call_args.kwargs["ExpectedBucketOwner"] == ACCOUNT
        s3.create_bucket.assert_not_called()
        assert not [c for c in s3.method_calls if c[0].startswith("put_")]

    def test_a_name_taken_elsewhere_is_refused(self):
        s3 = MagicMock()
        s3.head_bucket.side_effect = ClientError(
            {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadBucket"
        )
        s3.create_bucket.side_effect = ClientError(
            {"Error": {"Code": "BucketAlreadyExists", "Message": "x"}}, "CreateBucket"
        )
        sts = MagicMock()
        sts.get_caller_identity.return_value = {
            "Account": ACCOUNT,
            "Arn": f"arn:aws:iam::{ACCOUNT}:user/x",
        }
        with pytest.raises(IDPConfigurationError, match="taken by another account"):
            tf.ensure_state_backend(REGION, STACK, s3=s3, sts=sts, dynamodb=MagicMock())
        assert not [c for c in s3.method_calls if c[0].startswith("put_")]

    def test_the_policy_names_the_partition(self):
        policy = tf.state_bucket_policy("b", "aws-us-gov")
        assert policy["Statement"][0]["Resource"] == [
            "arn:aws-us-gov:s3:::b",
            "arn:aws-us-gov:s3:::b/*",
        ]


class TestInitialisedBackendType:
    def _record(self, directory: Path, text: str) -> None:
        (directory / ".terraform").mkdir()
        (directory / ".terraform" / tf.LOCAL_STATE_FILE).write_text(text)

    def test_a_backend_the_init_recorded(self, tmp_path):
        self._record(tmp_path, json.dumps({"backend": {"type": "s3", "config": {}}}))
        assert tf.initialised_backend_type(tmp_path) == "s3"

    def test_no_init_record_is_the_local_default(self, tmp_path):
        assert tf.initialised_backend_type(tmp_path) is None

    def test_a_record_without_a_backend_is_the_local_default(self, tmp_path):
        self._record(tmp_path, json.dumps({"version": 3}))
        assert tf.initialised_backend_type(tmp_path) is None

    def test_an_unreadable_record_is_the_local_default(self, tmp_path):
        self._record(tmp_path, "not json")
        assert tf.initialised_backend_type(tmp_path) is None


class TestBackendTf:
    def test_the_backend_block(self):
        text = tf.render_backend_tf(
            {
                "bucket": BUCKET,
                "key": "tfidp/terraform.tfstate",
                "region": REGION,
                "dynamodb_table": "idp-tf-lock-tfidp",
            }
        )
        assert text.startswith(tf.ROOT_MARKER + "\n")
        body = text.split("terraform {", 1)[1]
        assert body == (
            "\n"
            '  backend "s3" {\n'
            f'    bucket         = "{BUCKET}"\n'
            '    key            = "tfidp/terraform.tfstate"\n'
            f'    region         = "{REGION}"\n'
            "    encrypt        = true\n"
            '    dynamodb_table = "idp-tf-lock-tfidp"\n'
            "  }\n"
            "}\n"
        )

    def test_a_local_state_is_not_moved_into_s3(self, tmp_path):
        (tmp_path / "terraform.tfstate").write_text("{}")
        with pytest.raises(IDPConfigurationError, match="not supported yet"):
            tf.check_backend_switch(tmp_path, "s3")

    def test_an_s3_directory_is_not_moved_back_to_local(self, tmp_path):
        (tmp_path / "backend.tf").write_text(tf.ROOT_MARKER + "\n")
        with pytest.raises(IDPConfigurationError, match="--terraform-state s3"):
            tf.check_backend_switch(tmp_path, "local")

    def test_a_users_backend_tf_is_not_overwritten(self, tmp_path):
        (tmp_path / "backend.tf").write_text('terraform {\n  backend "gcs" {}\n}\n')
        with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
            tf.check_backend_switch(tmp_path, "s3")
        # With local state, the user's own backend file is left as today.
        tf.check_backend_switch(tmp_path, "local")


# --------------------------------------------------------------------------------------
# Through `client.stack.deploy_terraform`, with the binary replaced
# --------------------------------------------------------------------------------------


def _zip(manifest) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo(tf.MANIFEST_NAME), json.dumps(manifest))
    return buf.getvalue()


def _install(directory: Path) -> None:
    mod = directory / ".terraform" / "modules" / "idp"
    mod.mkdir(parents=True, exist_ok=True)
    (mod / "variables.tf").write_text("")
    (directory / ".terraform" / "modules" / "modules.json").write_text(
        json.dumps({"Modules": [{"Key": "idp", "Dir": ".terraform/modules/idp"}]})
    )


def _deploy(monkeypatch, directory, **kw):
    from idp_sdk.operations.stack import StackOperation

    monkeypatch.setattr(
        StackOperation, "_describe_stack", staticmethod(lambda d, n: None)
    )
    monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _zip(MODULE))
    monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
    commands = []

    def run(cmd, **_):
        commands.append(cmd[1:])
        if cmd[1] == "init":
            _install(directory)
        out = json.dumps({"resource_changes": []}) if cmd[1] == "show" else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(tf.subprocess, "run", run)
    result = IDPClient(stack_name=STACK, region=REGION).stack.deploy_terraform(
        admin_email="a@example.com",
        module_url=MODULE_URL,
        terraform_dir=str(directory),
        **kw,
    )
    return result, commands


def _root_files(directory: Path):
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()}


class TestDeployOperation:
    def test_local_writes_exactly_what_the_default_writes(
        self, monkeypatch, tmp_path, aws
    ):
        default, explicit = tmp_path / "default", tmp_path / "explicit"
        _deploy(monkeypatch, default)
        _deploy(monkeypatch, explicit, terraform_state="local")
        assert _root_files(default) == _root_files(explicit)
        assert "backend.tf" not in _root_files(default)
        # No AWS call made a bucket or a table for a local deploy.
        assert boto3.client("s3", region_name=REGION).list_buckets()["Buckets"] == []
        assert (
            boto3.client("dynamodb", region_name=REGION).list_tables()["TableNames"]
            == []
        )
        assert "backend" not in (default / "main.tf").read_text().split("\n", 3)[3]

    def test_s3_writes_the_backend_and_creates_then_reuses(
        self, monkeypatch, tmp_path, aws
    ):
        result, commands = _deploy(monkeypatch, tmp_path, terraform_state="s3")
        assert result.operation == "CREATE"
        text = (tmp_path / "backend.tf").read_text()
        assert f'bucket         = "{BUCKET}"' in text
        assert "encrypt        = true" in text
        assert f'dynamodb_table = "idp-tf-lock-{STACK}"' in text
        # The OpenTofu floor check runs first and reads no state.
        assert [c[0] for c in commands[:2]] == ["version", "init"]
        # main.tf and terraform.tfvars are what a local deploy writes.
        local = tmp_path.parent / "local"
        _deploy(monkeypatch, local)
        assert (tmp_path / "main.tf").read_bytes() == (local / "main.tf").read_bytes()

        boto3.client("s3", region_name=REGION).put_object(
            Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate", Body=b"{}"
        )
        result, _ = _deploy(monkeypatch, tmp_path, terraform_state="s3")
        assert result.operation == "UPDATE"

    def test_a_refused_switch_creates_nothing(self, monkeypatch, tmp_path, aws):
        (tmp_path / "terraform.tfstate").write_text("{}")
        with pytest.raises(IDPConfigurationError, match="not supported yet"):
            _deploy(monkeypatch, tmp_path, terraform_state="s3")
        assert boto3.client("s3", region_name=REGION).list_buckets()["Buckets"] == []
        assert not (tmp_path / "backend.tf").exists()

    def test_a_refused_bucket_leaves_the_directory_unwritten(
        self, monkeypatch, tmp_path, aws
    ):
        def refuse(region, name):
            raise IDPConfigurationError("taken")

        monkeypatch.setattr(tf, "ensure_state_backend", refuse)
        with pytest.raises(IDPConfigurationError, match="taken"):
            _deploy(monkeypatch, tmp_path, terraform_state="s3")
        assert not tmp_path.exists() or not any(tmp_path.iterdir())

    def test_delete_keeps_the_state_bucket(self, monkeypatch, tmp_path, aws):
        _deploy(monkeypatch, tmp_path, terraform_state="s3")
        s3 = boto3.client("s3", region_name=REGION)
        s3.put_object(Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate", Body=b"{}")
        (tmp_path / tf.MANIFEST_NAME).write_text(json.dumps(MODULE))
        mod = tmp_path / ".terraform" / "modules" / "idp"
        (mod / tf.MANIFEST_NAME).write_text(json.dumps(MODULE))

        def run(cmd, **_):
            out = "{}" if cmd[1] == "show" else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")

        monkeypatch.setattr(tf.subprocess, "run", run)
        IDPClient(stack_name=STACK, region=REGION).stack.delete_terraform(
            terraform_dir=str(tmp_path)
        )
        assert s3.get_object(Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate")
        assert (tmp_path / "backend.tf").exists()


# --------------------------------------------------------------------------------------
# `delete --terraform` repeats deploy's owner check before Terraform reads the state
# --------------------------------------------------------------------------------------

#: The account a foreign bucket belongs to in these tests.
FOREIGN = "210987654321"


def _owned_by(monkeypatch, owner):
    """Every S3 client made from here on answers ``HeadBucket`` as S3 does for
    a bucket of ``owner``: 403 when ``ExpectedBucketOwner`` names another
    account. moto ignores ``ExpectedBucketOwner``, so it is applied here.
    Returns the ``(operation, params)`` of every S3 call made."""
    real_client = boto3.client
    calls = []

    def record(model, params, **_):
        calls.append((model.name, dict(params)))

    def answer(model, params, **_):
        expected = params["headers"].get("x-amz-expected-bucket-owner")
        if model.name == "HeadBucket" and expected and expected != owner:
            return (
                None,
                {
                    "Error": {"Code": "403", "Message": "Forbidden"},
                    "ResponseMetadata": {"HTTPStatusCode": 403},
                },
            )
        return None

    def client(service, *a, **kw):
        made = real_client(service, *a, **kw)
        if service == "s3":
            made.meta.events.register("before-parameter-build.s3.*", record)
            made.meta.events.register("before-call.s3.*", answer)
        return made

    monkeypatch.setattr(boto3, "client", client)
    return calls


def _deployed_s3(monkeypatch, directory):
    """A directory an s3 deploy wrote, its module installed, with the binary
    replaced; returns the list the Terraform commands are recorded in."""
    _deploy(monkeypatch, directory, terraform_state="s3")
    boto3.client("s3", region_name=REGION).put_object(
        Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate", Body=b"{}"
    )
    mod = directory / ".terraform" / "modules" / "idp"
    (mod / tf.MANIFEST_NAME).write_text(json.dumps(MODULE))
    commands = []

    def run(cmd, **_):
        commands.append(cmd[1:])
        out = "{}" if cmd[1] == "show" else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(tf.subprocess, "run", run)
    return commands


def _delete(directory, **kw):
    return IDPClient(stack_name=STACK, region=REGION).stack.delete_terraform(
        terraform_dir=str(directory), **kw
    )


class TestDeleteChecksTheStateBucket:
    def test_a_bucket_of_another_account_is_refused_before_terraform_runs(
        self, monkeypatch, tmp_path, aws
    ):
        commands = _deployed_s3(monkeypatch, tmp_path)
        before = _root_files(tmp_path)
        calls = _owned_by(monkeypatch, FOREIGN)
        with pytest.raises(IDPConfigurationError, match="another account"):
            _delete(tmp_path, assume_role_arn=f"arn:aws:iam::{ACCOUNT}:role/r")
        assert commands == []  # no init, no destroy
        assert _root_files(tmp_path) == before  # main.tf not rewritten for the role
        assert calls == [
            ("HeadBucket", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT})
        ]

    def test_a_missing_bucket_is_refused_before_terraform_runs(
        self, monkeypatch, tmp_path, aws
    ):
        commands = _deployed_s3(monkeypatch, tmp_path)
        s3 = boto3.client("s3", region_name=REGION)
        s3.delete_object(Bucket=BUCKET, Key=f"{STACK}/terraform.tfstate")
        s3.delete_bucket_policy(Bucket=BUCKET)
        # Versioned: remove every version so the bucket can go.
        for v in s3.list_object_versions(Bucket=BUCKET).get("DeleteMarkers", []) + (
            s3.list_object_versions(Bucket=BUCKET).get("Versions", [])
        ):
            s3.delete_object(Bucket=BUCKET, Key=v["Key"], VersionId=v["VersionId"])
        s3.delete_bucket(Bucket=BUCKET)
        with pytest.raises(IDPConfigurationError, match="does not exist in account"):
            _delete(tmp_path)
        assert commands == []

    def test_the_callers_own_bucket_is_checked_then_used(
        self, monkeypatch, tmp_path, aws
    ):
        commands = _deployed_s3(monkeypatch, tmp_path)
        calls = _owned_by(monkeypatch, ACCOUNT)
        assert tf.verify_state_backend(tmp_path, REGION) == BUCKET
        calls.clear()
        result = _delete(tmp_path)
        assert result.status == "DESTROY_COMPLETE"
        assert calls[0] == (
            "HeadBucket",
            {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT},
        )
        # The OpenTofu floor check runs first and reads no state.
        assert [c[0] for c in commands[:2]] == ["version", "init"]
        assert ["destroy", "-auto-approve", "-input=false"] in commands

    def test_the_bucket_is_read_from_backend_tf_not_recomputed(self, tmp_path):
        # A directory deployed under one stack name and account keeps naming
        # its own bucket; that bucket is the one Terraform would read.
        tmp_path.joinpath(tf.BACKEND_FILE).write_text(
            tf.render_backend_tf(
                {
                    "bucket": "idp-tf-other-111122223333-eu-west-1",
                    "key": "other/terraform.tfstate",
                    "region": "eu-west-1",
                    "dynamodb_table": "idp-tf-lock-other",
                }
            )
        )
        s3 = MagicMock()
        s3.head_bucket.side_effect = ClientError(
            {"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadBucket"
        )
        sts = MagicMock()
        sts.get_caller_identity.return_value = {"Account": ACCOUNT}
        with pytest.raises(IDPConfigurationError, match="another account"):
            tf.verify_state_backend(tmp_path, REGION, s3=s3, sts=sts)
        s3.head_bucket.assert_called_once_with(
            Bucket="idp-tf-other-111122223333-eu-west-1", ExpectedBucketOwner=ACCOUNT
        )

    @pytest.mark.parametrize(
        "backend",
        [None, 'terraform {\n  backend "s3" {\n    bucket = "mine"\n  }\n}\n'],
        ids=["local-state", "user-written-backend"],
    )
    def test_no_idp_cli_backend_makes_no_aws_call(self, tmp_path, backend):
        if backend is not None:
            tmp_path.joinpath(tf.BACKEND_FILE).write_text(backend)
        s3, sts = MagicMock(), MagicMock()
        assert tf.verify_state_backend(tmp_path, REGION, s3=s3, sts=sts) is None
        assert s3.method_calls == [] and sts.method_calls == []

    def test_an_idp_cli_backend_naming_no_bucket_is_refused(self, tmp_path):
        tmp_path.joinpath(tf.BACKEND_FILE).write_text(
            f'{tf.ROOT_MARKER}\nterraform {{\n  backend "s3" {{\n  }}\n}}\n'
        )
        s3, sts = MagicMock(), MagicMock()
        with pytest.raises(IDPConfigurationError, match="names no state bucket"):
            tf.verify_state_backend(tmp_path, REGION, s3=s3, sts=sts)
        assert s3.method_calls == []

    def test_the_first_bucket_line_wins_as_it_does_for_terraform(self, tmp_path):
        # Terraform's init keeps the first of two `bucket` attributes.
        text = tf.render_backend_tf(
            {
                "bucket": "first-bucket",
                "key": "k",
                "region": REGION,
                "dynamodb_table": "t",
            }
        )
        text = text.replace(
            "    key ", '    bucket         = "second-bucket"\n    key ', 1
        )
        tmp_path.joinpath(tf.BACKEND_FILE).write_text(text)
        assert tf.read_managed_backend(tmp_path)["bucket"] == "first-bucket"

    def test_the_s3_client_uses_the_backends_region(self, monkeypatch, tmp_path):
        tmp_path.joinpath(tf.BACKEND_FILE).write_text(
            tf.render_backend_tf(
                {
                    "bucket": "b-eu",
                    "key": "k",
                    "region": "eu-west-1",
                    "dynamodb_table": "t",
                }
            )
        )
        made = []

        def client(service, region_name=None, **_):
            made.append((service, region_name))
            m = MagicMock()
            m.get_caller_identity.return_value = {"Account": ACCOUNT}
            return m

        monkeypatch.setattr(boto3, "client", client)
        assert tf.verify_state_backend(tmp_path, REGION) == "b-eu"
        assert ("s3", "eu-west-1") in made and ("sts", REGION) in made
