# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``config.upload`` validates a file's patterns as the save does.

Saving a profile does not refuse a document name or page-content pattern the
target profile or the default profile already stores on the same entry, so a
downloaded profile holding one (written by classes discovery, or stored before
the check existed) can be uploaded again. ``upload`` reads those profiles and
gives their patterns to validation, so it answers the same; ``validate`` on a bare
file has no stack and checks every pattern. The check itself is ``idp_common``'s;
only the configuration table is mocked here.
"""

from unittest.mock import patch

import pytest

from idp_sdk import IDPClient

pytestmark = pytest.mark.unit

_LONG = "a" * 1001

_STACK_RESOURCES = [
    {
        "StackResourceSummaries": [
            {
                "LogicalResourceId": "ConfigurationTable",
                "PhysicalResourceId": "test-table",
            }
        ]
    }
]


def _profile(class_name: str) -> dict:
    return {
        "classes": [
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": class_name,
                "x-aws-idp-document-type": class_name,
                "type": "object",
                "description": "A document",
                "x-aws-idp-document-name-regex": _LONG,
            }
        ]
    }


_FILE = """\
classes:
  - $schema: https://json-schema.org/draft/2020-12/schema
    $id: Discovered
    x-aws-idp-document-type: Discovered
    type: object
    description: A document
    x-aws-idp-document-name-regex: {pattern}
"""


@pytest.fixture(autouse=True)
def _contain_the_bridged_environment(monkeypatch):
    """Restore every variable ``upload`` writes, including its absence."""
    for name in (
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "CONFIGURATION_TABLE_NAME",
        "CONFIGURATION_BUCKET",
        "STACK_NAME",
    ):
        monkeypatch.setenv(name, "set-by-fixture-so-teardown-restores-it")
        monkeypatch.delenv(name)


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(_FILE.format(pattern=_LONG), encoding="utf-8")
    return str(path)


def _upload(config_file, stored):
    with (
        patch("boto3.client") as mock_boto3,
        patch(
            "idp_common.config.configuration_manager.ConfigurationManager"
        ) as mock_manager_class,
    ):
        mock_boto3.return_value.get_paginator.return_value.paginate.return_value = (
            _STACK_RESOURCES
        )
        manager = mock_manager_class.return_value
        manager.get_raw_configuration.side_effect = stored
        manager.get_configuration.return_value = None
        manager.handle_update_custom_configuration.return_value = True
        manager.resolve_published_revision.return_value = 1
        client = IDPClient(stack_name="test-stack", region="us-east-1")
        result = client.config.upload(config_file=config_file, config_profile="p1")
        return result, manager


def test_a_pattern_the_profile_already_stores_on_that_class_is_uploaded(
    config_file,
):
    result, manager = _upload(config_file, lambda kind, version: _profile("Discovered"))

    assert result.success is True, result.error
    read = [c.args[1] for c in manager.get_raw_configuration.call_args_list]
    assert read == ["p1", "default"]
    manager.handle_update_custom_configuration.assert_called_once()


def test_the_same_pattern_on_another_class_is_refused(config_file):
    result, manager = _upload(config_file, lambda kind, version: _profile("Other"))

    assert result.success is False
    assert result.error and "Invalid pattern" in result.error
    manager.handle_update_custom_configuration.assert_not_called()


def test_an_unreadable_profile_checks_every_pattern(config_file):
    def unreadable(kind, version):
        raise RuntimeError("throttled")

    result, manager = _upload(config_file, unreadable)

    assert result.success is False
    assert result.error and "Invalid pattern" in result.error
    manager.handle_update_custom_configuration.assert_not_called()


def test_validate_on_a_bare_file_checks_every_pattern(config_file):
    result = IDPClient().config.validate(config_file)

    assert result.valid is False
    assert any(e.startswith("Invalid pattern") for e in result.errors)


def test_a_file_with_no_pattern_to_report_reads_no_profile(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(_FILE.format(pattern="^discovered"), encoding="utf-8")
    result, manager = _upload(str(path), lambda kind, version: None)

    assert result.success is True, result.error
    manager.get_raw_configuration.assert_not_called()
