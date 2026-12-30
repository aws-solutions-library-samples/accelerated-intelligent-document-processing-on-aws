# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Terraform publish, deploy and delete: the logic behind `--terraform`.

Everything here is offline. `subprocess.run`, `shutil.which` and S3 are replaced,
so a test measures what the SDK decides and which commands it would run, never a
real binary or bucket.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from idp_sdk import IDPClient, default_terraform_pointer_url
from idp_sdk._core import terraform_adopt as adopt
from idp_sdk._core import terraform_deploy as tf
from idp_sdk.exceptions import IDPConfigurationError, IDPStackError

pytestmark = pytest.mark.unit


def _fresh_bucket_s3() -> MagicMock:
    """An S3 client double for a bucket with nothing in it yet: every read is
    ``NoSuchKey``, every listing is empty, and the service model is botocore's
    real one, so the conditional-write capability check sees the real API."""
    import botocore.session
    from botocore.exceptions import ClientError

    s3 = MagicMock()
    s3.get_object.side_effect = ClientError(
        {"Error": {"Code": "NoSuchKey", "Message": "absent"}}, "GetObject"
    )
    s3.get_paginator.return_value.paginate.return_value = [{}]
    s3.meta.service_model = botocore.session.get_session().get_service_model("s3")
    return s3


REGION = "us-west-2"
BUCKET = "tfspike-111122223333-us-west-2"

MANIFEST = {
    "formatVersion": 1,
    "version": "0.6.13",
    "parameters": {
        "AdminEmail": {
            "variable": "admin_email",
            "type": "String",
            "required": True,
            "sensitive": False,
        },
        "MaxConcurrentWorkflows": {
            "variable": "max_concurrent_workflows",
            "type": "Number",
            "required": False,
            "sensitive": False,
        },
        "SubnetIds": {
            "variable": "subnet_ids",
            "type": "List<AWS::EC2::Subnet::Id>",
            "required": False,
            "sensitive": False,
        },
        "AllowedCidrs": {
            "variable": "allowed_cidrs",
            "type": "CommaDelimitedList",
            "required": False,
            "sensitive": False,
        },
        "ApiKey": {
            "variable": "api_key",
            "type": "String",
            "required": False,
            "sensitive": True,
        },
    },
    "retainedAddresses": [
        "aws_s3_bucket.logging_bucket",
        "module.patternstack.aws_dynamodb_table.tracking",
        "aws_cloudwatch_log_group.never_created",
    ],
}


def _module_zip(manifest=MANIFEST) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("main.tf"), "# module\n")
        zf.writestr(zipfile.ZipInfo(tf.MANIFEST_NAME), json.dumps(manifest))
    return buf.getvalue()


# --------------------------------------------------------------------------------------
# URLs, keys and the pointer
# --------------------------------------------------------------------------------------


class TestUrlsAndPointer:
    def test_keys_sit_under_the_version_prefix_and_the_pointer_above_it(self):
        assert (
            tf.module_zip_key("idp", "0.6.13")
            == "idp/0.6.13/terraform/idp-terraform-0.6.13.zip"
        )
        assert tf.pointer_key("idp") == "idp/terraform/idp-terraform-latest.json"

    def test_module_url_is_https_s3_ending_zip(self):
        url = tf.s3_https_url(REGION, BUCKET, tf.module_zip_key("idp", "1.2.3"))
        assert url == (
            f"https://s3.us-west-2.amazonaws.com/{BUCKET}/"
            "idp/1.2.3/terraform/idp-terraform-1.2.3.zip"
        )
        assert url.endswith(".zip")

    def test_pointer_body(self):
        assert tf.build_pointer("1.2.3", "https://x/m.zip", "ab" * 32) == {
            "version": "1.2.3",
            "moduleUrl": "https://x/m.zip",
            "sha256": "ab" * 32,
        }

    def test_sha256_file_is_sha256sum_format(self):
        assert tf.sha256_file_body("cafe", "m.zip") == "cafe  m.zip\n"

    def test_default_pointer_mirrors_the_default_template_url(self):
        template = (
            "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/"
            "artifacts/genai-idp/idp-main.yaml"
        )
        assert default_terraform_pointer_url(template) == (
            "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/"
            "artifacts/genai-idp/terraform/idp-terraform-latest.json"
        )

    @pytest.mark.parametrize(
        "url,expected",
        [
            (
                "https://s3.us-west-2.amazonaws.com/b/k/m.zip",
                ("us-west-2", "b", "k/m.zip"),
            ),
            (
                "https://s3-eu-central-1.amazonaws.com/b/m.zip",
                ("eu-central-1", "b", "m.zip"),
            ),
            (
                "https://b.s3.ca-central-1.amazonaws.com/k/m.zip",
                ("ca-central-1", "b", "k/m.zip"),
            ),
            ("https://example.com/m.zip", None),
        ],
    )
    def test_parse_s3_https_url(self, url, expected):
        assert tf.parse_s3_https_url(url) == expected

    def test_module_source_uses_the_s3_getter_in_three_label_form(self):
        src = tf.terraform_module_source("https://s3.us-west-2.amazonaws.com/b/k/m.zip")
        assert src == "s3::https://s3-us-west-2.amazonaws.com/b/k/m.zip"
        assert len(src.removeprefix("s3::https://").split("/")[0].split(".")) == 3

    def test_module_source_leaves_other_urls_alone(self):
        assert tf.terraform_module_source("https://x.test/m.zip") == (
            "https://x.test/m.zip"
        )
        assert tf.terraform_module_source("s3::https://s3-a.amazonaws.com/b/k") == (
            "s3::https://s3-a.amazonaws.com/b/k"
        )


# --------------------------------------------------------------------------------------
# The zip
# --------------------------------------------------------------------------------------


def _tree(root: Path) -> None:
    (root / "modules" / "pattern").mkdir(parents=True)
    (root / "main.tf").write_text("a")
    (root / "modules" / "pattern" / "main.tf").write_text("b")
    (root / tf.MANIFEST_NAME).write_text("{}")
    (root / ".terraform" / "providers").mkdir(parents=True)
    (root / ".terraform" / "providers" / "big").write_text("x")
    (root / "modules" / "pattern" / ".build").mkdir()
    (root / "modules" / "pattern" / ".build" / "scratch").write_text("y")


class TestVariantNames:
    @pytest.mark.parametrize("variant", ["headless", "govcloud"])
    def test_variant_keys(self, variant):
        assert tf.module_zip_key("idp", "0.6.13", variant) == (
            f"idp/0.6.13/terraform/idp-terraform-{variant}-0.6.13.zip"
        )
        assert tf.pointer_key("idp", variant) == (
            f"idp/terraform/idp-terraform-{variant}-latest.json"
        )
        assert tf.variant_template_key("idp", variant) == f"idp/idp-{variant}.yaml"

    def test_the_standard_names_are_unchanged(self):
        assert tf.module_zip_key("idp", "1") == "idp/1/terraform/idp-terraform-1.zip"
        assert tf.pointer_key("idp") == "idp/terraform/idp-terraform-latest.json"
        assert tf.variant_template_key("idp") == "idp/idp-main.yaml"

    @pytest.mark.parametrize("variant", [None, "headless", "govcloud"])
    def test_default_pointer_selects_the_variant(self, variant):
        template = (
            "https://s3.us-east-1.amazonaws.com/rel/artifacts/genai-idp/idp-main.yaml"
        )
        stem = f"idp-terraform-{variant}" if variant else "idp-terraform"
        assert default_terraform_pointer_url(template, variant) == (
            f"https://s3.us-east-1.amazonaws.com/rel/artifacts/genai-idp/terraform/"
            f"{stem}-latest.json"
        )

    def test_upload_uses_the_variant_names(self, tmp_path):
        _tree(tmp_path)
        s3 = _fresh_bucket_s3()
        info = tf.upload_module(
            s3,
            module_dir=tmp_path,
            bucket=BUCKET,
            prefix="p",
            region=REGION,
            version="2",
            variant="headless",
        )
        keys = sorted(c.kwargs["Key"] for c in s3.put_object.call_args_list)
        assert keys == [
            "p/2/terraform/idp-terraform-headless-2.zip",
            "p/2/terraform/idp-terraform-headless-2.zip.sha256",
            "p/terraform/idp-terraform-headless-latest.json",
            "p/terraform/idp-terraform-headless-versions.json",
        ]
        assert info["moduleUrl"].endswith("idp-terraform-headless-2.zip")

    def test_unknown_variant_is_refused(self):
        with pytest.raises(IDPConfigurationError, match="unknown Terraform"):
            tf.pointer_key("idp", "minimal")

    def test_admin_email_is_ignored_by_a_module_without_admin_email(self, tmp_path):
        manifest = {
            "parameters": {
                k: v for k, v in MANIFEST["parameters"].items() if k != "AdminEmail"
            }
        }
        values = _write(tmp_path, manifest=manifest)
        assert "admin_email" not in values
        assert "admin_email" not in (tmp_path / "main.tf").read_text()


class TestZip:
    def test_same_files_give_the_same_bytes_whatever_the_mtime_or_order(self, tmp_path):
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        _tree(a)
        _tree(b)
        os.utime(b / "main.tf", (1_000_000_000, 1_000_000_000))
        assert tf.deterministic_module_zip(a) == tf.deterministic_module_zip(b)

    def test_entries_are_sorted_with_fixed_times_and_skip_caches(self, tmp_path):
        _tree(tmp_path)
        with zipfile.ZipFile(io.BytesIO(tf.deterministic_module_zip(tmp_path))) as zf:
            names = zf.namelist()
            assert names == sorted(names)
            assert names == [tf.MANIFEST_NAME, "main.tf", "modules/pattern/main.tf"]
            assert {i.date_time for i in zf.infolist()} == {(1980, 1, 1, 0, 0, 0)}

    def test_content_change_changes_the_bytes(self, tmp_path):
        _tree(tmp_path)
        before = tf.deterministic_module_zip(tmp_path)
        (tmp_path / "main.tf").write_text("changed")
        assert tf.deterministic_module_zip(tmp_path) != before

    def test_manifest_is_read_from_the_zip_root(self):
        assert tf.manifest_from_zip(_module_zip()) == MANIFEST

    def test_a_zip_without_a_manifest_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("main.tf", "")
        with pytest.raises(IDPConfigurationError, match=tf.MANIFEST_NAME):
            tf.manifest_from_zip(buf.getvalue())


# --------------------------------------------------------------------------------------
# Upload
# --------------------------------------------------------------------------------------


class TestUpload:
    def test_uploads_zip_checksum_and_pointer(self, tmp_path):
        _tree(tmp_path)
        s3 = _fresh_bucket_s3()
        info = tf.upload_module(
            s3,
            module_dir=tmp_path,
            bucket=BUCKET,
            prefix="tfspike",
            region=REGION,
            version="0.6.13",
        )
        puts = {c.kwargs["Key"]: c.kwargs for c in s3.put_object.call_args_list}
        zip_key = "tfspike/0.6.13/terraform/idp-terraform-0.6.13.zip"
        assert set(puts) == {
            zip_key,
            zip_key + ".sha256",
            "tfspike/terraform/idp-terraform-latest.json",
            "tfspike/terraform/idp-terraform-versions.json",
        }
        digest = hashlib.sha256(puts[zip_key]["Body"]).hexdigest()
        assert info["sha256"] == digest
        assert puts[zip_key + ".sha256"]["Body"].decode().startswith(digest + "  ")
        pointer = json.loads(
            puts["tfspike/terraform/idp-terraform-latest.json"]["Body"]
        )
        assert pointer == {
            "version": "0.6.13",
            "moduleUrl": f"https://s3.us-west-2.amazonaws.com/{BUCKET}/{zip_key}",
            "sha256": digest,
        }
        assert info["moduleUrl"] == pointer["moduleUrl"]
        assert all("ACL" not in kw for kw in puts.values())

    def test_public_applies_the_acl(self, tmp_path):
        _tree(tmp_path)
        s3 = _fresh_bucket_s3()
        tf.upload_module(
            s3,
            module_dir=tmp_path,
            bucket=BUCKET,
            prefix="p",
            region=REGION,
            version="1",
            public=True,
        )
        assert all(
            c.kwargs.get("ACL") == "public-read" for c in s3.put_object.call_args_list
        )


class TestTranslatorCommand:
    def test_online_translation_with_label_and_version(self, tmp_path):
        (tmp_path / "terraform" / "translator" / "idp_tf").mkdir(parents=True)
        (tmp_path / "terraform" / "translator" / "idp_tf" / "cli.py").write_text("")
        cmd, env = tf.translator_command(str(tmp_path), "t.yaml", "out", "cache", "9")
        assert cmd[1:4] == ["-m", "idp_tf.cli", "t.yaml"]
        assert "--offline" not in cmd
        assert cmd[cmd.index("--nested-cache") + 1] == "cache"
        assert cmd[cmd.index("--label-template") + 1] == "t.yaml"
        assert cmd[cmd.index("--version") + 1] == "9"
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(
            tmp_path / "terraform" / "translator"
        )

    def test_suppressions_come_from_the_checkouts_source_template(self, tmp_path):
        """The published template has no comments left, so the translator is
        pointed at the source template for the checkov skips it carries."""
        (tmp_path / "terraform" / "translator" / "idp_tf").mkdir(parents=True)
        (tmp_path / "terraform" / "translator" / "idp_tf" / "cli.py").write_text("")
        cmd, _ = tf.translator_command(str(tmp_path), "t.yaml", "out", "cache", "9")
        assert "--suppressions-source" not in cmd
        (tmp_path / "template.yaml").write_text("Resources: {}\n")
        cmd, _ = tf.translator_command(str(tmp_path), "t.yaml", "out", "cache", "9")
        assert cmd[cmd.index("--suppressions-source") + 1] == str(
            tmp_path / "template.yaml"
        )

    def test_missing_translator_is_refused(self, tmp_path):
        with pytest.raises(IDPConfigurationError, match="translator not found"):
            tf.translator_command(str(tmp_path), "t", "o", "c", "1")

    def test_a_missing_translator_dependency_is_named_before_running(
        self, tmp_path, monkeypatch
    ):
        """Without the terraform extra the translator would die with an import
        traceback in a subprocess; the SDK names the missing module and the fix."""
        (tmp_path / "terraform" / "translator" / "idp_tf").mkdir(parents=True)
        (tmp_path / "terraform" / "translator" / "idp_tf" / "cli.py").write_text("")
        real = tf.importlib.util.find_spec
        monkeypatch.setattr(
            tf.importlib.util,
            "find_spec",
            lambda name, *a: None if name == "samtranslator" else real(name, *a),
        )
        with pytest.raises(IDPConfigurationError, match=r"samtranslator.*terraform\]"):
            tf.translator_command(str(tmp_path), "t", "o", "c", "1")

    def test_translator_failure_is_raised(self, tmp_path, monkeypatch):
        (tmp_path / "terraform" / "translator" / "idp_tf").mkdir(parents=True)
        (tmp_path / "terraform" / "translator" / "idp_tf" / "cli.py").write_text("")
        monkeypatch.setattr(
            tf.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"),
        )
        with pytest.raises(IDPStackError, match="boom"):
            tf.translate_published_template(
                str(tmp_path), "t.yaml", str(tmp_path / "w"), "1"
            )


# --------------------------------------------------------------------------------------
# Parameter mapping
# --------------------------------------------------------------------------------------


class TestParameterMapping:
    def test_types_are_converted(self):
        out = tf.map_parameters(
            {
                "MaxConcurrentWorkflows": "50",
                "SubnetIds": "subnet-1, subnet-2",
                "AllowedCidrs": "",
                "AdminEmail": "a@example.com",
            },
            MANIFEST,
        )
        assert out == {
            "max_concurrent_workflows": 50,
            "subnet_ids": ["subnet-1", "subnet-2"],
            "allowed_cidrs": [],
            "admin_email": "a@example.com",
        }

    def test_fractional_number(self):
        out = tf.map_parameters({"MaxConcurrentWorkflows": "2.5"}, MANIFEST)
        assert out["max_concurrent_workflows"] == 2.5

    def test_non_numeric_number_is_refused(self):
        with pytest.raises(IDPConfigurationError, match="Number"):
            tf.map_parameters({"MaxConcurrentWorkflows": "lots"}, MANIFEST)

    def test_unknown_names_are_refused_together(self):
        with pytest.raises(IDPConfigurationError) as exc:
            tf.map_parameters({"Nope": "1", "Also": "2", "AdminEmail": "x"}, MANIFEST)
        assert "Also, Nope" in str(exc.value)

    def test_required_missing(self):
        assert tf.missing_required({"stack_name": "s"}, MANIFEST) == ["AdminEmail"]
        assert tf.missing_required({"admin_email": "a"}, MANIFEST) == []


# --------------------------------------------------------------------------------------
# Root configuration
# --------------------------------------------------------------------------------------

MODULE_URL = f"https://s3.us-west-2.amazonaws.com/{BUCKET}/p/1/terraform/m.zip"
ROLE = "arn:aws:iam::123456789012:role/idp-tf-deployer"


def _write(directory, **kw):
    args = dict(
        region=REGION,
        module_url=MODULE_URL,
        stack_name="tfidp",
        admin_email="a@example.com",
        parameters={},
        manifest=MANIFEST,
    )
    args.update(kw)
    return tf.write_root_config(directory, **args)


class TestRootConfig:
    def test_writes_main_tf_and_tfvars(self, tmp_path):
        values = _write(
            tmp_path, parameters={"MaxConcurrentWorkflows": "7", "ApiKey": "${x}"}
        )
        main = (tmp_path / "main.tf").read_text()
        assert main.startswith(tf.ROOT_MARKER)
        assert 'provider "aws" {\n  region = "us-west-2"' in main
        assert 'provider "awscc" {\n  region = "us-west-2"' in main
        assert (
            'source                   = "s3::https://s3-us-west-2.amazonaws.com/'
            f'{BUCKET}/p/1/terraform/m.zip"'
        ) in main
        assert 'variable "max_concurrent_workflows" {\n  type = number' in main
        assert 'variable "api_key" {\n  type      = string\n  sensitive = true' in main
        assert "  stack_name               = var.stack_name" in main
        assert 'backend "' not in main
        tfvars = (tmp_path / "terraform.tfvars").read_text()
        assert 'stack_name               = "tfidp"' in tfvars
        assert "max_concurrent_workflows = 7" in tfvars
        # A template sequence is escaped, so Terraform reads it literally.
        assert 'api_key                  = "$${x}"' in tfvars
        assert tf.parse_tfvars(tfvars) == values
        assert values["api_key"] == "${x}"
        assert (tmp_path / "terraform.tfvars").stat().st_mode & 0o077 == 0

    def test_list_values_render_as_hcl_lists(self, tmp_path):
        _write(tmp_path, parameters={"SubnetIds": "s-1,s-2"})
        assert (
            'subnet_ids  = ["s-1", "s-2"]'
            in (tmp_path / "terraform.tfvars").read_text()
        )
        assert "type = list(string)" in (tmp_path / "main.tf").read_text()

    def test_refuses_to_overwrite_a_foreign_main_tf(self, tmp_path):
        (tmp_path / "main.tf").write_text('terraform { backend "s3" {} }\n')
        with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
            _write(tmp_path)
        assert "backend" in (tmp_path / "main.tf").read_text()
        assert not (tmp_path / "terraform.tfvars").exists()

    def test_rewrites_its_own_main_tf_and_keeps_earlier_values(self, tmp_path):
        _write(tmp_path, parameters={"MaxConcurrentWorkflows": "7"})
        values = _write(tmp_path, admin_email=None, parameters={"SubnetIds": "s-1"})
        assert values == {
            "stack_name": "tfidp",
            "admin_email": "a@example.com",
            "max_concurrent_workflows": 7,
            "subnet_ids": ["s-1"],
        }

    def test_a_renamed_variable_keeps_its_value(self, tmp_path):
        """Values are remembered by CloudFormation name, so a module that
        renames the variable still receives the earlier value."""
        _write(tmp_path, parameters={"MaxConcurrentWorkflows": "7"})
        assert (
            json.loads((tmp_path / tf.PARAMETERS_FILE).read_text())[
                "MaxConcurrentWorkflows"
            ]
            == 7
        )
        renamed = json.loads(json.dumps(MANIFEST))
        renamed["parameters"]["MaxConcurrentWorkflows"]["variable"] = "max_workflows"
        values = _write(tmp_path, admin_email=None, manifest=renamed)
        assert values["max_workflows"] == 7
        assert "max_concurrent_workflows" not in values
        assert (tmp_path / tf.PARAMETERS_FILE).stat().st_mode & 0o077 == 0

    def test_a_parameter_the_new_module_lacks_is_dropped_with_a_warning(
        self, tmp_path, caplog
    ):
        _write(tmp_path, parameters={"MaxConcurrentWorkflows": "7"})
        smaller = json.loads(json.dumps(MANIFEST))
        del smaller["parameters"]["MaxConcurrentWorkflows"]
        with caplog.at_level("WARNING"):
            values = _write(tmp_path, admin_email=None, manifest=smaller)
        assert "max_concurrent_workflows" not in values
        assert "MaxConcurrentWorkflows" in caplog.text

    def test_a_required_name_missing_is_refused(self, tmp_path):
        with pytest.raises(IDPConfigurationError, match="AdminEmail"):
            _write(tmp_path, admin_email=None)
        assert not (tmp_path / "main.tf").exists()

    def test_unknown_parameter_writes_nothing(self, tmp_path):
        with pytest.raises(IDPConfigurationError, match="Bogus"):
            _write(tmp_path, parameters={"Bogus": "1"})
        assert not (tmp_path / "main.tf").exists()

    def test_no_role_writes_no_assume_role_block(self, tmp_path):
        _write(tmp_path)
        assert "assume_role" not in (tmp_path / "main.tf").read_text()

    def test_a_role_goes_into_both_providers_in_each_ones_syntax(self, tmp_path):
        """A block for aws, an object attribute for awscc. The real-validate
        check of this text is scripts/tests/test_terraform_assume_role_validate.py."""
        _write(tmp_path, assume_role_arn=ROLE)
        main = (tmp_path / "main.tf").read_text()
        assert (
            'provider "aws" {\n  region = "us-west-2"\n  assume_role {\n'
            f'    role_arn = "{ROLE}"\n  }}\n}}'
        ) in main
        assert (
            'provider "awscc" {\n  region = "us-west-2"\n  assume_role = {\n'
            f'    role_arn = "{ROLE}"\n  }}\n}}'
        ) in main

    def test_a_malformed_role_is_refused_and_writes_nothing(self, tmp_path):
        with pytest.raises(IDPConfigurationError, match="not an IAM role ARN"):
            _write(tmp_path, assume_role_arn="arn:aws:iam::123456789012:user/x")
        assert not (tmp_path / "main.tf").exists()

    def test_set_assume_role_rewrites_only_the_provider_blocks(self, tmp_path):
        _write(tmp_path)
        before = (tmp_path / "main.tf").read_text()
        tf.set_assume_role(tmp_path / "main.tf", ROLE, REGION)
        after = (tmp_path / "main.tf").read_text()
        assert after == before.replace(
            tf.render_provider_blocks(REGION), tf.render_provider_blocks(REGION, ROLE)
        )
        assert after.count(f'role_arn = "{ROLE}"') == 2
        # Idempotent, and replaceable by another role.
        tf.set_assume_role(tmp_path / "main.tf", ROLE + "2", REGION)
        again = (tmp_path / "main.tf").read_text()
        assert again == before.replace(
            tf.render_provider_blocks(REGION),
            tf.render_provider_blocks(REGION, ROLE + "2"),
        )

    def test_set_assume_role_keeps_the_recorded_region(self, tmp_path):
        _write(tmp_path)
        tf.set_assume_role(tmp_path / "main.tf", ROLE)
        main = (tmp_path / "main.tf").read_text()
        assert main.count(f"region = {json.dumps(REGION)}") == 2

    def test_set_assume_role_refuses_another_region(self, tmp_path):
        _write(tmp_path)
        before = (tmp_path / "main.tf").read_text()
        with pytest.raises(IDPConfigurationError, match=f"deploys to {REGION}"):
            tf.set_assume_role(tmp_path / "main.tf", ROLE, "eu-central-1")
        assert (tmp_path / "main.tf").read_text() == before

    def test_set_assume_role_refuses_a_foreign_main_tf(self, tmp_path):
        (tmp_path / "main.tf").write_text('provider "aws" {}\n')
        with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
            tf.set_assume_role(tmp_path / "main.tf", ROLE, REGION)

    def test_another_deployments_directory_is_refused(self, tmp_path):
        _write(tmp_path)
        with pytest.raises(IDPConfigurationError, match="'tfidp'"):
            _write(tmp_path, stack_name="other")


TAGGED_MANIFEST = {**MANIFEST, "tagsVariable": "tags"}

#: ``main.tf`` for ``_write(tmp_path)`` as idp-cli wrote it before the module had
#: a tags input; a deploy that passes no tags must still write exactly this.
UNTAGGED_MAIN_TF = f"""{tf.ROOT_MARKER}
# Rewritten on every deploy; put your own configuration (a backend block,
# for example) in another .tf file in this directory.

terraform {{
  required_providers {{
    aws   = {{ source = "hashicorp/aws" }}
    awscc = {{ source = "hashicorp/awscc" }}
  }}
}}

provider "aws" {{
  region = "us-west-2"
}}

provider "awscc" {{
  region = "us-west-2"
}}

variable "admin_email" {{
  type = string
}}

variable "stack_name" {{
  type = string
}}

module "idp" {{
  source      = "s3::https://s3-us-west-2.amazonaws.com/{BUCKET}/p/1/terraform/m.zip"
  admin_email = var.admin_email
  stack_name  = var.stack_name
}}
"""


class TestTags:
    def test_no_tags_writes_the_file_it_always_wrote(self, tmp_path):
        values = _write(tmp_path, manifest=TAGGED_MANIFEST)
        assert (tmp_path / "main.tf").read_text() == UNTAGGED_MAIN_TF
        assert "tags" not in (tmp_path / "terraform.tfvars").read_text()
        assert values.tags == {} and not values.tags_kept

    def test_tags_reach_the_module_and_the_aws_default_tags(self, tmp_path):
        tags = {"CostCenter": "42", "Owner": "team a"}
        values = _write(tmp_path, manifest=TAGGED_MANIFEST, tags=tags)
        main = (tmp_path / "main.tf").read_text()
        assert (
            'provider "aws" {\n  region = "us-west-2"\n  default_tags {\n'
            "    tags = var.tags\n  }\n}"
        ) in main
        assert 'provider "awscc" {\n  region = "us-west-2"\n}' in main
        assert 'variable "tags" {\n  type = map(string)\n}' in main
        assert "  tags        = var.tags\n}" in main
        tfvars = tf.parse_tfvars((tmp_path / "terraform.tfvars").read_text())
        assert tfvars["tags"] == tags
        # Tags are not a parameter: they are kept out of the parameter record.
        assert "tags" not in values
        assert "tags" not in json.loads((tmp_path / tf.PARAMETERS_FILE).read_text())

    def test_a_later_deploy_without_tags_keeps_them(self, tmp_path, caplog):
        _write(tmp_path, manifest=TAGGED_MANIFEST, tags={"Owner": "a"})
        with caplog.at_level("INFO"):
            values = _write(tmp_path, admin_email=None, manifest=TAGGED_MANIFEST)
        assert values.tags == {"Owner": "a"} and values.tags_kept
        assert "Keeping the previous deploy's tags (Owner)" in caplog.text
        assert "Variable tags" not in caplog.text
        assert "default_tags" in (tmp_path / "main.tf").read_text()

    def test_passed_tags_replace_and_empty_tags_remove(self, tmp_path):
        _write(tmp_path, manifest=TAGGED_MANIFEST, tags={"Owner": "a", "Team": "t"})
        values = _write(
            tmp_path, admin_email=None, manifest=TAGGED_MANIFEST, tags={"Owner": "b"}
        )
        assert values.tags == {"Owner": "b"} and not values.tags_kept
        _write(tmp_path, manifest=TAGGED_MANIFEST, tags={})
        assert (tmp_path / "main.tf").read_text() == UNTAGGED_MAIN_TF
        assert "tags" not in tf.parse_tfvars(
            (tmp_path / "terraform.tfvars").read_text()
        )

    def test_a_module_without_a_tags_input_refuses_tags_and_writes_nothing(
        self, tmp_path
    ):
        with pytest.raises(IDPConfigurationError, match="no tags input"):
            _write(tmp_path, tags={"Owner": "a"})
        assert not (tmp_path / "main.tf").exists()
        assert not (tmp_path / "terraform.tfvars").exists()

    def test_kept_tags_are_refused_by_a_module_without_a_tags_input(self, tmp_path):
        _write(tmp_path, manifest=TAGGED_MANIFEST, tags={"Owner": "a"})
        before = (tmp_path / "main.tf").read_text()
        with pytest.raises(IDPConfigurationError, match="previous deploy has tags"):
            _write(tmp_path, admin_email=None)
        assert (tmp_path / "main.tf").read_text() == before

    def test_more_tags_than_an_s3_object_takes_are_refused(self, tmp_path):
        tags = {f"k{i}": "v" for i in range(11)}
        with pytest.raises(IDPConfigurationError, match="at most 10"):
            _write(tmp_path, manifest=TAGGED_MANIFEST, tags=tags)
        assert not (tmp_path / "main.tf").exists()
        tags.pop("k0")
        assert len(_write(tmp_path, manifest=TAGGED_MANIFEST, tags=tags).tags) == 10

    def test_set_assume_role_keeps_the_default_tags(self, tmp_path):
        _write(tmp_path, manifest=TAGGED_MANIFEST, tags={"Owner": "a"})
        tf.set_assume_role(tmp_path / "main.tf", ROLE, REGION)
        main = (tmp_path / "main.tf").read_text()
        assert main.count(f'role_arn = "{ROLE}"') == 2
        assert "  default_tags {\n    tags = var.tags\n  }" in main


# --------------------------------------------------------------------------------------
# Retained addresses and state
# --------------------------------------------------------------------------------------

STATE_LIST = [
    "module.idp.aws_s3_bucket.logging_bucket",
    "module.idp.aws_s3_bucket.input_bucket",
    'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
    'module.idp.module.patternstack.aws_dynamodb_table.tracking["b"]',
    "module.idp.data.aws_region.current",
]

STATE = {
    "values": {
        "root_module": {
            "child_modules": [
                {
                    "address": "module.idp",
                    "resources": [
                        {
                            "address": "module.idp.aws_s3_bucket.logging_bucket",
                            "mode": "managed",
                            "type": "aws_s3_bucket",
                            "values": {"bucket": "tfidp-logging"},
                        },
                        {
                            "address": "module.idp.aws_s3_bucket.input_bucket",
                            "mode": "managed",
                            "type": "aws_s3_bucket",
                            "values": {"bucket": "tfidp-input"},
                        },
                        {
                            "address": "module.idp.awscc_s3_bucket.output",
                            "mode": "managed",
                            "type": "awscc_s3_bucket",
                            "values": {"bucket_name": "tfidp-output"},
                        },
                        {
                            "address": "module.idp.aws_s3_bucket.cfn_bridge",
                            "mode": "managed",
                            "type": "aws_s3_bucket",
                            "values": {
                                "bucket": "tfidp-cfnbridge-1",
                                "force_destroy": True,
                            },
                        },
                    ],
                    "child_modules": [
                        {
                            "resources": [
                                {
                                    "address": 'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
                                    "mode": "managed",
                                    "type": "aws_dynamodb_table",
                                    "values": {"name": "tfidp-tracking-a"},
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    }
}


class TestRetained:
    def test_prefixes_matches_every_instance_and_skips_absent(self):
        remove, absent = tf.retained_state_addresses(
            MANIFEST["retainedAddresses"], STATE_LIST
        )
        assert remove == [
            "module.idp.aws_s3_bucket.logging_bucket",
            'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
            'module.idp.module.patternstack.aws_dynamodb_table.tracking["b"]',
        ]
        assert absent == ["module.idp.aws_cloudwatch_log_group.never_created"]

    def test_unprefixed_state_entries_do_not_match(self):
        remove, absent = tf.retained_state_addresses(
            ["aws_s3_bucket.logging_bucket"], ["aws_s3_bucket.logging_bucket"]
        )
        assert remove == []
        assert absent == ["module.idp.aws_s3_bucket.logging_bucket"]

    def test_strip_instance_keys(self):
        assert tf.strip_instance_keys('module.a[0].x.y["k[1]"]') == "module.a.x.y"

    def test_buckets_to_empty_leave_out_retained_ones(self):
        buckets = tf.state_buckets(
            STATE, exclude=["module.idp.aws_s3_bucket.logging_bucket"]
        )
        assert [b["bucket_name"] for b in buckets] == ["tfidp-input", "tfidp-output"]

    def test_buckets_to_empty_leave_out_the_custom_resource_bridge_buckets(self):
        """The bridge buckets hold each custom resource's physical ID until its
        Delete runs; emptying one first sends every Delete in that module
        without its ID. The fixture has the shape and the four bridge buckets
        (root and three child modules, all ``force_destroy``) of a real
        deployment's state."""
        bridges = [
            ("module.idp", "tfidp-cfnbridge-1"),
            ("module.idp.module.documentkb[0]", "tfidp-documentkb-cfnbridge-2"),
            ("module.idp.module.patternstack", "tfidp-patternsta-cfnbridge-3"),
            (
                "module.idp.module.multidocdiscoverystack",
                "tfidp-multidocdi-cfnbridge-4",
            ),
        ]
        children = [
            {
                "address": module,
                "resources": [
                    {
                        "address": f"{module}.aws_s3_bucket.cfn_bridge",
                        "mode": "managed",
                        "type": "aws_s3_bucket",
                        "values": {"bucket": name, "force_destroy": True},
                    },
                    {
                        "address": f"{module}.aws_s3_bucket.data",
                        "mode": "managed",
                        "type": "aws_s3_bucket",
                        "values": {"bucket": f"{name}-data", "force_destroy": False},
                    },
                ],
            }
            for module, name in bridges
        ]
        state = {"values": {"root_module": {"child_modules": children}}}
        names = [b["bucket_name"] for b in tf.state_buckets(state)]
        assert names == [f"{name}-data" for _, name in bridges]

    def test_report_has_the_cloudformation_shape(self):
        remove, _ = tf.retained_state_addresses(
            MANIFEST["retainedAddresses"], STATE_LIST
        )
        report = tf.retained_report(STATE, remove)
        assert set(report) == {
            "dynamodb_tables",
            "log_groups",
            "s3_buckets",
            "other",
            "service_log_groups",
        }
        assert [r["physical_id"] for r in report["s3_buckets"]] == ["tfidp-logging"]
        assert [r["physical_id"] for r in report["dynamodb_tables"]] == [
            "tfidp-tracking-a"
        ]


def _state(*resources):
    return {
        "values": {
            "root_module": {
                "child_modules": [
                    {
                        "address": "module.idp",
                        "resources": [{"mode": "managed", **r} for r in resources],
                    }
                ]
            }
        }
    }


def _res(tf_type, label, **values):
    return {
        "address": f"module.idp.{tf_type}.{label}",
        "type": tf_type,
        "values": values,
    }


class TestRetainedReportNames:
    @pytest.mark.parametrize(
        "tf_type", ["awscc_apigateway_account", "aws_api_gateway_account"]
    )
    def test_the_api_gateway_account_setting_is_named_for_what_it_is(self, tf_type):
        role = "arn:aws:iam::123456789012:role/tfidp-apigw-cw"
        account = _res(tf_type, "acct", id="Wq3x9", cloudwatch_role_arn=role)
        report = tf.retained_report(_state(account), [account["address"]])
        [entry] = report["other"]
        assert entry["physical_id"] == "Wq3x9"
        assert entry["display_name"] == (
            f"API Gateway account settings for this Region (CloudWatch Logs role {role})"
        )

    @pytest.mark.parametrize("tf_type", ["awscc_kms_key", "aws_kms_key"])
    def test_the_kms_key_says_why_it_was_kept(self, tf_type):
        key_id = "1234abcd-12ab-34cd-56ef-1234567890ab"
        key = _res(tf_type, "customer_managed_encryption_key", id=key_id, key_id=key_id)
        [entry] = tf.retained_report(_state(key), [key["address"]])["other"]
        assert entry["physical_id"] == key_id
        assert entry["type"] == tf_type
        assert entry["display_name"] == (
            f"KMS key {key_id}, which encrypts the retained buckets"
        )

    def test_a_named_resource_gets_no_display_name(self):
        role = _res("aws_iam_role", "r", name="tfidp-role")
        [entry] = tf.retained_report(_state(role), [role["address"]])["other"]
        assert entry["physical_id"] == "tfidp-role"
        assert "display_name" not in entry


class TestServiceLogGroups:
    def test_a_function_without_a_declared_group_leaves_lambdas_default(self):
        # The provider computes log_group to the default when none is set; both
        # the computed value and an absent block mean the default group.
        computed = _res(
            "aws_lambda_function",
            "a",
            function_name="tfidp-a",
            logging_config=[{"log_group": "/aws/lambda/tfidp-a"}],
        )
        absent = _res("aws_lambda_function", "b", function_name="tfidp-b")
        groups = tf.service_log_groups(_state(computed, absent))
        assert [(g["physical_id"], g["created_for"]) for g in groups] == [
            ("/aws/lambda/tfidp-a", [computed["address"]]),
            ("/aws/lambda/tfidp-b", [absent["address"]]),
        ]
        assert all(g["status"] == "NOT_MANAGED" for g in groups)

    def test_a_declared_group_is_destroyed_so_it_is_not_listed(self):
        fn = _res(
            "aws_lambda_function",
            "a",
            function_name="tfidp-a",
            logging_config=[{"log_group": "/aws/lambda/tfidp-a"}],
        )
        lg = _res("aws_cloudwatch_log_group", "a", name="/aws/lambda/tfidp-a")
        other = _res(
            "aws_lambda_function",
            "b",
            function_name="tfidp-b",
            logging_config=[{"log_group": "/tfidp/lambda/b"}],
        )
        declared = _res("aws_cloudwatch_log_group", "b", name="/tfidp/lambda/b")
        assert tf.service_log_groups(_state(fn, lg, other, declared)) == []

    def test_a_group_named_elsewhere_is_not_the_deployments(self):
        fn = _res(
            "aws_lambda_function",
            "a",
            function_name="tfidp-a",
            logging_config=[{"log_group": "/somebody/else"}],
        )
        assert tf.service_log_groups(_state(fn)) == []

    def test_a_retained_function_keeps_its_group(self):
        fn = _res("aws_lambda_function", "a", function_name="tfidp-a")
        assert tf.service_log_groups(_state(fn), [fn["address"]]) == []

    def test_codebuild_default_group_unless_logging_is_off_or_declared(self):
        default = _res("aws_codebuild_project", "a", name="tfidp-a")
        off = _res(
            "aws_codebuild_project",
            "b",
            name="tfidp-b",
            logs_config=[{"cloudwatch_logs": [{"status": "DISABLED"}]}],
        )
        named = _res(
            "aws_codebuild_project",
            "c",
            name="tfidp-c",
            logs_config=[
                {"cloudwatch_logs": [{"status": "ENABLED", "group_name": "/t/c"}]}
            ],
        )
        lg = _res("aws_cloudwatch_log_group", "c", name="/t/c")
        groups = tf.service_log_groups(_state(default, off, named, lg))
        assert [g["physical_id"] for g in groups] == ["/aws/codebuild/tfidp-a"]

    def test_a_crawler_writes_its_streams_to_glues_shared_group(self):
        config = _res(
            "awscc_glue_security_configuration",
            "s",
            name="tfidp-sec",
            encryption_configuration={
                "s3_encryptions": [{"s3_encryption_mode": "SSE-KMS"}],
                "cloudwatch_encryption": None,
            },
        )
        crawlers = [
            _res(
                "awscc_glue_crawler",
                label,
                name=f"tfidp-{label}",
                role="tfidp-crawler-role",
                crawler_security_configuration="tfidp-sec",
            )
            for label in ("one", "two")
        ]
        [group] = tf.service_log_groups(_state(config, *crawlers))
        assert group["physical_id"] == "/aws-glue/crawlers"
        assert group["shared"] is True
        assert group["log_streams"] == ["tfidp-one", "tfidp-two"]

    def test_a_crawler_with_encrypted_logs_has_its_own_group(self):
        config = _res(
            "awscc_glue_security_configuration",
            "s",
            name="tfidp-sec",
            encryption_configuration={
                "cloudwatch_encryption": {"cloudwatch_encryption_mode": "SSE-KMS"}
            },
        )
        crawler = _res(
            "awscc_glue_crawler",
            "c",
            name="tfidp-c",
            role="arn:aws:iam::123456789012:role/service-role/tfidp-crawler",
            crawler_security_configuration="tfidp-sec",
        )
        [group] = tf.service_log_groups(_state(config, crawler))
        assert group["physical_id"] == "/aws-glue/crawlers-role/tfidp-crawler-tfidp-sec"
        assert group["shared"] is False
        assert "log_streams" not in group

    def test_disabled_log_encryption_means_the_shared_group(self):
        config = _res(
            "awscc_glue_security_configuration",
            "s",
            name="tfidp-sec",
            encryption_configuration={
                "cloudwatch_encryption": {"cloudwatch_encryption_mode": "DISABLED"}
            },
        )
        crawler = _res(
            "awscc_glue_crawler",
            "c",
            name="tfidp-c",
            role="tfidp-crawler",
            crawler_security_configuration="tfidp-sec",
        )
        [group] = tf.service_log_groups(_state(config, crawler))
        assert group["physical_id"] == "/aws-glue/crawlers"

    def test_an_awscc_log_group_counts_as_declared(self):
        fn = _res("aws_lambda_function", "a", function_name="tfidp-a")
        lg = _res("awscc_logs_log_group", "a", log_group_name="/aws/lambda/tfidp-a")
        assert tf.service_log_groups(_state(fn, lg)) == []

    def test_a_log_group_read_as_data_is_not_declared(self):
        fn = _res("aws_lambda_function", "a", function_name="tfidp-a")
        data = dict(
            _res("aws_cloudwatch_log_group", "a", name="/aws/lambda/tfidp-a"),
            mode="data",
        )
        state = _state(fn)
        state["values"]["root_module"]["child_modules"][0]["resources"].append(data)
        assert [g["physical_id"] for g in tf.service_log_groups(state)] == [
            "/aws/lambda/tfidp-a"
        ]

    def test_groups_are_listed_by_name(self):
        late = _res("aws_lambda_function", "z", function_name="tfidp-z")
        early = _res("aws_lambda_function", "a", function_name="tfidp-a")
        groups = tf.service_log_groups(_state(late, early))
        assert [g["physical_id"] for g in groups] == [
            "/aws/lambda/tfidp-a",
            "/aws/lambda/tfidp-z",
        ]

    def test_the_aws_provider_crawler_reads_security_configuration(self):
        config = _res(
            "aws_glue_security_configuration",
            "s",
            name="tfidp-sec",
            encryption_configuration=[
                {"cloudwatch_encryption": [{"cloudwatch_encryption_mode": "SSE-KMS"}]}
            ],
        )
        crawler = _res(
            "aws_glue_crawler",
            "c",
            name="tfidp-c",
            role="tfidp-crawler",
            security_configuration="tfidp-sec",
        )
        [group] = tf.service_log_groups(_state(config, crawler))
        assert group["physical_id"] == "/aws-glue/crawlers-role/tfidp-crawler-tfidp-sec"
        assert group["created_for"] == [crawler["address"]]

    def test_a_function_read_as_data_is_not_reported(self):
        fn = dict(
            _res("aws_lambda_function", "a", function_name="tfidp-a"), mode="data"
        )
        assert tf.service_log_groups(_state(fn)) == []

    def test_codebuild_naming_its_default_group_is_still_the_services(self):
        project = _res(
            "aws_codebuild_project",
            "a",
            name="tfidp-a",
            logs_config=[
                {
                    "cloudwatch_logs": [
                        {"status": "ENABLED", "group_name": "/aws/codebuild/tfidp-a"}
                    ]
                }
            ],
        )
        groups = tf.service_log_groups(_state(project))
        assert [g["physical_id"] for g in groups] == ["/aws/codebuild/tfidp-a"]

    def test_the_delete_report_leaves_out_a_retained_functions_group(self):
        kept = _res("aws_lambda_function", "k", function_name="tfidp-k")
        gone = _res("aws_lambda_function", "g", function_name="tfidp-g")
        report = tf.retained_report(_state(kept, gone), [kept["address"]])
        assert [g["physical_id"] for g in report["service_log_groups"]] == [
            "/aws/lambda/tfidp-g"
        ]

    def test_the_delete_report_carries_them(self):
        fn = _res("aws_lambda_function", "a", function_name="tfidp-a")
        report = tf.retained_report(_state(fn), [])
        assert [g["physical_id"] for g in report["service_log_groups"]] == [
            "/aws/lambda/tfidp-a"
        ]


# --------------------------------------------------------------------------------------
# The SDK operations, with the binary and AWS replaced
# --------------------------------------------------------------------------------------


#: Terraform's report of an adopted object that no longer exists, in the shape
#: a real upgrade printed it (diagnostic frame, wrapped, colour codes).
VANISHED_PLAN_OUTPUT = (
    "\x1b[31m\u2577\x1b[0m\n"
    "\u2502 \x1b[31mError: \x1b[0mCannot import non-existent remote object\n"
    "\u2502 \n"
    "\u2502 While attempting to import an existing object to\n"
    '\u2502 "module.idp.aws_sqs_queue.queue",\n'
    "\u2502 the provider detected that no object exists with the given id. Only\n"
    "\u2502 pre-existing objects can be imported; check that the id is correct and that\n"
    "\u2502 it is associated with the provider's configured region or endpoint, or use\n"
    '\u2502 "terraform apply" to create a new remote object for this resource.\n'
    "\u2575\n"
)


class _Calls:
    def __init__(self, outputs=None):
        self.cmds = []
        self.outputs = outputs or {}

    def __call__(self, cmd, **kwargs):
        self.cmds.append(cmd[1:])
        key = " ".join(cmd[1:])
        return subprocess.CompletedProcess(cmd, 0, self.outputs.get(key, ""), "")


class _StatefulCalls(_Calls):
    """``_Calls`` holding a state that ``state rm`` and ``state push`` change, as
    Terraform's do, and failing the step named by ``fail`` (``plan``, ``show`` or
    ``apply``)."""

    def __init__(self, outputs, state):
        super().__init__(outputs)
        self.state = json.loads(json.dumps(state))
        self.fail = None

    def addresses(self):
        return sorted(
            f"{r['module']}.{r['type']}.{r['name']}" for r in self.state["resources"]
        )

    def __call__(self, cmd, **kwargs):
        args = cmd[1:]
        if args[:2] == ["state", "pull"]:
            self.cmds.append(args)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.state), "")
        if args[:2] == ["state", "rm"]:
            self.cmds.append(args)
            gone = set(args[2:])
            self.state["resources"] = [
                r
                for r in self.state["resources"]
                if f"{r['module']}.{r['type']}.{r['name']}" not in gone
            ]
            self.state["serial"] += 1
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if args[:2] == ["state", "push"]:
            self.cmds.append(args)
            if self.fail == "push":
                return subprocess.CompletedProcess(cmd, 1, "", "lock held")
            pushed = json.loads(Path(args[2]).read_text())
            if (
                pushed["lineage"] != self.state["lineage"]
                or pushed["serial"] <= self.state["serial"]
            ):
                return subprocess.CompletedProcess(cmd, 1, "", "serial too low")
            self.state = pushed
            return subprocess.CompletedProcess(cmd, 0, "", "")
        step = {"plan": "plan", "show": "show", "apply": "apply"}.get(args[0])
        if step and step == self.fail:
            self.cmds.append(args)
            return subprocess.CompletedProcess(cmd, 1, "Error: refused\n", "refused")
        return super().__call__(cmd, **kwargs)


class _LocalInit(_Calls):
    """``_Calls`` whose ``init`` writes the modules.json Terraform writes for
    ``source = "./.idp-module"``."""

    def __init__(self, directory: Path, outputs=None):
        super().__init__(outputs or {SHOW_PLAN: json.dumps({"resource_changes": []})})
        self.directory = directory

    def __call__(self, cmd, **kwargs):
        if cmd[1:2] == ["init"]:
            if not (self.directory / tf.LOCAL_MODULE_DIR).is_dir():
                # Terraform's init fails on a local source that does not exist.
                self.cmds.append(cmd[1:])
                return subprocess.CompletedProcess(cmd, 1, "", "Unreadable module")
            modules = self.directory / ".terraform" / "modules"
            modules.mkdir(parents=True, exist_ok=True)
            (modules / "modules.json").write_text(
                json.dumps(
                    {
                        "Modules": [
                            {"Key": "", "Source": "", "Dir": "."},
                            {
                                "Key": "idp",
                                "Source": tf.LOCAL_MODULE_SOURCE,
                                "Dir": tf.LOCAL_MODULE_DIR,
                            },
                        ]
                    }
                )
            )
        return super().__call__(cmd, **kwargs)


@pytest.fixture(autouse=True)
def _local_state_by_default(monkeypatch):
    """These tests are about everything but where the state is kept: a directory
    without ``terraform_state`` keeps a local state here, as it did before S3
    became the default for a new directory. test_terraform_state_backend.py tests
    that default (``tf.default_terraform_state``)."""
    monkeypatch.setattr(tf, "default_terraform_state", lambda directory: tf.STATE_LOCAL)


@pytest.fixture
def no_cfn_stack(monkeypatch):
    from idp_sdk.operations.stack import StackOperation

    monkeypatch.setattr(
        StackOperation, "_describe_stack", staticmethod(lambda d, n: None)
    )


class TestDeployOperation:
    def test_missing_binary_is_refused_before_anything_else(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(tf.shutil, "which", lambda b: None)
        client = IDPClient(stack_name="tfidp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="'tofu' was not found"):
            client.stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
                terraform_bin="tofu",
            )
        assert list(tmp_path.iterdir()) == []

    def test_resolves_the_pointer_writes_and_applies(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        data = _module_zip()
        pointer = tf.build_pointer("1", MODULE_URL, hashlib.sha256(data).hexdigest())
        fetched = []

        def fetch(url, s3_factory=None):
            fetched.append(url)
            return json.dumps(pointer).encode() if url.endswith(".json") else data

        monkeypatch.setattr(tf, "fetch_url", fetch)
        monkeypatch.setattr(tf.shutil, "which", lambda b: f"/usr/bin/{b}")
        calls = _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        client = IDPClient(stack_name="tfidp", region=REGION)
        result = client.stack.deploy_terraform(
            admin_email="a@example.com",
            parameters={"MaxConcurrentWorkflows": "3"},
            pointer_url="https://s3.us-west-2.amazonaws.com/b/p/terraform/ptr.json",
            terraform_dir=str(tmp_path),
        )
        assert fetched[-1] == MODULE_URL
        assert calls.cmds == [
            # The OpenTofu floor check, before init (TerraformRunner.check_version).
            ["version"],
            ["init", "-input=false", "-upgrade"],
            # The state before this deploy changes it (tf.StateBeforePlan), then
            # the read for awscc resources to adopt (none: there is no state yet).
            ["state", "pull"],
            ["state", "pull"],
            ["plan", "-input=false", f"-out={tf.PLAN_FILE}"],
            ["show", "-json", tf.PLAN_FILE],
            ["apply", "-input=false", tf.PLAN_FILE],
        ]
        assert result.success and result.operation == "CREATE"
        assert (
            "max_concurrent_workflows = 3"
            in (tmp_path / "terraform.tfvars").read_text()
        )

    def test_an_update_checks_host_values_and_reapplies_extensions_after_the_apply(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """deploy_terraform runs the host-value pre-flight on its saved plan and the
        re-apply after the apply, and puts both into its result."""
        from idp_sdk._core import host_value_drift as drift

        data = _module_zip()
        pointer = tf.build_pointer("1", MODULE_URL, hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(
            tf,
            "fetch_url",
            lambda url, s3_factory=None: (
                json.dumps(pointer).encode() if url.endswith(".json") else data
            ),
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: f"/usr/bin/{b}")
        monkeypatch.setattr(
            tf.subprocess,
            "run",
            _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})}),
        )
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        client = IDPClient(stack_name="tfidp", region=REGION)
        plan = drift.HostValuePlan(host="tfidp", before={"UserPoolId": "p"})
        seen = []
        monkeypatch.setattr(
            client.upgrade,
            "host_values_from_terraform_plan",
            lambda plan_json, stack_name: seen.append("pre-flight") or plan,
        )
        reapplied = [drift.ReapplyResult("x", "tfidp-feature-x", "updated")]
        monkeypatch.setattr(
            client.upgrade,
            "reapply_extensions",
            lambda stack_name, plan: seen.append("re-apply") or reapplied,
        )
        result = client.stack.deploy_terraform(
            admin_email="a@example.com",
            pointer_url="https://s3.us-west-2.amazonaws.com/b/p/terraform/ptr.json",
            terraform_dir=str(tmp_path),
        )
        assert result.operation == "UPDATE"
        assert seen == ["pre-flight", "re-apply"]
        assert result.extension_reapply == reapplied
        assert result.host_value_lines

    def test_an_update_that_creates_the_host_values_reports_them_after_the_apply(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """The pre-flight reads /idp/<host>/ before the apply; an upgrade from a
        release that published none creates them in the apply, so the report in
        the result reads them again rather than repeating "publishes no host
        values" (seen live after an own-backend upgrade from 0.6.18)."""
        from idp_sdk._core import host_value_drift as drift

        data = _module_zip()
        pointer = tf.build_pointer("1", MODULE_URL, hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(
            tf,
            "fetch_url",
            lambda url, s3_factory=None: (
                json.dumps(pointer).encode() if url.endswith(".json") else data
            ),
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: f"/usr/bin/{b}")
        monkeypatch.setattr(
            tf.subprocess,
            "run",
            _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})}),
        )
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        client = IDPClient(stack_name="tfidp", region=REGION)
        monkeypatch.setattr(
            client.upgrade,
            "_host_value_clients",
            lambda: ("cfn", "ssm", "ddb", "s3"),
        )
        published: dict = {}
        monkeypatch.setattr(drift, "snapshot", lambda ssm, host: dict(published))

        def preflight(plan_json, stack_name):
            plan, _ = client.upgrade._start(stack_name, "ssm", "ddb")
            # The apply that follows creates the host values.
            published.update({"UserPoolId": "p", "WebUIBucketName": "w"})
            return plan

        monkeypatch.setattr(
            client.upgrade, "host_values_from_terraform_plan", preflight
        )
        monkeypatch.setattr(
            client.upgrade, "reapply_extensions", lambda stack_name, plan: []
        )
        result = client.stack.deploy_terraform(
            admin_email="a@example.com",
            pointer_url="https://s3.us-west-2.amazonaws.com/b/p/terraform/ptr.json",
            terraform_dir=str(tmp_path),
        )
        assert result.operation == "UPDATE"
        assert result.host_value_lines == [
            "Note: tfidp published no host values (/idp/tfidp/) before this update "
            "and publishes 2 after it; no installed extension was reading them "
            "from Parameter Store before the update"
        ]

    def _adopting_deploy(
        self,
        monkeypatch,
        tmp_path,
        plan_changes,
        stateful=False,
        manifest_extra=None,
        calls_factory=None,
    ):
        """Deploy a module whose manifest adopts one awscc queue, over a state
        that holds it, with ``plan_changes`` as the plan's resource changes. With
        ``stateful`` the state is a ``_StatefulCalls`` one that ``state rm`` and
        ``state push`` change. ``manifest_extra`` is merged into the manifest, and
        ``calls_factory(outputs)`` replaces ``_Calls``."""
        manifest = dict(
            MANIFEST,
            formatVersion=4,
            usesAwscc=False,
            adoptions=[
                {
                    "logicalId": "Queue",
                    "cfnType": "AWS::SQS::Queue",
                    "from": "awscc_sqs_queue.queue",
                    "to": [
                        {"address": "aws_sqs_queue.queue", "importId": "{queue_url}"}
                    ],
                }
            ],
        )
        manifest.update(manifest_extra or {})
        data = _module_zip(manifest)
        pointer = tf.build_pointer("1", MODULE_URL, hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(
            tf,
            "fetch_url",
            lambda url, s3_factory=None: (
                json.dumps(pointer).encode() if url.endswith(".json") else data
            ),
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: f"/usr/bin/{b}")
        state = {
            "version": 4,
            "resources": [
                {
                    "module": "module.idp",
                    "mode": "managed",
                    "type": "awscc_sqs_queue",
                    "name": "queue",
                    "instances": [{"attributes": {"queue_url": "https://q/1"}}],
                }
            ],
        }
        outputs = {
            "state pull": json.dumps(state),
            SHOW_PLAN: json.dumps({"resource_changes": plan_changes}),
        }
        if stateful:
            state.update(serial=7, lineage="l")
            (tmp_path / tf.LOCAL_STATE_FILE).write_text(json.dumps(state))
            calls = _StatefulCalls(outputs, state)
        else:
            calls = (calls_factory or _Calls)(outputs)
        monkeypatch.setattr(tf.subprocess, "run", calls)
        client = IDPClient(stack_name="tfidp", region=REGION)

        def deploy():
            return client.stack.deploy_terraform(
                admin_email="a@example.com",
                pointer_url="https://s3.us-west-2.amazonaws.com/b/p/terraform/ptr.json",
                terraform_dir=str(tmp_path),
            )

        return calls, deploy

    def test_an_upgrade_adopts_the_awscc_resources_before_planning(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        imported = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["no-op"], "importing": {"id": "https://q/1"}},
        }
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [imported])
        written = {}
        real_rm = tf.TerraformRunner.state_rm

        def state_rm(runner, addresses):
            # The import blocks exist before the old address leaves state.
            written["text"] = (tmp_path / adopt.ADOPTION_FILE).read_text()
            real_rm(runner, addresses)

        monkeypatch.setattr(tf.TerraformRunner, "state_rm", state_rm)
        deploy()
        assert calls.cmds[2:8] == [
            # The state before this deploy changes it (tf.StateBeforePlan), then
            # the adoption's own read.
            ["state", "pull"],
            ["state", "pull"],
            # The serial before and after this deploy's write (StateBeforePlan.track).
            ["state", "pull"],
            ["state", "rm", "module.idp.awscc_sqs_queue.queue"],
            ["state", "pull"],
            ["plan", "-input=false", f"-out={tf.PLAN_FILE}"],
        ]
        assert "to = module.idp.aws_sqs_queue.queue" in written["text"]
        assert 'id = "https://q/1"' in written["text"]
        # Applied: the imports are in state, so the file is gone.
        assert not (tmp_path / adopt.ADOPTION_FILE).exists()
        main_tf = (tmp_path / "main.tf").read_text()
        assert 'provider "awscc"' not in main_tf and "hashicorp/awscc" not in main_tf
        # Nothing awscc is left in state, so no provider is kept for leftovers.
        assert not (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).exists()

    def _vanished_queue_calls(self):
        """``_Calls`` whose first plan (streamed, then captured) fails with
        Terraform's error for an adopted object that no longer exists."""

        class Calls(_Calls):
            failures = 2

            def __call__(self, cmd, **kwargs):
                if cmd[1] == "plan" and Calls.failures:
                    Calls.failures -= 1
                    self.cmds.append(cmd[1:])
                    return subprocess.CompletedProcess(cmd, 1, VANISHED_PLAN_OUTPUT, "")
                return super().__call__(cmd, **kwargs)

        return Calls

    def test_a_vanished_object_of_another_type_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """A queue holds no data the module lists, but AWS does not delete one on
        its own, so its missing object could be a wrong import id: refused."""
        calls, deploy = self._adopting_deploy(
            monkeypatch,
            tmp_path,
            [],
            calls_factory=self._vanished_queue_calls(),
        )
        with pytest.raises(IDPStackError, match="wrong import id") as err:
            deploy()
        assert "module.idp.aws_sqs_queue.queue" in str(err.value)
        assert not any(c[0] == "apply" for c in calls.cmds)

    def test_a_vanished_object_that_holds_no_data_is_created_anew(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        # As if queues vanished on their own, as SNS subscriptions do.
        monkeypatch.setitem(adopt.VANISHING_TYPES, "aws_sqs_queue", "test")
        created = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["create"]},
        }
        calls, deploy = self._adopting_deploy(
            monkeypatch,
            tmp_path,
            [created],
            calls_factory=self._vanished_queue_calls(),
        )
        with caplog.at_level("WARNING"):
            deploy()
        plans = [c for c in calls.cmds if c[0] == "plan"]
        assert len(plans) == 3  # refused (streamed, captured), then planned again
        assert any(c[0] == "apply" for c in calls.cmds)
        assert "module.idp.aws_sqs_queue.queue no longer exists" in caplog.text
        assert not (tmp_path / adopt.ADOPTION_FILE).exists()

    def test_a_vanished_object_the_module_lists_as_stateful_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        calls, deploy = self._adopting_deploy(
            monkeypatch,
            tmp_path,
            [],
            manifest_extra={"statefulAddresses": ["aws_sqs_queue.queue"]},
            calls_factory=self._vanished_queue_calls(),
        )
        with pytest.raises(IDPStackError, match="holding data") as err:
            deploy()
        assert "module.idp.aws_sqs_queue.queue" in str(err.value)
        assert not any(c[0] == "apply" for c in calls.cmds)

    def test_awscc_leftovers_keep_an_awscc_provider_for_their_destroy(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        imported = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["no-op"], "importing": {"id": "https://q/1"}},
        }
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [imported])
        state = json.loads(calls.outputs["state pull"])
        state["resources"].append(
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "awscc_cloudwatch_alarm",
                "name": "removed_alarm",
                "instances": [{"attributes": {"alarm_name": "a1"}}],
            }
        )
        state["resources"].append(
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "awscc_apigateway_deployment",
                "name": "api_gateway_deployment0123456789",
                "instances": [{"attributes": {"deployment_id": "d1"}}],
            }
        )
        calls.outputs["state pull"] = json.dumps(state)
        deploy()
        text = (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).read_text()
        assert 'provider "awscc" {' in text and '"us-west-2"' in text
        rms = [c for c in calls.cmds if c[:2] == ["state", "rm"]]
        # The alarm stays in state, so the plan destroys it through awscc; the
        # earlier deployment is forgotten rather than destroyed.
        assert rms == [
            ["state", "rm", "module.idp.awscc_sqs_queue.queue"],
            [
                "state",
                "rm",
                "module.idp.awscc_apigateway_deployment.api_gateway_deployment0123456789",
            ],
        ]

    def test_the_apply_that_destroys_the_last_awscc_leftover_removes_its_provider(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """#2890: the leftover provider file was decided from the state before the
        plan, so it outlived the apply that destroyed the last awscc resource
        (seen live after upgrades from 0.6.18) until the next deploy."""
        imported = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["no-op"], "importing": {"id": "https://q/1"}},
        }
        seen = {}

        class _ApplyDestroysLeftovers(_Calls):
            def __call__(self, cmd, **kwargs):
                if cmd[1:2] == ["apply"]:
                    seen["during apply"] = (
                        tmp_path / adopt.LEFTOVER_PROVIDER_FILE
                    ).exists()
                    after = json.loads(self.outputs["state pull"])
                    after["resources"] = [
                        r
                        for r in after["resources"]
                        if not r["type"].startswith("awscc_")
                    ]
                    self.outputs["state pull"] = json.dumps(after)
                return super().__call__(cmd, **kwargs)

        calls, deploy = self._adopting_deploy(
            monkeypatch,
            tmp_path,
            [imported],
            calls_factory=_ApplyDestroysLeftovers,
        )
        state = json.loads(calls.outputs["state pull"])
        state["resources"].append(
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "awscc_lambda_layer_version",
                "name": "idp_common_base_layer",
                "instances": [{"attributes": {"layer_version_arn": "arn:l:1"}}],
            }
        )
        calls.outputs["state pull"] = json.dumps(state)
        result = deploy()
        # The plan and apply had the provider to destroy the layer through ...
        assert seen["during apply"] is True
        # ... and the deploy that left no awscc resource in state removed it.
        assert not (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).exists()
        assert calls.cmds[-1] == ["state", "pull"]
        assert not any(adopt.LEFTOVER_PROVIDER_FILE in n for n in result.notes)

    def test_a_deploy_that_keeps_the_leftover_provider_says_so_in_its_result(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """#2890: a deploy that ends with idp-awscc-leftovers.tf still in the
        directory names it, and why, in the result the CLI prints, rather than
        leaving the directory declaring the awscc provider without a word."""
        imported = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["no-op"], "importing": {"id": "https://q/1"}},
        }
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [imported])
        state = json.loads(calls.outputs["state pull"])
        state["resources"].append(
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "awscc_lambda_layer_version",
                "name": "idp_common_base_layer",
                "instances": [{"attributes": {"layer_version_arn": "arn:l:1"}}],
            }
        )
        # The apply leaves the layer in state (the stub apply changes nothing).
        calls.outputs["state pull"] = json.dumps(state)
        result = deploy()
        assert (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).exists()
        [note] = [n for n in result.notes if adopt.LEFTOVER_PROVIDER_FILE in n]
        assert note.startswith(f"kept {adopt.LEFTOVER_PROVIDER_FILE}")
        assert "module.idp.awscc_lambda_layer_version.idp_common_base_layer" in note

    @pytest.mark.parametrize(
        "readable", [True, False], ids=["awscc-left", "unreadable"]
    )
    def test_the_leftover_provider_stays_while_it_may_still_be_needed(
        self, tmp_path, readable
    ):
        """finish_leftovers keeps the file while the state still holds an awscc
        resource, and when the state cannot be read after the apply."""
        adopt.write_leftover_provider(tmp_path, 'provider "awscc" {}\n')
        held = {
            "version": 4,
            "resources": [
                {
                    "module": "module.idp",
                    "mode": "managed",
                    "type": "awscc_cloudwatch_alarm",
                    "name": "a",
                    "instances": [{"attributes": {}}],
                }
            ],
        }

        class _Runner:
            def capture(self, *args):
                if not readable:
                    raise IDPStackError("`terraform state pull` failed: lock held")
                return json.dumps(held)

        note = tf.finish_leftovers(_Runner(), tmp_path)
        assert (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).exists()
        # Kept, and the caller is told which file and why (#2890).
        assert note is not None
        assert note.startswith(f"kept {adopt.LEFTOVER_PROVIDER_FILE}")
        if readable:
            assert "module.idp.awscc_cloudwatch_alarm.a" in note
        else:
            assert "could not be read" in note and "lock held" in note

    def test_no_note_when_there_is_no_leftover_provider_or_it_is_removed(
        self, tmp_path
    ):
        class _Runner:
            def capture(self, *args):
                return json.dumps({"version": 4, "resources": []})

        assert tf.finish_leftovers(_Runner(), tmp_path) is None
        adopt.write_leftover_provider(tmp_path, 'provider "awscc" {}\n')
        assert tf.finish_leftovers(_Runner(), tmp_path) is None
        assert not (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).exists()

    @pytest.mark.parametrize(
        "changes",
        [
            [],
            [
                {
                    "address": "module.idp.aws_sqs_queue.queue",
                    "change": {
                        "actions": ["delete", "create"],
                        "importing": {"id": "https://q/1"},
                    },
                }
            ],
        ],
        ids=["import-missing", "import-then-replace"],
    )
    def test_an_upgrade_whose_plan_does_not_adopt_exactly_applies_nothing(
        self, monkeypatch, tmp_path, no_cfn_stack, changes
    ):
        calls, deploy = self._adopting_deploy(
            monkeypatch, tmp_path, changes, stateful=True
        )
        with pytest.raises(IDPStackError, match="does not adopt"):
            deploy()
        assert ["apply", "-input=false", tf.PLAN_FILE] not in calls.cmds
        # Nothing was applied, so the state is put back as it was: the old address
        # is in state again, where a delete destroys it, and the adoption file is
        # gone, as it was before this deploy.
        assert calls.addresses() == ["module.idp.awscc_sqs_queue.queue"]
        assert not (tmp_path / adopt.ADOPTION_FILE).exists()

    @pytest.mark.parametrize("failure", ["plan", "show"])
    def test_an_adoption_whose_plan_fails_puts_the_state_back(
        self, monkeypatch, tmp_path, no_cfn_stack, failure
    ):
        """A failed plan used to leave the adopted awscc resources out of state, so a
        delete in between left them standing (a leaked Cognito domain then stopped
        its user pool's deletion)."""
        imported = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["no-op"], "importing": {"id": "https://q/1"}},
        }
        calls, deploy = self._adopting_deploy(
            monkeypatch, tmp_path, [imported], stateful=True
        )
        calls.fail = failure
        with pytest.raises(IDPStackError):
            deploy()
        assert ["state", "rm", "module.idp.awscc_sqs_queue.queue"] in calls.cmds
        assert calls.addresses() == ["module.idp.awscc_sqs_queue.queue"]
        # Pushed above the serial the state rm left, so Terraform accepts it.
        assert calls.state["serial"] == 9
        assert not (tmp_path / adopt.ADOPTION_FILE).exists()
        # This deploy wrote main.tf for a module with no awscc provider, so the
        # restored awscc resources get one, which a delete destroys them through.
        leftover = (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).read_text()
        assert 'provider "awscc" {' in leftover and '"us-west-2"' in leftover
        # The next deploy adopts it again and applies.
        calls.fail = None
        deploy()
        assert calls.cmds[-1][:1] == ["apply"]
        assert not (tmp_path / adopt.ADOPTION_FILE).exists()

    def test_an_earlier_deploys_adoption_file_is_put_back_as_it_was(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [], stateful=True)
        earlier = adopt.render_adoption_file(
            [
                adopt.Adoption(
                    old="module.idp.awscc_sqs_queue.gone",
                    imports=[adopt.Import(to="module.idp.aws_sqs_queue.gone", id="g")],
                )
            ]
        )
        (tmp_path / adopt.ADOPTION_FILE).write_text(earlier)
        calls.fail = "plan"
        with pytest.raises(IDPStackError):
            deploy()
        assert (tmp_path / adopt.ADOPTION_FILE).read_text() == earlier
        assert calls.addresses() == ["module.idp.awscc_sqs_queue.queue"]

    def test_a_restore_that_cannot_push_keeps_the_adoption_file_and_the_cause(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        """The state goes back first: when its push fails, the adoption file still
        names every import for the next deploy, and the plan's failure is what is
        raised."""
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [], stateful=True)
        real = calls.__class__.__call__

        def plan_then_push_fails(self, cmd, **kwargs):
            if cmd[1:2] == ["plan"]:
                self.fail = "plan"
                out = real(self, cmd, **kwargs)
                self.fail = "push"
                return out
            return real(self, cmd, **kwargs)

        monkeypatch.setattr(_StatefulCalls, "__call__", plan_then_push_fails)
        with pytest.raises(IDPStackError, match="plan"):
            deploy()
        assert adopt.read_adoption_file(tmp_path)[0].id == "https://q/1"
        assert "Could not put the state back" in caplog.text

    @staticmethod
    def _another_writer_before_the_plan(monkeypatch):
        """The plan fails, and just before it another writer (an operator sharing
        the backend) adds a resource to the state."""
        real = _StatefulCalls.__call__

        def call(self, cmd, **kwargs):
            if cmd[1:2] == ["plan"] and not getattr(self, "wrote", False):
                self.wrote = True
                self.state["resources"].append(
                    {
                        "module": "module.idp",
                        "mode": "managed",
                        "type": "aws_sqs_queue",
                        "name": "theirs",
                        "instances": [{"attributes": {}}],
                    }
                )
                self.state["serial"] += 1
                self.fail = "plan"
            return real(self, cmd, **kwargs)

        monkeypatch.setattr(_StatefulCalls, "__call__", call)

    def test_a_restore_never_pushes_over_another_writers_change(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [], stateful=True)
        self._another_writer_before_the_plan(monkeypatch)
        with pytest.raises(IDPStackError, match="plan"):
            deploy()
        assert "module.idp.aws_sqs_queue.theirs" in calls.addresses()
        assert not [c for c in calls.cmds if c[:2] == ["state", "push"]]
        # The adoption file stays for the next deploy, and the log says why.
        assert adopt.read_adoption_file(tmp_path)[0].id == "https://q/1"
        assert "written by something other than this deploy" in caplog.text

    def test_a_write_before_this_deploys_first_one_also_stops_the_restore(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        """Another writer between the capture and this deploy's first write: the
        state this deploy then changes is no longer the one it captured, so the
        captured one is not pushed back over it."""
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [], stateful=True)
        real = _StatefulCalls.__call__

        def call(self, cmd, **kwargs):
            if cmd[1:3] == ["state", "pull"]:
                self.pulls = getattr(self, "pulls", 0) + 1
                if self.pulls == 2:  # the adoption's read, after the capture
                    self.state["resources"].append(
                        {
                            "module": "module.idp",
                            "mode": "managed",
                            "type": "aws_sqs_queue",
                            "name": "theirs",
                            "instances": [{"attributes": {}}],
                        }
                    )
                    self.state["serial"] += 1
            if cmd[1:2] == ["plan"]:
                self.fail = "plan"
            return real(self, cmd, **kwargs)

        monkeypatch.setattr(_StatefulCalls, "__call__", call)
        with pytest.raises(IDPStackError, match="plan"):
            deploy()
        assert "module.idp.aws_sqs_queue.theirs" in calls.addresses()
        assert not [c for c in calls.cmds if c[:2] == ["state", "push"]]
        assert "written by something other than this deploy" in caplog.text

    def test_a_deploy_that_wrote_nothing_restores_nothing(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        calls, deploy = self._adopting_deploy(monkeypatch, tmp_path, [], stateful=True)
        # Nothing to adopt: the state holds no awscc resource.
        calls.state["resources"][0]["type"] = "aws_sqs_queue"
        self._another_writer_before_the_plan(monkeypatch)
        with pytest.raises(IDPStackError, match="plan"):
            deploy()
        assert not [
            c for c in calls.cmds if c[:2] in (["state", "push"], ["state", "rm"])
        ]
        assert "module.idp.aws_sqs_queue.theirs" in calls.addresses()

    def test_a_failed_apply_keeps_the_state_terraform_wrote(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        imported = {
            "address": "module.idp.aws_sqs_queue.queue",
            "change": {"actions": ["no-op"], "importing": {"id": "https://q/1"}},
        }
        calls, deploy = self._adopting_deploy(
            monkeypatch, tmp_path, [imported], stateful=True
        )
        calls.fail = "apply"
        with pytest.raises(IDPStackError):
            deploy()
        assert not [c for c in calls.cmds if c[:2] == ["state", "push"]]
        # The adoption file stays for the next deploy, as before.
        assert adopt.read_adoption_file(tmp_path)[0].id == "https://q/1"

    def test_a_pointer_checksum_mismatch_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        pointer = tf.build_pointer("1", MODULE_URL, "0" * 64)
        monkeypatch.setattr(
            tf,
            "fetch_url",
            lambda url, s3_factory=None: (
                json.dumps(pointer).encode() if url.endswith(".json") else _module_zip()
            ),
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        client = IDPClient(stack_name="tfidp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="sha256"):
            client.stack.deploy_terraform(
                admin_email="a@example.com",
                pointer_url="https://x.test/ptr.json",
                terraform_dir=str(tmp_path),
            )

    def _index_fetch(self, data, sha256):
        """A fetch serving a versions index with 0.6.14 and 0.6.15, and the
        module zip at the URL the index entry resolves to."""
        base = "https://s3.us-west-2.amazonaws.com/b/p"
        index = {
            "schemaVersion": tf.VERSIONS_INDEX_SCHEMA,
            "versions": [
                tf.build_index_entry("0.6.14", "p/0.6.14/old.zip", "1" * 64, "d"),
                tf.build_index_entry("0.6.15", "p/0.6.15/pinned.zip", sha256, "d"),
            ],
        }
        fetched = []

        def fetch(url, s3_factory=None):
            fetched.append(url)
            if url == f"{base}/terraform/idp-terraform-versions.json":
                return json.dumps(index).encode()
            if url == f"{base}/0.6.15/pinned.zip":
                return data
            raise AssertionError(f"unexpected fetch {url}")

        return fetch, fetched, f"{base}/terraform/idp-terraform-latest.json"

    def test_a_module_version_is_resolved_through_the_index(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        data = _module_zip()
        fetch, fetched, pointer_url = self._index_fetch(
            data, hashlib.sha256(data).hexdigest()
        )
        monkeypatch.setattr(tf, "fetch_url", fetch)
        monkeypatch.setattr(tf.shutil, "which", lambda b: f"/usr/bin/{b}")
        calls = _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        client = IDPClient(stack_name="tfidp", region=REGION)
        result = client.stack.deploy_terraform(
            admin_email="a@example.com",
            pointer_url=pointer_url,
            module_version="0.6.15",
            terraform_dir=str(tmp_path),
        )
        # The pointer itself is never read; the zip is the pinned version's.
        assert pointer_url not in fetched
        assert fetched[-1].endswith("/0.6.15/pinned.zip")
        assert "/0.6.15/pinned.zip" in (tmp_path / "main.tf").read_text()
        assert result.success

    def test_a_module_version_whose_bytes_differ_from_the_index_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        fetch, _, pointer_url = self._index_fetch(_module_zip(), "2" * 64)
        monkeypatch.setattr(tf, "fetch_url", fetch)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        client = IDPClient(stack_name="tfidp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="but the versions index says"):
            client.stack.deploy_terraform(
                admin_email="a@example.com",
                pointer_url=pointer_url,
                module_version="0.6.15",
                terraform_dir=str(tmp_path),
            )
        assert list(tmp_path.iterdir()) == []

    def test_a_cloudformation_stack_of_that_name_is_refused(
        self, monkeypatch, tmp_path
    ):
        from idp_sdk.operations.stack import StackOperation

        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(
            StackOperation,
            "_describe_stack",
            staticmethod(lambda d, n: {"Description": "IDP stack"}),
        )
        client = IDPClient(stack_name="tfidp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="is a CloudFormation stack"):
            client.stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
            )

    def test_no_region_is_refused_before_terraform_runs(self, monkeypatch, tmp_path):
        """The root config pins the providers to the client's region; without
        one there is nothing to write, so nothing is written or run."""
        ran = []
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
        client = IDPClient(stack_name="tfidp", region=REGION)
        client._region = None
        with pytest.raises(IDPConfigurationError, match="region is required"):
            client.stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
            )
        assert ran == []
        assert list(tmp_path.iterdir()) == []

    def test_neither_a_module_nor_a_pointer_url_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        fetched = []
        monkeypatch.setattr(
            tf, "fetch_url", lambda url, s3_factory=None: fetched.append(url)
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        client = IDPClient(stack_name="tfidp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="module_url or pointer_url"):
            client.stack.deploy_terraform(
                admin_email="a@example.com", terraform_dir=str(tmp_path)
            )
        assert fetched == []
        assert not (tmp_path / "main.tf").exists()

    def test_an_existing_deployment_updates_and_returns_the_label_stack_outputs(
        self, monkeypatch, tmp_path
    ):
        """A label stack of the name is this deployment's own, so it is not
        refused; after the apply its outputs and id are the result's."""
        from idp_sdk.operations.stack import StackOperation

        label = {
            "StackId": "arn:aws:cloudformation:us-west-2:111122223333:stack/tfidp/x",
            "Description": "IDP (Terraform) read-only",
            "Outputs": [
                {"OutputKey": "ApplicationWebURL", "OutputValue": "https://ui.test"},
                {"OutputKey": "S3InputBucketName", "OutputValue": "tfidp-input"},
                {"OutputKey": "TerraformResourceDirectory", "OutputValue": "s3://b/k"},
            ],
        }
        monkeypatch.setattr(
            StackOperation, "_describe_stack", staticmethod(lambda d, n: label)
        )
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        (tmp_path / "terraform.tfstate").write_text("{}")
        result = IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
        )
        assert result.operation == "UPDATE"
        assert result.status == "APPLY_COMPLETE"
        assert result.stack_id == label["StackId"]
        assert result.outputs == {
            "ApplicationWebURL": "https://ui.test",
            "S3InputBucketName": "tfidp-input",
            "TerraformResourceDirectory": "s3://b/k",
        }


class TestDescribeStack:
    """`_describe_stack` turns "no such stack" into ``None``, and a refused read
    (``AccessDenied``, as a service control policy denying ``cloudformation:*``
    gives; see ``TestLabelStackUnreadable``) too; any other error is raised."""

    def _deployer(self):
        import boto3
        from botocore.stub import Stubber

        class _Deployer:
            cfn = boto3.client("cloudformation", region_name=REGION)

        deployer = _Deployer()
        return deployer, Stubber(deployer.cfn)

    def _describe(self, deployer, name="tfidp"):
        from idp_sdk.operations.stack import StackOperation

        return StackOperation._describe_stack(deployer, name)

    def test_a_stack_that_does_not_exist_is_none(self):
        deployer, stub = self._deployer()
        stub.add_client_error(
            "describe_stacks",
            service_error_code="ValidationError",
            service_message="Stack with id tfidp does not exist",
        )
        with stub:
            assert self._describe(deployer) is None

    def test_any_other_error_is_raised(self):
        deployer, stub = self._deployer()
        stub.add_client_error(
            "describe_stacks",
            service_error_code="ValidationError",
            service_message="1 validation error detected: Value 'x y' at 'stackName'",
        )
        with stub, pytest.raises(deployer.cfn.exceptions.ClientError):
            self._describe(deployer)

    def test_the_first_stack_is_returned_and_an_empty_answer_is_none(self):
        deployer, stub = self._deployer()
        stack = {
            "StackName": "tfidp",
            "StackStatus": "CREATE_COMPLETE",
            "CreationTime": "2026-01-01T00:00:00Z",
        }
        stub.add_response(
            "describe_stacks", {"Stacks": [stack]}, {"StackName": "tfidp"}
        )
        stub.add_response("describe_stacks", {"Stacks": []}, {"StackName": "tfidp"})
        with stub:
            assert self._describe(deployer)["StackName"] == "tfidp"
            assert self._describe(deployer) is None


SHOW_PLAN = f"show -json {tf.PLAN_FILE}"


def _change(address, *actions):
    return {"address": address, "change": {"actions": list(actions)}}


class TestInterruptedDeploy:
    """An upgrade interrupted at any step leaves ``main.tf`` and ``.idp-module``
    agreeing once recovered: both the old module or both the new one."""

    #: Each step of an upgrade's module install, in order, interrupted so that
    #: it does not happen. Up to and including the main.tf rewrite, main.tf
    #: still names the old module, so recovery keeps it; from the swap on,
    #: main.tf names the new one, so recovery rolls forward.
    STEPS = [
        ("extract", "old"),
        ("stage", "old"),
        ("rewrite main.tf", "old"),
        ("move old aside", "new"),
        ("move new in", "new"),
        ("remove old", "new"),
    ]

    @staticmethod
    def _manifest(version, retained):
        return {**MANIFEST, "version": version, "retainedAddresses": retained}

    def _deploy(self, monkeypatch, directory, data, plan=None):
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: data)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        plan = plan or {"resource_changes": []}
        monkeypatch.setattr(
            tf.subprocess, "run", _LocalInit(directory, {SHOW_PLAN: json.dumps(plan)})
        )
        return IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(directory),
        )

    def _interrupt(self, monkeypatch, step):
        """Make ``step`` raise, as a kill would: nothing in the deploy catches a
        ``BaseException`` that is not an error."""

        class Interrupted(BaseException):
            pass

        if step == "extract":
            monkeypatch.setattr(
                zipfile.ZipFile,
                "extractall",
                lambda self, path: (_ for _ in ()).throw(Interrupted()),
            )
        elif step == "rewrite main.tf":
            monkeypatch.setattr(
                tf,
                "render_main_tf",
                lambda *a, **k: (_ for _ in ()).throw(Interrupted()),
            )
        elif step == "remove old":
            real_rmtree = tf.shutil.rmtree

            def rmtree(path, *a, **kw):
                if Path(path).name.endswith(".previous"):
                    raise Interrupted()
                return real_rmtree(path, *a, **kw)

            monkeypatch.setattr(tf.shutil, "rmtree", rmtree)
        else:
            # The renames of an install: .partial -> .staged, the installed
            # module aside, the staged one in.
            nth = {"stage": 1, "move old aside": 2, "move new in": 3}[step]
            real_rename = Path.rename
            count = {"n": 0}

            def rename(self, dst):
                count["n"] += 1
                if count["n"] == nth:
                    raise Interrupted()
                return real_rename(self, dst)

            monkeypatch.setattr(Path, "rename", rename)
        return Interrupted

    @pytest.mark.parametrize("step,expected", STEPS)
    def test_main_tf_and_the_module_agree_after_recovery(
        self, monkeypatch, tmp_path, no_cfn_stack, step, expected
    ):
        old = _module_zip(self._manifest("1.0.0", []))
        new = _module_zip(self._manifest("2.0.0", []))
        self._deploy(monkeypatch, tmp_path, old)
        with monkeypatch.context() as m:
            interrupted = self._interrupt(m, step)
            with pytest.raises(interrupted):
                self._deploy(m, tmp_path, new)

        tf.recover_module_dir(tmp_path)
        want = {"old": old, "new": new}[expected]
        digest = hashlib.sha256(want).hexdigest()
        assert tf.main_tf_module_sha256(tmp_path) == digest
        assert tf.installed_module_sha256(tmp_path) == digest
        installed = tmp_path / tf.LOCAL_MODULE_DIR / tf.MANIFEST_NAME
        assert json.loads(installed.read_text())["version"] == (
            "1.0.0" if expected == "old" else "2.0.0"
        )
        tf.check_local_module_present(tmp_path)
        assert sorted(p.name for p in tmp_path.iterdir() if "idp-module" in p.name) == [
            tf.LOCAL_MODULE_DIR
        ]
        # And the next deploy completes with both on the new module.
        self._deploy(monkeypatch, tmp_path, new)
        new_digest = hashlib.sha256(new).hexdigest()
        assert tf.main_tf_module_sha256(tmp_path) == new_digest
        assert tf.installed_module_sha256(tmp_path) == new_digest

    def test_a_mismatched_module_is_refused_by_delete(self, monkeypatch, tmp_path):
        tf.install_module(tmp_path, _module_zip(self._manifest("1.0.0", [])))
        (tmp_path / "main.tf").write_text(
            f"{tf.ROOT_MARKER}\n{tf.MODULE_SHA256_COMMENT}{'0' * 64}\n"
            f'module "idp" {{\n  source = "{tf.LOCAL_MODULE_SOURCE}"\n}}\n'
        )
        with pytest.raises(IDPConfigurationError, match="reconcile"):
            tf.check_local_module_present(tmp_path)

    def test_the_installed_modules_retained_resources_stay_protected(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """A deploy interrupted with no installed module (moved aside, the new
        one not yet in) must not leave the next deploy reading no previous
        manifest: a resource that module retains would lose its protection."""
        kept = "aws_s3_bucket.logging_bucket"
        first = _module_zip(self._manifest("1.0.0", [kept]))
        self._deploy(monkeypatch, tmp_path, first)
        with monkeypatch.context() as m:
            # Interrupted before the staged module is moved in, after the
            # installed one was moved aside.
            interrupted = self._interrupt(m, "move new in")
            with pytest.raises(interrupted):
                self._deploy(m, tmp_path, _module_zip(self._manifest("2.0.0", [kept])))
        assert not (tmp_path / tf.LOCAL_MODULE_DIR).exists()
        # The next module drops the bucket and the plan deletes it.
        plan = {"resource_changes": [_change(f"module.idp.{kept}", "delete")]}
        with pytest.raises(IDPStackError, match="logging_bucket"):
            self._deploy(
                monkeypatch, tmp_path, _module_zip(self._manifest("3.0.0", [])), plan
            )


class TestRetainedResourceGuard:
    """`deploy --terraform` applies a saved plan only after checking it does not
    delete what CloudFormation would have kept."""

    def test_deletes_and_replaces_of_retained_resources_are_found(self):
        plan = {
            "resource_changes": [
                _change("module.idp.aws_s3_bucket.logging_bucket", "delete", "create"),
                _change(
                    'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
                    "delete",
                ),
                _change(
                    "module.idp.module.patternstack.aws_dynamodb_table.tracking[1]",
                    "create",
                    "delete",
                ),
                # Updated in place, created, or not retained: none is refused.
                _change("module.idp.aws_s3_bucket.logging_bucket", "update"),
                _change("module.idp.aws_cloudwatch_log_group.never_created", "create"),
                _change("module.idp.aws_s3_bucket.input_bucket", "delete"),
                _change("module.idp.aws_s3_bucket.logging_bucket", "no-op"),
                _change("module.idp.aws_s3_bucket.logging_bucket", "read"),
            ]
        }
        assert tf.retained_deletions(plan, MANIFEST["retainedAddresses"]) == [
            "module.idp.aws_s3_bucket.logging_bucket (replace)",
            'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
            "module.idp.module.patternstack.aws_dynamodb_table.tracking[1] (replace)",
        ]

    def test_an_address_outside_the_module_is_not_matched(self):
        plan = {"resource_changes": [_change("aws_s3_bucket.logging_bucket", "delete")]}
        assert tf.retained_deletions(plan, MANIFEST["retainedAddresses"]) == []

    def _deploy(self, monkeypatch, tmp_path, plan, **kwargs):
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls({SHOW_PLAN: json.dumps(plan)})
        real_run = calls.__call__

        def run(cmd, **kw):
            # Terraform writes the plan file; the SDK must remove it afterwards.
            if cmd[1] == "plan":
                (tmp_path / tf.PLAN_FILE).write_text("plan")
            return real_run(cmd, **kw)

        monkeypatch.setattr(tf.subprocess, "run", run)
        client = IDPClient(stack_name="tfidp", region=REGION)
        return calls, lambda: client.stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
            **kwargs,
        )

    def test_a_plan_replacing_a_retained_bucket_is_refused_and_not_applied(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        plan = {
            "resource_changes": [
                _change("module.idp.aws_s3_bucket.logging_bucket", "delete", "create")
            ]
        }
        calls, deploy = self._deploy(monkeypatch, tmp_path, plan)
        with pytest.raises(IDPStackError) as err:
            deploy()
        message = str(err.value)
        assert "module.idp.aws_s3_bucket.logging_bucket (replace)" in message
        assert "Nothing was applied" in message
        assert "--terraform-allow-replace-stateful" in message
        assert "(CloudFormation retains it)" in message
        assert not any(c[0] == "apply" for c in calls.cmds)
        assert not (tmp_path / tf.PLAN_FILE).exists()

    def test_the_flag_applies_the_checked_plan(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        plan = {
            "resource_changes": [
                _change("module.idp.aws_s3_bucket.logging_bucket", "delete")
            ]
        }
        calls, deploy = self._deploy(
            monkeypatch, tmp_path, plan, allow_replace_retained=True
        )
        assert deploy().success
        assert calls.cmds[-1] == ["apply", "-input=false", tf.PLAN_FILE]
        assert not (tmp_path / tf.PLAN_FILE).exists()

    def test_a_resource_only_the_previous_module_retained_is_guarded_too(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """The new module may stop declaring a retained resource; the plan then
        deletes it, and only the installed module's manifest still names it."""
        installed = tmp_path / ".terraform" / "modules" / "idp"
        installed.mkdir(parents=True)
        (installed / tf.MANIFEST_NAME).write_text(
            json.dumps({**MANIFEST, "retainedAddresses": ["aws_s3_bucket.old_kept"]})
        )
        (tmp_path / ".terraform" / "modules" / "modules.json").write_text(
            json.dumps({"Modules": [{"Key": "idp", "Dir": ".terraform/modules/idp"}]})
        )
        plan = {
            "resource_changes": [_change("module.idp.aws_s3_bucket.old_kept", "delete")]
        }
        _, deploy = self._deploy(monkeypatch, tmp_path, plan)
        with pytest.raises(IDPStackError, match="old_kept"):
            deploy()


class TestStatefulResourceGuard:
    """Every address of a stateful type is protected, not only retained ones.

    Measured on a live upgrade: renaming the roles replaced the knowledge base's
    data source, which no DeletionPolicy retains, so the retained-only guard
    applied the plan."""

    STATEFUL = {
        **MANIFEST,
        "formatVersion": 2,
        "statefulAddresses": [
            "module.documentkb.awscc_bedrock_data_source.s3_data_source",
            "aws_dynamodb_table.tracking_table",
        ],
    }

    def _deploy(self, monkeypatch, tmp_path, plan, manifest, **kwargs):
        monkeypatch.setattr(
            tf, "fetch_url", lambda url, s3_factory=None: _module_zip(manifest)
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls({SHOW_PLAN: json.dumps(plan)})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        client = IDPClient(stack_name="tfidp", region=REGION)
        return calls, lambda: client.stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
            **kwargs,
        )

    REPLACE_DS = {
        "resource_changes": [
            _change(
                "module.idp.module.documentkb.awscc_bedrock_data_source.s3_data_source[0]",
                "create",
                "delete",
            )
        ]
    }

    def test_replacing_a_stateful_resource_that_is_not_retained_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        calls, deploy = self._deploy(
            monkeypatch, tmp_path, self.REPLACE_DS, self.STATEFUL
        )
        with pytest.raises(IDPStackError) as err:
            deploy()
        assert "s3_data_source[0] (replace) (holds data)" in str(err.value)
        assert not any(c[0] == "apply" for c in calls.cmds)

    def test_deleting_the_old_address_of_a_moved_table_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """An address change without a moved block plans a delete of the old
        address and a create of the new: data loss, refused."""
        plan = {
            "resource_changes": [
                _change("module.idp.aws_dynamodb_table.tracking_table", "delete"),
                _change("module.idp.aws_dynamodb_table.tracking_table_v2", "create"),
            ]
        }
        _, deploy = self._deploy(monkeypatch, tmp_path, plan, self.STATEFUL)
        with pytest.raises(IDPStackError, match="tracking_table "):
            deploy()

    @pytest.mark.parametrize(
        "flag", ["allow_replace_stateful", "allow_replace_retained"]
    )
    def test_either_flag_name_applies_the_checked_plan(
        self, monkeypatch, tmp_path, no_cfn_stack, flag
    ):
        calls, deploy = self._deploy(
            monkeypatch, tmp_path, self.REPLACE_DS, self.STATEFUL, **{flag: True}
        )
        assert deploy().success
        assert calls.cmds[-1] == ["apply", "-input=false", tf.PLAN_FILE]

    def test_a_version_1_manifest_still_guards_its_retained_resources(self):
        assert tf.protected_addresses(MANIFEST) == {
            a: "retained" for a in MANIFEST["retainedAddresses"]
        }

    def test_retained_wins_over_stateful_in_the_reason(self):
        both = {
            "retainedAddresses": ["aws_s3_bucket.logging_bucket"],
            "statefulAddresses": ["aws_s3_bucket.logging_bucket", "aws_s3_bucket.b"],
        }
        assert tf.protected_addresses({}, both) == {
            "aws_s3_bucket.logging_bucket": "retained",
            "aws_s3_bucket.b": "stateful",
        }

    #: A renamed custom resource the module forgets, in a counted nested module.
    FORGOTTEN = "module.patternstack.aws_lambda_invocation.test_set_bucket_auto_delete"

    def test_a_forgotten_address_is_protected_whatever_its_type(self):
        """An ``aws_lambda_invocation`` is in no stateful list, so without the
        manifest's ``forgottenAddresses`` its delete (the old handler's Delete)
        would pass the guard."""
        new = {"forgottenAddresses": [self.FORGOTTEN]}
        assert tf.protected_addresses({}, new) == {self.FORGOTTEN: "forgotten"}
        # The installed module's forgotten addresses count too.
        assert tf.protected_addresses(new, {}) == {self.FORGOTTEN: "forgotten"}
        plan = {
            "resource_changes": [
                _change(
                    "module.idp.module.patternstack[0].aws_lambda_invocation."
                    "test_set_bucket_auto_delete",
                    "delete",
                ),
                # Forgotten (a removed block with destroy = false): not a delete.
                _change("module.idp.aws_lambda_invocation.other", "forget"),
            ]
        }
        protected = tf.protected_addresses(
            new, {"forgottenAddresses": ["aws_lambda_invocation.other"]}
        )
        assert tf.protected_deletions(plan, protected) == [
            "module.idp.module.patternstack[0].aws_lambda_invocation."
            "test_set_bucket_auto_delete"
        ]

    def test_a_forgotten_address_is_explained_in_the_refusal(self, tmp_path):
        protected = tf.protected_addresses({"forgottenAddresses": [self.FORGOTTEN]})
        blocked = [f"module.idp.{self.FORGOTTEN}"]
        with pytest.raises(IDPStackError) as e:
            tf.refuse_protected_deletions(blocked, tmp_path, protected)
        text = str(e.value)
        assert "runs the old release's Delete handler" in text
        assert "lifecycle { destroy = false }" in text
        assert "OpenTofu 1.10 or later" in text

    def test_forgotten_wins_over_stateful_and_retained_wins_over_both(self):
        address = "aws_lambda_invocation.kb"
        assert tf.protected_addresses(
            {"statefulAddresses": [address]}, {"forgottenAddresses": [address]}
        ) == {address: "forgotten"}
        assert tf.protected_addresses(
            {"retainedAddresses": [address], "forgottenAddresses": [address]}
        ) == {address: "retained"}


class TestAbsentAdoptionTarget:
    """A plan Terraform refuses because an adoption imports at an instance the
    deployment's settings leave out (the stack KMS key with
    CustomerManagedKmsKeyArn set) is explained, naming the counted imports;
    any other failure keeps the plain message."""

    def _runner(self, monkeypatch, tmp_path, output):
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/" + b)

        def run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout=output, stderr="")

        monkeypatch.setattr(tf.subprocess, "run", run)
        return tf.TerraformRunner("terraform", tmp_path)

    def test_the_refusal_is_explained(self, monkeypatch, tmp_path):
        adopt.write_adoption_file(
            tmp_path,
            [
                adopt.Adoption(
                    old="module.idp.awscc_kms_key.customer_managed_encryption_key",
                    imports=[
                        adopt.Import(
                            to="module.idp.aws_kms_key.customer_managed_encryption_key[0]",
                            id="k1",
                        )
                    ],
                )
            ],
        )
        runner = self._runner(
            monkeypatch,
            tmp_path,
            "\x1b[31mError: \x1b[0mConfiguration for import target does not exist\n",
        )
        with pytest.raises(IDPStackError) as err:
            runner.plan_or_cycle(tf.PLAN_FILE)
        message = str(err.value)
        assert "aws_kms_key.customer_managed_encryption_key[0]" in message
        assert "CustomerManagedKmsKeyArn" in message
        assert "state rm" in message

    def test_another_failure_keeps_the_plain_message(self, monkeypatch, tmp_path):
        runner = self._runner(monkeypatch, tmp_path, "Error: Something else\n")
        with pytest.raises(IDPStackError, match="failed with exit code 1"):
            runner.plan_or_cycle(tf.PLAN_FILE)


class TestOpenTofuFloor:
    """``init`` refuses OpenTofu before 1.10, which cannot parse the module's
    ``removed { lifecycle { destroy = false } }`` blocks; ``required_version``
    cannot, because Terraform 1.7 reads the same constraint."""

    def _runner(self, monkeypatch, tmp_path, version_output):
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/" + b)
        calls = _Calls({"version": version_output})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        return tf.TerraformRunner("tofu", tmp_path), calls

    @pytest.mark.parametrize("version", ["1.7.10", "1.9.4", "1.8.0"])
    def test_opentofu_before_1_10_is_refused_before_init(
        self, monkeypatch, tmp_path, version
    ):
        runner, calls = self._runner(
            monkeypatch, tmp_path, f"OpenTofu v{version}\non linux_amd64\n"
        )
        with pytest.raises(IDPConfigurationError) as e:
            runner.init()
        assert calls.cmds == [["version"]]  # init never ran
        assert f"OpenTofu {version}" in str(e.value)
        assert "OpenTofu 1.10.0 or later" in str(e.value)
        assert "removed" in str(e.value)

    @pytest.mark.parametrize(
        "output",
        [
            "OpenTofu v1.10.0\non linux_amd64\n",
            "OpenTofu v1.13.9\non linux_amd64\n",
            # Terraform's floor is required_version's business, not this check's.
            "Terraform v1.7.5\non linux_amd64\n",
            # Output naming neither tool: init applies required_version.
            "",
        ],
    )
    def test_a_supported_or_unrecognised_binary_reaches_init(
        self, monkeypatch, tmp_path, output
    ):
        runner, calls = self._runner(monkeypatch, tmp_path, output)
        runner.init()
        assert calls.cmds == [["version"], ["init", "-input=false"]]

    def test_the_floor_is_the_one_the_message_names(self):
        assert tf.OPENTOFU_MIN_VERSION == (1, 10, 0)


class TestPreviousReleaseManifest:
    """Publishing passes the previous release's manifest to the translator, so
    it can write moved blocks."""

    class _NoSuchKey(Exception):
        response = {"Error": {"Code": "NoSuchKey"}}

    def test_no_pointer_means_no_previous_release(self):
        s3 = MagicMock()
        s3.get_object.side_effect = self._NoSuchKey()
        assert tf.previous_release_manifest(s3, "b", "p") is None
        assert (
            s3.get_object.call_args.kwargs["Key"]
            == "p/terraform/idp-terraform-latest.json"
        )

    def test_the_pointer_names_the_module_whose_manifest_is_read(self):
        data = _module_zip()
        digest = hashlib.sha256(data).hexdigest()
        pointer = tf.build_pointer(
            "0.6.14", "https://s3.us-west-2.amazonaws.com/b/p/0.6.14/m.zip", digest
        )
        s3 = MagicMock()
        s3.get_object.side_effect = [
            {"Body": io.BytesIO(json.dumps(pointer).encode())},
            {"Body": io.BytesIO(data)},
        ]
        assert tf.previous_release_manifest(s3, "b", "p", "govcloud") == MANIFEST
        keys = [c.kwargs["Key"] for c in s3.get_object.call_args_list]
        assert keys == [
            "p/terraform/idp-terraform-govcloud-latest.json",
            "p/0.6.14/m.zip",
        ]

    def test_an_unreadable_pointer_fails_rather_than_dropping_the_moves(self):
        s3 = MagicMock()
        s3.get_object.side_effect = RuntimeError("AccessDenied")
        with pytest.raises(IDPStackError, match="previous Terraform pointer"):
            tf.previous_release_manifest(s3, "b", "p")

    def test_the_translator_is_given_the_previous_manifest(self, tmp_path):
        (tmp_path / "terraform" / "translator" / "idp_tf").mkdir(parents=True)
        (tmp_path / "terraform" / "translator" / "idp_tf" / "cli.py").write_text("")
        cmd, _ = tf.translator_command(
            str(tmp_path), "t.yaml", "out", "cache", "9", "/w/prev.json"
        )
        assert cmd[cmd.index("--previous-manifest") + 1] == "/w/prev.json"
        cmd, _ = tf.translator_command(str(tmp_path), "t.yaml", "out", "cache", "9")
        assert "--previous-manifest" not in cmd

    def test_publish_reads_the_pointer_before_uploading(self, monkeypatch, tmp_path):
        from idp_sdk.operations import publish as pub

        s3 = MagicMock()
        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: s3)
        order = []
        previous_zip = _module_zip()
        monkeypatch.setattr(
            tf,
            "previous_release_module",
            lambda s3c, b, p, v: order.append("previous") or previous_zip,
        )
        monkeypatch.setattr(
            tf,
            "translate_published_template",
            lambda src, tpl, work, ver, prev=None, prev_zip=None: (
                order.append(("translate", prev, prev_zip)) or Path(work)
            ),
        )
        monkeypatch.setattr(
            tf, "upload_module", lambda s3c, **kw: order.append("upload") or {}
        )
        IDPClient(region=REGION).publish.publish_terraform(
            str(tmp_path), "b-us-west-2", "p", REGION, "1"
        )
        # The manifest and the module it came from: an older manifest records
        # no inline policy names, and the translator reads them from the module.
        assert order == ["previous", ("translate", MANIFEST, previous_zip), "upload"]

    def test_the_translator_is_given_the_previous_module(self, tmp_path, monkeypatch):
        (tmp_path / "terraform" / "translator" / "idp_tf").mkdir(parents=True)
        (tmp_path / "terraform" / "translator" / "idp_tf" / "cli.py").write_text("")
        cmd, _ = tf.translator_command(
            str(tmp_path), "t.yaml", "out", "cache", "9", "/w/p.json", "/w/p.zip"
        )
        assert cmd[cmd.index("--previous-module") + 1] == "/w/p.zip"
        cmd, _ = tf.translator_command(str(tmp_path), "t.yaml", "out", "cache", "9")
        assert "--previous-module" not in cmd
        seen = {}

        def run(cmd, **kw):
            seen["zip"] = Path(cmd[cmd.index("--previous-module") + 1]).read_bytes()
            out = Path(cmd[cmd.index("--out") + 1])
            out.mkdir(parents=True)
            (out / tf.MANIFEST_NAME).write_text("{}")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(tf.subprocess, "run", run)
        tf.translate_published_template(
            str(tmp_path), "t.yaml", str(tmp_path / "w"), "1", MANIFEST, b"zip-bytes"
        )
        assert seen["zip"] == b"zip-bytes"

    def test_the_previous_module_is_checksum_verified(self):
        data = _module_zip()
        pointer = tf.build_pointer(
            "0.6.14", "https://s3.us-west-2.amazonaws.com/b/p/0.6.14/m.zip", "0" * 64
        )
        s3 = MagicMock()
        s3.get_object.side_effect = [
            {"Body": io.BytesIO(json.dumps(pointer).encode())},
            {"Body": io.BytesIO(data)},
        ]
        with pytest.raises(IDPConfigurationError, match="sha256"):
            tf.previous_release_module(s3, "b", "p")


class TestInitUpgrade:
    """Providers float to a newer release only when the module changes.

    ``init`` without ``-upgrade`` fails once the module raises a provider floor
    above the locked version (measured with Terraform 1.17.1: "locked provider
    registry.terraform.io/hashicorp/random 3.6.0 does not match configured
    version constraint >= 3.7.0; must use terraform init -upgrade"), so the
    module is identified by its bytes: every module is sourced from
    ``./.idp-module``, and one URL can serve a republished build."""

    def _deploy(self, monkeypatch, tmp_path, module_url, data=None):
        data = data if data is not None else _module_zip()
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: data)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=module_url,
            terraform_dir=str(tmp_path),
        )
        assert calls.cmds[0] == ["version"]  # the OpenTofu floor check
        return calls.cmds[1]

    UPGRADE = ["init", "-input=false", "-upgrade"]
    PLAIN = ["init", "-input=false"]

    def test_init_upgrades_on_the_first_deploy_and_when_the_module_changes(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL) == self.UPGRADE
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL) == self.PLAIN
        newer = _module_zip({**MANIFEST, "version": "0.6.14"})
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL, newer) == self.UPGRADE
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL, newer) == self.PLAIN

    def test_a_new_url_serving_the_same_module_does_not_upgrade(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL) == self.UPGRADE
        other = MODULE_URL.replace("/1/", "/2/")
        assert self._deploy(monkeypatch, tmp_path, other) == self.PLAIN

    def test_a_directory_recorded_by_url_upgrades_once(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """A directory an earlier idp-cli initialised records the module URL,
        which says nothing about the bytes in .idp-module."""
        (tmp_path / tf.LEGACY_MODULE_SOURCE_FILE).write_text(
            tf.terraform_module_source(MODULE_URL) + "\n"
        )
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL) == self.UPGRADE
        assert not (tmp_path / tf.LEGACY_MODULE_SOURCE_FILE).exists()
        assert self._deploy(monkeypatch, tmp_path, MODULE_URL) == self.PLAIN

    def test_a_failed_init_is_not_recorded(self, monkeypatch, tmp_path, no_cfn_stack):
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(
            tf.subprocess,
            "run",
            lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", ""),
        )
        with pytest.raises(IDPStackError, match="init"):
            IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
            )
        assert tf.needs_upgrade(tmp_path, hashlib.sha256(_module_zip()).hexdigest())


class _Shows(_Calls):
    """``_Calls`` whose successive ``show -json`` calls return ``plans`` in
    order, and whose ``plan`` writes the plan file as Terraform does."""

    def __init__(self, plans):
        super().__init__()
        self.plans = list(plans)

    def __call__(self, cmd, **kwargs):
        args = cmd[1:]
        self.cmds.append(args)
        if args[:1] == ["plan"]:
            # Terraform writes the plan file, which holds the variable values.
            out_arg = next(a for a in args if a.startswith("-out="))
            (Path(kwargs["cwd"]) / out_arg.removeprefix("-out=")).write_text("plan")
        out = json.dumps(self.plans.pop(0)) if " ".join(args) == SHOW_PLAN else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")


class TestRolePolicyConvergence:
    """An upgrade from before 0.6.16 can finish without a role's inline policy
    (#2259, #2861); the deploy plans again, applies that plan when all it does is
    create inline policies, and otherwise says so and applies nothing more."""

    MISSING = "module.idp.module.patternstack.aws_iam_role_policy.sm_role_policy15"
    PLAN_FILE_CMD = ["plan", "-input=false", f"-out={tf.PLAN_FILE}"]
    APPLY = ["apply", "-input=false", tf.PLAN_FILE]

    def _install(self, directory, version):
        installed = directory / ".terraform" / "modules" / "idp"
        installed.mkdir(parents=True)
        (installed / tf.MANIFEST_NAME).write_text(
            json.dumps({**MANIFEST, "version": version})
        )
        (directory / ".terraform" / "modules" / "modules.json").write_text(
            json.dumps({"Modules": [{"Key": "idp", "Dir": ".terraform/modules/idp"}]})
        )

    def _deploy(self, monkeypatch, tmp_path, calls, version="0.6.17"):
        data = _module_zip({**MANIFEST, "version": version})
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: data)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", calls)
        return IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
        )

    def _plan(self, *changes):
        return {"resource_changes": list(changes)}

    def _policy(self, address, *actions):
        return {**_change(address, *actions), "type": "aws_iam_role_policy"}

    def test_a_missing_policy_after_skipping_0_6_16_is_created_again(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        missing = self._plan(self._policy(self.MISSING, "create"))
        calls = _Shows([self._plan(), missing, self._plan()])
        result = self._deploy(monkeypatch, tmp_path, calls)
        assert result.success
        assert calls.cmds.count(self.APPLY) == 2
        show = ["show", "-json", tf.PLAN_FILE]
        assert calls.cmds[-6:] == [
            self.APPLY,
            self.PLAN_FILE_CMD,
            show,
            self.APPLY,
            self.PLAN_FILE_CMD,
            show,
        ]
        assert self.MISSING in caplog.text
        assert "so it is applied now" in caplog.text
        assert "would still create" not in caplog.text
        assert any("inline IAM policy" in n for n in result.notes)
        assert not (tmp_path / tf.PLAN_FILE).exists()

    def test_a_follow_up_plan_that_changes_more_is_reported_not_applied(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        other = {
            **_change("module.idp.aws_iam_role.r", "update"),
            "type": "aws_iam_role",
        }
        calls = _Shows(
            [self._plan(), self._plan(self._policy(self.MISSING, "create"), other)]
        )
        result = self._deploy(monkeypatch, tmp_path, calls)
        assert result.success
        assert calls.cmds.count(self.APPLY) == 1
        assert calls.cmds[-3:] == [
            self.APPLY,
            self.PLAN_FILE_CMD,
            ["show", "-json", tf.PLAN_FILE],
        ]
        assert self.MISSING in caplog.text
        assert "changes other resources too, so it was not applied" in caplog.text
        assert "idp-cli deploy --terraform` again" in caplog.text
        assert not result.notes

    def test_a_policy_still_missing_after_the_second_apply_is_reported(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        missing = self._plan(self._policy(self.MISSING, "create"))
        calls = _Shows([self._plan(), missing, missing])
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert calls.cmds.count(self.APPLY) == 2
        assert "applied them once already" in caplog.text

    def test_a_replaced_policy_is_never_applied_automatically(self):
        replace = self._plan(self._policy(self.MISSING, "delete", "create"))
        assert tf.only_role_policy_creations(replace) == []
        assert tf.only_role_policy_creations(
            self._plan(
                self._policy(self.MISSING, "create"),
                {**_change("module.idp.x.y", "no-op"), "type": "x"},
                {**_change("module.idp.data.z.w", "read"), "type": "z"},
            )
        ) == [self.MISSING]
        assert tf.only_role_policy_creations(self._plan()) == []

    def test_a_converged_upgrade_warns_nothing(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        updated = self._policy(self.MISSING, "update")
        calls = _Shows([self._plan(), self._plan(updated)])
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert calls.cmds[-1] == ["show", "-json", tf.PLAN_FILE]
        assert "aws_iam_role_policy" not in caplog.text

    @pytest.mark.parametrize("installed", [None, "0.6.16", "0.6.17"])
    def test_no_second_plan_unless_the_deploy_crosses_0_6_16(
        self, monkeypatch, tmp_path, no_cfn_stack, installed
    ):
        if installed:
            self._install(tmp_path, installed)
        calls = _Shows([self._plan()])
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert calls.cmds[-1] == self.APPLY

    def test_an_upgrade_onto_0_6_16_itself_is_checked(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """0.6.15 to 0.6.16 is the upgrade the defect was measured on."""
        self._install(tmp_path, "0.6.15")
        calls = _Shows([self._plan(), self._plan()])
        assert self._deploy(monkeypatch, tmp_path, calls, version="0.6.16").success
        assert calls.cmds[-1] == ["show", "-json", tf.PLAN_FILE]

    def test_a_failed_second_plan_is_a_warning_not_a_failure(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        calls = _Shows([self._plan()])
        real = calls.__call__

        def second_plan_fails(cmd, **kw):
            if cmd[1:] == self.PLAN_FILE_CMD and self.APPLY in calls.cmds:
                calls.cmds.append(cmd[1:])
                (Path(kw["cwd"]) / tf.PLAN_FILE).write_text("partial")
                return subprocess.CompletedProcess(cmd, 1, "", "throttled")
            return real(cmd, **kw)

        result = self._deploy(monkeypatch, tmp_path, second_plan_fails)
        assert result.success
        assert "follow-up plan" in caplog.text and "exit code 1" in caplog.text
        assert calls.cmds.count(self.APPLY) == 1
        assert not (tmp_path / tf.PLAN_FILE).exists()

    def test_an_unreadable_second_plan_is_a_warning_not_a_failure(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        calls = _Shows([self._plan()])
        real = calls.__call__

        def garbled_show(cmd, **kw):
            if cmd[1:] == ["show", "-json", tf.PLAN_FILE] and self.APPLY in calls.cmds:
                calls.cmds.append(cmd[1:])
                return subprocess.CompletedProcess(cmd, 0, "not json", "")
            return real(cmd, **kw)

        assert self._deploy(monkeypatch, tmp_path, garbled_show).success
        assert "follow-up plan" in caplog.text
        assert not (tmp_path / tf.PLAN_FILE).exists()

    def test_a_follow_up_plan_that_cannot_start_is_a_warning_not_a_failure(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        """subprocess.run raises OSError, not a non-zero exit, when the binary
        has gone; nothing raised after a successful apply may fail the deploy."""
        self._install(tmp_path, "0.6.15")
        calls = _Shows([self._plan()])
        real = calls.__call__

        def binary_gone(cmd, **kw):
            if cmd[1:] == self.PLAN_FILE_CMD and self.APPLY in calls.cmds:
                raise FileNotFoundError(2, "No such file or directory", cmd[0])
            return real(cmd, **kw)

        assert self._deploy(monkeypatch, tmp_path, binary_gone).success
        assert "follow-up plan" in caplog.text
        assert "No such file or directory" in caplog.text

    def test_a_plan_file_that_cannot_be_removed_is_a_warning(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install(tmp_path, "0.6.15")
        calls = _Shows([self._plan(), self._plan()])
        real_unlink = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == tf.PLAN_FILE and calls.cmds.count(self.PLAN_FILE_CMD) == 2:
                raise PermissionError(13, "Read-only file system", str(path))
            return real_unlink(path, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", unlink)
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert "Could not remove the plan file" in caplog.text

    def test_an_update_whose_previous_module_is_unknown_warns(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        """A directory kept without .terraform/: the installed version cannot be
        read, so the check cannot be decided, and the operator is told."""
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        calls = _Shows([self._plan()])
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert calls.cmds[-1] == self.APPLY
        assert "was ever on a module before 0.6.16" in caplog.text

    def _install_local_only(self, directory, version):
        """A directory copied without .terraform/: main.tf names the local module
        and .idp-module/ holds the one the deployment was applied with."""
        module = directory / tf.LOCAL_MODULE_DIR
        module.mkdir(parents=True)
        (module / tf.MANIFEST_NAME).write_text(
            json.dumps({**MANIFEST, "version": version})
        )
        (directory / "main.tf").write_text(
            f"{tf.ROOT_MARKER}\n"
            f'module "idp" {{\n  source = "{tf.LOCAL_MODULE_SOURCE}"\n}}\n'
        )
        (directory / tf.LOCAL_STATE_FILE).write_text("{}")

    def test_without_terraform_dir_the_installed_module_decides_the_check(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        """.terraform/ is regenerable, .idp-module/ is not: the version the
        deployment was on is read from .idp-module/ when .terraform/ is gone."""
        self._install_local_only(tmp_path, "0.6.15")
        calls = _Shows([self._plan(), self._plan()])
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert calls.cmds[-1] == ["show", "-json", tf.PLAN_FILE]
        assert "was ever on a module before 0.6.16" not in caplog.text

    def test_without_terraform_dir_a_post_0_6_16_module_is_not_checked(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        self._install_local_only(tmp_path, "0.6.16")
        calls = _Shows([self._plan()])
        assert self._deploy(monkeypatch, tmp_path, calls).success
        assert calls.cmds[-1] == self.APPLY
        assert "was ever on a module before 0.6.16" not in caplog.text

    def test_a_kept_directory_never_warns_again(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog
    ):
        """The first deploy into a new directory against an existing state
        cannot decide the check; it leaves .idp-module/ behind, so every later
        deploy from the directory reads the version from there instead."""
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        for _ in range(3):
            calls = _Shows([self._plan()])
            assert self._deploy(monkeypatch, tmp_path, calls).success
        assert caplog.text.count("was ever on a module before 0.6.16") == 1

    @pytest.mark.parametrize("version", ["0.6.15", None])
    def test_no_undecided_warning_on_a_first_deploy_or_an_old_target(
        self, monkeypatch, tmp_path, no_cfn_stack, caplog, version
    ):
        if version is None:
            calls = _Shows([self._plan()])
            assert self._deploy(monkeypatch, tmp_path, calls).success
        else:
            (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
            calls = _Shows([self._plan()])
            assert self._deploy(monkeypatch, tmp_path, calls, version=version).success
        assert "was ever on a module before 0.6.16" not in caplog.text

    @pytest.mark.parametrize(
        "old, new, crosses",
        [
            ("0.6.15", "0.6.16", True),
            ("0.6.15", "0.6.17", True),
            ("0.6.15", "0.6.17.dev1", True),
            ("0.6.14", "0.7.0", True),
            ("0.6.16", "0.6.17", False),
            ("0.6.16.dev1", "0.6.17", False),
            ("0.6.15", "0.6.15", False),
            (None, "0.6.17", False),
            ("0.6.15", None, False),
        ],
    )
    def test_crossing_0_6_16(self, old, new, crosses):
        def manifest(v):
            return {} if v is None else {"version": v}

        assert tf.crosses_role_policy_rename(manifest(old), manifest(new)) is crosses

    def test_only_creations_of_inline_role_policies_count(self):
        plan = self._plan(
            self._policy("module.idp.aws_iam_role_policy.a", "create"),
            self._policy("module.idp.aws_iam_role_policy.b", "delete", "create"),
            self._policy("module.idp.aws_iam_role_policy.c", "update"),
            self._policy("module.idp.aws_iam_role_policy.d", "delete"),
            {
                **_change("module.idp.aws_iam_role.e", "create"),
                "type": "aws_iam_role",
            },
        )
        assert tf.planned_role_policy_creations(plan) == [
            "module.idp.aws_iam_role_policy.a",
            "module.idp.aws_iam_role_policy.b",
        ]


class TestRefusedDirectoryKeepsNoStagedModule:
    """The module is staged before main.tf is written for it; a directory
    write_root_config refuses must not keep the staged copy."""

    def test_a_failed_cleanup_does_not_hide_the_refusal(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / "main.tf").write_text('terraform { backend "s3" {} }\n')
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", _Calls())
        real = tf.recover_module_dir
        calls = []

        def recover(directory):
            calls.append(directory)
            if len(calls) > 2:  # the cleanup after the refusal
                raise PermissionError(13, "Permission denied", str(directory))
            return real(directory)

        monkeypatch.setattr(tf, "recover_module_dir", recover)
        with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
            IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
            )

    def test_a_foreign_main_tf_leaves_no_staged_module(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / "main.tf").write_text('terraform { backend "s3" {} }\n')
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls()
        monkeypatch.setattr(tf.subprocess, "run", calls)
        with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
            IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
            )
        assert sorted(p.name for p in tmp_path.iterdir()) == ["main.tf"]
        assert calls.cmds == []


class TestPrivateFiles:
    def test_values_files_are_created_owner_only(self, monkeypatch, tmp_path):
        """Created 0600 by os.open, not narrowed after being written."""
        modes = {}
        real_open = os.open

        def recording_open(path, flags, mode=0o777, *a, **kw):
            modes[Path(path).name] = mode
            return real_open(path, flags, mode, *a, **kw)

        monkeypatch.setattr(tf.os, "open", recording_open)
        _write(tmp_path, parameters={"ApiKey": "secret"})
        assert modes == {"terraform.tfvars": 0o600, tf.PARAMETERS_FILE: 0o600}
        for name in modes:
            assert (tmp_path / name).stat().st_mode & 0o077 == 0

    def test_an_existing_wider_file_is_narrowed(self, tmp_path):
        path = tmp_path / "f"
        path.write_text("old")
        path.chmod(0o644)
        tf.write_private(path, "new")
        assert path.read_text() == "new"
        assert path.stat().st_mode & 0o777 == 0o600


class TestDeleteOperation:
    def _initialised(self, directory: Path) -> None:
        _write(directory)
        mod = directory / ".terraform" / "modules" / "idp"
        mod.mkdir(parents=True)
        (mod / tf.MANIFEST_NAME).write_text(json.dumps(MANIFEST))
        (directory / ".terraform" / "modules" / "modules.json").write_text(
            json.dumps({"Modules": [{"Key": "idp", "Dir": ".terraform/modules/idp"}]})
        )

    def test_empties_removes_retained_then_destroys(self, monkeypatch, tmp_path):
        from idp_sdk._core.stack import StackDeployer

        self._initialised(tmp_path)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls(
            {"show -json": json.dumps(STATE), "state list": "\n".join(STATE_LIST)}
        )
        monkeypatch.setattr(tf.subprocess, "run", calls)
        emptied = []
        monkeypatch.setattr(
            StackDeployer,
            "_empty_buckets",
            lambda self, info: emptied.append(
                (len(calls.cmds), [b["bucket_name"] for b in info])
            ),
        )
        client = IDPClient(stack_name="tfidp", region=REGION)
        result = client.stack.delete_terraform(terraform_dir=str(tmp_path))
        assert calls.cmds == [
            ["version"],
            ["init", "-input=false"],
            ["show", "-json"],
            ["state", "list"],
            [
                "state",
                "rm",
                "module.idp.aws_s3_bucket.logging_bucket",
                'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
                'module.idp.module.patternstack.aws_dynamodb_table.tracking["b"]',
            ],
            ["destroy", "-auto-approve", "-input=false"],
        ]
        # Emptied after reading the state and before `state rm`.
        assert emptied == [(4, ["tfidp-input", "tfidp-output"])]
        assert result.success
        assert [r["physical_id"] for r in result.retained_resources["s3_buckets"]] == [
            "tfidp-logging"
        ]

    def test_a_retained_resource_still_under_its_awscc_address_is_kept(
        self, monkeypatch, tmp_path
    ):
        """After an upgrade whose plan failed, the state is the earlier release's
        and holds the retained key under its awscc address, while the installed
        module names only the adopted one. Matching the new address alone destroyed
        the key the module retains; the old address is retained too."""
        manifest = dict(
            MANIFEST,
            retainedAddresses=["aws_kms_key.customer_managed_encryption_key"],
            adoptions=[
                {
                    "logicalId": "CustomerManagedEncryptionKey",
                    "cfnType": "AWS::KMS::Key",
                    "from": "awscc_kms_key.customer_managed_encryption_key",
                    "to": [
                        {
                            "address": "aws_kms_key.customer_managed_encryption_key",
                            "importId": "{key_id}",
                        }
                    ],
                },
                {
                    "logicalId": "Queue",
                    "cfnType": "AWS::SQS::Queue",
                    "from": "awscc_sqs_queue.queue",
                    "to": [{"address": "aws_sqs_queue.queue", "importId": "{q}"}],
                },
            ],
        )
        self._initialised(tmp_path)
        mod = tmp_path / ".terraform" / "modules" / "idp"
        (mod / tf.MANIFEST_NAME).write_text(json.dumps(manifest))
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        listed = [
            "module.idp.awscc_kms_key.customer_managed_encryption_key",
            "module.idp.awscc_sqs_queue.queue",
        ]
        calls = _Calls({"show -json": json.dumps({}), "state list": "\n".join(listed)})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        IDPClient(stack_name="tfidp", region=REGION).stack.delete_terraform(
            terraform_dir=str(tmp_path)
        )
        assert [
            "state",
            "rm",
            "module.idp.awscc_kms_key.customer_managed_encryption_key",
        ] in calls.cmds
        assert calls.cmds[-1] == ["destroy", "-auto-approve", "-input=false"]

    def test_the_api_gateway_logging_role_keeps_its_policy_and_is_settled(
        self, monkeypatch, tmp_path
    ):
        """A module from before 0.7.1 retains the API Gateway CloudWatch role and
        the account setting but not the role's policy attachment, so destroy
        detached AmazonAPIGatewayPushToCloudWatchLogs from the role the Region's
        setting still named, and logging stopped for every REST API in the
        Region. The attachment is now kept with the role, and the role in use is
        kept and reported as such."""
        import boto3
        from moto import mock_aws

        api = "module.apiresolverstack."
        role_addr = f"{api}aws_iam_role.api_gateway_cloud_watch_role"
        attach_addr = (
            f"{api}aws_iam_role_policy_attachment.api_gateway_cloud_watch_role"
        )
        account_addr = f"{api}aws_api_gateway_account.api_gateway_account"
        manifest = dict(MANIFEST, retainedAddresses=[role_addr, account_addr])
        self._initialised(tmp_path)
        mod = tmp_path / ".terraform" / "modules" / "idp"
        (mod / tf.MANIFEST_NAME).write_text(json.dumps(manifest))
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        name = "tfidp-ApiGatewayCloudWatchRole-1a2b3c4d-1794604656"
        with mock_aws():
            iam = boto3.client("iam", region_name=REGION)
            arn = iam.create_role(RoleName=name, AssumeRolePolicyDocument="{}")["Role"][
                "Arn"
            ]
            boto3.client("apigateway", region_name=REGION).update_account(
                patchOperations=[
                    {"op": "replace", "path": "/cloudwatchRoleArn", "value": arn}
                ]
            )
            attach = f'{attach_addr}["AmazonAPIGatewayPushToCloudWatchLogs"]'
            state = {
                "values": {
                    "root_module": {
                        "resources": [
                            {
                                "address": f"module.idp.{role_addr}[0]",
                                "type": "aws_iam_role",
                                "values": {"name": name, "arn": arn},
                            },
                            {
                                "address": f"module.idp.{attach}",
                                "type": "aws_iam_role_policy_attachment",
                                "values": {"role": name, "policy_arn": "p"},
                            },
                            {
                                "address": f"module.idp.{account_addr}[0]",
                                "type": "aws_api_gateway_account",
                                "values": {"id": "a", "cloudwatch_role_arn": arn},
                            },
                        ]
                    }
                }
            }
            listed = [r["address"] for r in state["values"]["root_module"]["resources"]]
            calls = _Calls(
                {"show -json": json.dumps(state), "state list": "\n".join(listed)}
            )
            monkeypatch.setattr(tf.subprocess, "run", calls)
            result = IDPClient(
                stack_name="tfidp", region=REGION
            ).stack.delete_terraform(terraform_dir=str(tmp_path))
            assert [r["RoleName"] for r in iam.list_roles()["Roles"]] == [name]
        removed = next(c for c in calls.cmds if c[:2] == ["state", "rm"])
        assert f"module.idp.{attach}" in removed
        assert calls.cmds[-1] == ["destroy", "-auto-approve", "-input=false"]
        assert len(result.warnings) == 1 and name in result.warnings[0]
        kept = [r.get("display_name") or "" for r in result.retained_resources["other"]]
        assert any("API Gateway CloudWatch Logs role" in k for k in kept)

    def test_what_the_earlier_module_retained_is_kept_until_an_upgrade_applies(
        self, monkeypatch, tmp_path
    ):
        """An upgrade that has not applied leaves the earlier module's record
        (PREVIOUS_MANIFEST_FILE); a delete then keeps what that module retained,
        under an address the new module no longer retains."""
        self._initialised(tmp_path)
        (tmp_path / tf.PREVIOUS_MANIFEST_FILE).write_text(
            json.dumps(
                {
                    "version": "0.6.18",
                    "retainedAddresses": ["aws_s3_bucket.old_name_bucket"],
                    "statefulAddresses": [],
                    "forgottenAddresses": [],
                }
            )
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        listed = ["module.idp.aws_s3_bucket.old_name_bucket", *STATE_LIST]
        calls = _Calls({"show -json": json.dumps({}), "state list": "\n".join(listed)})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        IDPClient(stack_name="tfidp", region=REGION).stack.delete_terraform(
            terraform_dir=str(tmp_path)
        )
        removed = next(c for c in calls.cmds if c[:2] == ["state", "rm"])
        assert "module.idp.aws_s3_bucket.old_name_bucket" in removed
        assert "module.idp.aws_s3_bucket.logging_bucket" in removed

    def test_only_a_retained_resources_adopted_source_is_retained(self):
        manifest = {
            "adoptions": [
                {"from": "awscc_kms_key.k", "to": [{"address": "aws_kms_key.k"}]},
                {"from": "awscc_sqs_queue.q", "to": [{"address": "aws_sqs_queue.q"}]},
                {
                    "from": "module.m.awscc_x.y",
                    "to": [{"address": "module.m.aws_x.y[0]"}],
                },
            ]
        }
        assert tf.retained_with_adopted_sources(
            ["aws_kms_key.k", "module.m.aws_x.y"], manifest
        ) == [
            "aws_kms_key.k",
            "awscc_kms_key.k",
            "module.m.aws_x.y",
            "module.m.awscc_x.y",
        ]

    def _deployed(self, monkeypatch, directory: Path) -> None:
        """A directory written by a real deploy: ``./.idp-module`` as the source
        and the module extracted there, with ``init`` writing the modules.json a
        local source gets (measured with Terraform 1.17.1 and OpenTofu 1.13.9)."""
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", _LocalInit(directory))
        IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(directory),
        )

    def _delete(self, monkeypatch, directory: Path):
        from idp_sdk._core.stack import StackDeployer

        calls = _LocalInit(
            directory,
            {"show -json": json.dumps(STATE), "state list": "\n".join(STATE_LIST)},
        )
        monkeypatch.setattr(tf.subprocess, "run", calls)
        monkeypatch.setattr(StackDeployer, "_empty_buckets", lambda self, info: None)
        result = IDPClient(stack_name="tfidp", region=REGION).stack.delete_terraform(
            terraform_dir=str(directory)
        )
        return calls, result

    def test_a_directory_the_deploy_wrote_is_deleted_from_its_local_module(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._deployed(monkeypatch, tmp_path)
        assert re.search(
            rf'source +=? *"{re.escape(tf.LOCAL_MODULE_SOURCE)}"',
            (tmp_path / "main.tf").read_text(),
        )
        assert not (tmp_path / ".terraform" / "modules" / "idp").exists()
        calls, result = self._delete(monkeypatch, tmp_path)
        # The retained addresses come from the manifest in .idp-module.
        assert [
            "state",
            "rm",
            "module.idp.aws_s3_bucket.logging_bucket",
            'module.idp.module.patternstack.aws_dynamodb_table.tracking["a"]',
            'module.idp.module.patternstack.aws_dynamodb_table.tracking["b"]',
        ] in calls.cmds
        assert calls.cmds[-1] == ["destroy", "-auto-approve", "-input=false"]
        assert result.success

    def test_delete_recovers_a_module_swap_a_deploy_left_half_done(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._deployed(monkeypatch, tmp_path)
        # Interrupted between moving the old module aside and the new one in.
        module = tmp_path / tf.LOCAL_MODULE_DIR
        module.rename(tmp_path / f"{tf.LOCAL_MODULE_DIR}.previous")
        (tmp_path / f"{tf.LOCAL_MODULE_DIR}.partial").mkdir()
        calls, result = self._delete(monkeypatch, tmp_path)
        assert (module / tf.MANIFEST_NAME).is_file()
        assert calls.cmds[-1] == ["destroy", "-auto-approve", "-input=false"]
        assert result.success

    def test_delete_without_the_local_module_is_refused_before_destroy(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        import shutil

        self._deployed(monkeypatch, tmp_path)
        shutil.rmtree(tmp_path / tf.LOCAL_MODULE_DIR)
        from idp_sdk._core.stack import StackDeployer

        calls = _LocalInit(tmp_path)
        monkeypatch.setattr(tf.subprocess, "run", calls)
        monkeypatch.setattr(StackDeployer, "_empty_buckets", lambda self, info: None)
        with pytest.raises(IDPConfigurationError, match=r"\.idp-module is missing"):
            IDPClient(stack_name="tfidp", region=REGION).stack.delete_terraform(
                terraform_dir=str(tmp_path)
            )
        # Refused before init, so nothing ran at all.
        assert calls.cmds == []

    def test_a_role_is_written_into_main_tf_before_init(self, monkeypatch, tmp_path):
        from idp_sdk._core.stack import StackDeployer

        self._initialised(tmp_path)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        seen = []

        def _run(cmd, **kw):
            if cmd[1:2] == ["init"]:
                seen.append((tmp_path / "main.tf").read_text().count(ROLE))
            out = {"show": json.dumps(STATE), "state": "\n".join(STATE_LIST)}
            return subprocess.CompletedProcess(cmd, 0, out.get(cmd[1], ""), "")

        monkeypatch.setattr(tf.subprocess, "run", _run)
        monkeypatch.setattr(StackDeployer, "_empty_buckets", lambda self, info: None)
        client = IDPClient(stack_name="tfidp", region=REGION)
        client.stack.delete_terraform(terraform_dir=str(tmp_path), assume_role_arn=ROLE)
        assert seen == [2]

    def test_a_role_with_another_region_is_refused_before_init(
        self, monkeypatch, tmp_path
    ):
        self._initialised(tmp_path)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls()
        monkeypatch.setattr(tf.subprocess, "run", calls)
        client = IDPClient(stack_name="tfidp", region="eu-central-1")
        with pytest.raises(IDPConfigurationError, match="--region us-west-2"):
            client.stack.delete_terraform(
                terraform_dir=str(tmp_path), assume_role_arn=ROLE
            )
        assert calls.cmds == []

    def test_missing_directory_is_refused(self, tmp_path):
        client = IDPClient(stack_name="tfidp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="no Terraform configuration"):
            client.stack.delete_terraform(terraform_dir=str(tmp_path / "none"))

    def test_another_deployments_directory_is_refused_before_terraform_runs(
        self, monkeypatch, tmp_path
    ):
        """Destroying from a directory holding a different deployment would
        destroy that one; the recorded name is checked before `init`."""
        self._initialised(tmp_path)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls()
        monkeypatch.setattr(tf.subprocess, "run", calls)
        client = IDPClient(stack_name="otheridp", region=REGION)
        with pytest.raises(IDPConfigurationError, match="'tfidp', not 'otheridp'"):
            client.stack.delete_terraform(terraform_dir=str(tmp_path))
        assert calls.cmds == []


class TestPublishOperation:
    def test_build_publishes_the_module_after_the_templates(
        self, monkeypatch, tmp_path
    ):
        from idp_sdk.operations import publish as pub

        calls = {}

        def fake_publish(self, **kw):
            calls.update(kw)
            return {
                "moduleUrl": "https://s3.us-west-2.amazonaws.com/b/m.zip",
                "sha256": "ab",
                "pointerUrl": "https://s3.us-west-2.amazonaws.com/b/p.json",
                "version": "1",
            }

        monkeypatch.setattr(pub.PublishOperation, "publish_terraform", fake_publish)
        publisher = MagicMock()
        monkeypatch.setattr(
            "idp_sdk._core.publish.IDPPublisher", lambda verbose=False: publisher
        )
        (tmp_path / "VERSION").write_text("1\n")
        client = IDPClient(region=REGION)
        result = client.publish.build(
            source_dir=str(tmp_path), bucket="b", prefix="p", terraform=True
        )
        assert result.success
        assert result.terraform_module_url.endswith(".zip")
        assert result.terraform_pointer_url.endswith(".json")
        assert calls == {
            "source_dir": str(tmp_path),
            "bucket": "b-us-west-2",
            "prefix": "p",
            "region": REGION,
            "version": "1",
            "public": False,
            "variant": None,
        }
        assert result.terraform_variant_modules == {}

    def _variant_build(self, monkeypatch, tmp_path, fake_publish, **flags):
        from idp_sdk.models.publish import TemplateTransformResult
        from idp_sdk.operations import publish as pub

        def transformed(self, source_template, output_path=None, **kw):
            return TemplateTransformResult(
                success=True, input_path=source_template, output_path=output_path
            )

        monkeypatch.setattr(pub.PublishOperation, "publish_terraform", fake_publish)
        monkeypatch.setattr(
            pub.PublishOperation, "transform_template_headless", transformed
        )
        monkeypatch.setattr(
            pub.PublishOperation, "transform_template_govcloud", transformed
        )
        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: MagicMock())
        monkeypatch.setattr(
            "idp_sdk._core.publish.IDPPublisher", lambda verbose=False: MagicMock()
        )
        (tmp_path / "VERSION").write_text("1\n")
        return IDPClient(region=REGION).publish.build(
            source_dir=str(tmp_path),
            bucket="b",
            prefix="p",
            terraform=True,
            no_validate=True,
            **flags,
        )

    def test_each_requested_variant_gets_its_own_module(self, monkeypatch, tmp_path):
        seen = []

        def fake_publish(self, **kw):
            seen.append(kw["variant"])
            stem = (
                f"idp-terraform-{kw['variant']}" if kw["variant"] else "idp-terraform"
            )
            return {
                "moduleUrl": f"https://s3.us-west-2.amazonaws.com/b/{stem}-1.zip",
                "sha256": "ab",
                "pointerUrl": f"https://s3.us-west-2.amazonaws.com/b/{stem}-latest.json",
                "version": "1",
            }

        result = self._variant_build(
            monkeypatch, tmp_path, fake_publish, headless=True, govcloud=True
        )
        assert result.success, result.error
        assert seen == [None, "headless", "govcloud"]
        assert result.terraform_module_url.endswith("/idp-terraform-1.zip")
        assert set(result.terraform_variant_modules) == {"headless", "govcloud"}
        assert result.terraform_variant_modules["govcloud"]["pointerUrl"].endswith(
            "idp-terraform-govcloud-latest.json"
        )

    def test_without_terraform_variant_flags_only_the_standard_module(
        self, monkeypatch, tmp_path
    ):
        seen = []

        def fake_publish(self, **kw):
            seen.append(kw["variant"])
            return {"moduleUrl": "u", "sha256": "s", "pointerUrl": "p"}

        result = self._variant_build(monkeypatch, tmp_path, fake_publish, headless=True)
        assert result.success
        assert seen == [None, "headless"]

    def test_a_variant_failure_fails_the_publish_naming_the_variant(
        self, monkeypatch, tmp_path
    ):
        def fake_publish(self, **kw):
            if kw["variant"] == "govcloud":
                raise IDPStackError("Terraform translation failed: CloudFront")
            return {"moduleUrl": "u", "sha256": "s", "pointerUrl": "p"}

        result = self._variant_build(
            monkeypatch, tmp_path, fake_publish, headless=True, govcloud=True
        )
        assert not result.success
        assert "Terraform govcloud module publish failed" in (result.error or "")

    def test_a_variant_template_this_run_did_not_publish_is_not_read(
        self, monkeypatch, tmp_path
    ):
        from idp_sdk.models.publish import TemplateTransformResult
        from idp_sdk.operations import publish as pub

        seen = []

        def fake_publish(self, **kw):
            seen.append(kw["variant"])
            return {"moduleUrl": "u", "sha256": "s", "pointerUrl": "p"}

        def failed(self, source_template, output_path=None, **kw):
            return TemplateTransformResult(
                success=False, input_path=source_template, error="x"
            )

        monkeypatch.setattr(pub.PublishOperation, "transform_template_headless", failed)
        monkeypatch.setattr(pub.PublishOperation, "publish_terraform", fake_publish)
        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: MagicMock())
        monkeypatch.setattr(
            "idp_sdk._core.publish.IDPPublisher", lambda verbose=False: MagicMock()
        )
        (tmp_path / "VERSION").write_text("1\n")
        result = IDPClient(region=REGION).publish.build(
            source_dir=str(tmp_path),
            bucket="b",
            prefix="p",
            terraform=True,
            headless=True,
            no_validate=True,
        )
        assert not result.success
        # The failed transform stops the build before any Terraform module is
        # published, so a run that could not produce the headless template does
        # not publish the standard module either, and never reads a variant
        # template it did not upload.
        assert (result.error or "").startswith(
            "Headless template transformation failed"
        )
        assert seen == []

    def test_publish_terraform_reads_the_variant_template(self, monkeypatch, tmp_path):
        from idp_sdk.operations import publish as pub

        s3 = MagicMock()
        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: s3)
        monkeypatch.setattr(tf, "previous_release_module", lambda *a: None)
        translated = []
        monkeypatch.setattr(
            tf,
            "translate_published_template",
            lambda src, tpl, work, ver, prev=None, prev_zip=None: (
                translated.append((tpl, work)) or Path(work)
            ),
        )
        uploaded = {}
        monkeypatch.setattr(
            tf, "upload_module", lambda s3c, **kw: uploaded.update(kw) or {"ok": 1}
        )
        IDPClient(region=REGION).publish.publish_terraform(
            str(tmp_path), "b-us-west-2", "p", REGION, "1", variant="govcloud"
        )
        args = s3.download_file.call_args.args
        assert args[:2] == ("b-us-west-2", "p/idp-govcloud.yaml")
        work = tmp_path / ".aws-sam" / "terraform" / "govcloud"
        assert translated == [(str(work / "idp-govcloud.yaml"), str(work))]
        assert uploaded["variant"] == "govcloud"

    def test_publish_terraform_refuses_an_empty_version(self, monkeypatch, tmp_path):
        """The version names the zip and labels the deployment; without one
        nothing is read from S3."""
        from idp_sdk.operations import publish as pub

        s3 = MagicMock()
        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: s3)
        with pytest.raises(IDPConfigurationError, match="a version is required"):
            IDPClient(region=REGION).publish.publish_terraform(
                str(tmp_path), "b-us-west-2", "p", REGION, ""
            )
        s3.download_file.assert_not_called()

    def test_an_unreadable_published_template_is_named_and_not_translated(
        self, monkeypatch, tmp_path
    ):
        from idp_sdk.operations import publish as pub

        s3 = MagicMock()
        s3.download_file.side_effect = RuntimeError("403 Forbidden")
        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: s3)
        translated = []
        monkeypatch.setattr(
            tf,
            "translate_published_template",
            lambda *a: translated.append(a) or Path(a[2]),
        )
        with pytest.raises(IDPStackError) as err:
            IDPClient(region=REGION).publish.publish_terraform(
                str(tmp_path), "b-us-west-2", "p", REGION, "1"
            )
        assert "s3://b-us-west-2/p/idp-main.yaml" in str(err.value)
        assert "403 Forbidden" in str(err.value)
        assert translated == []

    def test_a_failed_module_upload_is_raised_as_a_stack_error(
        self, monkeypatch, tmp_path
    ):
        from idp_sdk.operations import publish as pub

        monkeypatch.setattr(pub.boto3, "client", lambda *a, **k: MagicMock())
        monkeypatch.setattr(tf, "previous_release_module", lambda *a: None)
        monkeypatch.setattr(
            tf,
            "translate_published_template",
            lambda src, tpl, work, ver, prev=None, prev_zip=None: Path(work),
        )

        def upload(s3c, **kw):
            raise OSError("connection reset")

        monkeypatch.setattr(tf, "upload_module", upload)
        with pytest.raises(IDPStackError, match="upload failed: connection reset"):
            IDPClient(region=REGION).publish.publish_terraform(
                str(tmp_path), "b-us-west-2", "p", REGION, "1"
            )

    def test_publish_terraform_refuses_an_unknown_variant(self, tmp_path):
        with pytest.raises(IDPConfigurationError, match="unknown Terraform"):
            IDPClient(region=REGION).publish.publish_terraform(
                str(tmp_path), "b", "p", REGION, "1", variant="minimal"
            )

    def test_a_translation_failure_fails_the_publish(self, monkeypatch, tmp_path):
        from idp_sdk.operations import publish as pub

        def boom(self, **kw):
            raise IDPStackError("translation failed: x")

        monkeypatch.setattr(pub.PublishOperation, "publish_terraform", boom)
        monkeypatch.setattr(
            "idp_sdk._core.publish.IDPPublisher", lambda verbose=False: MagicMock()
        )
        (tmp_path / "VERSION").write_text("1\n")
        result = IDPClient(region=REGION).publish.build(
            source_dir=str(tmp_path), bucket="b", prefix="p", terraform=True
        )
        assert not result.success
        assert "Terraform module publish failed" in (result.error or "")

    def _module_build(self, monkeypatch, tmp_path, bundled):
        from idp_sdk.operations import publish as pub

        monkeypatch.setattr(
            pub.PublishOperation,
            "publish_terraform",
            lambda self, **kw: {"moduleUrl": "u.zip", "sha256": "ab", "version": "1"},
        )
        publisher = MagicMock()
        publisher.published_extension_templates = [{"featureId": "sample-feature"}]
        monkeypatch.setattr(
            "idp_sdk._core.publish.IDPPublisher", lambda verbose=False: publisher
        )
        monkeypatch.setattr(
            pub.PublishOperation, "publish_bundled_extension_modules", bundled
        )
        (tmp_path / "VERSION").write_text("1\n")
        return IDPClient(region=REGION).publish.build(
            source_dir=str(tmp_path), bucket="b", prefix="p", terraform=True
        )

    def test_build_publishes_each_bundled_extensions_module(
        self, monkeypatch, tmp_path
    ):
        calls = []
        result = self._module_build(
            monkeypatch, tmp_path, lambda self, **kw: calls.append(kw) or []
        )
        assert result.success
        assert calls == [
            {
                "source_dir": str(tmp_path),
                "bucket": "b-us-west-2",
                "region": REGION,
                "public": False,
                "published": [{"featureId": "sample-feature"}],
            }
        ]

    def test_a_bundled_module_that_fails_fails_the_publish(self, monkeypatch, tmp_path):
        def boom(self, **kw):
            raise IDPStackError("sample-feature: cannot be translated")

        result = self._module_build(monkeypatch, tmp_path, boom)
        assert not result.success
        assert "Terraform extension module publish failed" in (result.error or "")
        assert "sample-feature" in (result.error or "")


class TestBundledExtensionModules:
    """``publish --terraform`` publishes each bundled extension's module too."""

    def test_each_module_is_translated_from_the_published_template(
        self, monkeypatch, tmp_path
    ):
        import boto3
        from moto import mock_aws

        from idp_sdk._core import extension_terraform as ext

        translated = []

        def translate(checkout, template, out, **kw):
            translated.append(Path(template).read_text())
            out.mkdir(parents=True, exist_ok=True)
            (out / "idp-terraform.json").write_text(json.dumps({"extension": True}))
            (out / "main.tf").write_text("# module\n")
            return out

        monkeypatch.setattr(ext, "translate_template", translate)
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
        with mock_aws():
            s3 = boto3.client("s3", region_name=REGION)
            s3.create_bucket(
                Bucket="b-us-west-2",
                CreateBucketConfiguration={"LocationConstraint": REGION},
            )
            for feature_id in ("sample-feature", "workflows"):
                s3.put_object(
                    Bucket="b-us-west-2",
                    Key=f"p/extensions/{feature_id}/template.yaml",
                    Body=f"# {feature_id} as published\n".encode(),
                )
            modules = IDPClient(
                region=REGION
            ).publish.publish_bundled_extension_modules(
                source_dir=str(tmp_path),
                bucket="b-us-west-2",
                region=REGION,
                public=False,
                published=[
                    {
                        "featureId": "sample-feature",
                        "version": "1.2.0",
                        "extensionBase": "p/extensions/sample-feature",
                        "templateKey": "p/extensions/sample-feature/template.yaml",
                        "workflowServiceRoles": False,
                    },
                    {
                        "featureId": "workflows",
                        "version": "0.1.0",
                        "extensionBase": "p/extensions/workflows",
                        "templateKey": "p/extensions/workflows/template.yaml",
                        "workflowServiceRoles": True,
                    },
                ],
            )
            keys = {
                o["Key"] for o in s3.list_objects_v2(Bucket="b-us-west-2")["Contents"]
            }
            pointer = json.loads(
                s3.get_object(
                    Bucket="b-us-west-2",
                    Key="p/extensions/sample-feature/terraform/latest.json",
                )["Body"].read()
            )
        # An extension that declares workflowServiceRoles gets a module too: a
        # Terraform host checks its roles by their generated names.
        assert translated == [
            "# sample-feature as published\n",
            "# workflows as published\n",
        ]
        assert [m["featureId"] for m in modules] == ["sample-feature", "workflows"]
        zip_key = ext.module_zip_key(
            "p/extensions/sample-feature", "sample-feature", "1.2.0"
        )
        assert zip_key in keys and f"{zip_key}.sha256" in keys
        assert pointer["sha256"] == modules[0]["sha256"]
        assert (
            ext.module_zip_key("p/extensions/workflows", "workflows", "0.1.0") in keys
        )

    @pytest.mark.parametrize("failure", ["unreadable", "untranslatable"])
    def test_a_module_that_cannot_be_made_names_its_extension(
        self, monkeypatch, tmp_path, failure
    ):
        import boto3
        from moto import mock_aws

        from idp_sdk._core import extension_terraform as ext

        def refuse(checkout, template, out, **kw):
            raise ext.ExtensionTerraformError("no mapping for AWS::Strays::Thing")

        monkeypatch.setattr(ext, "translate_template", refuse)
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
        with mock_aws():
            s3 = boto3.client("s3", region_name=REGION)
            s3.create_bucket(
                Bucket="b-us-west-2",
                CreateBucketConfiguration={"LocationConstraint": REGION},
            )
            if failure == "untranslatable":
                s3.put_object(
                    Bucket="b-us-west-2",
                    Key="p/extensions/x/template.yaml",
                    Body=b"# x\n",
                )
            with pytest.raises(IDPStackError) as caught:
                IDPClient(region=REGION).publish.publish_bundled_extension_modules(
                    source_dir=str(tmp_path),
                    bucket="b-us-west-2",
                    region=REGION,
                    public=False,
                    published=[
                        {
                            "featureId": "x",
                            "version": "1.0.0",
                            "extensionBase": "p/extensions/x",
                            "templateKey": "p/extensions/x/template.yaml",
                        }
                    ],
                )
        if failure == "unreadable":
            assert "cannot read the published template" in str(caught.value)
        else:
            assert str(caught.value).startswith("x: ")
            assert "AWS::Strays::Thing" in str(caught.value)

    def test_nothing_published_reads_nothing(self):
        assert (
            IDPClient(region=REGION).publish.publish_bundled_extension_modules(
                source_dir=".", bucket="b", region=REGION, public=False, published=[]
            )
            == []
        )


class TestFetch:
    def test_an_s3_url_is_read_through_the_s3_api_in_its_region(self):
        s3 = MagicMock()
        s3.get_object.return_value = {"Body": io.BytesIO(b"zip")}
        regions = []

        def factory(region):
            regions.append(region)
            return s3

        data = tf.fetch_url(
            "https://s3.eu-central-1.amazonaws.com/b/p/m.zip", s3_factory=factory
        )
        assert data == b"zip"
        assert regions == ["eu-central-1"]
        s3.get_object.assert_called_once_with(Bucket="b", Key="p/m.zip")

    def test_a_non_https_url_is_refused(self):
        with pytest.raises(IDPConfigurationError, match="HTTPS"):
            tf.fetch_url("http://example.com/m.zip")


PUBLIC_URL = (
    "https://s3.us-east-1.amazonaws.com/public-bucket/artifacts/0.6.16/"
    "terraform/idp-terraform-0.6.16.zip"
)


def _stubbed_s3(region, *, error_code=None, status=None, body=None):
    """A real botocore S3 client whose one ``get_object`` call is answered by a
    Stubber, so a refusal arrives as the ``ClientError`` botocore itself builds."""
    import boto3
    from botocore.response import StreamingBody
    from botocore.stub import Stubber

    s3 = boto3.client(
        "s3",
        region_name=region,
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )
    stubber = Stubber(s3)
    if error_code is not None:
        stubber.add_client_error(
            "get_object", service_error_code=error_code, http_status_code=status
        )
    else:
        stubber.add_response(
            "get_object", {"Body": StreamingBody(io.BytesIO(body), len(body))}
        )
    stubber.activate()
    return s3, stubber


class TestPublicObjectFallback:
    """A signed read S3 refuses is retried unsigned, as a public object."""

    def _unsigned(self, monkeypatch, result):
        calls = []

        def unsigned(region, bucket, key):
            calls.append((region, bucket, key))
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(tf, "unsigned_s3_read", unsigned)
        return calls

    def test_a_signed_read_that_succeeds_makes_no_unsigned_attempt(self, monkeypatch):
        s3, stubber = _stubbed_s3("us-east-1", body=b"signed")
        calls = self._unsigned(monkeypatch, AssertionError("not called"))
        assert tf.fetch_url(PUBLIC_URL, s3_factory=lambda r: s3) == b"signed"
        assert calls == []
        stubber.assert_no_pending_responses()

    @pytest.mark.parametrize(
        "code,status", [("AccessDenied", 403), ("Forbidden", 403), ("403", 403)]
    )
    def test_an_access_denied_signed_read_is_retried_unsigned(
        self, monkeypatch, code, status
    ):
        s3, _ = _stubbed_s3("us-east-1", error_code=code, status=status)
        calls = self._unsigned(monkeypatch, b"public")
        assert tf.fetch_url(PUBLIC_URL, s3_factory=lambda r: s3) == b"public"
        assert calls == [
            (
                "us-east-1",
                "public-bucket",
                "artifacts/0.6.16/terraform/idp-terraform-0.6.16.zip",
            )
        ]

    def test_both_reads_failing_names_both_attempts(self, monkeypatch):
        from botocore.exceptions import ClientError

        s3, _ = _stubbed_s3("us-east-1", error_code="AccessDenied", status=403)
        unsigned_error = ClientError(
            {
                "Error": {"Code": "AccessDenied", "Message": "Access Denied"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
            "GetObject",
        )
        self._unsigned(monkeypatch, unsigned_error)
        with pytest.raises(IDPConfigurationError) as info:
            tf.fetch_url(PUBLIC_URL, s3_factory=lambda r: s3)
        message = str(info.value)
        assert "signed S3 read" in message and "unsigned read" in message
        assert "neither readable by your identity nor public, or it does not exist" in (
            message
        )
        assert PUBLIC_URL in message
        assert info.value.__cause__ is unsigned_error

    @pytest.mark.parametrize(
        "code,status", [("NoSuchKey", 404), ("InternalError", 500)]
    )
    def test_any_other_error_is_raised_as_is_with_no_retry(
        self, monkeypatch, code, status
    ):
        from botocore.exceptions import ClientError

        s3, _ = _stubbed_s3("us-east-1", error_code=code, status=status)
        calls = self._unsigned(monkeypatch, b"public")
        with pytest.raises(ClientError) as info:
            tf.fetch_url(PUBLIC_URL, s3_factory=lambda r: s3)
        assert info.value.response["Error"]["Code"] == code
        assert calls == []

    def test_the_sha256_is_checked_on_the_unsigned_bytes(self, monkeypatch):
        s3, _ = _stubbed_s3("us-east-1", error_code="AccessDenied", status=403)
        self._unsigned(monkeypatch, b"tampered")
        expected = hashlib.sha256(b"genuine").hexdigest()
        with pytest.raises(IDPConfigurationError, match="sha256"):
            tf.load_module_zip(PUBLIC_URL, expected, s3_factory=lambda r: s3)

    def test_the_unsigned_bytes_pass_a_matching_sha256(self, monkeypatch):
        s3, _ = _stubbed_s3("us-east-1", error_code="AccessDenied", status=403)
        self._unsigned(monkeypatch, b"genuine")
        expected = hashlib.sha256(b"genuine").hexdigest()
        data = tf.load_module_zip(PUBLIC_URL, expected, s3_factory=lambda r: s3)
        assert data == b"genuine"

    def test_the_unsigned_read_sends_no_signature(self, monkeypatch):
        import boto3
        from botocore import UNSIGNED

        seen = {}
        client = MagicMock()
        client.get_object.return_value = {"Body": io.BytesIO(b"public")}

        def fake_client(service, region_name=None, config=None):
            seen.update(service=service, region=region_name, config=config)
            return client

        monkeypatch.setattr(boto3, "client", fake_client)
        assert tf.unsigned_s3_read("eu-west-1", "b", "k/m.zip") == b"public"
        assert seen["service"] == "s3" and seen["region"] == "eu-west-1"
        assert seen["config"].signature_version is UNSIGNED
        client.get_object.assert_called_once_with(Bucket="b", Key="k/m.zip")


class TestLocalModuleSource:
    """``terraform init`` reads the module the deploy checked, not a download."""

    def _deploy(self, monkeypatch, tmp_path, data, module_url=MODULE_URL):
        fetched = []

        def fetch(url, s3_factory=None):
            fetched.append(url)
            return data

        monkeypatch.setattr(tf, "fetch_url", fetch)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        calls = _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})})
        monkeypatch.setattr(tf.subprocess, "run", calls)
        IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=module_url,
            terraform_dir=str(tmp_path),
        )
        return fetched

    def test_main_tf_sources_the_extracted_module_and_names_its_url(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        data = _module_zip()
        fetched = self._deploy(monkeypatch, tmp_path, data)
        main_tf = (tmp_path / "main.tf").read_text()
        assert re.search(rf'source +=? *"{re.escape(tf.LOCAL_MODULE_SOURCE)}"', main_tf)
        assert "s3::" not in main_tf
        assert MODULE_URL in main_tf
        # The zip is read once; Terraform has nothing to download.
        assert fetched == [MODULE_URL]
        installed = tmp_path / tf.LOCAL_MODULE_DIR
        assert (installed / "main.tf").read_text() == "# module\n"
        assert json.loads((installed / tf.MANIFEST_NAME).read_text()) == MANIFEST

    def test_a_redeploy_replaces_the_extracted_module_whole(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._deploy(monkeypatch, tmp_path, _module_zip())
        stale = tmp_path / tf.LOCAL_MODULE_DIR / "dropped.tf"
        stale.write_text("# gone in the new module\n")
        self._deploy(monkeypatch, tmp_path, _module_zip())
        assert not stale.exists()
        assert not (tmp_path / f"{tf.LOCAL_MODULE_DIR}.partial").exists()

    def test_the_installed_module_is_what_read_manifest_from_dir_finds(self, tmp_path):
        tf.install_module(tmp_path, _module_zip())
        modules = tmp_path / ".terraform" / "modules"
        modules.mkdir(parents=True)
        # The modules.json shape terraform init writes for a local source,
        # measured with Terraform 1.17.1 and OpenTofu 1.13.9.
        (modules / "modules.json").write_text(
            json.dumps(
                {
                    "Modules": [
                        {"Key": "", "Source": "", "Dir": "."},
                        {
                            "Key": "idp",
                            "Source": tf.LOCAL_MODULE_SOURCE,
                            "Dir": tf.LOCAL_MODULE_DIR,
                        },
                    ]
                }
            )
        )
        assert tf.read_manifest_from_dir(tmp_path) == MANIFEST

    def test_an_entry_outside_the_module_directory_is_refused(self, tmp_path):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../escape.tf", "# no\n")
        with pytest.raises(IDPConfigurationError, match="outside the module"):
            tf.install_module(tmp_path, buf.getvalue())
        assert not (tmp_path.parent / "escape.tf").exists()
        assert not (tmp_path / tf.LOCAL_MODULE_DIR).exists()

    @staticmethod
    def _zip_of(files):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, text in files.items():
                zf.writestr(name, text)
        return buf.getvalue()

    #: The steps of a swap, in order. The three renames are, in turn, the staging
    #: directory to staged (stage_module), the live module aside and the staged
    #: module in (activate_staged_module); each label below interrupts the rename
    #: it names, by its position among the renames.
    SWAP_STEPS = [
        "extract",
        "finish staging",
        "move old aside",
        "move new in",
        "remove old",
    ]

    @pytest.mark.parametrize("step", SWAP_STEPS)
    def test_a_swap_interrupted_at_any_step_leaves_a_whole_module_next_run(
        self, monkeypatch, tmp_path, step
    ):
        old = self._zip_of({"main.tf": "# old\n", "old_only.tf": "# old\n"})
        new = self._zip_of({"main.tf": "# new\n"})
        tf.install_module(tmp_path, old)
        target = tmp_path / tf.LOCAL_MODULE_DIR

        class Interrupted(BaseException):
            """Stands for a kill: no handler in install_module catches it."""

        with monkeypatch.context() as m:
            if step == "extract":
                m.setattr(
                    zipfile.ZipFile,
                    "extractall",
                    lambda self, path: (_ for _ in ()).throw(Interrupted()),
                )
            elif step == "remove old":
                real_rmtree = tf.shutil.rmtree

                def rmtree(path, *a, **kw):
                    if Path(path).name.endswith(".previous"):
                        raise Interrupted()
                    return real_rmtree(path, *a, **kw)

                m.setattr(tf.shutil, "rmtree", rmtree)
            else:
                nth = self.SWAP_STEPS.index(step)  # 1, 2 or 3: which rename
                real_rename = Path.rename
                count = {"n": 0}

                def rename(self, dst):
                    count["n"] += 1
                    if count["n"] == nth:
                        raise Interrupted()
                    return real_rename(self, dst)

                m.setattr(Path, "rename", rename)
            with pytest.raises(Interrupted):
                tf.install_module(tmp_path, new)

        # Before the next run, recovery alone leaves a whole module, old or new.
        tf.recover_module_dir(tmp_path)
        assert (target / "main.tf").read_text() in ("# old\n", "# new\n")
        if (target / "main.tf").read_text() == "# old\n":
            assert (target / "old_only.tf").exists()
        else:
            assert not (target / "old_only.tf").exists()
        assert sorted(p.name for p in tmp_path.iterdir()) == [tf.LOCAL_MODULE_DIR]
        # And the next install ends with the new module and nothing left over.
        tf.install_module(tmp_path, new)
        assert (target / "main.tf").read_text() == "# new\n"
        assert not (target / "old_only.tf").exists()
        assert sorted(p.name for p in tmp_path.iterdir()) == [tf.LOCAL_MODULE_DIR]

    def test_a_staging_directory_a_killed_extraction_left_is_removed(self, tmp_path):
        tf.install_module(tmp_path, self._zip_of({"main.tf": "# old\n"}))
        partial = tmp_path / f"{tf.LOCAL_MODULE_DIR}.partial"
        partial.mkdir()
        (partial / "main.tf").write_text("# half\n")
        tf.install_module(tmp_path, self._zip_of({"main.tf": "# new\n"}))
        assert not partial.exists()
        assert (tmp_path / tf.LOCAL_MODULE_DIR / "main.tf").read_text() == "# new\n"

    def test_render_main_tf_without_a_module_source_keeps_the_s3_getter(self):
        text = tf.render_main_tf(REGION, MODULE_URL, {}, {})
        source = re.escape(tf.terraform_module_source(MODULE_URL))
        assert re.search(rf'source += "{source}"', text)


def test_a_retained_buckets_settings_are_reported_with_the_bucket_not_as_other():
    state = {
        "values": {
            "root_module": {
                "child_modules": [
                    {
                        "address": "module.idp",
                        "resources": [
                            {
                                "address": "module.idp.aws_s3_bucket.b",
                                "type": "aws_s3_bucket",
                                "values": {"bucket": "stk-b-1"},
                            },
                            {
                                "address": "module.idp.aws_s3_bucket_versioning.b_versioning",
                                "type": "aws_s3_bucket_versioning",
                                "values": {"bucket": "stk-b-1"},
                            },
                        ],
                    }
                ]
            }
        }
    }
    report = tf.retained_report(
        state,
        [
            "module.idp.aws_s3_bucket.b",
            "module.idp.aws_s3_bucket_versioning.b_versioning",
        ],
    )
    assert [r["physical_id"] for r in report["s3_buckets"]] == ["stk-b-1"]
    assert report["other"] == []


class TestLabelStackUnreadable:
    """Where a service control policy denies every ``cloudformation:`` action,
    the deploy's read of the label stack is refused; it must carry on as for a
    deployment with no label (``enable_cfn_stack_label = false``)."""

    def _deployer(self, error_code=None, message=""):
        import boto3
        from botocore.stub import Stubber

        cfn = boto3.client("cloudformation", region_name=REGION)
        stub = Stubber(cfn)
        if error_code:
            stub.add_client_error(
                "describe_stacks",
                service_error_code=error_code,
                service_message=message,
            )
        stub.activate()
        return type("D", (), {"cfn": cfn})()

    def test_access_denied_reads_as_no_stack(self, caplog):
        from idp_sdk.operations.stack import StackOperation

        deployer = self._deployer("AccessDenied", "explicit deny in an SCP")
        with caplog.at_level("WARNING"):
            assert StackOperation._describe_stack(deployer, "tfidp") is None
        assert "treating it as absent" in caplog.text

    def test_another_error_still_raises(self):
        from botocore.exceptions import ClientError

        from idp_sdk.operations.stack import StackOperation

        deployer = self._deployer("Throttling", "Rate exceeded")
        with pytest.raises(ClientError):
            StackOperation._describe_stack(deployer, "tfidp")


class TestLabelSwitch:
    """``cfn_stack_label`` (``--terraform-no-label``): the label stack is the one
    thing a Terraform deployment creates through CloudFormation, so turning it
    off has to be possible from idp-cli and has to survive a later deploy."""

    def _write(self, tmp_path, **kwargs):
        return tf.write_root_config(
            tmp_path,
            region=REGION,
            module_url=MODULE_URL,
            stack_name="tfidp",
            admin_email="a@example.com",
            parameters={},
            manifest=MANIFEST,
            **kwargs,
        )

    def test_off_writes_the_module_variable(self, tmp_path):
        self._write(tmp_path, cfn_stack_label=False)
        main_tf = (tmp_path / "main.tf").read_text()
        assert re.search(r"^\s+enable_cfn_stack_label\s+= false$", main_tf, re.M)
        assert tf.label_disabled_in(tmp_path / "main.tf")

    def test_a_later_deploy_that_says_nothing_keeps_it_off(self, tmp_path):
        self._write(tmp_path, cfn_stack_label=False)
        self._write(tmp_path)
        assert tf.label_disabled_in(tmp_path / "main.tf")

    def test_it_can_be_turned_back_on_and_is_on_by_default(self, tmp_path):
        self._write(tmp_path, cfn_stack_label=False)
        self._write(tmp_path, cfn_stack_label=True)
        assert "enable_cfn_stack_label" not in (tmp_path / "main.tf").read_text()
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        self._write(fresh)
        assert not tf.label_disabled_in(fresh / "main.tf")


class _RecordingCfn:
    """A CloudFormation client that records every call. ``describe_stacks``
    answers with ``stack`` (or "does not exist"); any other call fails the test,
    so a CloudFormation call the deploy was not expected to make is caught
    whatever its name."""

    def __init__(self, calls, stack=None):
        from botocore.exceptions import ClientError

        self._calls = calls
        self._stack = stack
        self.exceptions = type("E", (), {"ClientError": ClientError})

    def describe_stacks(self, **kwargs):
        from botocore.exceptions import ClientError

        self._calls.append(("describe_stacks", kwargs))
        if self._stack is None:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": "Stack with id tfidp does not exist",
                    }
                },
                "DescribeStacks",
            )
        return {"Stacks": [self._stack]}

    def __getattr__(self, name):
        self._calls.append((name, None))
        raise AssertionError(f"unexpected CloudFormation call {name}")


class TestNoCloudFormationCallWithTheLabelOff:
    """With the label stack off, ``deploy_terraform`` makes no CloudFormation call
    at all: no same-name check, no read of recorded parameters, no outputs. That
    is what lets it run where every ``cloudformation:`` action is denied without
    a single refused request, which the live test
    (scripts/sdlc/terraform_no_cloudformation_test.py) counts as a regression."""

    LABEL = {
        "StackId": "arn:aws:cloudformation:us-west-2:111122223333:stack/tfidp/x",
        "Description": "IDP (Terraform) read-only",
        "Outputs": [
            {"OutputKey": "S3InputBucketName", "OutputValue": "tfidp-input"},
            {"OutputKey": "TerraformResourceDirectory", "OutputValue": "s3://b/k"},
        ],
    }

    def _deploy(self, monkeypatch, tmp_path, stack=None, **kwargs):
        from idp_sdk._core.stack import StackDeployer

        calls = []

        def init(deployer, region=None):
            deployer.region = region
            deployer.cfn = _RecordingCfn(calls, stack)

        monkeypatch.setattr(StackDeployer, "__init__", init)
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: _module_zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(
            tf.subprocess,
            "run",
            _Calls({SHOW_PLAN: json.dumps({"resource_changes": []})}),
        )
        result = IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
            **kwargs,
        )
        return result, calls

    def _label_off_directory(self, tmp_path):
        TestLabelSwitch()._write(tmp_path, cfn_stack_label=False)
        assert tf.label_disabled_in(tmp_path / "main.tf")

    def test_label_off_makes_no_cloudformation_call(
        self, monkeypatch, tmp_path, caplog
    ):
        with caplog.at_level("INFO"):
            result, calls = self._deploy(
                monkeypatch, tmp_path, stack=self.LABEL, cfn_stack_label=False
            )
        assert calls == []
        assert result.success and result.outputs == {} and result.stack_id is None
        assert "label stack is off for tfidp, so no label is read" in caplog.text

    def test_a_directory_with_the_label_off_makes_no_cloudformation_call(
        self, monkeypatch, tmp_path
    ):
        """``cfn_stack_label=None`` keeps what ``main.tf`` says, and that is read
        before anything else, so the deploy does not ask CloudFormation first."""
        self._label_off_directory(tmp_path)
        result, calls = self._deploy(monkeypatch, tmp_path, stack=self.LABEL)
        assert calls == []
        assert result.success
        assert tf.label_disabled_in(tmp_path / "main.tf")

    def test_label_off_keeps_parameters_from_the_directory_not_a_label(
        self, monkeypatch, tmp_path
    ):
        """No label is read, so nothing is passed as its recorded values."""
        seen = {}
        original = tf.write_root_config

        def recording(directory, **kwargs):
            seen["recorded"] = kwargs.get("recorded")
            return original(directory, **kwargs)

        monkeypatch.setattr(tf, "write_root_config", recording)
        self._deploy(monkeypatch, tmp_path, stack=self.LABEL, cfn_stack_label=False)
        assert seen["recorded"] is None

    def test_label_off_skips_the_same_name_stack_refusal(self, monkeypatch, tmp_path):
        """That refusal reads CloudFormation, so with the label off it is not
        made, even where a CloudFormation stack of the name would answer."""
        foreign = {"Description": "IDP stack"}
        result, calls = self._deploy(
            monkeypatch, tmp_path, stack=foreign, cfn_stack_label=False
        )
        assert calls == [] and result.success

    def test_label_on_still_reads_the_label_before_and_after(
        self, monkeypatch, tmp_path
    ):
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        result, calls = self._deploy(monkeypatch, tmp_path, stack=self.LABEL)
        assert calls == [
            ("describe_stacks", {"StackName": "tfidp"}),
            ("describe_stacks", {"StackName": "tfidp"}),
        ]
        assert result.outputs["S3InputBucketName"] == "tfidp-input"
        assert result.stack_id == self.LABEL["StackId"]

    def test_turning_the_label_back_on_reads_it_again(self, monkeypatch, tmp_path):
        self._label_off_directory(tmp_path)
        _, calls = self._deploy(monkeypatch, tmp_path, cfn_stack_label=True)
        assert [c[0] for c in calls] == ["describe_stacks", "describe_stacks"]

    def test_turning_an_existing_label_off_reads_it_once_first(
        self, monkeypatch, tmp_path
    ):
        """On-to-off: the label still holds the parameters in effect, and the
        creation-fixed values the deploy is held to, so it is read before the
        apply. After the apply it is gone, so it is not read again."""
        TestLabelSwitch()._write(tmp_path)
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        assert not tf.label_disabled_in(tmp_path / "main.tf")
        label = {
            **self.LABEL,
            "Parameters": [
                {"ParameterKey": "MaxConcurrentWorkflows", "ParameterValue": "7"}
            ],
        }
        result, calls = self._deploy(
            monkeypatch, tmp_path, stack=label, cfn_stack_label=False
        )
        assert calls == [("describe_stacks", {"StackName": "tfidp"})]
        tfvars = tf.parse_tfvars((tmp_path / "terraform.tfvars").read_text())
        assert tfvars["max_concurrent_workflows"] == 7
        assert tf.label_disabled_in(tmp_path / "main.tf")
        assert result.outputs == {} and result.stack_id is None

    def test_a_main_tf_without_the_off_line_reads_the_label(
        self, monkeypatch, tmp_path
    ):
        """A main.tf that exists without the off line has the label on, whatever
        this deploy asks for, so its label is read."""
        TestLabelSwitch()._write(tmp_path, cfn_stack_label=True)
        _, calls = self._deploy(monkeypatch, tmp_path, cfn_stack_label=False)
        assert calls[:1] == [("describe_stacks", {"StackName": "tfidp"})]

    def test_label_on_still_refuses_a_cloudformation_stack_of_that_name(
        self, monkeypatch, tmp_path
    ):
        with pytest.raises(IDPConfigurationError, match="is a CloudFormation stack"):
            self._deploy(monkeypatch, tmp_path, stack={"Description": "IDP stack"})


class TestRetriedUpgradeKeepsTheEarlierProtection:
    """A deploy run again after its upgrade's plan was refused still refuses what
    only the earlier module protected: the first attempt installs the new module
    before it plans, so the module installed on the retry is already the new one.
    Measured on an upgrade of a 0.6.17 deployment with EnableWorkflows=true, whose
    retry planned the DMN engine's artifact bucket for deletion unrefused."""

    BUCKET = "aws_s3_bucket.engine_artifact_bucket"

    @staticmethod
    def _manifest(version, stateful):
        return {**MANIFEST, "version": version, "statefulAddresses": stateful}

    def _deploy(self, monkeypatch, directory, data, plan=None, **kwargs):
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: data)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        plan = plan or {"resource_changes": []}
        monkeypatch.setattr(
            tf.subprocess, "run", _LocalInit(directory, {SHOW_PLAN: json.dumps(plan)})
        )
        return IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(directory),
            **kwargs,
        )

    def test_the_retry_is_refused_too_until_an_apply_succeeds(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._deploy(
            monkeypatch, tmp_path, _module_zip(self._manifest("0.6.17", [self.BUCKET]))
        )
        new = _module_zip(self._manifest("0.7.0", []))
        plan = {"resource_changes": [_change(f"module.idp.{self.BUCKET}[0]", "delete")]}
        for _attempt in range(2):
            with pytest.raises(IDPStackError, match="engine_artifact_bucket"):
                self._deploy(monkeypatch, tmp_path, new, plan)
        assert (tmp_path / tf.PREVIOUS_MANIFEST_FILE).exists()
        # A record of another shape is refused, never read as no protection.
        good = (tmp_path / tf.PREVIOUS_MANIFEST_FILE).read_text()
        (tmp_path / tf.PREVIOUS_MANIFEST_FILE).write_text('{"statefulAddresses": "x"}')
        with pytest.raises(IDPConfigurationError, match="not a list of addresses"):
            self._deploy(monkeypatch, tmp_path, new, plan)
        (tmp_path / tf.PREVIOUS_MANIFEST_FILE).write_text(good)
        self._deploy(monkeypatch, tmp_path, new, plan, allow_replace_stateful=True)
        assert not (tmp_path / tf.PREVIOUS_MANIFEST_FILE).exists()

    def test_a_redeploy_of_the_same_version_records_nothing(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        data = _module_zip(self._manifest("0.7.0", []))
        self._deploy(monkeypatch, tmp_path, data)
        self._deploy(monkeypatch, tmp_path, data)
        assert not (tmp_path / tf.PREVIOUS_MANIFEST_FILE).exists()

    def test_an_unreadable_record_is_refused(self, monkeypatch, tmp_path, no_cfn_stack):
        self._deploy(monkeypatch, tmp_path, _module_zip(self._manifest("0.7.0", [])))
        (tmp_path / tf.PREVIOUS_MANIFEST_FILE).write_text("{not json")
        with pytest.raises(IDPConfigurationError, match="cannot be read"):
            self._deploy(
                monkeypatch, tmp_path, _module_zip(self._manifest("0.7.0", []))
            )


class _CyclingPlan(_LocalInit):
    """``_LocalInit`` whose first ``plan`` is refused, with ``first_plan`` as its
    output, and whose later ones succeed."""

    def __init__(self, directory, outputs, first_plan):
        super().__init__(directory, outputs)
        self.first_plan = first_plan
        self.plans = 0

    def __call__(self, cmd, **kwargs):
        if cmd[1:2] == ["plan"]:
            self.plans += 1
            # The streamed plan, then the captured one that classifies its failure.
            if self.plans <= 2:
                self.cmds.append(cmd[1:])
                return subprocess.CompletedProcess(cmd, 1, self.first_plan, "")
        return super().__call__(cmd, **kwargs)


class _CyclingTwice(_CyclingPlan):
    """``_CyclingPlan`` whose first two plans (each streamed, then captured) are
    refused with ``first_plan``."""

    def __call__(self, cmd, **kwargs):
        if cmd[1:2] == ["plan"] and 2 <= self.plans < 4:
            self.plans += 1
            self.cmds.append(cmd[1:])
            return subprocess.CompletedProcess(cmd, 1, self.first_plan, "")
        return super().__call__(cmd, **kwargs)


class _NoStateYet(_LocalInit):
    """``_LocalInit`` in a backend holding no state, where ``terraform state
    list`` and ``state pull`` exit 1 with "No state file was found!"."""

    def __call__(self, cmd, **kwargs):
        if cmd[1:3] in (["state", "list"], ["state", "pull"]):
            self.cmds.append(cmd[1:])
            return subprocess.CompletedProcess(cmd, 1, "", "No state file was found!\n")
        return super().__call__(cmd, **kwargs)


class TestBoundaryRewriteAtDeploy:
    """``deploy --terraform`` rewrites the recorded dependencies only when an
    update's plan is refused with ``Error: Cycle``, and then plans again."""

    STATE = {
        "version": 4,
        "serial": 3,
        "lineage": "l",
        "resources": [
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "aws_lambda_function",
                "name": "f",
                "instances": [{"dependencies": ["module.idp.time_sleep.gone"]}],
            },
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "time_sleep",
                "name": "gone",
                "instances": [{"dependencies": []}],
            },
        ],
    }
    CYCLE = "\x1b[31mError: \x1b[0mCycle: module.idp.aws_lambda_function.f, ...\n"

    @staticmethod
    def _zip() -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                zipfile.ZipInfo("main.tf"), 'resource "aws_lambda_function" "f" {\n}\n'
            )
            zf.writestr(zipfile.ZipInfo(tf.MANIFEST_NAME), json.dumps(MANIFEST))
        return buf.getvalue()

    def _deploy(self, monkeypatch, directory, state, first_plan=None, calls=None):
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: self._zip())
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        outputs = {
            SHOW_PLAN: json.dumps({"resource_changes": []}),
            "state pull": json.dumps(state),
            "state list": "".join(
                f"{r['module']}.{r['type']}.{r['name']}\n"
                for r in state.get("resources", [])
            ),
        }
        if calls is None:
            calls = (
                _LocalInit(directory, outputs)
                if first_plan is None
                else _CyclingPlan(directory, outputs, first_plan)
            )
        monkeypatch.setattr(tf.subprocess, "run", calls)
        self.calls = calls
        self.result = IDPClient(
            stack_name="tfidp", region=REGION
        ).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(directory),
        )
        return [c[:2] for c in calls.cmds]

    def test_a_cycle_is_rewritten_and_planned_again(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        cmds = self._deploy(monkeypatch, tmp_path, self.STATE, self.CYCLE)
        plans = [i for i, c in enumerate(cmds) if c[:1] == ["plan"]]
        assert len(plans) == 3
        push = cmds.index(["state", "push"])
        assert plans[1] < push < plans[2]
        assert cmds[-1][:1] == ["apply"]

    def test_a_cycle_left_after_the_first_rewrite_gets_the_second(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """A state written by 0.6.15 or 0.6.16 (#2860): the plan still cycles
        after the first rewrite, so every record of the declared function is
        removed, and the plan is made once more."""
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        state = json.loads(json.dumps(self.STATE))
        state["resources"].append(
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "aws_lambda_function",
                "name": "f",
                "instances": [],
            }
        )
        state["resources"][0]["instances"][0]["dependencies"] = [
            "module.idp.time_sleep.gone",
            "module.idp.aws_lambda_function.f",
        ]
        calls = _CyclingTwice(
            tmp_path,
            {
                SHOW_PLAN: json.dumps({"resource_changes": []}),
                "state pull": json.dumps(state),
                "state list": "",
            },
            self.CYCLE,
        )
        cmds = self._deploy(monkeypatch, tmp_path, state, calls=calls)
        plans = [i for i, c in enumerate(cmds) if c[:1] == ["plan"]]
        pushes = [i for i, c in enumerate(cmds) if c[:2] == ["state", "push"]]
        # Refused, first rewrite, refused again, second rewrite, planned.
        assert len(plans) == 5 and len(pushes) == 2
        assert plans[1] < pushes[0] < plans[2] < plans[3] < pushes[1] < plans[4]
        assert cmds[-1][:1] == ["apply"]
        # The fake's `state pull` answers the original state each time, so the
        # counts are not cumulative; the order and the kinds are what count.
        first, second = self.result.notes
        assert first.startswith("first rewrite: removed 1 recorded dependencies on")
        assert second.startswith("second rewrite: removed 2 recorded dependencies of")

    def test_a_cycle_left_after_both_rewrites_is_refused_and_put_back(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")

        class Always(_LocalInit):
            def __call__(inner, cmd, **kwargs):
                if cmd[1:2] == ["plan"]:
                    inner.cmds.append(cmd[1:])
                    return subprocess.CompletedProcess(cmd, 1, self.CYCLE, "")
                return super().__call__(cmd, **kwargs)

        calls = Always(
            tmp_path,
            {
                SHOW_PLAN: json.dumps({"resource_changes": []}),
                "state pull": json.dumps(self.STATE),
                "state list": "",
            },
        )
        with pytest.raises(IDPStackError, match="again after the recorded"):
            self._deploy(monkeypatch, tmp_path, self.STATE, calls=calls)
        assert not any(c[:1] == ["apply"] for c in calls.cmds)

    def test_a_plan_that_does_not_cycle_rewrites_nothing(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        cmds = self._deploy(monkeypatch, tmp_path, self.STATE)
        assert ["state", "push"] not in cmds
        assert len([c for c in cmds if c[:1] == ["plan"]]) == 1

    def test_another_plan_failure_is_raised_without_a_rewrite(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        with pytest.raises(IDPStackError, match="exit code 1"):
            self._deploy(monkeypatch, tmp_path, self.STATE, "Error: Invalid value\n")
        assert ["state", "push"] not in [c[:2] for c in self.calls.cmds]

    def test_a_cycle_with_nothing_to_rewrite_is_refused(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        state = json.loads(json.dumps(self.STATE))
        state["resources"][0]["instances"][0]["dependencies"] = []
        with pytest.raises(IDPStackError, match="no recorded dependency"):
            self._deploy(monkeypatch, tmp_path, state, self.CYCLE)

    def test_a_first_deploy_rewrites_nothing(self, monkeypatch, tmp_path, no_cfn_stack):
        with pytest.raises(IDPStackError, match="Error: Cycle"):
            self._deploy(monkeypatch, tmp_path, self.STATE, self.CYCLE)
        assert ["state", "push"] not in [c[:2] for c in self.calls.cmds]

    @staticmethod
    def _own_backend(directory, kind="s3", config=None):
        config = {"bucket": "own", "key": "idp.tfstate"} if config is None else config
        body = "".join(f'    {k} = "{v}"\n' for k, v in config.items())
        (directory / "backend.tf").write_text(
            f'terraform {{\n  backend "{kind}" {{\n{body}  }}\n}}\n'
        )
        (directory / ".terraform").mkdir(exist_ok=True)
        (directory / ".terraform" / tf.LOCAL_STATE_FILE).write_text(
            json.dumps({"backend": {"type": kind, "config": config}})
        )

    def test_a_first_deploy_to_a_backend_holding_no_state_file_is_a_create(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        # Terraform exits 1 with "No state file was found!" from `state list`
        # and `state pull` in a backend that has never been written to.
        self._own_backend(tmp_path)
        calls = _NoStateYet(tmp_path)
        self._deploy(monkeypatch, tmp_path, {}, calls=calls)
        assert self.result.operation == "CREATE"
        assert calls.cmds[-1][:1] == ["apply"]

    def test_a_first_deploy_to_a_local_backend_holding_no_state_is_a_create(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._own_backend(tmp_path, "local", {})
        self._deploy(monkeypatch, tmp_path, {}, calls=_NoStateYet(tmp_path))
        assert self.result.operation == "CREATE"

    def test_an_update_in_a_local_backend_with_a_path_of_its_own_is_rewritten(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._own_backend(tmp_path, "local", {"path": "state/idp.tfstate"})
        assert not (tmp_path / tf.LOCAL_STATE_FILE).exists()
        cmds = self._deploy(monkeypatch, tmp_path, self.STATE, self.CYCLE)
        plans = [i for i, c in enumerate(cmds) if c[:1] == ["plan"]]
        assert len(plans) == 3
        assert plans[1] < cmds.index(["state", "push"]) < plans[2]
        assert self.result.operation == "UPDATE"

    def test_a_first_deploy_to_an_empty_backend_of_its_own_rewrites_nothing(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._own_backend(tmp_path)
        with pytest.raises(IDPStackError, match="on a first deploy"):
            self._deploy(monkeypatch, tmp_path, {}, self.CYCLE)
        assert ["state", "push"] not in [c[:2] for c in self.calls.cmds]

    def test_an_update_in_a_backend_of_its_own_is_rewritten_and_planned_again(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._own_backend(tmp_path)
        assert not (tmp_path / tf.LOCAL_STATE_FILE).exists()
        cmds = self._deploy(monkeypatch, tmp_path, self.STATE, self.CYCLE)
        plans = [i for i, c in enumerate(cmds) if c[:1] == ["plan"]]
        assert len(plans) == 3
        push = cmds.index(["state", "push"])
        assert plans[1] < push < plans[2]
        assert cmds[-1][:1] == ["apply"]

    def test_an_update_in_a_backend_of_its_own_reports_an_update(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._own_backend(tmp_path)
        self._deploy(monkeypatch, tmp_path, self.STATE)
        assert self.result.operation == "UPDATE"


class TestRetriedUpgradeKeepsTheRolePolicyCheck(
    TestRetriedUpgradeKeepsTheEarlierProtection
):
    """The role-policy convergence check of an upgrade across 0.6.16 reads the module
    before the upgrade, also on the retry that applies after a refused attempt."""

    def test_the_retry_that_applies_runs_the_follow_up_plan(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        self._deploy(
            monkeypatch, tmp_path, _module_zip(self._manifest("0.6.15", [self.BUCKET]))
        )
        new = _module_zip(self._manifest("0.7.0", []))
        plan = {"resource_changes": [_change(f"module.idp.{self.BUCKET}[0]", "delete")]}
        with pytest.raises(IDPStackError, match="engine_artifact_bucket"):
            self._deploy(monkeypatch, tmp_path, new, plan)
        calls = _LocalInit(tmp_path, {SHOW_PLAN: json.dumps(plan)})
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: new)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", calls)
        IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
            allow_replace_stateful=True,
        )
        # The deploy's plan, then the follow-up plan of the 0.6.16 check.
        assert len([c for c in calls.cmds if c[:1] == ["plan"]]) == 2


class TestPlanOnly:
    """``deploy_terraform(plan_only=True)`` (``--terraform-plan-only``, and
    ``idp-cli upgrade check --terraform-dir``) plans, runs every guard, writes the
    plan as text, puts the state back and applies nothing (#2853)."""

    PLAN = {
        "resource_changes": [
            _change("module.idp.aws_lambda_function.f", "create", "delete"),
            _change("module.idp.aws_iam_role.r", "update"),
            _change("module.idp.aws_iam_role.n", "create"),
            _change("module.idp.time_sleep.gone", "delete"),
            _change("module.idp.x.y", "no-op"),
            {
                "address": "module.idp.aws_s3_bucket.b",
                "change": {"actions": ["no-op"], "importing": {"id": "b"}},
            },
        ]
    }

    def _deploy(self, monkeypatch, tmp_path, calls, data=None, **kwargs):
        data = data or _module_zip()
        monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: data)
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", calls)
        return IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
            admin_email="a@example.com",
            module_url=MODULE_URL,
            terraform_dir=str(tmp_path),
            plan_only=True,
            **kwargs,
        )

    def test_nothing_is_applied_and_the_plan_is_written(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        calls = _LocalInit(
            tmp_path,
            {
                SHOW_PLAN: json.dumps(self.PLAN),
                f"show -no-color {tf.PLAN_FILE}": "Plan: 1 to add\n",
            },
        )
        result = self._deploy(monkeypatch, tmp_path, calls)
        assert result.operation == "PLAN" and result.planned_operation == "CREATE"
        assert result.plan_summary == {
            "create": 1,
            "update": 1,
            "delete": 1,
            "replace": 1,
            "import": 1,
            "forget": 0,
        }
        assert not any(c[:1] == ["apply"] for c in calls.cmds)
        text = tmp_path / tf.PLAN_TEXT_FILE
        assert result.plan_file == str(text)
        assert text.read_text() == "Plan: 1 to add\n"
        assert text.stat().st_mode & 0o077 == 0
        assert not (tmp_path / tf.PLAN_FILE).exists()

    def test_the_state_a_cycle_rewrote_is_put_back(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        """The rewrite pushed a state; a plan-only run pushes the one it found
        back, at a higher serial, so the deployment is as it was."""
        (tmp_path / tf.LOCAL_STATE_FILE).write_text("{}")
        state = TestBoundaryRewriteAtDeploy.STATE
        calls = _StatefulCalls({SHOW_PLAN: json.dumps(self.PLAN)}, state)
        cycle = TestBoundaryRewriteAtDeploy.CYCLE
        plans = []

        def run(cmd, **kwargs):
            if cmd[1:2] == ["init"]:
                _LocalInit(tmp_path)(cmd, **kwargs)
            if cmd[1:2] == ["plan"]:
                plans.append(cmd)
                calls.cmds.append(cmd[1:])
                if len(plans) <= 2:
                    return subprocess.CompletedProcess(cmd, 1, cycle, "")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return calls(cmd, **kwargs)

        result = self._deploy(
            monkeypatch, tmp_path, run, data=TestBoundaryRewriteAtDeploy._zip()
        )
        pushes = [c for c in calls.cmds if c[:2] == ["state", "push"]]
        assert len(pushes) == 2
        assert tf._without_serial(calls.state) == tf._without_serial(state)
        assert calls.state["serial"] > state["serial"]
        assert any(n.startswith("first rewrite") for n in result.notes)
        assert any("put back" in n for n in result.notes)
        assert not any(c[:1] == ["apply"] for c in calls.cmds)

    def test_a_refused_plan_is_raised_with_the_plan_written(
        self, monkeypatch, tmp_path, no_cfn_stack
    ):
        refused = {
            "resource_changes": [
                _change("module.idp.aws_dynamodb_table.tracking_table", "delete")
            ]
        }
        calls = _LocalInit(
            tmp_path,
            {
                SHOW_PLAN: json.dumps(refused),
                f"show -no-color {tf.PLAN_FILE}": "Plan: 0 to add, 1 to destroy\n",
            },
        )
        monkeypatch.setattr(
            tf,
            "fetch_url",
            lambda url, s3_factory=None: _module_zip(
                {**MANIFEST, "statefulAddresses": ["aws_dynamodb_table.tracking_table"]}
            ),
        )
        monkeypatch.setattr(tf.shutil, "which", lambda b: "/usr/bin/terraform")
        monkeypatch.setattr(tf.subprocess, "run", calls)
        with pytest.raises(IDPStackError, match="tracking_table"):
            IDPClient(stack_name="tfidp", region=REGION).stack.deploy_terraform(
                admin_email="a@example.com",
                module_url=MODULE_URL,
                terraform_dir=str(tmp_path),
                plan_only=True,
            )
        assert (tmp_path / tf.PLAN_TEXT_FILE).is_file()
        assert not any(c[:1] == ["apply"] for c in calls.cmds)
