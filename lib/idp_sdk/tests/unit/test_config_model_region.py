# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``config.validate(region=...)`` and ``config.upload`` judge model geography.

A cross-Region inference profile whose geography prefix the stack's Region cannot
call fails every call. ``validate`` refuses one when it is told the Region, and
``upload`` tells it the Region it finds the stack in, so such a file is refused
before it is stored. The check itself is ``idp_common``'s; only the DynamoDB write
is mocked here.
"""

from unittest.mock import patch

import pytest

from idp_sdk import IDPClient

pytestmark = pytest.mark.unit

_EU_MODEL = """\
classes:
  - name: invoice
    description: An invoice
extraction:
  model: eu.amazon.nova-2-lite-v1:0
"""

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
    path.write_text(_EU_MODEL, encoding="utf-8")
    return str(path)


def test_validate_refuses_it_for_the_region_given(config_file):
    result = IDPClient().config.validate(config_file, region="us-east-1")

    assert result.valid is False
    assert any("cannot be called from us-east-1" in e for e in result.errors)


def test_validate_does_not_judge_it_without_a_region(config_file):
    """The client's Region is not used: validation names no stack."""
    result = IDPClient(region="us-east-1").config.validate(config_file)

    assert result.valid is True, result.errors


def _upload(config_file, region):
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
        manager.get_configuration.return_value = None
        manager.handle_update_custom_configuration.return_value = True
        manager.resolve_published_revision.return_value = 1
        client = IDPClient(stack_name="test-stack", region=region)
        return client.config.upload(config_file=config_file, config_profile="p1"), (
            manager
        )


def test_upload_refuses_it_for_the_stack_region(config_file):
    result, manager = _upload(config_file, "us-east-1")

    assert result.success is False
    assert result.error and "cannot be called from us-east-1" in result.error
    manager.handle_update_custom_configuration.assert_not_called()


def test_upload_stores_it_in_its_own_geography(config_file):
    result, manager = _upload(config_file, "eu-west-1")

    assert result.success is True, result.error
    manager.handle_update_custom_configuration.assert_called_once()
