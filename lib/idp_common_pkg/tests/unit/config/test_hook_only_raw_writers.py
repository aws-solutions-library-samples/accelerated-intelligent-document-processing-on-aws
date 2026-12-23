# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The writers that save through ``save_raw_configuration`` respect a hook-only ``default`` (#2611).

Classes discovery, the BDA blueprint optimizer and the synthesis bootstrap save a
class into a profile by reading its stored body, adding the class and writing it
back through ``save_raw_configuration``. Into a profile with nothing stored of its
own (no record, or a record with no settings) that first save must take
``default``'s hook-only setting, as the Configuration page shows it and as the
per-request check reads it, and must be checked: a class that names a Bedrock
model is refused, naming the profile and the setting, and the refusal reaches
the operation's result instead of being dropped.

These writers write classes (and, for the bootstrap's processing options, step
switches), never model settings, so under a hook-only ``default`` (whose own
settings were checked when it was saved) the check can refuse only a class-schema
model override in what they write. Discovery's replace-mode clear writes nothing
at all into a profile with no classes, so it cannot be refused there.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION
from idp_common.config.lambda_hook_coverage import HOOKABLE_SETTINGS
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[5]
_DISCOVERY_UPLOAD_DIR = (
    _REPO_ROOT
    / "nested"
    / "api-resolvers"
    / "src"
    / "lambda"
    / "discovery_upload_resolver"
)
TABLE = "hook-only-raw-writers-table"
BUCKET = "hook-only-raw-writers-bucket"
ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"
BEDROCK = "us.anthropic.claude-sonnet-4-6"
TARGET = "new-profile"


def _set(config: dict, path: str, value: Any) -> None:
    node = config
    parts = path.split(".")
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    node[parts[-1]] = value


def _hooked_default(require: bool) -> IDPConfig:
    body = IDPConfig().model_dump(mode="python")
    if require:
        for path, setting in HOOKABLE_SETTINGS.items():
            _set(body, path, "LambdaHook")
            _set(body, setting.hook_field, ARN)
    _set(body, "model_routing.require_lambda_hook", require)
    return IDPConfig.model_validate(body)


def _class(class_id: str, model: str | None = None) -> Dict[str, Any]:
    cls: Dict[str, Any] = {
        "$id": class_id,
        "x-aws-idp-document-type": class_id,
        "type": "object",
        "description": "A class added by the save under test",
        "properties": {"Field": {"type": "string", "description": "a field"}},
    }
    if model:
        cls["x-aws-idp-extraction-model"] = model
    return cls


@pytest.fixture
def manager(monkeypatch):
    for key, value in {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "CONFIGURATION_TABLE_NAME": TABLE,
        "CONFIGURATION_BUCKET": BUCKET,
    }.items():
        monkeypatch.setenv(key, value)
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
        yield ConfigurationManager()


def _seed(mgr: ConfigurationManager, *, require: bool, shape: str) -> None:
    mgr.save_configuration(
        CONFIG_TYPE_CONFIG, _hooked_default(require), version=DEFAULT_VERSION
    )
    if shape == "empty record":
        mgr.table.put_item(
            Item={"Configuration": f"{CONFIG_TYPE_CONFIG}#{TARGET}", "IsActive": False}
        )


# One driver per writer; each runs the writer's own code down to the save.


def _via_classes_discovery(mgr: ConfigurationManager, cls: Dict[str, Any]) -> None:
    from idp_common.discovery.classes_discovery import ClassesDiscovery

    discovery = object.__new__(ClassesDiscovery)
    discovery.config_manager = mgr
    discovery.version = TARGET
    discovery._merge_and_save_class(cls)


def _via_blueprint_optimizer(mgr: ConfigurationManager, cls: Dict[str, Any]) -> None:
    from idp_common.blueprints.optimizer import BlueprintOptimizer

    optimizer = object.__new__(BlueprintOptimizer)
    optimizer.config_manager = mgr
    optimizer.blueprint_creator = MagicMock()  # the BDA calls, not the save
    optimizer.blueprint_service = SimpleNamespace(
        transform_bda_blueprint_to_idp_class_schema=lambda _schema: dict(cls)
    )
    optimizer._apply_optimized_schema(
        "arn:aws:bedrock:us-east-1:000000000000:blueprint/b",
        "arn:aws:bedrock:us-east-1:000000000000:data-automation-project/p",
        {},
        dict(cls),
        TARGET,
    )


def _via_synthesis_bootstrap(mgr: ConfigurationManager, cls: Dict[str, Any]) -> None:
    from idp_common.synthesis.bootstrap import merge_class_into_version

    merge_class_into_version(cls, TARGET, config_manager=mgr)


WRITERS = {
    "classes discovery": _via_classes_discovery,
    "blueprint optimizer": _via_blueprint_optimizer,
    "synthesis bootstrap": _via_synthesis_bootstrap,
}
SHAPES = ["no record", "empty record"]


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_a_bedrock_class_override_is_refused_naming_the_profile(manager, writer, shape):
    _seed(manager, require=True, shape=shape)
    before = manager.get_raw_configuration(CONFIG_TYPE_CONFIG, TARGET)

    with pytest.raises(ConfigurationValidationError) as refused:
        WRITERS[writer](manager, _class("Invoice", model=BEDROCK))

    message = str(refused.value)
    assert f"'{TARGET}' was not saved" in message
    assert "x-aws-idp-extraction-model" in message and BEDROCK in message
    assert manager.get_raw_configuration(CONFIG_TYPE_CONFIG, TARGET) == before


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_the_first_save_takes_a_hook_only_default_s_setting(manager, writer, shape):
    _seed(manager, require=True, shape=shape)

    WRITERS[writer](manager, _class("Invoice"))

    stored = manager.get_configuration(CONFIG_TYPE_CONFIG, TARGET)
    assert stored.model_routing.require_lambda_hook is True
    listed = {v["versionName"]: v for v in manager.list_config_versions()}
    assert listed[TARGET]["requireLambdaHook"] is True


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_under_an_ordinary_default_the_writers_are_unchanged(manager, writer):
    _seed(manager, require=False, shape="no record")

    WRITERS[writer](manager, _class("Invoice", model=BEDROCK))

    stored = manager.get_configuration(CONFIG_TYPE_CONFIG, TARGET)
    assert stored.model_routing.require_lambda_hook is False
    assert stored.classes[-1]["x-aws-idp-extraction-model"] == BEDROCK


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_a_profile_with_settings_of_its_own_still_does_not_inherit(manager, writer):
    _seed(manager, require=True, shape="no record")
    own = IDPConfig().model_dump(mode="python")
    own.pop("model_routing")
    own["notes"] = "its own"
    manager.save_raw_configuration(CONFIG_TYPE_CONFIG, own, version=TARGET)
    item = manager._read_item(CONFIG_TYPE_CONFIG, TARGET)
    assert item is not None
    item.pop("model_routing", None)
    manager.table.put_item(Item=manager._compress_item(item))

    WRITERS[writer](manager, _class("Invoice", model=BEDROCK))

    stored = manager.get_configuration(CONFIG_TYPE_CONFIG, TARGET)
    assert stored.model_routing.require_lambda_hook is False


def test_the_quick_start_tool_reports_the_refusal(manager):
    """Quick Start's save tool returns the refusal to the agent instead of a
    generic "try again", so the user is told why the profile was not saved."""
    import json

    from idp_common.agents.quick_start.tools.bootstrap_tools import (
        create_config_version_impl,
    )

    _seed(manager, require=True, shape="no record")
    result = json.loads(
        create_config_version_impl(json.dumps(_class("Invoice", model=BEDROCK)), TARGET)
    )
    assert result["refused"] is True
    assert result["activated"] is False
    assert f"'{TARGET}' was not saved" in result["error"]
    assert "x-aws-idp-extraction-model" in result["error"]
    assert manager.get_raw_configuration(CONFIG_TYPE_CONFIG, TARGET) is None


def test_the_refusal_reaches_the_optimizer_result(manager):
    """Driven through ``optimize``: the BDA steps are stubbed, the profile save
    is real and refused, and the result is FAILED with the refusal's message."""
    from idp_common.blueprints.optimizer import BlueprintOptimizer, OptimizationStatus

    _seed(manager, require=True, shape="no record")
    cls = _class("Invoice", model=BEDROCK)
    optimizer = object.__new__(BlueprintOptimizer)
    optimizer.config_manager = manager
    optimizer.blueprint_creator = MagicMock()
    optimizer.blueprint_service = SimpleNamespace(
        transform_bda_blueprint_to_idp_class_schema=lambda _schema: dict(cls),
        get_or_create_project_for_version=lambda _version: "arn:project",
    )
    optimizer._create_blueprint_for_class = lambda *_a: "arn:blueprint"
    optimizer._upload_optimization_assets = lambda *_a, **_k: ("s3://d", "s3://g")
    optimizer._invoke_optimization = lambda *_a, **_k: "arn:invocation"
    optimizer._poll_optimization_status = lambda *_a: {
        "status": "Success",
        "outputConfiguration": {"s3Object": {"s3Uri": "s3://out"}},
    }
    optimizer._fetch_optimization_results = lambda *_a: {
        "evaluationComparison": {"after": {"blueprintSchema": "{}"}}
    }
    optimizer._evaluate_improvement = lambda *_a: (True, {}, {})

    result = optimizer.optimize(dict(cls), "doc.pdf", "gt.json", "bucket", TARGET)

    assert result.status == OptimizationStatus.FAILED
    assert result.error_message is not None
    assert f"'{TARGET}' was not saved" in result.error_message
    assert "x-aws-idp-extraction-model" in result.error_message
    assert manager.get_raw_configuration(CONFIG_TYPE_CONFIG, TARGET) is None


@pytest.mark.parametrize("with_ground_truth", [False, True])
def test_classes_discovery_raises_the_refusal_unwrapped(
    manager, monkeypatch, with_ground_truth
):
    """Both discovery entry points re-raise a refused save as it is, so the
    discovery processor finds it and stores its message on the job, rather than
    wrapping it in a plain ``Exception`` like a model failure."""
    from idp_common.discovery.classes_discovery import ClassesDiscovery

    _seed(manager, require=True, shape="no record")
    cls = _class("Invoice", model=BEDROCK)
    discovery = object.__new__(ClassesDiscovery)
    discovery.config_manager = manager
    discovery.version = TARGET
    monkeypatch.setattr(discovery, "_extract_data_from_document", lambda *a, **k: cls)
    monkeypatch.setattr(
        discovery,
        "_extract_data_from_document_with_ground_truth",
        lambda *a, **k: cls,
    )
    monkeypatch.setattr(discovery, "_load_ground_truth", lambda *a, **k: {})

    with pytest.raises(ConfigurationValidationError) as refused:
        if with_ground_truth:
            discovery.discovery_classes_with_document_and_ground_truth(
                "bucket", "doc.pdf", "gt.json", file_bytes=b"%PDF-1.4"
            )
        else:
            discovery.discovery_classes_with_document(
                "bucket", "doc.pdf", file_bytes=b"%PDF-1.4"
            )
    assert type(refused.value) is ConfigurationValidationError
    assert f"'{TARGET}' was not saved" in str(refused.value)


def test_the_replace_mode_clear_writes_nothing_into_an_empty_profile(manager):
    """It returns before any write when there are no classes to clear, so a
    profile with nothing stored is never saved by it."""
    _seed(manager, require=True, shape="empty record")
    before = manager.get_raw_configuration(CONFIG_TYPE_CONFIG, TARGET)
    sys.path.insert(0, str(_DISCOVERY_UPLOAD_DIR))
    sys.modules.pop("index", None)
    try:
        module = importlib.import_module("index")
        assert Path(module.__file__).parent == _DISCOVERY_UPLOAD_DIR
        module._clear_version_schema(TARGET, "classes")
    finally:
        sys.path.remove(str(_DISCOVERY_UPLOAD_DIR))
        sys.modules.pop("index", None)
    assert manager.get_raw_configuration(CONFIG_TYPE_CONFIG, TARGET) == before
