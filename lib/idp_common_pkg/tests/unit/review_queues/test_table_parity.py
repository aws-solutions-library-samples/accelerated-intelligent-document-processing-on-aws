# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The moto fixture's HITLTable is the one the parent template deploys."""

import pytest

from tests.unit.notifications._cfn_yaml import REPO_ROOT, load_cfn_yaml

from ._table import TABLE_ATTRIBUTE_DEFINITIONS, TABLE_GSIS, TABLE_KEY_SCHEMA

_PARENT_TEMPLATE = REPO_ROOT / "template.yaml"


@pytest.fixture(scope="module")
def template():
    return load_cfn_yaml(_PARENT_TEMPLATE)


@pytest.fixture(scope="module")
def table_properties(template):
    resource = template["Resources"]["HITLTable"]
    assert resource["Type"] == "AWS::DynamoDB::Table"
    return resource["Properties"]


def _by_name(entries, key):
    return sorted(entries, key=lambda e: e[key])


@pytest.mark.unit
class TestHITLTableParity:
    def test_attribute_definitions_match_fixture(self, table_properties):
        assert _by_name(
            table_properties["AttributeDefinitions"], "AttributeName"
        ) == _by_name(TABLE_ATTRIBUTE_DEFINITIONS, "AttributeName")

    def test_key_schema_matches_fixture(self, table_properties):
        assert table_properties["KeySchema"] == TABLE_KEY_SCHEMA

    def test_gsis_match_fixture(self, table_properties):
        assert table_properties["GlobalSecondaryIndexes"] == TABLE_GSIS

    def test_ttl_pitr_and_cmk_encryption(self, table_properties):
        assert table_properties["TimeToLiveSpecification"] == {
            "AttributeName": "ExpiresAfter",
            "Enabled": True,
        }
        assert table_properties["PointInTimeRecoverySpecification"] == {
            "PointInTimeRecoveryEnabled": True
        }
        assert table_properties["BillingMode"] == "PAY_PER_REQUEST"
        sse = table_properties["SSESpecification"]
        assert sse["SSEType"] == "KMS"
        # The deployment key: CustomerManagedKmsKeyArn when supplied, else the
        # key the stack creates (#2016).
        assert sse["KMSMasterKeyId"] == {
            "!If": [
                "UseSuppliedKmsKey",
                {"!GetAtt": "CustomerManagedKmsKeyCheckG2.KeyArn"},
                {"!Ref": "CustomerManagedEncryptionKey"},
            ]
        }

    def test_table_name_output_has_no_export(self, template):
        output = template["Outputs"]["HITLTableName"]
        assert output["Value"] == {"!Ref": "HITLTable"}
        assert "Export" not in output


@pytest.mark.unit
def test_the_previous_release_lacks_at_most_one_of_this_tables_indexes(
    table_properties,
):
    """DynamoDB creates at most one GSI per table update, so an in-place upgrade from
    the previous release may add at most one to HITLTable, and removes none. The
    release is named by the CHANGELOG. Both CIs check out the full history with its
    tags, so there a missing tag fails; a local checkout without it skips."""
    import os
    import subprocess

    import yaml

    from tests.unit.test_attribute_lookup import _previous_release

    tag = _previous_release(
        (REPO_ROOT / "CHANGELOG.md").read_text(), (REPO_ROOT / "VERSION").read_text()
    )
    shown = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "show", f"{tag}:template.yaml"],
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode != 0:
        message = f"{tag} is not in this checkout (git fetch --tags)"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    previous = yaml.load(shown.stdout, Loader=_Loader)["Resources"].get("HITLTable")
    if previous is None:
        return  # the table is new in this release, created with all its indexes
    before = {g["IndexName"] for g in previous["Properties"]["GlobalSecondaryIndexes"]}
    after = {g["IndexName"] for g in table_properties["GlobalSecondaryIndexes"]}
    assert before <= after
    assert len(after - before) <= 1, sorted(after - before)
