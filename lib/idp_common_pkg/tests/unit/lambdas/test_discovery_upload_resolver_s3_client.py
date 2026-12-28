import importlib
import os
import sys
from unittest.mock import MagicMock

import pytest

LAMBDA_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../nested/api-resolvers/src/lambda/discovery_upload_resolver",
    )
)


@pytest.fixture(autouse=True)
def _path_setup():
    sys.path.insert(0, LAMBDA_DIR)
    yield
    sys.path.remove(LAMBDA_DIR)
    sys.modules.pop("index", None)


def _reload():
    if "index" in sys.modules:
        del sys.modules["index"]
    return importlib.import_module("index")


def test_public_mode_path_addressing(monkeypatch):
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    mod = _reload()
    assert mod.s3_client.meta.config.s3["addressing_style"] == "path"
    assert mod.s3_client.meta.endpoint_url.endswith("amazonaws.com")


def test_private_mode_vpce(monkeypatch):
    monkeypatch.setenv(
        "S3_ENDPOINT_URL",
        "https://bucket.vpce-xyz.s3.us-west-2.vpce.amazonaws.com",
    )
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    mod = _reload()
    assert mod.s3_client.meta.config.s3["addressing_style"] == "virtual"
    assert (
        mod.s3_client.meta.endpoint_url
        == "https://bucket.vpce-xyz.s3.us-west-2.vpce.amazonaws.com"
    )


def _mock_config_manager(monkeypatch, existing):
    """Patch ConfigurationManager (imported lazily inside the resolver) so
    _clear_version_schema operates on an in-memory config dict."""
    manager = MagicMock()
    manager.get_raw_configuration.return_value = existing

    fake_cm_module = MagicMock()
    fake_cm_module.ConfigurationManager.return_value = manager
    # The clear's retry loop reads these from the module; a mock attribute is not
    # an attempt count or an exception class.
    fake_cm_module.DISCOVERY_SAVE_ATTEMPTS = 6
    fake_cm_module.ConfigurationConflictError = type(
        "ConfigurationConflictError", (RuntimeError,), {}
    )
    monkeypatch.setitem(
        sys.modules, "idp_common.config.configuration_manager", fake_cm_module
    )
    return manager


def test_clear_version_schema_classes(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    mod = _reload()
    existing = {
        "classes": [{"$id": "A"}, {"$id": "B"}],
        "extraction": {"model": "m"},
    }
    manager = _mock_config_manager(monkeypatch, existing)

    mod._clear_version_schema("v1", discovery_type="classes")

    # classes cleared, other sections preserved, saved back to same version
    saved_type, saved_config = manager.save_raw_configuration.call_args[0][:2]
    assert saved_type == "Config"
    assert saved_config["classes"] == []
    assert saved_config["extraction"] == {"model": "m"}
    assert manager.save_raw_configuration.call_args.kwargs["version"] == "v1"


def test_clear_version_schema_rules_clears_policy_classes(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    mod = _reload()
    existing = {
        "policy_classes": [{"x-aws-idp-policy-type": "P"}],
        "classes": [{"$id": "A"}],
    }
    manager = _mock_config_manager(monkeypatch, existing)

    mod._clear_version_schema("v1", discovery_type="rules")

    saved_config = manager.save_raw_configuration.call_args[0][1]
    # rules discovery only clears policy_classes, leaves classes untouched
    assert saved_config["policy_classes"] == []
    assert saved_config["classes"] == [{"$id": "A"}]


def test_clear_version_schema_noop_when_empty(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    mod = _reload()
    manager = _mock_config_manager(monkeypatch, {"classes": []})

    mod._clear_version_schema("v1", discovery_type="classes")

    # Nothing to clear -> no save call
    manager.save_raw_configuration.assert_not_called()


def test_clear_version_schema_noop_without_version(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    mod = _reload()
    # No ConfigurationManager import should even happen; passing None returns early.
    mod._clear_version_schema(None, discovery_type="classes")


# --- multi-doc discovery zip upload -----------------------------------------
#
# The upload mutation (uploadMultiDocDiscoveryZip) and the start mutation
# (startMultiDocDiscovery) run as separate calls. The upload mints a new key per
# upload under the caller's Cognito sub and returns it as objectKey; the start
# takes it back as s3Prefix. The presigned URL must be a plain PUT URL (the UI
# uploads with fetch(url, {method: 'PUT'}), which cannot consume a POST form).

SUB = "11111111-2222-3333-4444-555555555555"
# An Admin: these tests are about the S3 key, and an Admin is never
# profile-scoped, so the configuration-scope lookup is not reached.
ADMIN = {"claims": {"cognito:groups": ["Admin"], "sub": SUB}}


def _fake_creds(monkeypatch):
    """Presigned-URL generation signs locally but needs credentials configured."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")


def test_multi_doc_zip_key_is_per_upload_and_under_the_sub(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    mod = _reload()
    upload_id = "0b7c2f3e-1d2a-4b5c-8d9e-0f1a2b3c4d5e"
    assert (
        mod.multi_doc_zip_key(SUB, "My Statements.zip", upload_id)
        == f"multi-doc-discovery/uploads/{SUB}/{upload_id}/My_Statements.zip"
    )
    # A new upload id each time: two uploads of the same name never share a key.
    assert mod.multi_doc_zip_key(SUB, "docs.zip") != mod.multi_doc_zip_key(
        SUB, "docs.zip"
    )


def test_upload_multi_doc_zip_returns_plain_put_url(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_BUCKET", "discovery-bucket")
    _fake_creds(monkeypatch)
    mod = _reload()

    result = mod.handle_upload_multi_doc_discovery_zip(
        {
            "identity": ADMIN,
            "arguments": {
                "fileName": "docs.zip",
                "fileSize": 123,
                "configVersion": "v1",
            },
        },
        None,
    )

    # Plain presigned PUT URL string — not a json.dumps'd POST form.
    assert result["presignedUrl"].startswith("https://")
    assert not result["presignedUrl"].startswith("{")
    assert result["objectKey"].startswith(f"multi-doc-discovery/uploads/{SUB}/")
    assert result["objectKey"].endswith("/docs.zip")


def _start_env(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_BUCKET", "discovery-bucket")
    monkeypatch.delenv("DISCOVERY_TRACKING_TABLE", raising=False)
    monkeypatch.setenv(
        "MULTI_DOC_DISCOVERY_STATE_MACHINE_ARN",
        "arn:aws:states:us-east-1:123456789012:stateMachine:multi-doc",
    )
    mod = _reload()
    mod.sfn_client = MagicMock()
    mod.sfn_client.start_execution.return_value = {"executionArn": "arn:exec"}
    return mod


def test_start_multi_doc_discovery_refuses_a_name_only_start(monkeypatch):
    mod = _start_env(monkeypatch)
    with pytest.raises(ValueError, match="s3Prefix must be the objectKey"):
        mod.handle_start_multi_doc_discovery(
            {
                "identity": ADMIN,
                "arguments": {
                    "configVersion": "v1",
                    "zipFileName": "docs.zip",
                    "zipFileSize": 123,
                },
            },
            None,
        )
    mod.sfn_client.start_execution.assert_not_called()


def test_start_multi_doc_discovery_honors_the_returned_key(monkeypatch):
    mod = _start_env(monkeypatch)
    key = mod.multi_doc_zip_key(SUB, "docs.zip")

    mod.handle_start_multi_doc_discovery(
        {
            "identity": ADMIN,
            "arguments": {
                "configVersion": "v1",
                "zipFileName": "docs.zip",
                "s3Prefix": key,
            },
        },
        None,
    )

    import json

    sfn_input = json.loads(mod.sfn_client.start_execution.call_args.kwargs["input"])
    # The start handler looks where the upload handler put the zip.
    assert sfn_input["prefix"] == key
    assert sfn_input["bucket"] == "discovery-bucket"
    assert sfn_input["isZipUpload"] is True

    # Any other key is refused: the Prepare step deletes the zip it is given.
    mod.sfn_client.start_execution.reset_mock()
    with pytest.raises(ValueError, match="s3Prefix must be the objectKey"):
        mod.handle_start_multi_doc_discovery(
            {
                "identity": ADMIN,
                "arguments": {
                    "configVersion": "v1",
                    "zipFileName": "docs.zip",
                    "s3Prefix": "custom/location/docs.zip",
                },
            },
            None,
        )
    mod.sfn_client.start_execution.assert_not_called()
