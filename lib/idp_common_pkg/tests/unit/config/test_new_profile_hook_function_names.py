# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A save that creates a profile is checked for every function the profile names.

``ConfigurationManager.handle_update_custom_configuration`` refuses to create a
profile whose LambdaHook or ``lambda``-backend decision-model function is named
without the ``GENAIIDP-`` prefix, including a value copied unchanged from the
profile it was built from. It does so with no write guard, which is how the SDK
and the CLI call it. An edit of an existing profile is not held to this: a stored
value it leaves unchanged stays editable. Engine: moto's DynamoDB and S3.
"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

TABLE = "new-profile-hook-names-table"
BUCKET = "new-profile-hook-names-bucket"
BAD = "arn:aws:lambda:us-east-1:123456789012:function:other-summarize"
GOOD = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-summarize"


@pytest.fixture
def manager(monkeypatch):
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
        manager = ConfigurationManager()
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(), version=DEFAULT_VERSION
        )
        yield manager


def _with_bad_hook():
    config = IDPConfig()
    config.summarization.model_lambda_hook_arn = BAD
    return config


def _stored(manager, version):
    return manager.get_configuration(CONFIG_TYPE_CONFIG, version)


def test_save_as_profile_of_a_whole_configuration_is_refused(manager):
    """The Custom Models and PII pairing flows send a whole configuration."""
    body = _with_bad_hook().model_dump(mode="json")
    body["saveAsVersion"] = True

    with pytest.raises(ConfigurationValidationError) as raised:
        manager.handle_update_custom_configuration(json.dumps(body), version="copy")

    assert "summarization.model_lambda_hook_arn" in str(raised.value)
    assert _stored(manager, "copy") is None


def test_a_copy_of_a_stored_value_is_refused_although_it_is_unchanged(manager):
    """Save as Profile with copyOf: the value is the source's, unchanged."""
    manager.save_configuration(CONFIG_TYPE_CONFIG, _with_bad_hook(), version="source")
    body = _with_bad_hook().model_dump(mode="json")
    body["saveAsVersion"] = True
    body["copyOf"] = "source"

    with pytest.raises(ConfigurationValidationError) as raised:
        manager.handle_update_custom_configuration(json.dumps(body), version="copy")

    assert "copied unchanged" in str(raised.value)
    assert "unchanged from profile 'source'" in str(raised.value)
    assert _stored(manager, "copy") is None


def test_an_unflagged_save_that_creates_a_profile_is_refused(manager):
    """An ordinary save to a new name creates the profile from default."""
    with pytest.raises(ConfigurationValidationError):
        manager.handle_update_custom_configuration(
            {"summarization": {"model_lambda_hook_arn": BAD}}, version="fresh"
        )

    assert _stored(manager, "fresh") is None


def test_a_name_default_carries_is_refused_in_a_new_profile(manager):
    """A create is built from default, and default's stored value is checked too."""
    manager.save_configuration(
        CONFIG_TYPE_CONFIG, _with_bad_hook(), version=DEFAULT_VERSION
    )

    with pytest.raises(ConfigurationValidationError) as raised:
        manager.handle_update_custom_configuration(
            {"saveAsVersion": True, "notes": "mine"}, version="fresh"
        )

    # The value is not one the caller set, so the message says where it is.
    assert "unchanged from profile 'default'" in str(raised.value)
    assert _stored(manager, "fresh") is None


def test_save_as_default_from_a_new_profile_name_is_refused(manager):
    """Save as Default also writes the named profile, creating it if it is new."""
    body = _with_bad_hook().model_dump(mode="json")
    body["saveAsDefault"] = True

    with pytest.raises(ConfigurationValidationError):
        manager.handle_update_custom_configuration(json.dumps(body), version="fresh")

    assert _stored(manager, "fresh") is None
    default = _stored(manager, DEFAULT_VERSION)
    assert default.summarization.model_lambda_hook_arn != BAD


def test_a_valid_new_profile_is_created(manager):
    config = IDPConfig()
    config.summarization.model_lambda_hook_arn = GOOD
    body = config.model_dump(mode="json")
    body["saveAsVersion"] = True

    assert manager.handle_update_custom_configuration(json.dumps(body), version="copy")

    assert _stored(manager, "copy").summarization.model_lambda_hook_arn == GOOD


def test_an_edit_of_an_existing_profile_keeps_a_stored_value(manager):
    """An existing profile stays editable with a value stored before the rule."""
    manager.save_configuration(CONFIG_TYPE_CONFIG, _with_bad_hook(), version="mine")

    assert manager.handle_update_custom_configuration(
        {"notes": "unrelated"}, version="mine"
    )

    stored = _stored(manager, "mine")
    assert stored.notes == "unrelated"
    assert stored.summarization.model_lambda_hook_arn == BAD


def test_a_reset_to_default_of_a_new_name_is_not_checked(manager):
    """Reset to default copies default verbatim and is the way out of a bad profile."""
    manager.save_configuration(
        CONFIG_TYPE_CONFIG, _with_bad_hook(), version=DEFAULT_VERSION
    )

    assert manager.handle_update_custom_configuration(
        {"resetToDefault": True}, version="fresh"
    )
