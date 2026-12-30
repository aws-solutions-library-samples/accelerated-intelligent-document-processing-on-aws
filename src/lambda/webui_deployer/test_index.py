# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""WebUIDeployerFunction: the prebuilt web UI copied into WebUIBucket.

Run against moto's S3 with a versioned bucket, as WebUIBucket is, so that cache
headers, the two-generation cleanup, ``features/``, the once-per-key re-encryption
and the rollback's restore of overwritten versions are all read back from the
bucket rather than from calls. CloudFront and the stack status are stubbed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "webui_deployer_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

REGION = "us-east-1"
STACK_ID = f"arn:aws:cloudformation:{REGION}:123456789012:stack/IDP1/guid"
ARTIFACTS = "artifacts-bucket"
WEBUI = "webui-bucket"
FEATURE_KEY = "features/docs-by-status/v0.2.2/ui-bundle.js"

CONFIG = {
    "settingsParameter": "IDP1-Settings",
    "region": REGION,
    "userPoolId": "us-east-1_EXAMPLE1",
    "userPoolClientId": "exampleclientid",
    "identityPoolId": "us-east-1:00000000-0000-0000-0000-000000000000",
    "apiBaseUrl": "https://abcdefghij.execute-api.us-east-1.amazonaws.com/api",
    "streamUrl": "https://example.lambda-url.us-east-1.on.aws/",
    "cognitoDomain": "",
    "externalIdpName": "",
    "externalIdpAutoLogin": "false",
    "cloudFrontDomain": "https://d111111abcdef8.cloudfront.net/",
    "shouldHideSignUp": "true",
    "enableQuickStartWidget": "true",
}


def make_bundle(files: dict[str, bytes], **override: Any) -> bytes:
    """A bundle zip in the publisher's shape (webui_bundle.write_bundle)."""
    entries = []
    for path in sorted(files):
        entry = {
            "path": path,
            "size": len(files[path]),
            "sha256": hashlib.sha256(files[path]).hexdigest(),
            "contentType": "text/javascript; charset=utf-8"
            if path.endswith(".js")
            else "text/html; charset=utf-8",
            "cacheClass": "immutable" if mod.HASHED_ASSET.match(path) else "no-cache",
        }
        entry.update(override.get(path, {}))
        entries.append(entry)
    tree = hashlib.sha256(
        "".join(f"{e['path']}{e['sha256']}" for e in entries).encode()
    )
    manifest = {
        "schemaVersion": 1,
        "bundle": f"webui-{tree.hexdigest()[:16]}",
        "files": entries,
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, data in sorted(files.items()):
            archive.writestr(path, data)
        archive.writestr(mod.BUNDLE_MANIFEST, json.dumps(manifest))
    return out.getvalue()


def generation(tag: str, *, shared: str = "shared-AAAAAAAA") -> dict[str, bytes]:
    """One build: its own hashed entry chunk, a shared one, and index.html."""
    chunk = f"assets/index-{tag * 8}.js"
    return {
        "index.html": f'<script src="./{chunk}"></script>'.encode(),
        chunk: f"// {tag}".encode(),
        f"assets/{shared}.js": b"// shared",
        "favicon.ico": b"ico",
        "manifest.json": b"{}",
    }


class FakeCloudFront:
    def __init__(self, fail: bool = False):
        self.calls: list[dict] = []
        self.fail = fail

    def create_invalidation(self, **kwargs):
        if self.fail:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "AccessDenied"}}, "CreateInvalidation")
        self.calls.append(kwargs)
        return {"Invalidation": {"Id": "I1", "Status": "InProgress"}}

    def get_invalidation(self, **kwargs):
        return {"Invalidation": {"Id": kwargs["Id"], "Status": "Completed"}}


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setattr(mod, "INVALIDATION_POLL_SECONDS", 0)
    with mock_aws():
        mod._CLIENTS.clear()
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=ARTIFACTS)
        s3.create_bucket(Bucket=WEBUI)
        s3.put_bucket_versioning(
            Bucket=WEBUI, VersioningConfiguration={"Status": "Enabled"}
        )
        s3.put_object(Bucket=WEBUI, Key=FEATURE_KEY, Body=b"feature")
        cloudfront = FakeCloudFront()
        mod._CLIENTS["cloudfront"] = cloudfront
        yield s3, cloudfront
        mod._CLIENTS.clear()


def status(monkeypatch, value):
    """The stack status the contract reads (``None``: unreadable, or Terraform)."""
    monkeypatch.setattr(mod.custom_resource, "stack_status", lambda _event: value)


def event(request: str, key: str, **props: Any) -> dict:
    properties = {
        "BundleBucket": ARTIFACTS,
        "BundleKey": key,
        "WebUIBucket": WEBUI,
        "RuntimeConfig": dict(CONFIG),
        "DistributionId": "",
        "KmsKeyArn": "",
    }
    properties.update(props)
    out = {
        "RequestType": request,
        "StackId": STACK_ID,
        "RequestId": f"req-{request}-{key}",
        "LogicalResourceId": "WebUIDeployment",
        "ResourceProperties": properties,
    }
    if request != "Create":
        out["PhysicalResourceId"] = "IDP1-WebUIDeployment"
    return out


def publish(s3, name: str, files: dict[str, bytes], **override) -> str:
    key = f"idp/0.7.0/webui/{name}.zip"
    s3.put_object(Bucket=ARTIFACTS, Key=key, Body=make_bundle(files, **override))
    return key


def keys(s3) -> set[str]:
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=WEBUI)
    return {o["Key"] for p in pages for o in p.get("Contents") or []}


def body(s3, key: str) -> bytes:
    return s3.get_object(Bucket=WEBUI, Key=key)["Body"].read()


def deploy(
    s3, monkeypatch, request: str, files, name, stack="UPDATE_IN_PROGRESS", **props
):
    status(monkeypatch, stack)
    result = mod.handler(event(request, publish(s3, name, files), **props), None)
    assert result["Status"] == "SUCCESS", result
    return result


# --- runtime config -------------------------------------------------------------------


class TestRuntimeConfig:
    def test_the_document_carries_every_key_with_typed_booleans(self):
        config = mod.runtime_config(dict(CONFIG))
        assert config["schemaVersion"] == 1
        assert list(config)[1:] == list(mod.FIELDS)
        assert config["externalIdpAutoLogin"] is False
        assert config["shouldHideSignUp"] is True
        assert config["apiBaseUrl"] == CONFIG["apiBaseUrl"]

    @pytest.mark.parametrize(
        "change, message",
        [
            ({"enableQuickStartWidget": "yes"}, "expected true or false"),
            ({"userPoolId": ""}, "userPoolId is empty"),
            ({"apiBaseUrl": "/api"}, "not an absolute"),
            ({"apiBaseUrl": ""}, "not an absolute"),
            ({"streamUrl": "ftp://x"}, "not empty and not an absolute"),
            ({"region": 5}, "expected a string"),
        ],
    )
    def test_a_value_the_browser_would_refuse_is_refused(self, change, message):
        with pytest.raises(mod.DeployError, match=message):
            mod.runtime_config({**CONFIG, **change})

    def test_optional_urls_may_be_empty(self):
        config = mod.runtime_config({**CONFIG, "streamUrl": "", "cloudFrontDomain": ""})
        assert config["streamUrl"] == "" and config["cloudFrontDomain"] == ""

    def test_a_missing_or_unknown_key_is_refused(self):
        values = dict(CONFIG)
        del values["region"]
        values["inputBucketName"] = "x"
        with pytest.raises(
            mod.DeployError,
            match=r"unknown \['inputBucketName'\].*missing \['region'\]",
        ):
            mod.runtime_config(values)

    def test_an_unknown_key_alone_is_refused(self):
        """A template key the UI does not read is drift, even with nothing missing."""
        with pytest.raises(mod.DeployError, match="unknown"):
            mod.runtime_config({**CONFIG, "inputBucketName": "x"})

    def test_the_fields_match_the_ui_validator(self):
        """The same table as FIELDS in src/ui/src/runtime-config.ts."""
        source = (_HERE.parents[1] / "ui" / "src" / "runtime-config.ts").read_text()
        block = source.split("const FIELDS = {", 1)[1].split("}", 1)[0]
        ui = dict(re.findall(r"(\w+): '(\w+)'", block))
        assert ui == mod.FIELDS


# --- the bundle ----------------------------------------------------------------------


class TestBundle:
    def test_only_the_two_immutable_classes_are_immutable_whatever_the_manifest_says(
        self,
    ):
        assert (
            mod.cache_control("assets/main-d8_rodXZ.js", "immutable")
            == mod.CACHE_IMMUTABLE
        )
        assert (
            mod.cache_control("assets/all.en-GB-CIY-xvRn.js", "immutable")
            == mod.CACHE_IMMUTABLE
        )
        for path in ("index.html", "manifest.json", "favicon.ico", "assets/logo.svg"):
            assert mod.cache_control(path, "immutable") == mod.CACHE_NO_CACHE

    def test_the_versioned_editor_files_are_immutable_and_nothing_else_under_monaco(
        self,
    ):
        for path in (
            "monaco/0.55.1/vs/loader.js",
            "monaco/0.55.1/vs/editor/editor.main.css",
            "monaco/0.55.1/ThirdPartyNotices.txt",
        ):
            assert mod.cache_control(path, "immutable") == mod.CACHE_IMMUTABLE, path
            assert mod.cache_control(path, "no-cache") == mod.CACHE_NO_CACHE, path
        for path in ("monaco/vs/loader.js", "monaco/latest/vs/loader.js"):
            assert mod.cache_control(path, "immutable") == mod.CACHE_NO_CACHE, path

    def test_the_editor_files_are_uploaded_before_index_html_and_not_invalidated(
        self,
    ):
        files = dict(generation("a"))
        files["monaco/0.55.1/vs/loader.js"] = b"loader"
        files["monaco/0.55.1/LICENSE"] = b"MIT"
        entries = {
            path: {"cacheClass": "immutable"}
            for path in ("monaco/0.55.1/vs/loader.js", "monaco/0.55.1/LICENSE")
        }
        bundle = mod.Bundle(make_bundle(files, **entries))
        waves = bundle.upload_order()
        assert "monaco/0.55.1/vs/loader.js" in waves[0]
        assert "monaco/0.55.1/LICENSE" in waves[0]
        paths = mod.invalidation_paths(bundle)
        assert "/monaco/0.55.1/vs/loader.js" not in paths
        assert "/index.html" in paths

    @pytest.mark.parametrize(
        "path, message",
        [
            ("../escape.js", "unsafe path"),
            ("/abs.js", "unsafe path"),
            ("features/x/ui-bundle.js", "the deployment owns"),
            ("runtime-config.json", "the deployment owns"),
            (".idp-webui-manifest.json", "the deployment owns"),
            ("assets/.encrypted-0123456789abcdef", "may not carry"),
        ],
    )
    def test_a_bundle_naming_a_key_it_may_not_write_is_refused(self, path, message):
        with pytest.raises(mod.DeployError, match=message):
            mod.Bundle(make_bundle({"index.html": b"x", path: b"y"}))

    def test_the_zip_and_its_manifest_must_agree(self):
        data = make_bundle({"index.html": b"x"})
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
            for info in src.infolist():
                dst.writestr(info, src.read(info))
            dst.writestr("extra.js", b"not listed")
        with pytest.raises(mod.DeployError, match="disagree"):
            mod.Bundle(out.getvalue())

    def test_a_file_that_does_not_match_its_digest_is_refused(self):
        bundle = mod.Bundle(
            make_bundle({"index.html": b"x"}, **{"index.html": {"sha256": "0" * 64}})
        )
        with pytest.raises(mod.DeployError, match="SHA-256"):
            bundle.read("index.html")

    def test_an_entry_with_a_malformed_digest_is_refused(self):
        with pytest.raises(mod.DeployError, match="no SHA-256"):
            mod.Bundle(
                make_bundle(
                    {"index.html": b"x"}, **{"index.html": {"sha256": "A" * 64}}
                )
            )

    def test_an_entry_without_a_digest_is_refused(self):
        with pytest.raises(mod.DeployError, match="no SHA-256"):
            mod.Bundle(
                make_bundle({"index.html": b"x"}, **{"index.html": {"sha256": None}})
            )

    def test_a_bundle_without_index_html_is_refused(self):
        with pytest.raises(mod.DeployError, match="no index.html"):
            mod.Bundle(make_bundle({"assets/a-AAAAAAAA.js": b"x"}))

    def test_index_html_is_uploaded_last_and_hashed_assets_first(self):
        bundle = mod.Bundle(make_bundle(generation("a")))
        waves = bundle.upload_order()
        assert waves[-1] == ["index.html"]
        assert waves[-2] == ["runtime-config.json"]
        assert all(mod.HASHED_ASSET.match(k) for k in waves[0])
        assert "manifest.json" in waves[1] and mod.BUNDLE_MANIFEST in waves[1]


# --- deploy ---------------------------------------------------------------------------


class TestDeploy:
    def test_files_carry_their_content_type_and_cache_class(self, aws, monkeypatch):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        index = s3.head_object(Bucket=WEBUI, Key="index.html")
        assert index["CacheControl"] == "no-cache"
        assert index["ContentType"] == "text/html; charset=utf-8"
        chunk = s3.head_object(Bucket=WEBUI, Key="assets/index-aaaaaaaa.js")
        assert chunk["CacheControl"] == "public, max-age=31536000, immutable"
        assert (
            s3.head_object(Bucket=WEBUI, Key="manifest.json")["CacheControl"]
            == "no-cache"
        )
        config = s3.head_object(Bucket=WEBUI, Key="runtime-config.json")
        assert (config["CacheControl"], config["ContentType"]) == (
            "no-cache",
            "application/json",
        )

    def test_runtime_config_holds_the_stack_values(self, aws, monkeypatch):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        written = json.loads(body(s3, "runtime-config.json"))
        assert written == mod.runtime_config(dict(CONFIG))
        assert written["userPoolId"] == CONFIG["userPoolId"]
        assert written["enableQuickStartWidget"] is True

    def test_a_changed_value_rewrites_the_file(self, aws, monkeypatch):
        s3, _ = aws
        files = generation("a")
        deploy(s3, monkeypatch, "Create", files, "a", stack="CREATE_IN_PROGRESS")
        config = {**CONFIG, "enableQuickStartWidget": "false"}
        deploy(s3, monkeypatch, "Update", files, "a", RuntimeConfig=config)
        assert (
            json.loads(body(s3, "runtime-config.json"))["enableQuickStartWidget"]
            is False
        )

    def test_an_invalid_value_fails_the_deployment_before_any_write(
        self, aws, monkeypatch
    ):
        s3, _ = aws
        status(monkeypatch, "CREATE_IN_PROGRESS")
        bad = {**CONFIG, "apiBaseUrl": ""}
        result = mod.handler(
            event("Create", publish(s3, "a", generation("a")), RuntimeConfig=bad), None
        )
        assert result["Status"] == "FAILED"
        assert "apiBaseUrl" in result["Reason"]
        assert keys(s3) == {FEATURE_KEY}

    def test_a_missing_bundle_fails_the_deployment(self, aws, monkeypatch):
        s3, _ = aws
        status(monkeypatch, "CREATE_IN_PROGRESS")
        result = mod.handler(event("Create", "idp/0.7.0/webui/none.zip"), None)
        assert result["Status"] == "FAILED"
        assert "cannot read the web UI bundle" in result["Reason"]

    def test_the_record_names_this_and_the_replaced_generation(self, aws, monkeypatch):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        deploy(s3, monkeypatch, "Update", generation("b"), "b")
        record = json.loads(body(s3, mod.RECORD_KEY))
        assert "assets/index-bbbbbbbb.js" in record["current"]["files"]
        assert "assets/index-aaaaaaaa.js" in record["previous"]["files"]
        assert record["deployment"]["requestType"] == "Update"


class TestTwoGenerationCleanup:
    def test_the_replaced_generation_survives_and_the_one_before_it_goes(
        self, aws, monkeypatch
    ):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        deploy(s3, monkeypatch, "Update", generation("b"), "b")
        # A tab holding generation a's index.html still finds its chunk.
        assert "assets/index-aaaaaaaa.js" in keys(s3)
        result = deploy(s3, monkeypatch, "Update", generation("c"), "c")
        present = keys(s3)
        assert "assets/index-aaaaaaaa.js" not in present
        assert {"assets/index-bbbbbbbb.js", "assets/index-cccccccc.js"} <= present
        assert "assets/shared-AAAAAAAA.js" in present
        assert result["Data"]["Deleted"] == "1"

    def test_a_file_the_replaced_generation_kept_from_the_one_before_survives(
        self, aws, monkeypatch
    ):
        """In A and B, not in C: B's index.html still loads it, so C keeps it."""
        s3, _ = aws
        carried = "assets/carried-CCCCCCCC.js"
        a = {**generation("a"), carried: b"// carried"}
        b = {**generation("b"), carried: b"// carried"}
        deploy(s3, monkeypatch, "Create", a, "a", stack="CREATE_IN_PROGRESS")
        deploy(s3, monkeypatch, "Update", b, "b")
        deploy(s3, monkeypatch, "Update", generation("c"), "c")
        assert carried in keys(s3)
        deploy(s3, monkeypatch, "Update", generation("d"), "d")
        assert carried not in keys(s3)

    def test_nothing_the_previous_index_html_names_is_deleted(self, aws, monkeypatch):
        s3, _ = aws
        for i, tag in enumerate("abcd"):
            deploy(
                s3, monkeypatch, "Create" if i == 0 else "Update", generation(tag), tag
            )
            previous = body(s3, "index.html")
            named = re.findall(rb"\./([^\"]+)", previous)
            assert all(n.decode() in keys(s3) for n in named)
        record = json.loads(body(s3, mod.RECORD_KEY))
        assert set(record["previous"]["files"]) <= keys(s3)

    def test_files_this_handler_did_not_write_are_never_deleted(self, aws, monkeypatch):
        s3, _ = aws
        # An earlier release's CodeBuild output, and something put there by hand.
        s3.put_object(Bucket=WEBUI, Key="assets/index-OLDBUILD.js", Body=b"old")
        s3.put_object(Bucket=WEBUI, Key="notes.txt", Body=b"hand")
        for i, tag in enumerate("abcd"):
            deploy(
                s3, monkeypatch, "Create" if i == 0 else "Update", generation(tag), tag
            )
        assert {"assets/index-OLDBUILD.js", "notes.txt"} <= keys(s3)

    def test_an_unreadable_record_deletes_nothing(self, aws, monkeypatch):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        deploy(s3, monkeypatch, "Update", generation("b"), "b")
        s3.put_object(Bucket=WEBUI, Key=mod.RECORD_KEY, Body=b"not json")
        result = deploy(s3, monkeypatch, "Update", generation("c"), "c")
        assert result["Data"]["Deleted"] == "0"
        assert "assets/index-aaaaaaaa.js" in keys(s3)

    def test_a_record_naming_protected_keys_cannot_delete_them(self):
        record = {
            "previous": {
                "files": [
                    "index.html",
                    FEATURE_KEY,
                    mod.RECORD_KEY,
                    "runtime-config.json",
                    "assets/.encrypted-0123456789abcdef",
                    "assets/gone-AAAAAAAA.js",
                ]
            },
            "current": {"files": []},
        }
        assert mod.stale_keys(record, set()) == ["assets/gone-AAAAAAAA.js"]


class TestFeaturesUntouched:
    def test_no_deploy_cleanup_or_reencryption_changes_features(self, aws, monkeypatch):
        s3, _ = aws
        before = s3.head_object(Bucket=WEBUI, Key=FEATURE_KEY)
        kms = boto3.client("kms", region_name=REGION)
        key = kms.create_key()["KeyMetadata"]["Arn"]
        for i, tag in enumerate("abcd"):
            deploy(
                s3,
                monkeypatch,
                "Create" if i == 0 else "Update",
                generation(tag),
                tag,
                KmsKeyArn=key,
            )
        after = s3.head_object(Bucket=WEBUI, Key=FEATURE_KEY)
        assert after["VersionId"] == before["VersionId"]
        assert after.get("ServerSideEncryption") == before.get("ServerSideEncryption")
        versions = s3.list_object_versions(Bucket=WEBUI, Prefix="features/")
        assert len(versions.get("Versions", [])) == 1
        assert not versions.get("DeleteMarkers")

    def test_writable_refuses_every_feature_key(self):
        assert not mod.writable("features/")
        assert not mod.writable(FEATURE_KEY)
        assert mod.writable("featuresx.js")
        with pytest.raises(mod.DeployError, match="refusing"):
            mod.put(WEBUI, FEATURE_KEY, b"", "text/plain", "no-cache", "")


class TestReencryption:
    def test_earlier_objects_are_copied_under_the_key_once(self, aws, monkeypatch):
        s3, _ = aws
        kms = boto3.client("kms", region_name=REGION)
        key = kms.create_key()["KeyMetadata"]["Arn"]
        s3.put_object(
            Bucket=WEBUI,
            Key="assets/index-OLDBUILD.js",
            Body=b"old",
            ContentType="text/javascript",
            CacheControl="max-age=60",
        )
        result = deploy(
            s3,
            monkeypatch,
            "Create",
            generation("a"),
            "a",
            stack="CREATE_IN_PROGRESS",
            KmsKeyArn=key,
        )
        old = s3.head_object(Bucket=WEBUI, Key="assets/index-OLDBUILD.js")
        assert (old["ServerSideEncryption"], old["SSEKMSKeyId"]) == ("aws:kms", key)
        assert (old["ContentType"], old["CacheControl"]) == (
            "text/javascript",
            "max-age=60",
        )
        assert body(s3, "assets/index-OLDBUILD.js") == b"old"
        assert int(result["Data"]["Reencrypted"]) >= 1
        marker = mod.marker_key(key)
        assert marker in keys(s3)
        assert (
            marker
            == "assets/.encrypted-" + hashlib.sha256(key.encode()).hexdigest()[:16]
        )
        index = s3.head_object(Bucket=WEBUI, Key="index.html")
        assert index["SSEKMSKeyId"] == key
        again = deploy(s3, monkeypatch, "Update", generation("b"), "b", KmsKeyArn=key)
        assert again["Data"]["Reencrypted"] == "0"

    def test_a_failed_copy_writes_no_marker(self, aws, monkeypatch):
        s3, _ = aws
        key = boto3.client("kms", region_name=REGION).create_key()["KeyMetadata"]["Arn"]
        s3.put_object(Bucket=WEBUI, Key="assets/index-OLDBUILD.js", Body=b"old")
        real = mod.client("s3")

        class Failing:
            def __getattr__(self, name):
                return getattr(real, name)

            def copy_object(self, **kwargs):
                from botocore.exceptions import ClientError

                raise ClientError({"Error": {"Code": "AccessDenied"}}, "CopyObject")

        monkeypatch.setitem(mod._CLIENTS, "s3", Failing())
        result = mod.reencrypt(WEBUI, key)
        assert result["failed"] >= 1
        assert mod.marker_key(key) not in keys(s3)

    def test_a_failed_listing_writes_no_marker(self, aws, monkeypatch):
        from botocore.exceptions import ClientError

        s3, _ = aws
        key = boto3.client("kms", region_name=REGION).create_key()["KeyMetadata"]["Arn"]
        s3.put_object(Bucket=WEBUI, Key="assets/index-OLDBUILD.js", Body=b"old")
        real = mod.client("s3")

        class FailingListing:
            def __getattr__(self, name):
                return getattr(real, name)

            def get_paginator(self, name):
                from botocore.exceptions import ClientError

                raise ClientError({"Error": {"Code": "AccessDenied"}}, "ListObjectsV2")

        monkeypatch.setitem(mod._CLIENTS, "s3", FailingListing())
        with pytest.raises(ClientError):
            mod.reencrypt(WEBUI, key)
        assert mod.marker_key(key) not in keys(s3)

    def test_the_marker_name_does_not_disclose_the_key(self):
        key = "arn:aws:kms:us-east-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"
        name = mod.marker_key(key)
        assert name.startswith(mod.ENCRYPTION_MARKER_PREFIX)
        assert "1234abcd" not in name
        assert "123456789012" not in name

    def test_a_marker_from_the_codebuild_build_skips_the_walk(self, aws):
        s3, _ = aws
        key = "arn:aws:kms:us-east-1:123456789012:key/k"
        s3.put_object(Bucket=WEBUI, Key=mod.marker_key(key), Body=b"")
        assert mod.reencrypt(WEBUI, key)["skipped"] is True


class TestInvalidation:
    def test_cloudfront_hosting_invalidates_the_no_cache_paths(self, aws, monkeypatch):
        s3, cloudfront = aws
        result = deploy(
            s3,
            monkeypatch,
            "Create",
            generation("a"),
            "a",
            stack="CREATE_IN_PROGRESS",
            DistributionId="E123",
        )
        (call,) = cloudfront.calls
        paths = call["InvalidationBatch"]["Paths"]["Items"]
        assert {"/", "/index.html", "/runtime-config.json", "/manifest.json"} <= set(
            paths
        )
        assert not any(
            p.startswith("/assets/") or p.startswith("/features/") for p in paths
        )
        assert result["Data"]["InvalidationId"] == "I1"

    def test_each_update_of_a_long_named_stack_gets_its_own_invalidation(
        self, aws, monkeypatch
    ):
        """A reused CallerReference returns the earlier invalidation instead."""
        s3, cloudfront = aws
        long_stack = (
            f"arn:aws:cloudformation:{REGION}:123456789012:stack/{'s' * 128}/guid"
        )
        key = publish(s3, "a", generation("a"))
        status(monkeypatch, "UPDATE_IN_PROGRESS")
        for request_id in ("first", "second"):
            e = event("Update", key, DistributionId="E123")
            e["StackId"] = long_stack
            e["PhysicalResourceId"] = f"{'s' * 128}-WebUIDeployment"
            e["RequestId"] = request_id
            assert mod.handler(e, None)["Status"] == "SUCCESS"
        refs = [c["InvalidationBatch"]["CallerReference"] for c in cloudfront.calls]
        assert len(refs) == 2 and refs[0] != refs[1]
        assert all(len(r) <= 64 for r in refs)

    def test_api_gateway_hosting_invalidates_nothing(self, aws, monkeypatch):
        s3, cloudfront = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        assert cloudfront.calls == []

    def test_a_failed_invalidation_does_not_fail_the_deployment(self, aws, monkeypatch):
        s3, _ = aws
        mod._CLIENTS["cloudfront"] = FakeCloudFront(fail=True)
        result = deploy(
            s3,
            monkeypatch,
            "Create",
            generation("a"),
            "a",
            stack="CREATE_IN_PROGRESS",
            DistributionId="E123",
        )
        assert "InvalidationId" not in result["Data"]

    def test_many_paths_collapse_to_one_wildcard(self):
        cloudfront = FakeCloudFront()
        mod._CLIENTS["cloudfront"] = cloudfront
        try:
            mod.invalidate("E1", [f"/f{i}" for i in range(80)], "t")
        finally:
            mod._CLIENTS.clear()
        assert cloudfront.calls[0]["InvalidationBatch"]["Paths"]["Items"] == ["/*"]


# --- Delete and rollback (design 7.7) ------------------------------------------------


class TestDelete:
    @pytest.mark.parametrize(
        "stack",
        [
            "DELETE_IN_PROGRESS",
            "ROLLBACK_IN_PROGRESS",
            "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
            None,
        ],
    )
    def test_delete_removes_nothing(self, aws, monkeypatch, stack):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        before = {k: s3.head_object(Bucket=WEBUI, Key=k)["VersionId"] for k in keys(s3)}
        status(monkeypatch, stack)
        result = mod.handler(event("Delete", "idp/0.7.0/webui/a.zip"), None)
        assert result["Status"] == "SUCCESS"
        after = {k: s3.head_object(Bucket=WEBUI, Key=k)["VersionId"] for k in keys(s3)}
        assert after == before

    def test_rollback_of_the_create_puts_back_what_it_overwrote(self, aws, monkeypatch):
        s3, _ = aws
        # What an earlier release's CodeBuild build left.
        s3.put_object(Bucket=WEBUI, Key="index.html", Body=b"old index")
        s3.put_object(Bucket=WEBUI, Key="favicon.ico", Body=b"old ico")
        deploy(s3, monkeypatch, "Create", generation("a"), "a")  # during the upgrade
        assert body(s3, "index.html") != b"old index"
        status(monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS")
        result = mod.handler(event("Delete", "idp/0.7.0/webui/a.zip"), None)
        assert result["Status"] == "SUCCESS"
        assert "put back" in result["Reason"]
        assert body(s3, "index.html") == b"old index"
        assert body(s3, "favicon.ico") == b"old ico"
        present = keys(s3)
        # What the Create added in place of nothing is removed; features/ is not touched.
        assert "runtime-config.json" not in present and mod.RECORD_KEY not in present
        assert FEATURE_KEY in present

    def test_a_create_that_fails_part_way_is_still_undone(self, aws, monkeypatch):
        """The overwritten versions are recorded before index.html is replaced."""
        s3, _ = aws
        s3.put_object(Bucket=WEBUI, Key="index.html", Body=b"old index")
        real = mod.client("s3")

        class FailingFinalRecord:
            def __getattr__(self, name):
                return getattr(real, name)

            def put_object(self, **kwargs):
                if (
                    kwargs["Key"] == mod.RECORD_KEY
                    and b"provisional" not in kwargs["Body"]
                ):
                    from botocore.exceptions import ClientError

                    raise ClientError({"Error": {"Code": "SlowDown"}}, "PutObject")
                return real.put_object(**kwargs)

        monkeypatch.setitem(mod._CLIENTS, "s3", FailingFinalRecord())
        status(monkeypatch, "UPDATE_IN_PROGRESS")
        failed = mod.handler(event("Create", publish(s3, "a", generation("a"))), None)
        assert failed["Status"] == "FAILED"
        assert body(s3, "index.html") != b"old index"
        monkeypatch.setitem(mod._CLIENTS, "s3", real)
        status(monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS")
        result = mod.handler(event("Delete", "idp/0.7.0/webui/a.zip"), None)
        assert "put back" in result["Reason"]
        assert body(s3, "index.html") == b"old index"
        assert mod.RECORD_KEY not in keys(s3)

    def test_rollback_delete_of_another_resource_puts_nothing_back(
        self, aws, monkeypatch
    ):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        index = body(s3, "index.html")
        status(monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS")
        other = event("Delete", "idp/0.7.0/webui/a.zip")
        other["PhysicalResourceId"] = "IDP1-SomeOtherDeployment"
        result = mod.handler(other, None)
        assert "nothing to put back" in result["Reason"]
        assert body(s3, "index.html") == index

    def test_rollback_after_an_update_puts_nothing_back(self, aws, monkeypatch):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        deploy(s3, monkeypatch, "Update", generation("b"), "b")
        index = body(s3, "index.html")
        status(monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS")
        result = mod.handler(event("Delete", "idp/0.7.0/webui/b.zip"), None)
        assert "nothing to put back" in result["Reason"]
        assert body(s3, "index.html") == index

    def test_a_rollback_update_redeploys_the_previous_bundle(self, aws, monkeypatch):
        s3, _ = aws
        deploy(
            s3, monkeypatch, "Create", generation("a"), "a", stack="CREATE_IN_PROGRESS"
        )
        deploy(s3, monkeypatch, "Update", generation("b"), "b")
        deploy(
            s3,
            monkeypatch,
            "Update",
            generation("a"),
            "a",
            stack="UPDATE_ROLLBACK_IN_PROGRESS",
        )
        assert b"aaaaaaaa" in body(s3, "index.html")
        assert "assets/index-bbbbbbbb.js" in keys(s3)

    def test_a_failure_during_rollback_is_answered_with_success(self, aws, monkeypatch):
        s3, _ = aws
        status(monkeypatch, "UPDATE_ROLLBACK_IN_PROGRESS")
        result = mod.handler(event("Update", "idp/0.6.0/webui/gone.zip"), None)
        assert result["Status"] == "SUCCESS"
        assert result["Reason"].startswith("UPDATE_ROLLBACK_IN_PROGRESS:")
        assert "skipped so that the rollback completes" in result["Reason"]

    def test_the_same_failure_outside_a_rollback_fails(self, aws, monkeypatch):
        s3, _ = aws
        status(monkeypatch, "UPDATE_IN_PROGRESS")
        result = mod.handler(event("Update", "idp/0.6.0/webui/gone.zip"), None)
        assert result["Status"] == "FAILED"

    def test_classify_delete_keys_the_rollback_on_any_update_rollback_status(self):
        for value in (
            "UPDATE_ROLLBACK_IN_PROGRESS",
            "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
        ):
            assert mod.custom_resource.in_rollback(value)
        assert not mod.custom_resource.in_rollback(
            "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
        )

    @pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
    def test_delete_follows_the_table(self, aws, monkeypatch, row):
        """Only a rollback Delete of this resource's Create puts anything back; every
        other row removes nothing (destroy is None: WebUIBucket is retained)."""
        status_value, stack_id, kind = row
        s3, _ = aws
        s3.put_object(Bucket=WEBUI, Key="index.html", Body=b"old index")
        deploy(s3, monkeypatch, "Create", generation("a"), "a")
        status(monkeypatch, status_value)
        e = event("Delete", "idp/0.7.0/webui/a.zip")
        e["StackId"] = stack_id
        result = mod.handler(e, None)
        assert result["Status"] == "SUCCESS"
        action = testing.expected_action(kind, adopted=False)
        restored = action is cr.DeleteAction.REMOVE_CREATED
        assert (body(s3, "index.html") == b"old index") is restored, (kind, action)


class TestStackStatus:
    def test_terraform_stack_id_reads_as_unknown(self, aws):
        e = event("Delete", "k")
        e["StackId"] = "arn:aws:cloudformation:us-east-1:1:stack/x/terraform"
        assert mod.custom_resource.stack_status(e) is None

    def test_status_comes_from_describe_stacks_on_the_owning_stack(self, monkeypatch):
        calls = []

        class Cfn:
            def describe_stacks(self, StackName):
                calls.append(StackName)
                return {"Stacks": [{"StackStatus": "DELETE_IN_PROGRESS"}]}

        monkeypatch.setattr(mod.custom_resource, "client", lambda *_a, **_k: Cfn())
        mod.custom_resource._STATUS_CACHE.clear()
        e = event("Delete", "k")
        assert mod.custom_resource.stack_status(e) == "DELETE_IN_PROGRESS"
        assert mod.custom_resource.stack_status(e) == "DELETE_IN_PROGRESS"
        assert calls == [STACK_ID]
        mod.custom_resource._STATUS_CACHE.clear()

    def test_the_handler_never_lists_stack_resources_with_describe(self):
        source = (_HERE / "index.py").read_text()
        assert "describe_stack_resources" not in source
        assert "DescribeStackResources" not in source.replace(
            "nothing calls\n``DescribeStackResources``", ""
        )
        # Rollback is any UPDATE_ROLLBACK* status, never one spelling alone.
        assert '== "UPDATE_ROLLBACK_IN_PROGRESS"' not in source


class TestResponse:
    def test_the_response_carries_a_stable_physical_id(self, aws, monkeypatch):
        s3, _ = aws
        sent = []

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(request, timeout):
            sent.append(json.loads(request.data))
            return Response()

        monkeypatch.setattr(mod.custom_resource.urllib.request, "urlopen", urlopen)
        status(monkeypatch, "CREATE_IN_PROGRESS")
        e = event("Create", publish(s3, "a", generation("a")))
        e["ResponseURL"] = "https://cloudformation-custom-resource-response.example/r"
        mod.handler(e, None)
        assert sent[0]["Status"] == "SUCCESS"
        assert sent[0]["PhysicalResourceId"] == "IDP1-WebUIDeployment"

    def test_a_non_https_response_url_is_not_called(self, monkeypatch):
        monkeypatch.setattr(
            mod.custom_resource.urllib.request,
            "urlopen",
            lambda *a, **k: pytest.fail("called"),
        )
        e = event("Create", "k")
        e["ResponseURL"] = "http://x"
        monkeypatch.setattr(mod, "deploy", lambda request: {"BundleId": "b"})
        status(monkeypatch, "CREATE_IN_PROGRESS")
        assert mod.handler(e, None)["Status"] == "SUCCESS"
