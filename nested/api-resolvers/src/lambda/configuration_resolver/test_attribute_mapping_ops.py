# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Config attribute mapping operations in the configuration resolver (#1851).

CRUD is Admin-only, a mapping to a profile that does not exist is refused at write
time, a profile an attribute mapping names cannot be deleted, and the dry run
applies attribute mappings without naming an out-of-scope profile. The
Configuration table is moto; the manager is spec'd against the real class.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_index_attr", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_index_attr"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _event(field, args=None, groups=("Admin",)):
    return {
        "info": {"fieldName": field},
        "arguments": args or {},
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "admin@example.com"}
        },
    }


@pytest.fixture
def table(monkeypatch):
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_common.config.prefix_mappings import PrefixMappingStore

    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="attr-config-table",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        for profile in ("bordereaux", "lending"):
            table.put_item(Item={"Configuration": f"Config#{profile}"})
        fake = MagicMock(spec=ConfigurationManager)
        fake.table = table
        fake.resolve_active_version.return_value = "active"
        fake.resolve_published_revision.return_value = None
        fake.get_configuration.return_value.managed = False
        monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: fake)
        monkeypatch.setattr(
            index, "_prefix_mapping_store", lambda m: PrefixMappingStore(m.table)
        )
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda email, sub="": None
        )
        yield table


def _put(value='"bordereau"', profile="bordereaux", **extra):
    return index.handler(
        _event(
            "putConfigAttributeMapping",
            {
                "attributeKey": "document_type",
                "attributeValue": value,
                "configProfile": profile,
                **extra,
            },
        ),
        None,
    )


@pytest.mark.parametrize(
    "field",
    [
        "listConfigAttributeMappings",
        "putConfigAttributeMapping",
        "deleteConfigAttributeMapping",
    ],
)
@pytest.mark.parametrize("group", ["Author", "Viewer", "Reviewer", "Annotator"])
def test_attribute_mapping_crud_is_admin_only(table, field, group):
    with pytest.raises(Exception, match="^Unauthorized"):
        index.handler(_event(field, {}, groups=(group,)), None)


def test_put_list_delete_round_trip_with_typed_values(table):
    assert _put()["success"] is True
    assert _put("1", profile="lending")["success"] is True
    listed = index.handler(_event("listConfigAttributeMappings"), None)
    assert {(m["attributeValue"], m["configProfile"]) for m in listed["mappings"]} == {
        ("bordereau", "bordereaux"),
        (1, "lending"),
    }
    gone = index.handler(
        _event(
            "deleteConfigAttributeMapping",
            {"attributeKey": "document_type", "attributeValue": "1"},
        ),
        None,
    )
    assert gone["success"] is True
    again = index.handler(
        _event(
            "deleteConfigAttributeMapping",
            {"attributeKey": "document_type", "attributeValue": "1"},
        ),
        None,
    )
    assert again["success"] is False and again["error"]["type"] == "NotFound"


def test_put_refuses_what_could_never_resolve(table):
    assert _put(profile="ghost")["error"]["type"] == "NotFound"
    assert _put(value="not json")["error"]["type"] == "ValidationError"
    assert _put(value=json.dumps({"a": 1}))["error"]["type"] == "ValidationError"
    bad_key = index.handler(
        _event(
            "putConfigAttributeMapping",
            {
                "attributeKey": "Bad Key",
                "attributeValue": '"x"',
                "configProfile": "lending",
            },
        ),
        None,
    )
    assert bad_key["error"]["type"] == "ValidationError"


def test_a_profile_an_attribute_mapping_names_cannot_be_deleted(table):
    _put()
    result = index.handler(
        _event("deleteConfigVersion", {"versionName": "bordereaux"}), None
    )
    assert result["success"] is False
    assert "attribute 'document_type'" in result["error"]["message"]
    # Named by key only: the mapped value is document data.
    assert "bordereau'" not in result["error"]["message"]


def _dry_run(attributes, groups=("Admin",)):
    return index.handler(
        _event(
            "resolveConfigPrefixMapping",
            {"objectKey": "in/x.pdf", "attributes": json.dumps(attributes)},
            groups=groups,
        ),
        None,
    )


def test_the_dry_run_applies_the_attribute_mappings(table):
    _put()
    out = _dry_run({"document_type": "bordereau"})
    assert out["assignment"]["configProfile"] == "bordereaux"
    assert out["assignment"]["source"] == "attribute-mapping"
    plain = index.handler(
        _event("resolveConfigPrefixMapping", {"objectKey": "in/x.pdf"}), None
    )
    assert plain["assignment"]["configProfile"] == "active"


def test_the_dry_run_does_not_name_an_attribute_claimed_profile_out_of_scope(
    table, monkeypatch
):
    _put()
    monkeypatch.setattr(
        index, "_get_user_allowed_config_versions", lambda email, sub="": ["lend*"]
    )
    out = _dry_run({"document_type": "bordereau"}, groups=("Author",))
    assert out["assignment"]["outOfScope"] is True
    assert "bordereaux" not in json.dumps(out)


def test_the_dry_run_refuses_invalid_attributes(table):
    out = _dry_run({"Bad Key": "x"})
    assert out["success"] is False and out["error"]["type"] == "ValidationError"


def test_the_dry_run_checks_an_overridden_attribute_claim_too(table, monkeypatch):
    """Where a prefix mapping wins, the attribute's claim is still checked: it is
    the profile ingest would apply if the mapping read failed open."""
    from idp_common.config.prefix_mappings import PrefixMappingStore

    _put()
    PrefixMappingStore(table).put("in/", "lending")
    monkeypatch.setattr(
        index, "_get_user_allowed_config_versions", lambda email, sub="": ["lend*"]
    )
    out = _dry_run({"document_type": "bordereau"}, groups=("Author",))
    assert out["assignment"]["outOfScope"] is True
    plain = index.handler(
        _event(
            "resolveConfigPrefixMapping", {"objectKey": "in/x.pdf"}, groups=("Author",)
        ),
        None,
    )
    assert plain["assignment"]["configProfile"] == "lending"
