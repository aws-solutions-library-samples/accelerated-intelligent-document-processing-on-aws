"""The preset's detection model is translated for the stack's Region on apply.

The bundled preset (``config-preset/pii-preprocessing.yaml``) and the Config
Pairing wizard ship ``us.`` inference profiles, which an EU Region rejects as an
invalid model identifier. The ui-deployer, not the host's deploy-time swap, writes
the preset into the configuration table, so it translates the id there. Its table
must say what the swap says, and the wizard's copy must say what it says.
"""

from __future__ import annotations

import ast
import importlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

_HANDLER_DIR = Path(__file__).resolve().parents[1]
_FEATURE = _HANDLER_DIR.parent
_REPO = _FEATURE.parents[1]
_PRESET = _FEATURE / "config-preset" / "pii-preprocessing.yaml"
_WIZARD = _FEATURE / "feature-ui" / "src" / "ConfigPairingView.tsx"
_SWAP = _REPO / "src" / "lambda" / "update_configuration" / "index.py"


@pytest.fixture
def mod(monkeypatch):
    for name, value in {
        "FEATURE_ID": "pii-anonymizer",
        "FEATURE_DISPLAY_NAME": "PII Anonymization",
        "FEATURE_VERSION": "0.1.0",
        "MAIN_STACK_NAME": "IDP",
        "WEBUI_BUCKET": "webui",
        "FEATURE_BUCKET": "artifacts",
        "FEATURE_ARTIFACT_PREFIX": "idp-cli/extensions/f",
        "REGISTER_FEATURE_FUNCTION_ARN": "arn:aws:lambda:x:1:function:R",
        "REGISTER_FEATURE_HOOKS_FUNCTION_ARN": "arn:aws:lambda:x:1:function:RH",
        "APPLY_FEATURE_CONFIG_PRESET_FUNCTION_ARN": "arn:aws:lambda:x:1:function:A",
        "HOOK_FUNCTION_ARN": "arn:aws:lambda:x:1:function:H",
        "AWS_DEFAULT_REGION": "us-west-2",
    }.items():
        monkeypatch.setenv(name, value)
    sys.path.insert(0, str(_HANDLER_DIR))
    sys.modules.pop("handler", None)
    try:
        yield importlib.import_module("handler")
    finally:
        sys.path.remove(str(_HANDLER_DIR))
        sys.modules.pop("handler", None)


def _shipped_model_id() -> str:
    preset = yaml.safe_load(_PRESET.read_text(encoding="utf-8"))
    (value,) = [
        a["value"] for a in preset["preprocessing"]["args"] if a["key"] == "model_id"
    ]
    return value


def _applied_preset(mod, monkeypatch, region: str) -> dict[str, Any]:
    """Run ``_apply_config_preset`` against the bundled preset; return what it
    hands the host."""
    monkeypatch.setenv("AWS_REGION", region)
    body = _PRESET.read_bytes()

    class _S3:
        def get_object(self, **_kwargs):
            return {"Body": io.BytesIO(body)}

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(mod, "_s3", _S3())
    monkeypatch.setattr(
        mod, "_invoke_resolver", lambda _arn, _field, args: sent.append(args)
    )
    mod._apply_config_preset()
    (args,) = sent
    return json.loads(args["input"]["config"])


def _model_arg(preset: dict[str, Any]) -> str:
    (value,) = [
        a["value"] for a in preset["preprocessing"]["args"] if a["key"] == "model_id"
    ]
    return value


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("us-east-1", "us.anthropic.claude-haiku-4-5-20251001-v1:0"),
        ("eu-central-1", "eu.anthropic.claude-haiku-4-5-20251001-v1:0"),
        ("eu-west-1", "eu.anthropic.claude-haiku-4-5-20251001-v1:0"),
        # Haiku 4.5's us. profile is callable from Canada; the swap leaves it.
        ("ca-central-1", "us.anthropic.claude-haiku-4-5-20251001-v1:0"),
    ],
)
def test_the_applied_preset_names_a_model_callable_from_the_region(
    mod, monkeypatch, region, expected
):
    assert _model_arg(_applied_preset(mod, monkeypatch, region)) == expected


def test_the_shipped_preset_stays_a_us_preset():
    assert _shipped_model_id().startswith("us.")


def test_a_model_with_no_row_is_left_as_it_is(mod):
    preset = {"preprocessing": {"args": [{"key": "model_id", "value": "custom.x"}]}}
    mod._translate_preset_models(preset, "eu-west-1")
    assert _model_arg(preset) == "custom.x"


def test_a_preset_with_no_args_is_left_alone(mod):
    preset: dict[str, Any] = {"preprocessing": {"enabled": True}}
    mod._translate_preset_models(preset, "eu-west-1")
    assert preset == {"preprocessing": {"enabled": True}}


# ----- the copies say what the host's swap says -------------------------------


def _swap_tables() -> dict[str, dict[str, str]]:
    tree = ast.parse(_SWAP.read_text(encoding="utf-8"))
    tables = {
        target.id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
        and target.id in ("MODEL_MAPPINGS", "CA_MODEL_MAPPINGS")
    }
    return {"eu-": tables["MODEL_MAPPINGS"], "ca-": tables["CA_MODEL_MAPPINGS"]}


def _wizard_ids() -> set[str]:
    text = _WIZARD.read_text(encoding="utf-8")
    block = text[text.index("const MODEL_OPTIONS") :]
    block = block[: block.index("];")]
    return set(re.findall(r"value: '([^']+)'", block))


def _wizard_table() -> dict[str, dict[str, str]]:
    text = _WIZARD.read_text(encoding="utf-8")
    start = text.index("const REGIONAL_MODEL_IDS")
    body = text[text.index("= {", start) + 2 : text.index("\n};", start) + 2]
    body = re.sub(r",(\s*})", r"\1", body.replace("'", '"'))
    return json.loads(body)


def test_every_offered_id_is_translated_as_the_swap_translates_it(mod):
    """For each US id the preset or the wizard offers, each Region family's row
    holds exactly what the deploy-time swap produces, or nothing if the swap
    leaves the id alone."""
    offered = _wizard_ids() | {_shipped_model_id()}
    assert offered, "found no offered model ids"
    swap = _swap_tables()
    for prefix, swap_row in swap.items():
        expected = {i: swap_row[i] for i in offered if i in swap_row}
        assert mod._REGIONAL_MODEL_IDS.get(prefix, {}) == expected, prefix
    assert set(mod._REGIONAL_MODEL_IDS) <= set(swap)


def test_the_wizard_copy_matches_the_deployer(mod):
    assert _wizard_table() == mod._REGIONAL_MODEL_IDS


def test_every_wizard_id_is_a_us_profile():
    """The table translates from ``us.``; an id in another form would never be
    translated."""
    assert all(i.startswith("us.") for i in _wizard_ids())
