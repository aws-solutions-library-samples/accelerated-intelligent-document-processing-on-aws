# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The deployed stack holds what its templates declare."""

import pytest
from harness import resources, stack
from harness.users import web_ui_settings

from idp_sdk import IDPClient


def test_every_resource_can_be_read_back(deployment):
    assert resources.missing(deployment.session) == []


@pytest.mark.parametrize(
    "output",
    [
        "ApplicationWebURL",
        "S3InputBucketName",
        "S3OutputBucketName",
        "StateMachineArn",
        "TrackingTableName",
    ],
)
def test_the_outputs_other_themes_need_have_a_value(deployment, output):
    assert deployment.outputs.get(output)


def test_the_web_ui_settings_have_a_value(deployment):
    settings = web_ui_settings(deployment)
    for name in ("USER_POOL_ID", "USER_POOL_CLIENT_ID", "API_BASE_URL"):
        assert settings.get(f"VITE_{name}"), name


def test_the_default_configuration_is_active(deployment):
    profiles = IDPClient(stack_name=stack.STACK).config.list().versions
    active = [profile.version_name for profile in profiles if profile.is_active]
    assert active == ["default"]
