# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which profiles discovery may save into for a caller who is not an Admin, and
how the Replace clear writes.

Discovery saves what it finds into the named profile, so the rule every profile
write applies holds here too: `default` and a stack-managed profile are written
by Admins only, and a profile that does not exist yet may be created by an Author
only within their configuration scope (#2366). It is checked before any
upload URL is issued and before Replace clears anything. The clear itself writes
conditionally on the profile it read, so a save landing meanwhile is kept, and
its revision names the caller.
"""

import importlib
import sys
from pathlib import Path
from unittest import mock

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

DISCOVERY_BUCKET = "discovery-bucket"
_OWN_SUB = "11111111-2222-3333-4444-555555555555"
TABLE = "discovery-write-rules-config"
BUCKET = "discovery-write-rules-config-bucket"

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _event(field, arguments, groups=("Author",)):
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {
            "claims": {
                "cognito:groups": list(groups),
                "email": "author@example.com",
                "sub": "11111111-2222-3333-4444-555555555555",
            }
        },
    }


@pytest.fixture
def index(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_BUCKET", DISCOVERY_BUCKET)
    monkeypatch.setenv(
        "MULTI_DOC_DISCOVERY_STATE_MACHINE_ARN",
        "arn:aws:states:us-east-1:123456789012:stateMachine:multi-doc",
    )
    monkeypatch.delenv("DISCOVERY_TRACKING_TABLE", raising=False)
    monkeypatch.delenv("DISCOVERY_QUEUE_URL", raising=False)
    import index as module

    importlib.reload(module)
    monkeypatch.setattr(module, "_active_version", lambda: "production")
    monkeypatch.setattr(module, "resolve_allowed_config_versions", lambda *a, **k: None)
    monkeypatch.setattr(module, "sfn_client", mock.MagicMock())
    return module


@pytest.fixture
def refusing(index, monkeypatch):
    refusal = mock.MagicMock(return_value="stack-managed, Admin only")
    monkeypatch.setattr(index, "_profile_write_refusal", refusal)
    return refusal


class TestProfilesOnlyAnAdminWrites:
    def test_single_document_discovery_issues_no_url_and_clears_nothing(
        self, index, refusing, monkeypatch
    ):
        presign = mock.MagicMock()
        clear = mock.MagicMock()
        jobs = mock.MagicMock()
        monkeypatch.setattr(index, "create_s3_signed_post_url", presign)
        monkeypatch.setattr(index, "_clear_version_schema", clear)
        monkeypatch.setattr(index, "create_discovery_job", jobs)

        with pytest.raises(PermissionError, match="Admin only"):
            index.handler(
                _event(
                    "uploadDiscoveryDocument",
                    {
                        "fileName": "a.pdf",
                        "bucket": DISCOVERY_BUCKET,
                        "version": "preset",
                        "saveMode": "replace",
                    },
                ),
                None,
            )

        refusing.assert_called_once_with("preset", None)
        presign.assert_not_called()
        clear.assert_not_called()
        jobs.assert_not_called()

    def test_multi_document_discovery_starts_nothing(
        self, index, refusing, monkeypatch
    ):
        clear = mock.MagicMock()
        monkeypatch.setattr(index, "_clear_version_schema", clear)

        with pytest.raises(PermissionError, match="Admin only"):
            index.handler(
                _event(
                    "startMultiDocDiscovery",
                    {
                        "configVersion": "preset",
                        "s3Bucket": DISCOVERY_BUCKET,
                        "s3Prefix": f"discovery-uploads/{_OWN_SUB}/batch/",
                        "saveMode": "replace",
                    },
                ),
                None,
            )

        clear.assert_not_called()
        index.sfn_client.start_execution.assert_not_called()

    def test_the_zip_upload_mints_no_url(self, index, refusing, monkeypatch):
        presign = mock.MagicMock(return_value="https://presigned")
        monkeypatch.setattr(index.s3_client, "generate_presigned_url", presign)

        with pytest.raises(PermissionError, match="Admin only"):
            index.handler(
                _event(
                    "uploadMultiDocDiscoveryZip",
                    {"fileName": "docs.zip", "configVersion": "preset"},
                ),
                None,
            )

        presign.assert_not_called()

    def test_an_admin_is_not_asked(self, index, refusing):
        index.handler(
            _event(
                "startMultiDocDiscovery",
                {
                    "configVersion": "preset",
                    "s3Bucket": DISCOVERY_BUCKET,
                    "s3Prefix": f"discovery-uploads/{_OWN_SUB}/batch/",
                },
                groups=("Admin",),
            ),
            None,
        )

        refusing.assert_not_called()
        index.sfn_client.start_execution.assert_called_once()


class TestTheCallersScopeDecidesACreate:
    """Discovery into a profile that does not exist yet creates it (#2366)."""

    @pytest.mark.parametrize("scope", [None, ["claims-*"]])
    def test_the_callers_resolved_scope_is_what_is_judged(
        self, index, refusing, monkeypatch, scope
    ):
        monkeypatch.setattr(
            index, "resolve_allowed_config_versions", lambda *a, **k: scope
        )

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "startMultiDocDiscovery",
                    {"configVersion": "claims-new", "s3Bucket": DISCOVERY_BUCKET},
                ),
                None,
            )

        refusing.assert_called_once_with("claims-new", scope)

    @pytest.fixture
    def table(self, monkeypatch):
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            monkeypatch.setenv(name, "testing")
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
        monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
        with mock_aws():
            boto3.resource("dynamodb", region_name="us-east-1").create_table(
                TableName=TABLE,
                KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "Configuration", "AttributeType": "S"}
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            yield

    @pytest.mark.parametrize(
        "scope, name, refused",
        [
            (None, "brand-new", False),
            (["claims-*"], "claims-new", False),
            (["claims-new"], "claims-new", True),
            (None, "fake-w2", True),
        ],
    )
    def test_the_stored_rule_applies(self, index, table, scope, name, refused):
        refusal = index._profile_write_refusal(name, scope)

        assert (refusal is not None) is refused


class TestTheReplaceClear:
    @pytest.fixture
    def manager(self, monkeypatch):
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            monkeypatch.setenv(name, "testing")
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
        monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
        with mock_aws():
            boto3.resource("dynamodb", region_name="us-east-1").create_table(
                TableName=TABLE,
                KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "Configuration", "AttributeType": "S"}
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
            from idp_common.config.configuration_manager import ConfigurationManager
            from idp_common.config.models import IDPConfig

            manager = ConfigurationManager()
            manager.save_configuration("Config", IDPConfig(), version="default")
            manager.save_configuration(
                "Config",
                IDPConfig(
                    notes="before",
                    classes=[{"$id": "Invoice", "type": "object", "properties": {}}],
                ),
                version="staging",
            )
            yield manager

    def test_a_save_landing_during_the_clear_is_kept(self, index, manager, monkeypatch):
        from idp_common.config.configuration_manager import ConfigurationManager
        from idp_common.config.models import IDPConfig

        original = ConfigurationManager.get_raw_configuration
        state = {"interleaved": False}

        def read_then_let_another_save_land(self, *args, **kwargs):
            raw = original(self, *args, **kwargs)
            if not state["interleaved"]:
                state["interleaved"] = True
                current = manager.get_configuration("Config", "staging")
                manager.save_configuration(
                    "Config",
                    current.model_copy(update={"notes": "saved meanwhile"}),
                    version="staging",
                )
            return raw

        monkeypatch.setattr(
            ConfigurationManager,
            "get_raw_configuration",
            read_then_let_another_save_land,
        )

        index._clear_version_schema("staging", created_by="author@example.com")

        stored = manager.get_configuration("Config", "staging")
        assert isinstance(stored, IDPConfig)
        assert stored.classes == []
        assert stored.notes == "saved meanwhile"
        newest = manager.list_revisions("staging")[0]
        assert newest["createdBy"] == "author@example.com"
