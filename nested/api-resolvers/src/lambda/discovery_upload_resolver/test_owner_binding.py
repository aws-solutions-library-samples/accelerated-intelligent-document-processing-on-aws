# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every discovery input resolves only to the caller's own uploads.

A single-document upload gets a key under the uploader's Cognito ``sub``
(``discovery-uploads/<sub>/...``), as a multi-document zip already does
(``multi-doc-discovery/uploads/<sub>/...``). The operations that read a discovery
upload back by a caller-supplied key hold that key to the caller's own areas:

* ``autoDetectSections`` reads only a key in the discovery bucket under one of the
  caller's upload areas;
* ``startMultiDocDiscovery`` refuses a prefix job with no prefix in any bucket, and
  in the discovery bucket refuses a prefix outside the caller's upload areas.

Both rules hold for Admins too, as the zip key rule does. Every refusal is checked
to happen before anything is read, recorded or started.
"""

import importlib
import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

pytestmark = pytest.mark.unit

DISCOVERY_BUCKET = "discovery-bucket"
INPUT_BUCKET = "input-bucket"
TEST_SET_BUCKET = "test-set-bucket"
CALLER_SUB = "11111111-2222-3333-4444-555555555555"
OTHER_SUB = "99999999-8888-7777-6666-555555555555"

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _event(field, arguments, sub=CALLER_SUB, groups=("Author",)):
    claims = {"cognito:groups": list(groups), "email": "author@example.com"}
    if sub is not None:
        claims["sub"] = sub
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {"claims": claims},
    }


@pytest.fixture
def index(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_BUCKET", DISCOVERY_BUCKET)
    monkeypatch.setenv("CONFIGURATION_BUCKET", "config-bucket")
    monkeypatch.setenv("SCOPED_SOURCE_INPUT_BUCKET", INPUT_BUCKET)
    monkeypatch.setenv("MULTI_DOC_SOURCE_TEST_SET_BUCKET", TEST_SET_BUCKET)
    monkeypatch.setenv(
        "MULTI_DOC_DISCOVERY_STATE_MACHINE_ARN",
        "arn:aws:states:us-east-1:123456789012:stateMachine:multi-doc",
    )
    monkeypatch.delenv("DISCOVERY_TRACKING_TABLE", raising=False)
    monkeypatch.delenv("DISCOVERY_QUEUE_URL", raising=False)
    import index as module

    importlib.reload(module)
    # Unscoped callers and an ordinary writable profile: the profile rules have
    # suites of their own, and what is under test here is the object rule.
    monkeypatch.setattr(
        module, "resolve_allowed_config_versions", mock.MagicMock(return_value=None)
    )
    monkeypatch.setattr(
        module, "_profile_write_refusal", lambda version, creator_scope=None: None
    )
    monkeypatch.setattr(module, "_active_version", lambda: "production")
    monkeypatch.setattr(module, "_refuse_multi_doc_if_hook_only", lambda version: None)
    monkeypatch.setattr(module, "_refuse_multi_doc_analysis_hook", lambda version: None)
    sfn = mock.MagicMock()
    sfn.start_execution.return_value = {"executionArn": "arn:x"}
    monkeypatch.setattr(module, "sfn_client", sfn)
    return module


@pytest.fixture
def detector(monkeypatch):
    """A stand-in for ClassesDiscovery that records what it was asked to read."""
    discovery = mock.MagicMock()
    discovery.return_value.auto_detect_sections.return_value = [
        {"start": 1, "end": 1, "type": "Letter"}
    ]
    monkeypatch.setitem(
        sys.modules,
        "idp_common.discovery.classes_discovery",
        types.SimpleNamespace(ClassesDiscovery=discovery),
    )
    return discovery


def _detect(index, key, bucket=DISCOVERY_BUCKET, sub=CALLER_SUB, groups=("Author",)):
    return index.handler(
        _event(
            "autoDetectSections",
            {"documentKey": key, "bucket": bucket, "version": "staging"},
            sub,
            groups,
        ),
        None,
    )


def _start(index, bucket, prefix, sub=CALLER_SUB, groups=("Author",)):
    arguments = {"configVersion": "staging", "s3Bucket": bucket}
    if prefix is not None:
        arguments["s3Prefix"] = prefix
    return index.handler(_event("startMultiDocDiscovery", arguments, sub, groups), None)


ADMIN_AND_AUTHOR = pytest.mark.parametrize(
    "groups", [("Author",), ("Admin",)], ids=["author", "admin"]
)


class TestASingleDocumentUploadSitsUnderItsUploader:
    def _upload(self, index, sub, **arguments):
        return index.handler(
            _event(
                "uploadDiscoveryDocument",
                {
                    "fileName": "scan.pdf",
                    "bucket": DISCOVERY_BUCKET,
                    "skipJobCreation": True,
                    **arguments,
                },
                sub,
            ),
            None,
        )

    def test_two_callers_get_keys_in_two_areas(self, index):
        mine = self._upload(index, CALLER_SUB)["objectKey"]
        theirs = self._upload(index, OTHER_SUB)["objectKey"]
        assert mine.startswith(f"discovery-uploads/{CALLER_SUB}/document/")
        assert theirs.startswith(f"discovery-uploads/{OTHER_SUB}/document/")

    def test_a_caller_prefix_is_a_folder_inside_the_area(self, index):
        result = self._upload(
            index, CALLER_SUB, prefix="batch-1", groundTruthFileName="truth.json"
        )
        root = f"discovery-uploads/{CALLER_SUB}/batch-1/"
        assert result["objectKey"].startswith(root + "document/")
        assert result["groundTruthObjectKey"].startswith(root + "groundtruth/")

    @pytest.mark.parametrize("prefix", ["../other", "a/../../b", f"../{OTHER_SUB}"])
    def test_a_prefix_cannot_climb_out_of_the_area(self, index, prefix):
        with pytest.raises(ValueError):
            self._upload(index, CALLER_SUB, prefix=prefix)

    def test_a_caller_with_no_sub_gets_no_url(self, index, monkeypatch):
        presign = mock.MagicMock()
        monkeypatch.setattr(index.s3_client, "generate_presigned_post", presign)
        with pytest.raises(PermissionError):
            self._upload(index, None)
        presign.assert_not_called()

    def test_the_uploaded_key_is_one_auto_detect_reads(self, index, detector):
        key = self._upload(index, CALLER_SUB)["objectKey"]
        assert json.loads(_detect(index, key)) == [
            {"start": 1, "end": 1, "type": "Letter"}
        ]
        assert detector.call_args.kwargs["input_prefix"] == key


class TestAutoDetectReadsOnlyTheCallersOwnUpload:
    @ADMIN_AND_AUTHOR
    @pytest.mark.parametrize(
        "key",
        [
            f"discovery-uploads/{OTHER_SUB}/document/20260101_000000_x.pdf",
            f"multi-doc-discovery/uploads/{OTHER_SUB}/u/docs.zip",
            "document/20260101_000000_x.pdf",
            "multi-doc-discovery/0b1c/documents/x.pdf",
            f"discovery-uploads/{CALLER_SUB}",
            f"discovery-uploads/{CALLER_SUB}/",
            f"discovery-uploads/{CALLER_SUB}X/document/x.pdf",
            f"discovery-uploads/{CALLER_SUB}/../{OTHER_SUB}/document/x.pdf",
        ],
        ids=[
            "another-callers-upload",
            "another-callers-zip",
            "an-unowned-key",
            "extracted-zip-documents",
            "the-root-without-slash",
            "the-root-itself",
            "a-longer-sub",
            "a-parent-segment",
        ],
    )
    def test_a_key_outside_the_callers_area_is_refused_before_any_read(
        self, index, detector, key, groups
    ):
        with pytest.raises(
            (index.ResourceAccessDenied, ValueError),
            match="must name one of your own discovery uploads|not a canonical relative path",
        ):
            _detect(index, key, groups=groups)
        detector.assert_not_called()

    def test_the_configuration_bucket_is_refused(self, index, detector):
        with pytest.raises(index.ResourceAccessDenied):
            _detect(
                index,
                f"discovery-uploads/{CALLER_SUB}/document/x.pdf",
                bucket="config-bucket",
            )
        detector.assert_not_called()

    def test_a_caller_with_no_sub_is_refused(self, index, detector):
        with pytest.raises(PermissionError):
            _detect(index, f"discovery-uploads/{CALLER_SUB}/document/x.pdf", sub=None)
        detector.assert_not_called()

    @ADMIN_AND_AUTHOR
    def test_the_callers_own_upload_is_read(self, index, detector, groups):
        key = f"discovery-uploads/{CALLER_SUB}/document/20260101_000000_x.pdf"
        _detect(index, key, groups=groups)
        assert detector.call_args.kwargs["input_prefix"] == key
        assert detector.call_args.kwargs["input_bucket"] == DISCOVERY_BUCKET

    def test_the_refusal_names_only_the_callers_own_areas(self, index, detector):
        with pytest.raises(index.ResourceAccessDenied) as excinfo:
            _detect(index, f"discovery-uploads/{OTHER_SUB}/document/x.pdf")
        message = str(excinfo.value)
        assert message.startswith("Unauthorized")
        assert OTHER_SUB not in message
        assert f"'discovery-uploads/{CALLER_SUB}/'" in message


class TestAPrefixJobNamesAFolderTheCallerMayRead:
    @ADMIN_AND_AUTHOR
    @pytest.mark.parametrize(
        "bucket", [DISCOVERY_BUCKET, INPUT_BUCKET, TEST_SET_BUCKET]
    )
    @pytest.mark.parametrize("prefix", [None, "", "/", "  ", " / "])
    def test_an_empty_prefix_is_refused_in_every_bucket(
        self, index, bucket, prefix, groups
    ):
        with pytest.raises(ValueError, match="s3Prefix is required"):
            _start(index, bucket, prefix, groups=groups)
        index.sfn_client.start_execution.assert_not_called()

    @ADMIN_AND_AUTHOR
    @pytest.mark.parametrize(
        "prefix",
        [
            f"discovery-uploads/{OTHER_SUB}/",
            f"multi-doc-discovery/uploads/{OTHER_SUB}/",
            "discovery-uploads/",
            "multi-doc-discovery/",
            "document/",
            f"discovery-uploads/{CALLER_SUB}",
            f"discovery-uploads/{CALLER_SUB[:-1]}",
            f"discovery-uploads/{CALLER_SUB}/../{OTHER_SUB}/",
        ],
        ids=[
            "another-callers-uploads",
            "another-callers-zips",
            "every-callers-uploads",
            "every-job",
            "unowned-keys",
            "the-root-without-slash",
            "a-shorter-sub",
            "a-parent-segment",
        ],
    )
    def test_a_discovery_prefix_outside_the_callers_area_starts_nothing(
        self, index, prefix, groups
    ):
        with pytest.raises(
            (index.ResourceAccessDenied, ValueError),
            match="must name one of your own discovery uploads|not a canonical relative path",
        ):
            _start(index, DISCOVERY_BUCKET, prefix, groups=groups)
        index.sfn_client.start_execution.assert_not_called()

    @ADMIN_AND_AUTHOR
    @pytest.mark.parametrize(
        "prefix",
        [
            f"discovery-uploads/{CALLER_SUB}/",
            f"discovery-uploads/{CALLER_SUB}/batch-1/document/",
            f"multi-doc-discovery/uploads/{CALLER_SUB}/",
        ],
    )
    def test_a_folder_of_the_callers_own_uploads_runs(self, index, prefix, groups):
        assert (
            _start(index, DISCOVERY_BUCKET, prefix, groups=groups)["status"] == "QUEUED"
        )
        sfn_input = json.loads(
            index.sfn_client.start_execution.call_args.kwargs["input"]
        )
        assert sfn_input["bucket"] == DISCOVERY_BUCKET
        assert sfn_input["prefix"] == prefix

    def test_a_replace_with_a_refused_prefix_clears_nothing(self, index, monkeypatch):
        clear = mock.MagicMock()
        monkeypatch.setattr(index, "_clear_version_schema", clear)
        with pytest.raises(index.ResourceAccessDenied):
            index.handler(
                _event(
                    "startMultiDocDiscovery",
                    {
                        "configVersion": "staging",
                        "s3Bucket": DISCOVERY_BUCKET,
                        "s3Prefix": f"discovery-uploads/{OTHER_SUB}/",
                        "saveMode": "replace",
                    },
                ),
                None,
            )
        clear.assert_not_called()

    def test_a_refused_prefix_records_no_job(self, index, monkeypatch):
        table = mock.MagicMock()
        monkeypatch.setenv("DISCOVERY_TRACKING_TABLE", "jobs")
        monkeypatch.setattr(index.dynamodb, "Table", lambda name: table)
        with pytest.raises(index.ResourceAccessDenied):
            _start(index, DISCOVERY_BUCKET, f"discovery-uploads/{OTHER_SUB}/")
        table.put_item.assert_not_called()

    def test_a_zip_start_naming_a_bucket_still_needs_the_callers_zip_key(self, index):
        """With zipFileName the bucket argument is ignored and the key rule decides."""
        with pytest.raises(ValueError, match="uploadMultiDocDiscoveryZip"):
            index.handler(
                _event(
                    "startMultiDocDiscovery",
                    {
                        "configVersion": "staging",
                        "s3Bucket": INPUT_BUCKET,
                        "s3Prefix": f"multi-doc-discovery/uploads/{OTHER_SUB}/"
                        "0b1c2d3e-0000-0000-0000-000000000000/docs.zip",
                        "zipFileName": "docs.zip",
                    },
                ),
                None,
            )
        index.sfn_client.start_execution.assert_not_called()

    def test_an_input_bucket_folder_still_runs_for_an_unscoped_caller(self, index):
        assert _start(index, INPUT_BUCKET, "lending/2026/")["status"] == "QUEUED"
