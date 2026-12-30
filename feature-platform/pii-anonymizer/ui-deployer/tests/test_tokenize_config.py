# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Config Pairing wizard's tokenize-and-restore profile.

`tokenizeConfig.ts` ships in the UI bundle this deployer serves and imports
nothing but `./i18n.generated.ts`; both hold only TypeScript that plain `node`
strips itself, so it runs here under plain `node`. Without these tests a wrong profile is caught only by the tokenizer's
preprocessing refusal, when a document is processed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = (
    Path(__file__).resolve().parents[2] / "feature-ui" / "src" / "tokenizeConfig.ts"
)
IN_CI = bool(os.getenv("CI") or os.getenv("GITLAB_CI") or os.getenv("GITHUB_ACTIONS"))
ARN = "arn:aws:lambda:us-east-1:111122223333:function:tokenizer"
_SRC = MODULE.parent
_MODULES = tuple(
    json.dumps(str(_SRC / name)) for name in (MODULE.name, "i18n.generated.ts")
)

# The helper returns what it tells the admin as message descriptors with their values (the view words
# them), or throws a WordedError. This adds the English of each, formatted by the page's own English
# formatter (i18n.generated.ts), which plain node imports: both files hold only erasable TypeScript.
HARNESS = """
import * as m from %s;
import { createText } from %s;
const text = createText('en');
const worded = (v) =>
  v && typeof v === 'object' && !Array.isArray(v) && v.message && typeof v.message.id === 'string' &&
  typeof v.message.defaultMessage === 'string' && Object.keys(v).every((k) => k === 'message' || k === 'values');
let input = '';
process.stdin.on('data', (d) => (input += d)).on('end', () => {
  const out = JSON.parse(input).map(([name, args]) => {
    try {
      return { value: m[name](...args) };
    } catch (e) {
      return { error: String(e && e.message), id: e && e.descriptor && e.descriptor.id };
    }
  });
  const withEnglish = (k, v) => (worded(v) ? { ...v, english: text.t(v.message, v.values) } : v);
  process.stdout.write(JSON.stringify(out, withEnglish));
});
"""


def _run(calls: list[tuple[str, list]]) -> list[dict]:
    if shutil.which("node") is None:
        reason = "node is not on PATH, and these tests run the wizard's helper under it"
        if IN_CI:
            pytest.fail(f"{reason}. CI must run them, so give this job node.")
        pytest.skip(reason)
    done = subprocess.run(
        ["node", "--input-type=module", "-e", HARNESS % _MODULES],
        input=json.dumps(calls),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if done.returncode != 0:
        pytest.fail(f"node could not run tokenizeConfig.ts: {done.stderr.strip()}")
    return json.loads(done.stdout)


def _profile(base: dict, **opts) -> dict:
    options = {"methods": ["comprehend", "regex"], "imageMode": "masked"}
    options["customPatterns"] = ""
    options.update(opts)
    (out,) = _run([("tokenizeProfile", [base, ARN, options])])
    assert "error" not in out, out
    value = out["value"]
    # The warnings come back as message keys and values, with their English formatted by the harness.
    value["warnings"] = [w["english"] for w in value["warnings"]]
    return value


@pytest.mark.unit
def test_every_hook_entry_runs_the_tokenizer_with_on_error_fail() -> None:
    config = _profile({"ocr": {"backend": "textract"}})["config"]
    entries = [config["preprocessing"], config["ocr"]["postHook"][0]]
    entries.append(config["postprocessing"])
    for entry in entries:
        assert entry["arn"] == ARN and entry["onError"] == "fail", entry
        assert entry["featureId"] == "pii-anonymizer"
    assert config["use_aws_blueprints"] is False
    assert "use_bda" not in config


@pytest.mark.parametrize(
    "flags",
    [
        {"use_aws_blueprints": True},
        {"use_bda": True},
        # A profile saved after the rename carries only the new name; one written by
        # an older client can carry both, and the new name decides.
        {"use_aws_blueprints": True, "use_bda": False},
    ],
    ids=["current-name", "former-name", "both-names"],
)
@pytest.mark.unit
def test_a_blueprint_mode_base_is_switched_to_pipeline_mode_with_a_warning(
    flags: dict,
) -> None:
    out = _profile({"ocr": {"backend": "textract"}, **flags})
    assert out["config"]["use_aws_blueprints"] is False
    assert "use_bda" not in out["config"]
    assert any("Blueprint mode" in w for w in out["warnings"]), out["warnings"]


@pytest.mark.unit
def test_a_pipeline_mode_base_gets_no_mode_warning() -> None:
    out = _profile({"ocr": {"backend": "textract"}, "use_aws_blueprints": False})
    assert not any("Blueprint mode" in w for w in out["warnings"])


@pytest.mark.unit
def test_the_tokenizer_runs_first_and_other_ocr_hooks_are_kept() -> None:
    other = {"featureId": "other", "arn": "arn:other", "onError": "continue"}
    out = _profile({"ocr": {"backend": "textract", "postHook": [other]}})
    hooks = out["config"]["ocr"]["postHook"]
    assert [h["featureId"] for h in hooks] == ["pii-anonymizer", "other"]
    assert hooks[1] == other
    assert any("other post-OCR hook" in w for w in out["warnings"])


@pytest.mark.unit
@pytest.mark.parametrize(
    "methods, present",
    [(["comprehend", "regex"], True), (["comprehend"], False)],
    ids=["regex-selected", "regex-not-selected"],
)
def test_custom_patterns_are_written_only_with_regex(methods, present) -> None:
    patterns = '[{"name": "m", "pattern": "MB-[0-9]{6}"}]'
    config = _profile({}, methods=methods, customPatterns=patterns)["config"]
    keys = {a["key"] for a in config["ocr"]["postHook"][0]["args"]}
    assert ("custom_patterns" in keys) is present


@pytest.mark.unit
def test_value_protection_names_the_tokenizer() -> None:
    config = _profile({})["config"]
    assert config["value_protection"] == {
        "enabled": True,
        "arn": ARN,
        "featureId": "pii-anonymizer",
    }


@pytest.mark.unit
def test_text_only_mode_sends_classification_text_and_warns_for_the_rest() -> None:
    base = {"classification": {"model": "m", "modality": {"text": True}}}
    out = _profile(base, imageMode="text_only")
    assert out["config"]["classification"] == {
        "model": "m",
        "modality": {"text": True, "images": False},
    }
    assert any("{DOCUMENT_IMAGE}" in w for w in out["warnings"])
    assert base["classification"]["modality"] == {"text": True}, "base not mutated"


@pytest.mark.unit
def test_a_pattern_javascript_cannot_compile_warns_instead_of_blocking() -> None:
    text = json.dumps([{"name": "m", "pattern": "(?i)mb-[0-9]{6}"}])
    problems, warnings = _run(
        [("customPatternProblems", [text]), ("customPatternWarnings", [text])]
    )
    assert problems["value"] == []
    assert [w["message"]["id"] for w in warnings["value"]] == [
        "extensions.piiAnonymizer.pattern.noCompile"
    ]
    assert any(
        "does not compile in the browser" in w["english"] for w in warnings["value"]
    )


@pytest.mark.unit
def test_the_cheap_pattern_checks_still_block() -> None:
    text = json.dumps([{"pattern": "(a+)+"}])
    (problems,) = _run([("customPatternProblems", [text])])
    joined = " ".join(p["english"] for p in problems["value"])
    assert "needs a name" in joined and "nests a quantifier" in joined


@pytest.mark.unit
def test_the_tokenizer_sorts_ahead_of_every_other_ocr_hook() -> None:
    others = [
        {"featureId": "audit-export", "arn": "arn:a", "order": 0},
        {"featureId": "early", "arn": "arn:b", "order": -5},
        {"featureId": "unordered", "arn": "arn:c"},
    ]
    hooks = _profile({"ocr": {"backend": "textract", "postHook": others}})["config"]
    hooks = hooks["ocr"]["postHook"]

    def key(h):
        return (h.get("order", 100), h["featureId"])

    assert sorted(hooks, key=key)[0]["featureId"] == "pii-anonymizer"
    assert hooks[0]["order"] == -6


@pytest.mark.unit
def test_the_redaction_hook_is_a_foreign_hook_though_it_shares_the_feature_id() -> None:
    redaction = {
        "featureId": "pii-anonymizer",
        "arn": "arn:aws:lambda:us-east-1:111122223333:function:redact",
    }
    stale = {"featureId": "other", "arn": ARN + ":live"}  # this tokenizer, by alias
    out = _profile({"ocr": {"backend": "textract", "postHook": [redaction, stale]}})
    hooks = out["config"]["ocr"]["postHook"]
    assert [h["arn"] for h in hooks] == [ARN, redaction["arn"]]
    assert any("1 other post-OCR hook" in w for w in out["warnings"])


@pytest.mark.unit
def test_an_aliased_tokenizer_at_preprocessing_is_not_reported_as_replaced() -> None:
    base = {"preprocessing": {"enabled": True, "arn": ARN + ":live", "featureId": "x"}}
    out = _profile(base)
    assert not any("preprocessing hook" in w for w in out["warnings"])


@pytest.mark.unit
@pytest.mark.parametrize("mode", ["text_only", "masked"])
def test_signatures_and_figures_are_detected_in_both_image_modes(mode) -> None:
    config = _profile({"ocr": {"backend": "textract"}}, imageMode=mode)["config"]
    names = {f["name"] for f in config["ocr"]["features"]}
    assert {"LAYOUT", "SIGNATURES"} <= names


# ---------------------------------------------------------------------------
# The profile the wizard writes, read by the tokenizer's own settings parser
# (#2882). A profile the parser refuses fails every document, because each of the
# tokenizer's hooks runs with onError: fail.
# ---------------------------------------------------------------------------

TOKENIZER_DIR = MODULE.parents[2] / "tokenizer"
LLM_MODEL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"


def _parse_settings(args_map: dict):
    """``pii_tokenize.settings.parse_settings``, imported from the tokenizer tree."""
    import importlib
    import sys

    sys.path.insert(0, str(TOKENIZER_DIR))
    try:
        settings = importlib.import_module("pii_tokenize.settings")
    finally:
        sys.path.remove(str(TOKENIZER_DIR))
    return settings.parse_settings(args_map)


def _args_map(config: dict) -> dict:
    # The pipeline-hooks dispatcher hands a hook its args as `argsMap`, the
    # {key: value} flattening of the entry's `args` list
    # (patterns/unified/src/pipeline_hooks_function/index.py).
    (entry,) = [h for h in config["ocr"]["postHook"] if h["arn"] == ARN]
    return {str(a["key"]): a.get("value") for a in entry["args"]}


@pytest.mark.unit
@pytest.mark.parametrize(
    "methods",
    [
        ["comprehend"],
        ["regex"],
        ["llm"],
        ["comprehend", "regex"],
        ["comprehend", "llm"],
        ["comprehend", "regex", "llm"],
    ],
    ids=lambda m: "+".join(m),
)
@pytest.mark.parametrize("image_mode", ["text_only", "masked"])
def test_every_wizard_profile_is_accepted_by_the_tokenizer(methods, image_mode) -> None:
    patterns = '[{"name": "m", "pattern": "MB-[0-9]{6}", "entityType": "MEMBER_ID"}]'
    config = _profile(
        {},
        methods=methods,
        imageMode=image_mode,
        customPatterns=patterns,
        llmModelId=LLM_MODEL,
    )["config"]
    settings = _parse_settings(_args_map(config))
    assert settings.methods == methods
    assert settings.image_mode == image_mode
    assert settings.llm_model_id == (LLM_MODEL if "llm" in methods else "")


@pytest.mark.unit
def test_the_llm_method_writes_the_chosen_model() -> None:
    config = _profile({}, methods=["comprehend", "llm"], llmModelId=LLM_MODEL)["config"]
    assert _args_map(config)["llm_model_id"] == LLM_MODEL


@pytest.mark.unit
def test_no_model_is_written_without_the_llm_method() -> None:
    config = _profile({}, methods=["comprehend"], llmModelId=LLM_MODEL)["config"]
    assert "llm_model_id" not in _args_map(config)


@pytest.mark.unit
@pytest.mark.parametrize("model", [None, "", "  "], ids=["absent", "empty", "blank"])
def test_the_llm_method_without_a_model_is_refused_before_saving(model) -> None:
    options = {"methods": ["llm"], "imageMode": "masked", "customPatterns": ""}
    if model is not None:
        options["llmModelId"] = model
    (out,) = _run([("tokenizeProfile", [{}, ARN, options])])
    assert out.get("id") == "extensions.piiAnonymizer.tokenize.llmNeedsModel", out
    assert out.get("error") == "The LLM detection method needs a model.", out


@pytest.mark.unit
def test_the_wizard_passes_its_model_choice_to_the_tokenize_profile() -> None:
    view = (MODULE.parent / "ConfigPairingView.tsx").read_text(encoding="utf-8")
    assert "llmModelId: model.value" in view
    # The field is labelled with a message of the view whose English is the label it always had.
    assert "label={text.t(messages.llmModelLabel)}" in view
    assert "defaultMessage: 'LLM detection model'" in view
