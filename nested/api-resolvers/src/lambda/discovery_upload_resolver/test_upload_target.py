# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which S3 bucket and key the discovery upload path may target.

`bucket` and `prefix` are request arguments and this function's role holds write on the
discovery bucket, so the request is bounded here or not at all. The check sits in
`create_s3_signed_post_url`, the one choke point every presign path in the module goes
through, rather than at each caller — a per-caller check is one a new caller can be
added without.

The rule is the shared `s3_targets` one, the same allow-list the read path in
`get_file_contents_resolver` applies; this function carries the `idp_common` layer so
it imports it rather than vendoring a copy.

`test_a_legitimate_upload_still_succeeds` is the control that matters: this is a live
path, so a constraint that over-refuses breaks discovery uploads.
"""

import importlib
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

DISCOVERY_BUCKET = "discovery-bucket"
OWNER_SUB = "11111111-2222-3333-4444-555555555555"
OWN_ROOT = f"discovery-uploads/{OWNER_SUB}/"

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture
def index(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_BUCKET", DISCOVERY_BUCKET)
    monkeypatch.setenv("DISCOVERY_TABLE", "IDP-DiscoveryTable")
    import index as module

    importlib.reload(module)
    return module


class TestTheUploadTargetIsConstrained:
    def test_a_legitimate_upload_still_succeeds(self, index):
        key, presigned = index.create_s3_signed_post_url(
            DISCOVERY_BUCKET,
            "application/pdf",
            "scan.pdf",
            "document",
            "",
            owner_sub=OWNER_SUB,
        )

        assert key.startswith(OWN_ROOT + "document/")
        assert key.endswith("_scan.pdf")
        assert presigned

    def test_an_upload_under_a_caller_prefix_still_succeeds(self, index):
        key, _ = index.create_s3_signed_post_url(
            DISCOVERY_BUCKET,
            "application/pdf",
            "scan.pdf",
            "document",
            "batch-1",
            owner_sub=OWNER_SUB,
        )

        assert key.startswith(OWN_ROOT + "batch-1/document/")

    def test_a_bucket_outside_the_deployment_is_refused(self, index):
        with pytest.raises(PermissionError) as excinfo:
            index.create_s3_signed_post_url(
                "someone-elses-bucket",
                "application/pdf",
                "x.pdf",
                "document",
                "",
                owner_sub=OWNER_SUB,
            )

        assert str(excinfo.value).startswith("Unauthorized")
        assert "someone-elses-bucket" not in str(excinfo.value)

    def test_a_write_once_prefix_names_only_a_folder_in_the_callers_area(self, index):
        """The caller's prefix is a folder under the uploader's own area, so it can
        no longer spell a write-once store's key; the write-once rule still runs on
        the key that is built."""
        key, _ = index.create_s3_signed_post_url(
            DISCOVERY_BUCKET,
            "application/gzip",
            "000001.json.gz",
            "x",
            "config_revisions/default",
            owner_sub=OWNER_SUB,
        )

        assert key.startswith(OWN_ROOT + "config_revisions/default/x/")
        assert index.s3_targets.write_once_reason(key) is None

    @pytest.mark.parametrize("owner_sub", ["", None, "a/b", "../x", "x" * 129])
    def test_a_key_is_never_built_without_a_usable_owner(
        self, index, monkeypatch, owner_sub
    ):
        minted = []
        monkeypatch.setattr(
            index.s3_client,
            "generate_presigned_post",
            lambda **kw: minted.append(kw) or {},
        )

        with pytest.raises(PermissionError):
            index.create_s3_signed_post_url(
                DISCOVERY_BUCKET,
                "application/pdf",
                "x.pdf",
                "document",
                "",
                owner_sub=owner_sub,
            )

        assert minted == []

    def test_no_presigned_url_is_minted_for_a_refused_target(self, index, monkeypatch):
        """The refusal must precede the mint, or the capability already exists."""
        minted = []
        monkeypatch.setattr(
            index.s3_client,
            "generate_presigned_post",
            lambda **kw: minted.append(kw) or {},
        )

        with pytest.raises(PermissionError):
            index.create_s3_signed_post_url(
                "someone-elses-bucket",
                "application/pdf",
                "x.pdf",
                "document",
                "",
                owner_sub=OWNER_SUB,
            )

        assert minted == []

    @pytest.mark.parametrize(
        "prefix", ["config_library", "config_library/unified/x", "samples"]
    )
    def test_the_configuration_bucket_is_not_a_destination(
        self, index, monkeypatch, prefix
    ):
        """This function names the Configuration bucket too, for reading profiles,
        so the deployment allow-list admits it. A discovery document is not written
        there."""
        monkeypatch.setenv("CONFIGURATION_BUCKET", "config-bucket")
        importlib.reload(index)
        assert "config-bucket" in index.ALLOWED_BUCKETS

        with pytest.raises(PermissionError) as excinfo:
            index.create_s3_signed_post_url(
                "config-bucket",
                "application/pdf",
                "x.pdf",
                "document",
                prefix,
                owner_sub=OWNER_SUB,
            )

        assert str(excinfo.value).startswith("Unauthorized")

    @pytest.mark.parametrize("file_name", ["a/b.pdf", "..", "a\\b.pdf"])
    def test_a_file_name_that_is_a_path_is_refused(self, index, file_name):
        with pytest.raises(ValueError):
            index.create_s3_signed_post_url(
                DISCOVERY_BUCKET,
                "application/pdf",
                file_name,
                "document",
                "",
                owner_sub=OWNER_SUB,
            )

    def test_a_parent_segment_in_the_prefix_is_refused(self, index):
        with pytest.raises(ValueError):
            index.create_s3_signed_post_url(
                DISCOVERY_BUCKET,
                "application/pdf",
                "x.pdf",
                "document",
                "a/../b",
                owner_sub=OWNER_SUB,
            )

    def test_a_content_type_that_is_not_one_media_type_is_refused(self, index):
        with pytest.raises(ValueError):
            index.create_s3_signed_post_url(
                DISCOVERY_BUCKET,
                "text/html,",
                "x.pdf",
                "document",
                "",
                owner_sub=OWNER_SUB,
            )

    @pytest.mark.parametrize(
        "content_type", ["application/xml", "image/svg+xml", "text/html", "text/xsl"]
    )
    def test_an_active_content_type_is_stored_as_octet_stream(
        self, index, content_type
    ):
        _key, post = index.create_s3_signed_post_url(
            DISCOVERY_BUCKET,
            content_type,
            "x.pdf",
            "document",
            "",
            owner_sub=OWNER_SUB,
        )

        assert post["fields"]["Content-Type"] == "application/octet-stream"

    @pytest.mark.parametrize("file_name", ["../../x.zip", "a/b.zip", "a\\b.zip"])
    def test_the_multi_document_zip_takes_a_file_name_not_a_path(
        self, index, monkeypatch, file_name
    ):
        """The multi-document zip upload mints a presigned PUT at a key built from
        `fileName`, so it applies the same rule as the presigned POSTs."""
        minted = []
        monkeypatch.setattr(
            index.s3_client,
            "generate_presigned_url",
            lambda *a, **kw: minted.append(kw) or "https://example.invalid/",
        )

        with pytest.raises(ValueError):
            index.handle_upload_multi_doc_discovery_zip(
                {"arguments": {"fileName": file_name, "configVersion": "default"}},
                None,
            )

        assert minted == []

    @pytest.mark.parametrize("save_mode", ["augment", "replace"])
    @pytest.mark.parametrize("zip_file_name", ["a/b.zip", "../x.zip", "a\\b.zip"])
    def test_starting_a_multi_document_run_takes_the_same_file_name_rule(
        self, index, monkeypatch, zip_file_name, save_mode
    ):
        """startMultiDocDiscovery rebuilds the upload's key from `zipFileName`, so
        it refuses the names uploadMultiDocDiscoveryZip refuses before any job is
        recorded or started, and before replace mode clears the profile's schema."""
        monkeypatch.setattr(index, "_assert_profile_in_scope", lambda *a, **kw: None)
        monkeypatch.setattr(index, "_assert_source_in_scope", lambda *a, **kw: None)
        monkeypatch.setattr(index, "_assert_may_write_profile", lambda *a, **kw: None)
        monkeypatch.setattr(index, "_assert_replace_allowed", lambda *a, **kw: None)
        started = []
        monkeypatch.setattr(
            index,
            "_clear_version_schema",
            lambda *a, **kw: started.append(("cleared", a)),
        )
        monkeypatch.setattr(
            index.sfn_client,
            "start_execution",
            lambda **kw: started.append(kw) or {"executionArn": "arn"},
        )
        monkeypatch.setattr(index.dynamodb, "Table", lambda name: started.append(name))

        with pytest.raises(ValueError, match="zipFileName"):
            index.handle_start_multi_doc_discovery(
                {
                    "arguments": {
                        "configVersion": "my-profile",
                        "zipFileName": zip_file_name,
                        "saveMode": save_mode,
                    }
                },
                None,
            )

        assert started == []

    def test_the_read_path_refuses_a_foreign_bucket_too(self, index):
        """`autoDetectSections` reads a caller-named bucket; the allow-list applies,
        the write-once key rule does not."""
        with pytest.raises(PermissionError):
            index.handle_auto_detect_sections(
                {
                    "arguments": {
                        "documentKey": "x.pdf",
                        "bucket": "someone-elses-bucket",
                    }
                },
                None,
            )


class TestTheAllowListFailsClosed:
    def test_an_unconfigured_allow_list_refuses_every_upload(self, monkeypatch):
        for name in (
            "INPUT_BUCKET",
            "OUTPUT_BUCKET",
            "CONFIGURATION_BUCKET",
            "EVALUATION_BASELINE_BUCKET",
            "REPORTING_BUCKET",
            "TEST_SET_BUCKET",
            "DISCOVERY_BUCKET",
            "WORKING_BUCKET",
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        import index as module

        importlib.reload(module)
        assert module.ALLOWED_BUCKETS == set()

        with pytest.raises(PermissionError, match="not configured"):
            module.create_s3_signed_post_url(
                "any-bucket",
                "application/pdf",
                "x.pdf",
                "document",
                "",
                owner_sub=OWNER_SUB,
            )
