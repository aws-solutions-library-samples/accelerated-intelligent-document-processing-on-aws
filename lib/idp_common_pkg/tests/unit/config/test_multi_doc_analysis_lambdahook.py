# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``discovery.multi_document.analysis_model_id: LambdaHook`` is refused (#2778).

The multi-document cluster analysis agent is a Strands agent that calls Bedrock and
has no hook path, so ``LambdaHook`` there was accepted and then sent to Bedrock as a
model id, failing every cluster analysis with an error that did not say why. The
value is refused where it is set: ``merge_utils.validate_config`` (``idp-cli
config-validate`` and ``config-upload``) and every ``ConfigurationManager`` write
mode (the API and the web UI), against moto. ``startMultiDocDiscovery``'s refusal of
a stored profile is tested beside its other refusals, in
``nested/api-resolvers/src/lambda/discovery_upload_resolver/test_hook_only.py``.

Each refusal is paired with the profile it must still accept: a Bedrock analysis
model, with or without ``LambdaHook`` as the embedding model, which does have a
hook path.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from idp_common.config import hook_only
from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION
from idp_common.config.lambda_hook_coverage import (
    LAMBDA_HOOK_MODEL,
    MULTI_DOC_ANALYSIS_HOOK_MESSAGE,
    MULTI_DOC_ANALYSIS_MODEL_SETTING,
    UNCOVERED_MODEL_SETTINGS,
    multi_doc_analysis_hook_refusal,
)
from idp_common.config.merge_utils import merge_config_with_defaults, validate_config
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

BEDROCK = "us.anthropic.claude-sonnet-4-6"
ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"
TABLE = "mdd-analysis-hook-config-table"
BUCKET = "mdd-analysis-hook-config-bucket"


def _multi_doc(analysis: str, embedding: str = "us.cohere.embed-v4:0") -> dict:
    return {
        "discovery": {
            "multi_document": {
                "analysis_model_id": analysis,
                "embedding_model_id": embedding,
                "model_lambda_hook_arn": ARN,
            }
        }
    }


def test_the_refused_setting_is_the_one_the_inventory_says_has_no_hook_path():
    """The rule is about the setting the coverage inventory lists as uncovered,
    not a second spelling of it."""
    assert MULTI_DOC_ANALYSIS_MODEL_SETTING in UNCOVERED_MODEL_SETTINGS


@pytest.mark.parametrize("shape", ["delta", "merged dict", "IDPConfig"])
def test_the_rule_reads_every_shape_a_caller_passes(shape):
    hooked = _multi_doc(LAMBDA_HOOK_MODEL)
    plain = _multi_doc(BEDROCK, embedding=LAMBDA_HOOK_MODEL)
    if shape != "delta":
        hooked = merge_config_with_defaults(hooked)
        plain = merge_config_with_defaults(plain)
    if shape == "IDPConfig":
        hooked = IDPConfig.model_validate(hooked)
        plain = IDPConfig.model_validate(plain)
    assert multi_doc_analysis_hook_refusal(hooked) == MULTI_DOC_ANALYSIS_HOOK_MESSAGE
    assert multi_doc_analysis_hook_refusal(plain) is None


def test_an_unrelated_delta_and_no_config_are_not_refused():
    assert multi_doc_analysis_hook_refusal({"extraction": {"model": BEDROCK}}) is None
    assert multi_doc_analysis_hook_refusal(None) is None


def test_validate_config_reports_lambdahook_as_the_analysis_model():
    result = validate_config(_multi_doc(LAMBDA_HOOK_MODEL))
    assert result["valid"] is False
    assert MULTI_DOC_ANALYSIS_HOOK_MESSAGE in result["errors"]


@pytest.mark.parametrize("embedding", ["us.cohere.embed-v4:0", LAMBDA_HOOK_MODEL])
def test_validate_config_accepts_a_bedrock_analysis_model(embedding):
    result = validate_config(_multi_doc(BEDROCK, embedding))
    assert MULTI_DOC_ANALYSIS_HOOK_MESSAGE not in result["errors"]
    assert not any(MULTI_DOC_ANALYSIS_MODEL_SETTING in e for e in result["errors"])


# ---------------------------------------------------------------------------
# The save path (ConfigurationManager, against moto)
# ---------------------------------------------------------------------------


@pytest.fixture
def manager(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
        monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        mgr = ConfigurationManager()
        mgr.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig.model_validate(merge_config_with_defaults({})),
            version=DEFAULT_VERSION,
        )
        assert mgr.ensure_active_pointer() == DEFAULT_VERSION
        hook_only.reset_cache()
        yield mgr
        hook_only.reset_cache()


def _stored_analysis_model(mgr: ConfigurationManager, version: str):
    stored = mgr._get_full_config_for_version(version)
    return stored.discovery.multi_document.analysis_model_id if stored else None


def _body(analysis: str, mode: str, embedding: str = "us.cohere.embed-v4:0") -> dict:
    body = _multi_doc(analysis, embedding)
    if mode == "save_as_version":
        body["saveAsVersion"] = True
    if mode == "save_as_default":
        body = {
            **IDPConfig.model_validate(
                merge_config_with_defaults(_multi_doc(analysis, embedding))
            ).model_dump(mode="python"),
            "saveAsDefault": True,
        }
    return body


MODES = ["update", "save_as_version", "save_as_default"]


@pytest.mark.parametrize("mode", MODES)
def test_every_write_mode_refuses_lambdahook_as_the_analysis_model(manager, mode):
    before = _stored_analysis_model(manager, DEFAULT_VERSION)
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.handle_update_custom_configuration(_body(LAMBDA_HOOK_MODEL, mode), "p1")
    assert str(excinfo.value) == MULTI_DOC_ANALYSIS_HOOK_MESSAGE
    assert _stored_analysis_model(manager, "p1") in (None, before)
    assert _stored_analysis_model(manager, DEFAULT_VERSION) == before


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("embedding", ["us.cohere.embed-v4:0", LAMBDA_HOOK_MODEL])
def test_every_write_mode_saves_a_bedrock_analysis_model(manager, mode, embedding):
    model = "us.amazon.nova-pro-v1:0"
    assert manager.handle_update_custom_configuration(
        _body(model, mode, embedding), "p1"
    )
    assert _stored_analysis_model(manager, "p1") == model


def test_a_save_that_does_not_set_it_is_not_refused_over_a_stored_value(manager):
    """Scoped to what the write submits: a profile stored with the value before
    this check (or by a path that skips it) can still be edited, and the job
    start refuses it instead."""
    stored = merge_config_with_defaults(_multi_doc(LAMBDA_HOOK_MODEL))
    manager.save_configuration(
        CONFIG_TYPE_CONFIG, IDPConfig.model_validate(stored), version="old"
    )
    assert manager.handle_update_custom_configuration(
        {"summarization": {"model": BEDROCK}}, "old"
    )
    assert _stored_analysis_model(manager, "old") == LAMBDA_HOOK_MODEL
    # Changing it to a Bedrock model is the remedy, and is accepted.
    assert manager.handle_update_custom_configuration(
        {"discovery": {"multi_document": {"analysis_model_id": BEDROCK}}}, "old"
    )
    assert _stored_analysis_model(manager, "old") == BEDROCK


@pytest.mark.parametrize(
    ("analysis", "refused"), [(LAMBDA_HOOK_MODEL, True), (BEDROCK, False)]
)
def test_a_save_as_with_no_default_profile_is_checked_too(
    manager, monkeypatch, analysis, refused
):
    """Save as, when the default profile cannot be read, stores the body as sent
    (its own branch in ``handle_update_custom_configuration``)."""
    real = manager.get_configuration

    def no_default(config_type, version=None, *a, **k):
        if version == DEFAULT_VERSION:
            return None
        return real(config_type, version, *a, **k)

    monkeypatch.setattr(manager, "get_configuration", no_default)
    body = _body(analysis, "save_as_default")
    body.pop("saveAsDefault")
    body["saveAsVersion"] = True
    if refused:
        with pytest.raises(ConfigurationValidationError) as excinfo:
            manager.handle_update_custom_configuration(body, "fresh")
        assert str(excinfo.value) == MULTI_DOC_ANALYSIS_HOOK_MESSAGE
        assert _stored_analysis_model(manager, "fresh") is None
    else:
        assert manager.handle_update_custom_configuration(body, "fresh")
        assert _stored_analysis_model(manager, "fresh") == BEDROCK
