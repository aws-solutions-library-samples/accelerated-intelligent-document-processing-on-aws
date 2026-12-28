# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The model surfaces agree with each other, and no dead model is reachable.

Which model a deployment can run is decided across SEVEN places that nothing
compared:

1. the ``AllowedValues`` of a CloudFormation model parameter — and its
   ``Default:``, which is a model a customer receives without choosing anything,
   and which four templates set on a parameter carrying no ``AllowedValues`` at
   all;
2. the ``enum`` of every ``model`` / ``model_id`` field in the ConfigSchema that
   drives the configuration UI's picklists;
3. ``config_library/pricing.yaml``, which is how a cost report resolves a rate;
4. ``config_library/model_config_limits.yaml``, which is how auto-sizing learns
   the model's context window;
5. the UI's own hardcoded per-class override dropdown, whose comment already says
   "keep in sync with the model enum in patterns/unified/template.yaml" — a
   written invariant with nothing enforcing it;
6. the resolved model defaults of ``idp_common``'s ``IDPConfig``, which decide
   what most deployments actually run: no shipped preset sets
   ``summarization.model`` or either ``rule_validation`` model, so the default IS
   the live value, and nobody chose it;
7. the shipped configuration presets under ``config_library/``, which
   ``idp-cli deploy --custom-config`` installs verbatim. This surface can point a
   documented feature at a dead model with no enum, no UI entry and no code
   default involved: a preset can name a model on a field with no ConfigSchema
   entry at all, and then a preset is the only way to reach it.

Three failure modes follow, all of which had shipped:

1. **A model selectable but unpriced** — cost reporting resolves nothing and
   silently reports zero for it.
2. **A model selectable but unmatched by any limits pattern** — auto-sizing falls
   back to a conservative window instead of the model's real one.
3. **A dead model still reachable** — Nova Premier (EOL 2026-09-14) was in 17
   enum positions, the UI dropdown, both quota-code maps and the summarization
   default; Claude 3.5 Sonnet 20240620 (also EOL) was the default for both
   rule-validation models and named by five shipped presets. Either fails at
   inference with no useful signal.

Everything here is DERIVED from the files. The expected model set is never
restated: templates are discovered by content over ``git ls-files``, enums are
read out of them, pricing and limits out of their YAML, presets out of
``config_library/``, and defaults from the config models two ways at once —
because neither way alone is enough. Instantiating ``IDPConfig`` and walking the
resolved tree is needed since ``default_factory`` overrides a nested class's own
``default=``, so a regex over ``default=`` polices the overridden value and misses
the effective one. But the instance cannot reach a field behind
``Optional[X] = None``, which is where four model defaults live — including the two
this change found an end-of-life model on. So the declared field defaults of every
BaseModel are collected as well, and the two results unioned.

The one irreducibly hand-maintained fact is which models are dead, and it lives in
**shipped code** (``idp_common.config.retired_models``) rather than here, so that
``validate_config`` and the #708 gate read the same registry instead of keeping
their own copies — which had already produced two lists encoding contradictory
policies. ``LEGACY_EXAMPLES`` below gives the deprecated-but-still-usable models an
expiry date so a hard-coded lifecycle fact cannot rot silently.

Reading only ``git ls-files`` matters: walking the filesystem picks up
``.aws-sam`` build output and other worktrees, producing findings CI cannot
reproduce. ``code_defaults`` asserts the same thing about the ``idp_common`` it
imports, because that package is an editable install: without ``PYTHONPATH``
pointing at this checkout it would read defaults from one tree and file surfaces
from another.

**Two known gaps, latent today.** ``_walk_model_values`` recurses into a list but
does not inspect a plain string *inside* one, so a model id in a list of strings
(rather than as a mapping value) is not collected. ``_walk_enums`` reads parsed
YAML, so an ``enum`` embedded inside a JSON **string** is invisible to it. No
tracked file has either shape, and both are recorded rather than fixed so that a
future change introducing one is a known risk rather than a surprise.
"""

from __future__ import annotations

import datetime
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import first_party_provenance
import pytest

yaml = pytest.importorskip("yaml")

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]

PRICING = "config_library/pricing.yaml"
LIMITS = "config_library/model_config_limits.yaml"
UI_CONSTANTS = "src/ui/src/constants/schemaConstants.ts"
CONFIG_MODELS = "lib/idp_common_pkg/idp_common/config/models.py"
PRESET_GLOB = "config_library/"
KB_EMBED_TEMPLATE = "nested/bedrockkb/template.yaml"

# A Bedrock model or inference-profile id as this repo writes them: an OPTIONAL
# region/geo prefix, then `provider.model`. Anchored, so prose and ARNs are not
# mistaken for ids.
#
# The region prefix must stay optional. A bare `provider.model` id is not exotic —
# it is the ONLY form that works in GovCloud (see the comment block above
# `KnowledgeBaseModelId` in template.yaml), and the tree ships several
# deliberately: `amazon.nova-pro-v1:0` and `amazon.nova-lite-v1:0` as GovCloud
# ids, five `openai.gpt-5.x`, `qwen.qwen3-vl-235b-a22b`,
# `nvidia.nemotron-nano-12b-v2`, `google.gemma-3-27b-it`, and three embedding
# models. Requiring the prefix made 13 of 88 selectable ids invisible to every
# invariant in this file, including the entire GovCloud surface — so a bare
# end-of-life id appended to any enum passed green. A sibling gate
# (`test_pricing_lookup.py`) already handles the bare form.
# The provider segment must START WITH A LETTER and the model segment must CONTAIN
# one. Without both, `provider.model` also matches a bare decimal: `0.7` (a
# `top_p` default) was picked up as a model id the moment the region prefix became
# optional, and `v1.0`-style version strings would be too.
MODEL_ID = re.compile(
    r"^(?:(?:us|eu|apac|ca|global|us-gov)\.)?"  # optional region / geo prefix
    r"[a-z][a-z0-9-]+\."  # provider, e.g. amazon / openai
    r"(?=[a-z0-9.:_-]*[a-z])[a-z0-9][a-z0-9.:_-]*$"  # model, must contain a letter
)

# Values that appear in a `model` enum but are not Bedrock model ids. `LambdaHook`
# selects a customer Lambda instead of a model, so it has no price and no limits.
NON_MODEL_CHOICES = {"LambdaHook"}

# ---------------------------------------------------------------------------
# End-of-life models come from SHIPPED CODE, not from a copy kept here.
#
# `idp_common.config.retired_models` is the single registry. It has to live in
# product code because `validate_config` needs the same answer — `idp-cli
# config-validate` rejects a configuration that pins a dead model — and because
# this repository previously had TWO registries with contradictory policies: the
# #708 gate (`scripts/sdlc/tests/test_retired_models_not_offered.py`) required a
# retired model to be ABSENT from pricing.yaml, since that absence is what made
# validation fail, while this gate requires the pricing row to be RETAINED so a
# historical cost report still resolves its rate. Both goals are legitimate and
# neither can be met by the presence or absence of a pricing row, so validation
# now rejects on retirement itself and the row stays. See that module's docstring.
#
# Whether a model is dead is not knowable from this tree and CI is offline, so the
# registry is hand-maintained — but it is hand-maintained in ONE place, with each
# entry carrying its date and the exact command that establishes it.
# ---------------------------------------------------------------------------
_retired = pytest.importorskip("idp_common.config.retired_models")
EOL_MODELS = _retired.RETIRED_MODELS
_base_model = _retired.base_model_id

# Models this repo offers that AWS has moved to LEGACY: deprecated with a known
# EOL date, but still invocable by existing users, so they correctly stay
# selectable. Removing one on the day AWS announces LEGACY would strand every
# deployed stack whose stored configuration names it, months before the model
# stops answering.
#
# Recorded for two reasons. `docs/configuration.md` uses one as its worked example
# of that state, and an example that silently becomes end-of-life teaches the
# wrong thing. And the EOL date is the one fact about a LEGACY model that nothing
# offline can discover, so it is written down where a test can watch it expire.
#
# `review_by` is normally the EOL date read from `list-foundation-models`'
# `modelLifecycle.endOfLifeTime`. An AWS Health deprecation notice can arrive
# BEFORE the API carries the dates, and then the notice is the source and the
# entry says so. The test below fails once `review_by` is reached, which is the
# prompt to move the model to EOL_MODELS, pull it from the selectable surfaces and
# pick a new example.
#
# A LEGACY model should not be any DEFAULT, which is a separate question this
# registry does not answer: a default is a model nobody chose, and a LEGACY model
# takes no further Service Quota increases.
LEGACY_EXAMPLES = {
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0": {
        "review_by": "2027-04-08",
        "note": (
            "LEGACY from 2026-10-08, extended access 2027-01-08, end of life "
            "2027-04-08 — dates from the AWS Health notice, which is AHEAD of the "
            "API: list-foundation-models still reported status ACTIVE with no "
            "endOfLifeTime in us-west-2 and eu-west-1 on 2026-10-09. Re-read "
            "modelLifecycle once AWS publishes it and correct review_by if it "
            "differs. Stays selectable and stays a mapping target for its own EU "
            "twin while invocable; it is no longer any default"
        ),
    },
    "us.anthropic.claude-opus-4-1-20250805-v1:0": {
        "review_by": "2027-01-08",
        "note": (
            "endOfLifeTime 2027-01-08T08:00:00Z; keeps its keys in template.yaml's "
            "quota maps while it remains invocable, mapped to null because "
            "Service Quotas lists no Opus 4.1 quota (us-west-2 and us-east-1, "
            "2026-11-15)"
        ),
    },
}

# ---------------------------------------------------------------------------
# Limits-coverage exemptions. Each one's PREMISE is asserted by a test below, so
# an exemption cannot quietly rest on a reason that has stopped being true.
# ---------------------------------------------------------------------------
# Premise: an id matching no limits pattern is degraded, not broken —
# `idp_common.bedrock.sizing` falls back to a documented conservative window.
# Every model here is selectable and Active; what is missing is a decided
# context-window number, and overstating one makes auto-sizing shard too little
# and fail at the Bedrock API, which is worse than the conservative fallback.
#
# Llama 4: AWS's own sources disagree — the model cards give 1M (Maverick) and 10M
# (Scout) while the Bedrock launch announcement gives 1M and 3.5M.
#
# Qwen3-VL, Nemotron Nano and Gemma 3 are `agents.chat_companion.model_id`
# choices carried over from earlier releases with no limits entry ever added. They
# were invisible to this gate until the bare-id fix above, which is the reason
# they are listed rather than fixed here: each needs its own looked-up number.
LIMITS_EXEMPT = {
    "us.meta.llama4-maverick-17b-instruct-v1:0",
    "us.meta.llama4-scout-17b-instruct-v1:0",
    "qwen.qwen3-vl-235b-a22b",
    "nvidia.nemotron-nano-12b-v2",
    "google.gemma-3-27b-it",
}

# Embedding models, selectable ONLY as the Bedrock Knowledge Base's embedding
# model (`pEmbedModel` in nested/bedrockkb/template.yaml, and the root parameter
# template.yaml passes to it). They are exempt from
# both the pricing and the limits invariants, and the premise for each is asserted
# below: an embedding model is not a text-generation model, so it has no
# max-output-tokens in the sense the limits file means, and it is not a pipeline
# stage this solution meters, so it has no `bedrock/<id>` pricing row. Asserted
# structurally — if one of these ever appears in a ConfigSchema `model` field, it
# IS a pipeline stage and the exemption fails.
EMBEDDING_MODELS = {
    "amazon.titan-embed-text-v2:0",
    "cohere.embed-english-v3",
    "cohere.embed-multilingual-v3",
}

# Premise (asserted below): not a text-generation model, so it appears in no
# `model` picklist. `us.cohere.embed-v4:0` is the Knowledge Base embedding model
# named as a code default rather than a template enum value.
NON_SELECTABLE_DEFAULTS = {
    "us.cohere.embed-v4:0": "Cohere embeddings model, not a chat model",
}


#: base model id -> listed id, so any regional variant of a dead model matches.
EOL_BASE_MODELS = {_base_model(m): m for m in EOL_MODELS}


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag_to_python(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{tag_suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{tag_suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag_to_python)


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def _tracked_templates() -> list[str]:
    """Templates discovered by CONTENT, matching `make cfn-lint`'s convention, so
    a new template carrying a model enum cannot be added without being covered."""
    found = []
    for rel in _tracked_files():
        if not rel.endswith((".yaml", ".yml")):
            continue
        try:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "AWSTemplateFormatVersion" in text:
            found.append(rel)
    return found


def _walk_enums(node: Any, path: str, acc: dict[str, set[str]]) -> None:
    """Collect every model-shaped string a template OFFERS.

    Two shapes, not one:

    * an ``enum`` / ``AllowedValues`` list — a constrained choice;
    * a ``Default:`` on a CloudFormation ``Parameter`` — which a customer
      **receives without choosing anything**. A parameter with no
      ``AllowedValues`` is completely unconstrained, so a dead model there is
      exactly the class this file's docstring calls "worse than a picklist entry",
      and tracked templates ship a model id in that shape (``BedrockModelId``,
      ``TargetModelId``).
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("enum", "AllowedValues") and isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and MODEL_ID.match(item):
                        acc.setdefault(item, set()).add(f"{path}.{key}")
            # A `Default:` is only a model offering when it sits on a Parameter;
            # `Default` appears elsewhere in a ConfigSchema as a field default,
            # which the code-defaults surface covers instead.
            if (
                key == "Default"
                and isinstance(value, str)
                and MODEL_ID.match(value)
                and ".Parameters." in f"{path}.{key}"
            ):
                acc.setdefault(value, set()).add(f"{path}.{key}")
            _walk_enums(value, f"{path}.{key}", acc)
    elif isinstance(node, list):
        for item in node:
            _walk_enums(item, path, acc)


@pytest.fixture(scope="module")
def selectable() -> dict[str, set[str]]:
    """model id -> the enum paths that offer it, over every tracked template."""
    acc: dict[str, set[str]] = {}
    for rel in _tracked_templates():
        doc = yaml.load(
            (REPO_ROOT / rel).read_text(encoding="utf-8"), Loader=_CfnLoader
        )
        _walk_enums(doc, rel, acc)
    return acc


@pytest.fixture(scope="module")
def priced() -> set[str]:
    doc = yaml.safe_load((REPO_ROOT / PRICING).read_text(encoding="utf-8"))
    return {
        entry["name"][len("bedrock/") :]
        for entry in doc["pricing"]
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and entry["name"].startswith("bedrock/")
    }


@pytest.fixture(scope="module")
def limit_patterns() -> list[str]:
    doc = yaml.safe_load((REPO_ROOT / LIMITS).read_text(encoding="utf-8"))
    return [entry["pattern"] for entry in doc["model_limits"]]


@pytest.fixture(scope="module")
def ui_dropdown() -> set[str]:
    text = (REPO_ROOT / UI_CONSTANTS).read_text(encoding="utf-8")
    values = set(re.findall(r"value:\s*'([^']*)'", text)) | set(
        re.findall(r'value:\s*"([^"]*)"', text)
    )
    return {v for v in values if MODEL_ID.match(v)}


def _walk_model_values(node: Any, path: str, acc: dict[str, set[str]]) -> None:
    """Collect every model-shaped string value under a `model`-ish key."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str) and MODEL_ID.match(value):
                acc.setdefault(value, set()).add(f"{path}.{key}")
            else:
                _walk_model_values(value, f"{path}.{key}", acc)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _walk_model_values(item, f"{path}[{i}]", acc)


def _declared_field_defaults(models_module: Any, acc: dict[str, set[str]]) -> None:
    """Every model-shaped field default declared by any BaseModel in models.py.

    The second of two passes, and it exists because the first one alone was a
    coverage REGRESSION. Walking the instantiated ``IDPConfig()`` sees only fields
    present in the resolved instance, and ``RuleValidationConfig`` declares four
    sub-configs as ``Optional[X] = None`` — so
    ``IDPConfig().rule_validation.fact_extraction`` is ``None`` and the walk never
    descends. The four fields it could not reach were
    ``FactExtractionConfig.model``, ``RuleValidationOrchestratorConfig.model``,
    ``Z3RuleTranslatorConfig.model`` and ``Z3ValueExtractionConfig.model`` — the
    first two being exactly where this change found its second end-of-life model.
    The default is live, not theoretical::

        IDPConfig(rule_validation={"enabled": True, "fact_extraction": {}}) \\
            .rule_validation.fact_extraction.model

    The regex this replaced did catch those, because ``re.findall`` scans module
    text irrespective of reachability. So the rewrite gained ``default_factory``
    coverage and lost reachability-independent coverage, with the new blind spot
    in a different place from the old one. Both passes are kept and unioned:
    reachability-independent from the class declarations, factory-aware from the
    instance.
    """
    import inspect as _inspect

    import pydantic

    for name, obj in vars(models_module).items():
        if not (
            _inspect.isclass(obj)
            and issubclass(obj, pydantic.BaseModel)
            and obj is not pydantic.BaseModel
        ):
            continue
        # Only classes DEFINED here, not ones imported into the namespace.
        if getattr(obj, "__module__", None) != models_module.__name__:
            continue
        for field_name, field in obj.model_fields.items():
            # A pydantic v2 default_factory may take a validated-data argument, so
            # calling it zero-arg can raise. A factory we cannot evaluate simply
            # yields nothing here — the instantiated-tree pass covers the reachable
            # ones, and this pass exists for the declared `default=` values behind
            # Optional sub-configs.
            produced = None
            if field.default_factory is not None:
                try:
                    produced = field.default_factory()  # pyright: ignore[reportCallIssue]
                except TypeError:
                    produced = None
            for value in (field.default, produced):
                if isinstance(value, str) and MODEL_ID.match(value):
                    acc.setdefault(value, set()).add(f"{name}.{field_name}")
                elif isinstance(value, pydantic.BaseModel):
                    # A factory returning a sub-model, e.g.
                    # `default_factory=lambda: SummarizationConfig(model=…)`.
                    _walk_model_values(
                        value.model_dump(mode="python"), f"{name}.{field_name}", acc
                    )


@pytest.fixture(scope="module")
def code_defaults() -> dict[str, set[str]]:
    """Every model id a default resolves to, from BOTH directions.

    1. The **instantiated** ``IDPConfig()`` tree, which is what a stack actually
       reads. A regex over ``default="…"`` misses
       ``default_factory=lambda: X(model="…")``, and for ``IDPConfig`` the factory
       GOVERNS, overriding the nested class's own ``default=``. Reverting only the
       factory to an end-of-life model left a regex-based check green while
       ``IDPConfig().summarization.model`` returned it.
    2. Every **declared** field default on every BaseModel in the module, which
       does not depend on a field being reachable from a default instance. See
       ``_declared_field_defaults`` — four model fields live behind
       ``Optional[X] = None`` and are invisible to (1).

    Neither pass alone is sufficient and their blind spots are in different places,
    so both run and the results are unioned.
    """
    models = pytest.importorskip("idp_common.config.models")
    # Provenance guard: idp_common is an editable install, so without PYTHONPATH
    # pointing at this checkout the defaults could be read from a DIFFERENT tree than
    # the file surfaces above — green for a fix that is not in the code under test.
    #
    # This was the tree's first copy of the check and is now routed through the shared
    # helper, which answers the question more precisely: the hand-rolled version asked
    # whether the module was UNDER `REPO_ROOT`, which accepts a git worktree nested at
    # `.claude/worktrees/` even though that is a different revision.
    first_party_provenance.assert_resolves_in("idp_common.config.models", __file__)

    acc: dict[str, set[str]] = {}
    _walk_model_values(models.IDPConfig().model_dump(mode="python"), "IDPConfig()", acc)
    _declared_field_defaults(models, acc)
    return {k: v for k, v in acc.items() if k not in NON_MODEL_CHOICES}


@pytest.fixture(scope="module")
def preset_models() -> dict[str, set[str]]:
    """Model ids named by the shipped configuration presets under config_library/.

    A seventh surface, and one a customer reaches directly:
    ``idp-cli deploy --custom-config config_library/unified/<preset>/config.yaml``
    installs exactly this configuration. A preset can therefore point a documented
    feature at a dead model with no enum, no UI list and no code default involved.
    A preset can name a model on a field that has no ConfigSchema entry at all, which
    makes it reachable ONLY through this walk — five `ocr-benchmark` presets did
    exactly that, on a block that no longer exists.
    """
    acc: dict[str, set[str]] = {}
    for rel in _tracked_files():
        if not rel.startswith(PRESET_GLOB) or not rel.endswith((".yaml", ".yml")):
            continue
        # pricing.yaml and model_config_limits.yaml are the lookup tables, not
        # presets; they legitimately name retired models and are checked elsewhere.
        if Path(rel).name in ("pricing.yaml", "model_config_limits.yaml"):
            continue
        try:
            doc = yaml.safe_load((REPO_ROOT / rel).read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        _walk_model_values(doc, rel, acc)
    return {k: v for k, v in acc.items() if k not in NON_MODEL_CHOICES}


# ---------------------------------------------------------------------------
# The fixtures must actually find things, or every assertion below is vacuous.
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_discovery_is_not_vacuous(
    selectable, priced, limit_patterns, ui_dropdown, code_defaults, preset_models
):
    assert len(_tracked_templates()) >= 25, "template discovery collapsed"
    assert len(selectable) >= 80, f"only {len(selectable)} selectable models found"
    assert len(priced) >= 50, f"only {len(priced)} priced models found"
    assert len(limit_patterns) >= 10
    assert len(ui_dropdown) >= 20
    assert len(code_defaults) >= 5
    assert len(preset_models) >= 5, f"only {len(preset_models)} preset models found"


@pytest.mark.unit
def test_bare_provider_ids_are_recognised():
    """The prefix-optional shape of MODEL_ID, pinned by example.

    Requiring a region prefix silently excluded 13 of 88 selectable ids — the whole
    GovCloud surface among them — so every invariant in this file skipped them and a
    bare end-of-life id appended to any enum passed green.
    """
    for bare in (
        "amazon.nova-pro-v1:0",
        "amazon.nova-lite-v1:0",
        "openai.gpt-5.6-sol",
        "qwen.qwen3-vl-235b-a22b",
        "nvidia.nemotron-nano-12b-v2",
        "google.gemma-3-27b-it",
        "amazon.titan-embed-text-v2:0",
        "anthropic.claude-3-5-sonnet-20240620-v1:0",
    ):
        assert MODEL_ID.match(bare), f"{bare} is a real id this gate must see"
    for prefixed in ("us.amazon.nova-pro-v1:0", "us-gov.anthropic.claude-sonnet-4-6"):
        assert MODEL_ID.match(prefixed), prefixed
    # Still anchored: prose, ARNs and bare words are not ids. `0.7` and `v1.0` are
    # the two shapes the prefix-optional widening actually created — a `top_p`
    # default and a version string, both of which matched until the provider was
    # required to start with a letter and the model segment to contain one.
    for not_an_id in (
        "LambdaHook",
        "arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-pro-v1:0",
        "a model id",
        "enabled",
        "us-east-1",
        "0.7",
        "1.0",
        "0.95",
        "2.5",
        "v1.0",
    ):
        assert not MODEL_ID.match(not_an_id), f"{not_an_id} must not match"


@pytest.mark.unit
def test_template_discovery_reads_only_tracked_files():
    """Untracked build output and sibling worktrees produce findings CI cannot
    reproduce, which is why discovery goes through `git ls-files`."""
    for rel in _tracked_templates():
        assert not rel.startswith(".aws-sam"), rel
        assert ".aws-sam/" not in rel, rel
        rc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", rel],
            cwd=REPO_ROOT,
            capture_output=True,
        ).returncode
        assert rc == 0, f"{rel} is not tracked by git"


# ---------------------------------------------------------------------------
# 1. Selectable implies priced
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_every_selectable_model_has_a_price(selectable, priced):
    missing = {
        m: sorted(paths)[:2]
        for m, paths in selectable.items()
        if m not in priced and m not in EMBEDDING_MODELS
    }
    assert not missing, (
        "these models can be selected but have no bedrock/<id> entry in "
        f"{PRICING}, so every cost report that includes them under-reports "
        f"silently: {json.dumps(missing, indent=2, sort_keys=True)}"
    )


# ---------------------------------------------------------------------------
# 2. Selectable implies a limits pattern (with premise-checked exemptions)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_every_selectable_model_matches_a_limits_pattern(selectable, limit_patterns):
    unmatched = sorted(
        m
        for m in selectable
        if m not in LIMITS_EXEMPT
        and m not in EMBEDDING_MODELS
        and not any(re.search(p, m, re.IGNORECASE) for p in limit_patterns)
    )
    assert not unmatched, (
        f"these models are selectable but match no pattern in {LIMITS}, so "
        "auto-sizing uses a fallback window rather than the model's real one. "
        "Add a pattern with the number from the model card, or add to "
        f"LIMITS_EXEMPT with a premise this file asserts: {unmatched}"
    )


@pytest.mark.unit
def test_limits_exemptions_are_still_selectable_and_still_unmatched(
    selectable, limit_patterns
):
    """The exemption's own premise, part one: the entry is real and still needed.

    A stale exemption is worse than none — it names a model the check would now
    pass anyway, so a reader trusts a carve-out that is doing nothing.
    """
    for model in sorted(LIMITS_EXEMPT):
        assert model in selectable, (
            f"{model} is exempted from limits coverage but is no longer "
            "selectable — remove it from LIMITS_EXEMPT"
        )
        assert not any(re.search(p, model, re.IGNORECASE) for p in limit_patterns), (
            f"{model} now matches a limits pattern, so the exemption is stale — "
            "remove it from LIMITS_EXEMPT"
        )


@pytest.mark.unit
def test_unmatched_model_is_degraded_not_broken():
    """The exemption's own premise, part two: the consequence really is a
    documented conservative fallback, not a crash.

    This is the whole reason the Llama 4 entries are tolerable, and it is NOT
    obvious: the resolver itself, ``get_model_max_output_tokens``, *raises*
    ``ValueError`` for an unmatched model. The premise rests entirely on every
    caller catching that — so this asserts the behaviour for the exempt ids
    directly, rather than inspecting one fallback constant and assuming the rest.
    """
    sizing = pytest.importorskip("idp_common.bedrock.sizing")
    model_utils = pytest.importorskip("idp_common.bedrock.model_utils")

    for model in sorted(LIMITS_EXEMPT):
        # The mechanism: the resolver really does reject these.
        with pytest.raises(ValueError):
            model_utils.get_model_max_output_tokens(model)
        # The consequence: sizing still yields a usable positive window, and
        # honestly reports that it did not resolve it.
        max_in, max_out, resolved = sizing._resolve_limits(model)
        assert max_in > 0 and max_out > 0, (
            f"sizing yields a non-positive window for exempt model {model}, so "
            "the LIMITS_EXEMPT premise ('degraded, not broken') is false"
        )
        assert resolved is False, (
            f"sizing reports {model} as resolved, which contradicts it matching "
            "no limits pattern — one of the two is wrong"
        )


@pytest.mark.unit
def test_every_limits_resolver_caller_handles_the_unknown_model_raise():
    """The exemption's own premise, part three: no caller is left unguarded.

    ``get_model_max_output_tokens`` raises for an unmatched model, so a call site
    that does not catch turns "no limits entry" into a hard failure and makes
    LIMITS_EXEMPT unsound. Call sites are discovered from the tracked sources
    rather than listed, so a new one is covered as soon as it is written.
    """
    unguarded = []
    for rel in _tracked_files():
        if not rel.endswith(".py") or "/tests/" in rel or rel.startswith("scripts/"):
            continue
        text = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="ignore")
        if "get_model_max_output_tokens(" not in text:
            continue
        lines = text.splitlines()
        for i, line in enumerate(lines):
            stripped = line.strip()
            if "get_model_max_output_tokens(" not in line or "def " in line:
                continue
            # Not real call sites: the import, docstring doctest examples and
            # comments. `>>>` lines in particular are documentation of the happy
            # path and are never executed.
            if "import" in line or stripped.startswith((">>>", "...", "#")):
                continue
            # Guarded == a `try:` within the 6 lines above AND an `except` within
            # the 12 below. Deliberately a plain text window, not an indentation
            # analysis: it is a cheap tripwire for "somebody added a bare call",
            # and it can both miss an unguarded call whose try/except is further
            # away and pass one whose `try:` guards something else. A real
            # implementation would walk the AST; the value here is catching the
            # common shape, so the looseness is accepted rather than hidden.
            window_before = "\n".join(lines[max(0, i - 6) : i])
            window_after = "\n".join(lines[i : i + 12])
            if "try:" in window_before and "except" in window_after:
                continue
            unguarded.append(f"{rel}:{i + 1}: {line.strip()}")
    assert not unguarded, (
        "these call sites invoke get_model_max_output_tokens without catching "
        "the ValueError it raises for a model absent from "
        f"{LIMITS}, so an unmatched model would hard-fail rather than degrade "
        f"(which is what LIMITS_EXEMPT assumes): {unguarded}"
    )


# ---------------------------------------------------------------------------
# 3. No end-of-life model is reachable
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_no_eol_model_is_selectable(selectable):
    offenders = {
        model: {
            **EOL_MODELS[EOL_BASE_MODELS[_base_model(model)]],
            "paths": sorted(paths)[:3],
        }
        for model, paths in selectable.items()
        if _base_model(model) in EOL_BASE_MODELS
    }
    assert not offenders, (
        "these models are end-of-life and completely inaccessible in every "
        "region, but can still be chosen — a customer who picks one gets a "
        "deployment that fails at inference with no useful signal: "
        f"{json.dumps(offenders, indent=2, sort_keys=True)}"
    )


@pytest.mark.unit
def test_no_eol_model_in_the_ui_dropdown(ui_dropdown):
    offenders = sorted(m for m in ui_dropdown if _base_model(m) in EOL_BASE_MODELS)
    assert not offenders, (
        f"{UI_CONSTANTS} still offers end-of-life model(s) {offenders}. The UI "
        "list is hardcoded, so removing a model from the template enum does not "
        "remove it here."
    )


@pytest.mark.unit
def test_no_eol_model_is_a_code_default(code_defaults):
    offenders = {
        m: sorted(code_defaults[m])
        for m in sorted(code_defaults)
        if _base_model(m) in EOL_BASE_MODELS
    }
    assert not offenders, (
        f"{CONFIG_MODELS} resolves a default model field to end-of-life model(s) "
        f"{json.dumps(offenders, indent=2, sort_keys=True)}. A default is worse "
        "than a picklist entry: a stored config that omits the field gets it "
        "without anyone choosing it. An `IDPConfig().…` path names the field a "
        "default instance already resolves; a `Class.field` path names a declared "
        "default behind an Optional sub-config, which a config supplying that "
        "sub-config resolves."
    )


@pytest.mark.unit
def test_eol_models_keep_their_pricing_entry(priced):
    """Removal from the selectable set must NOT remove the price.

    Pricing lookup is retrospective: a cost report over documents processed while
    the model was selectable resolves its rate by model id, so deleting the entry
    would silently re-price historical runs at zero. This is the one surface where
    an EOL model must stay.
    """
    missing = sorted(
        m for m, facts in EOL_MODELS.items() if facts["was_offered"] and m not in priced
    )
    assert not missing, (
        f"end-of-life model(s) {missing} have no entry in {PRICING}, so cost "
        "reports covering documents processed while they were selectable now "
        "resolve no rate and under-report. Keep the entry; only the selectable "
        "surfaces get cleaned."
    )


# ---------------------------------------------------------------------------
# 4. The UI dropdown does not outrun the templates
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_ui_dropdown_is_a_subset_of_the_template_enums(ui_dropdown, selectable):
    """`schemaConstants.ts` says "keep in sync with the model enum in
    patterns/unified/template.yaml". The dropdown is deliberately a curated
    SUBSET (it omits the EU/global/`:priority` variants), so equality is not the
    invariant — but a value it offers that no enum accepts is, and that is exactly
    what a removal leaves behind.
    """
    extra = sorted(set(ui_dropdown) - set(selectable))
    assert not extra, (
        f"{UI_CONSTANTS} offers model(s) no template enum accepts: {extra}. "
        "Either add them to the enums or drop them from the dropdown."
    )


# ---------------------------------------------------------------------------
# 5. Code defaults are live and, where they are picklist models, selectable
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_every_code_default_is_selectable_or_premise_checked(code_defaults, selectable):
    unexplained = sorted(
        m
        for m in code_defaults
        if m not in selectable and m not in NON_SELECTABLE_DEFAULTS
    )
    assert not unexplained, (
        f"{CONFIG_MODELS} defaults a model field to {unexplained}, which no "
        "template enum offers. The UI cannot represent the value, and a config "
        "omitting the field runs a model nobody could have chosen. Point the "
        "default at a selectable model, or record why it is not selectable in "
        "NON_SELECTABLE_DEFAULTS."
    )


@pytest.mark.unit
def test_non_selectable_default_exemptions_are_still_needed(code_defaults, selectable):
    """The exemption's own premise: still a default, and still not selectable."""
    for model, why in NON_SELECTABLE_DEFAULTS.items():
        assert model in code_defaults, (
            f"{model} is recorded in NON_SELECTABLE_DEFAULTS ({why}) but is no "
            f"longer a default in {CONFIG_MODELS} — remove the entry"
        )
        assert model not in selectable, (
            f"{model} is now selectable, so the NON_SELECTABLE_DEFAULTS entry is "
            "stale — remove it"
        )


# ---------------------------------------------------------------------------
# 6. A removed model leaves nothing behind in the quota-code maps
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_quota_code_maps_hold_no_eol_model():
    """The parent template's BEDROCK_MODEL_*_QUOTA_CODES are JSON blobs keyed by
    model id, used to look up a model's TPM/RPM Service Quotas code when
    calculating capacity.

    This checks only for END-OF-LIFE keys, not for merely non-selectable ones.
    Like ``pricing.yaml``, these maps are legitimately a SUPERSET of the currently
    selectable set: they are consulted for whatever model a *deployed stack's*
    stored configuration names, which includes models that were selectable in an
    earlier release and are now LEGACY — still invocable by existing users, so
    still needing a quota lookup. ``us.anthropic.claude-opus-4-1-20250805-v1:0``
    is exactly that case and is correct to keep. An EOL model is different: it
    cannot be invoked in any region, so no capacity calculation for it can ever
    run, and a key for it reads as support for a model that is gone.
    """
    text = (REPO_ROOT / "template.yaml").read_text(encoding="utf-8")
    found_any = False
    for name, blob in re.findall(
        r"(BEDROCK_MODEL_(?:RPM_)?QUOTA_CODES):\s*'(\{.*?\})'\s*$",
        text,
        re.MULTILINE,
    ):
        found_any = True
        keys = {k for k in json.loads(blob) if MODEL_ID.match(k)}
        dead = sorted(k for k in keys if _base_model(k) in EOL_BASE_MODELS)
        assert not dead, f"{name} has quota codes for end-of-life model(s): {dead}"
    assert found_any, "no BEDROCK_MODEL_*_QUOTA_CODES map found in template.yaml"


# ---------------------------------------------------------------------------
# 7. Shipped configuration presets — a surface a customer installs directly
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_no_eol_model_in_a_shipped_preset(preset_models):
    """`idp-cli deploy --custom-config <preset>` installs these verbatim.

    This surface has no enum and no UI list behind it, so nothing else in this file
    would ever have looked at it. The case that motivated it was five `ocr-benchmark`
    presets naming an end-of-life model on a field with no ConfigSchema entry, which
    made it reachable only through a preset.
    """
    offenders = {
        m: sorted(preset_models[m])
        for m in sorted(preset_models)
        if _base_model(m) in EOL_BASE_MODELS
    }
    assert not offenders, (
        "these shipped presets name an end-of-life model, so deploying with "
        "--custom-config installs a configuration whose stage fails on every "
        f"call: {json.dumps(offenders, indent=2, sort_keys=True)}"
    )


@pytest.mark.unit
def test_preset_discovery_reaches_the_nested_config_files():
    """Not vacuous: the preset walk must reach a model key **nested inside another
    block**, not merely the top-level ones, or it proves nothing about depth.

    `evaluation.llm_method.model` is the deepest model key in this ~900-line preset,
    and it is the anchor for that reason. A walk that stopped one level in would
    still find `classification.model`, `extraction.model` and `summarization.model`
    and look like it worked.
    """
    rel = "config_library/unified/ocr-benchmark/config.yaml"
    assert (REPO_ROOT / rel).is_file(), f"{rel} moved; update this test"
    doc = yaml.safe_load((REPO_ROOT / rel).read_text(encoding="utf-8"))
    acc: dict[str, set[str]] = {}
    _walk_model_values(doc, rel, acc)
    paths = {p for ps in acc.values() for p in ps}
    assert any(p.endswith("evaluation.llm_method.model") for p in paths), (
        "the preset walk no longer reaches evaluation.llm_method.model, the "
        "deepest model key in this preset; a shallower walk would still find the "
        "top-level ones and appear to work"
    )


# ---------------------------------------------------------------------------
# 8. Embedding-model exemptions, premise asserted structurally
# ---------------------------------------------------------------------------


def _cfn_refs(node: object) -> set[str]:
    """Names read through ``Ref`` or ``Fn::Sub`` anywhere under ``node``."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("Ref", "Fn::Ref") and isinstance(value, str):
                found.add(value)
            elif key == "Fn::Sub":
                text = value[0] if isinstance(value, list) and value else value
                if isinstance(text, str):
                    found.update(re.findall(r"\$\{([A-Za-z0-9:]+)[.}]", text))
            found |= _cfn_refs(value)
    elif isinstance(node, list):
        for item in node:
            found |= _cfn_refs(item)
    return found


def _kb_embed_model_offerings() -> tuple[str, ...]:
    """Enum-path prefixes that offer the Knowledge Base embedding model, derived.

    The nested template's ``pEmbedModel``, plus a root parameter ``template.yaml``
    passes to it -- read from the nested-stack resource whose ``TemplateURL`` is the
    knowledge-base stack -- and only if that resource's ``pEmbedModel`` is the
    parameter's ONLY reader in ``template.yaml``. A root parameter that offers embedding models and also
    feeds anything else is no longer just the knowledge base's setting, so it stays
    reported.
    """
    prefixes = [f"{KB_EMBED_TEMPLATE}.Parameters.pEmbedModel."]
    parent = yaml.load(
        (REPO_ROOT / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnLoader
    )
    resources = parent.get("Resources") or {}
    kb_dir = "./" + KB_EMBED_TEMPLATE.rsplit("/", 1)[0] + "/"
    for logical_id, resource in resources.items():
        properties = resource.get("Properties") or {}
        url = properties.get("TemplateURL")
        if not (isinstance(url, str) and url.startswith(kb_dir)):
            continue
        passed = (properties.get("Parameters") or {}).get("pEmbedModel")
        if not (isinstance(passed, dict) and isinstance(passed.get("Fn::Ref"), str)):
            continue
        name = passed["Fn::Ref"]
        others = {k: v for k, v in resources.items() if k != logical_id}
        others[logical_id] = {
            **resource,
            "Properties": {
                **properties,
                "Parameters": {
                    key: value
                    for key, value in (properties.get("Parameters") or {}).items()
                    if key != "pEmbedModel"
                },
            },
        }
        elsewhere = _cfn_refs(
            {
                key: value
                for key, value in parent.items()
                if key not in ("Resources", "Metadata", "Parameters")
            }
        ) | _cfn_refs(others)
        if name not in elsewhere:
            prefixes.append(f"template.yaml.Parameters.{name}.")
    return tuple(prefixes)


@pytest.mark.unit
def test_embedding_models_are_only_selectable_as_the_kb_embed_model(selectable):
    """The premise behind exempting them from pricing AND limits.

    They are infrastructure parameters of the Bedrock Knowledge Base, not pipeline
    stages this solution meters or size-plans. If one ever appears in a ConfigSchema
    `model` / `model_id` field it IS a pipeline stage, and both exemptions become
    unsound — so this asserts the structural fact rather than restating the reason.
    """
    for model in sorted(EMBEDDING_MODELS):
        assert model in selectable, (
            f"{model} is exempted as a KB embedding model but is no longer "
            "selectable anywhere — remove it from EMBEDDING_MODELS"
        )
        paths = sorted(selectable[model])
        offending = [p for p in paths if not p.startswith(_kb_embed_model_offerings())]
        assert not offending, (
            f"{model} is exempted from the pricing and limits invariants on the "
            "premise that it is only the Knowledge Base's embedding model, but it "
            f"is now offered at {offending}. If that is a pipeline stage it needs "
            "real pricing and limits entries and must come off EMBEDDING_MODELS."
        )


# ---------------------------------------------------------------------------
# 9. The lifecycle facts this file hard-codes carry an expiry
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_legacy_examples_have_not_reached_their_eol_date():
    """A LEGACY model that this repo cites as "deprecated but still usable" stops
    being that on its EOL date, and nothing in an offline CI can notice.

    So the date AWS published is recorded and asserted to be in the future. When
    this fails it is not a code defect: it is the prompt to re-verify the model
    against the live API, move it into EOL_MODELS, pull it from every selectable
    surface, and pick a new example for docs/configuration.md.
    """
    today = datetime.date.today()
    expired = {
        model: facts
        for model, facts in LEGACY_EXAMPLES.items()
        if datetime.date.fromisoformat(facts["review_by"]) <= today
    }
    assert not expired, (
        "these models were recorded as LEGACY (deprecated but still invocable) and "
        "have now reached the end-of-life date AWS published for them, so the "
        "premise has expired. Re-verify with `aws bedrock get-foundation-model`, "
        "then move each to EOL_MODELS and remove it from the selectable surfaces: "
        f"{json.dumps(expired, indent=2, sort_keys=True)}"
    )


@pytest.mark.unit
def test_no_model_is_both_legacy_and_end_of_life():
    """The two registers are states of the same lifecycle, so they are disjoint.

    Retiring a model is a two-part edit — delete the ``LEGACY_EXAMPLES`` entry,
    add the ``RETIRED_MODELS`` one — and doing only the second half leaves the
    model recorded as "deprecated but still invocable" *and* as dead. Nothing else
    here notices: the expiry test above only reads ``review_by``, which a
    half-finished edit can leave in the future, and every EOL assertion would
    already be satisfied by the new registry entry. Compared on the base model id,
    because a ``us.``-prefixed legacy entry and an ``eu.``-prefixed retirement
    describe one foundation model.
    """
    both = sorted(
        model for model in LEGACY_EXAMPLES if _base_model(model) in EOL_BASE_MODELS
    )
    assert not both, (
        "these models are listed as LEGACY (deprecated but still invocable) while "
        "also being in the retired-model registry, which cannot both be true. The "
        "LEGACY_EXAMPLES entry is the one to delete when a model reaches its "
        f"end-of-life date: {both}"
    )


@pytest.mark.unit
def test_no_eol_model_is_in_the_cachepoint_allowlist():
    """A stale allowlist entry advertises prompt caching for a model that is gone.

    ``scripts/sdlc/tests/test_retired_models_not_offered.py`` checks this too, but
    by exact string against the one spelling the registry lists, so the ``eu.``
    entry of a model registered under its ``us.`` id was invisible to it — and
    both spellings are listed here for every Anthropic model. End of life is a
    property of the foundation model, so this compares base ids.
    """
    client = pytest.importorskip("idp_common.bedrock.client")
    allowlist = client.CACHEPOINT_SUPPORTED_MODELS
    assert allowlist, "the cachePoint allowlist is empty; this check is vacuous"
    offenders = sorted(m for m in allowlist if _base_model(m) in EOL_BASE_MODELS)
    assert not offenders, (
        "the Converse cachePoint allowlist still names end-of-life model(s) "
        f"{offenders}. Every call built for one fails at Bedrock regardless, so "
        "the entry only advertises a discount for a model that cannot be invoked."
    )


@pytest.mark.unit
def test_eol_entries_are_well_formed():
    """Each EOL fact carries a parseable date and a reproducible command, because
    a hand-maintained list whose provenance rots is the thing this file exists to
    prevent elsewhere."""
    assert EOL_MODELS, "EOL_MODELS is empty; every EOL assertion is vacuous"
    today = datetime.date.today()
    for model, facts in EOL_MODELS.items():
        assert MODEL_ID.match(model), f"{model} is not a model-id shape"
        recorded = datetime.date.fromisoformat(facts["eol"])
        assert recorded <= today, (
            f"{model} is listed as end-of-life on {facts['eol']}, which is in the "
            "future — a model is not EOL until its date passes, and until then it "
            "belongs in LEGACY_EXAMPLES instead"
        )
        assert isinstance(facts["was_offered"], bool), (
            f"{model} must record whether this repo ever OFFERED it: only a model "
            "that was once selectable needs its pricing entry retained"
        )
        assert facts["verify"].startswith("aws bedrock get-foundation-model"), (
            f"{model}'s evidence must be a command a reader can re-run: "
            f"{facts['verify']!r}"
        )


@pytest.mark.unit
def test_eol_matching_is_prefix_insensitive():
    """Every region/geo variant of an end-of-life model is itself end-of-life.

    Pins `_base_model`: EOL is a property of the foundation model, so `us.`, `eu.`,
    `global.` and the bare GovCloud form must all resolve to the same fact. Keying
    the EOL checks on the exact string meant only the one spelling listed in
    EOL_MODELS was caught.
    """
    assert _base_model("us.amazon.nova-premier-v1:0") == "amazon.nova-premier-v1:0"
    assert _base_model("amazon.nova-premier-v1:0") == "amazon.nova-premier-v1:0"
    assert _base_model("global.amazon.nova-premier-v1:0") == "amazon.nova-premier-v1:0"
    assert _base_model("us-gov.anthropic.claude-sonnet-4-6") == (
        "anthropic.claude-sonnet-4-6"
    )
    # A provider whose name happens to start like a region prefix is not stripped.
    assert _base_model("amazon.nova-pro-v1:0") == "amazon.nova-pro-v1:0"
    for variant in (
        "us.amazon.nova-premier-v1:0",
        "amazon.nova-premier-v1:0",
        "eu.amazon.nova-premier-v1:0",
        "global.amazon.nova-premier-v1:0",
    ):
        assert _base_model(variant) in EOL_BASE_MODELS, variant


@pytest.mark.unit
def test_every_model_bearing_config_class_is_covered(code_defaults):
    """Coverage of the defaults walk, asserted rather than assumed.

    Fifteen classes in ``models.py`` declare a model-shaped field default. The
    instantiated-tree pass alone reaches eleven: ``RuleValidationConfig`` declares
    four sub-configs as ``Optional[X] = None``, so a default instance has ``None``
    there and the walk cannot descend. Those four —
    ``FactExtractionConfig.model``, ``RuleValidationOrchestratorConfig.model``,
    ``Z3RuleTranslatorConfig.model`` and ``Z3ValueExtractionConfig.model`` — are
    where this change found its second end-of-life model, so a check that cannot
    see them is no check at all.

    This asserts the union covers every one, by comparing against the classes
    discovered from the module rather than against a list written here.
    """
    import inspect as _inspect

    import pydantic

    models = pytest.importorskip("idp_common.config.models")

    expected: set[str] = set()
    for name, obj in vars(models).items():
        if not (
            _inspect.isclass(obj)
            and issubclass(obj, pydantic.BaseModel)
            and obj is not pydantic.BaseModel
            and getattr(obj, "__module__", None) == models.__name__
        ):
            continue
        for field_name, field in obj.model_fields.items():
            if isinstance(field.default, str) and MODEL_ID.match(field.default):
                expected.add(f"{name}.{field_name}")

    assert len(expected) >= 15, (
        f"only {len(expected)} model-bearing field defaults discovered; the class "
        "walk has stopped finding them and this test is vacuous"
    )

    covered = {p for paths in code_defaults.values() for p in paths}
    missing = sorted(expected - covered)
    assert not missing, (
        "these declared model defaults are not covered by the defaults walk, so an "
        f"end-of-life model placed on one would be invisible: {missing}"
    )

    # The specific four the instantiated pass cannot reach, named so a future
    # simplification back to one pass fails loudly instead of quietly regressing.
    for behind_optional in (
        "FactExtractionConfig.model",
        "RuleValidationOrchestratorConfig.model",
        "Z3RuleTranslatorConfig.model",
        "Z3ValueExtractionConfig.model",
    ):
        assert behind_optional in covered, (
            f"{behind_optional} sits behind an Optional[...] = None sub-config, so "
            "the instantiated-tree pass cannot see it. The declared-defaults pass "
            "is what covers it — do not drop one of the two passes."
        )


@pytest.mark.unit
def test_the_optional_subconfigs_really_are_unreachable_from_a_default_instance():
    """The premise behind keeping two passes.

    If these ever stop defaulting to ``None``, the instantiated pass reaches them
    and the second pass becomes belt-and-braces rather than load-bearing — worth
    knowing, and worth failing on so the comment above stops being wrong.
    """
    models = pytest.importorskip("idp_common.config.models")
    rv = models.IDPConfig().rule_validation
    for field in (
        "fact_extraction",
        "rule_validation_orchestrator",
        "z3_rule_translator",
        "z3_value_extraction",
    ):
        assert getattr(rv, field) is None, (
            f"rule_validation.{field} is no longer None by default, so the "
            "instantiated-tree pass now reaches it. Update the reasoning in "
            "_declared_field_defaults rather than leaving it stale."
        )
    # …and the default they hide is genuinely live once the sub-config is supplied.
    supplied = models.IDPConfig(
        rule_validation={"enabled": True, "fact_extraction": {}}
    ).rule_validation.fact_extraction
    assert supplied is not None and MODEL_ID.match(supplied.model), supplied


@pytest.mark.unit
def test_parameter_defaults_are_actually_collected(selectable):
    """Not vacuous: a CloudFormation `Parameter` `Default:` is a real surface here.

    An unconstrained parameter default is a model a customer receives without
    choosing anything, and six tracked parameters carry one. If this ever collects
    nothing, an end-of-life model placed on one becomes invisible.
    """
    default_paths = sorted(
        {p for paths in selectable.values() for p in paths if p.endswith(".Default")}
    )
    assert len(default_paths) >= 5, (
        f"only {len(default_paths)} parameter-default paths collected: {default_paths}"
    )
    # A Default is only an offering on a Parameter; the ConfigSchema's field-level
    # `Default`s are the code-defaults surface's business, not this one.
    for path in default_paths:
        assert ".Parameters." in path, path


@pytest.mark.unit
def test_the_retired_model_registry_is_shared_with_the_other_eol_gate():
    """One registry, read by both gates, so they cannot drift.

    ``scripts/sdlc/tests/test_retired_models_not_offered.py`` (the #708 gate) kept
    its own ``RETIRED_MODEL_IDS`` and covers two surfaces this file does not — the
    Converse cachePoint allowlist and the UI's SchemaInspector list. Two hand-kept
    lists of the same fact had already diverged: a newly retired model was in one
    and not the other, and neither referenced the other. Both now derive from
    ``idp_common.config.retired_models``, and this asserts the #708 gate really does
    rather than having been re-hardcoded.
    """
    other = (
        REPO_ROOT / "scripts/sdlc/tests/test_retired_models_not_offered.py"
    ).read_text(encoding="utf-8")
    assert "idp_common.config.retired_models" in other, (
        "the #708 gate no longer derives its retired-model list from the shared "
        "registry, so the two gates can disagree about which models are dead"
    )
    assert "_registry.RETIRED_MODELS.items()" in other, (
        "the #708 gate's list is no longer built from the shared registry's entries"
    )
    # And the registry the product code enforces is the one this file uses.
    validate_src = (
        REPO_ROOT / "lib/idp_common_pkg/idp_common/config/merge_utils.py"
    ).read_text(encoding="utf-8")
    assert "retirement_of" in validate_src, (
        "validate_config no longer consults the retired-model registry, so "
        "`idp-cli config-validate` would accept a configuration pinning a dead "
        "model — which is what #708 asked it not to do"
    )


# ---------------------------------------------------------------------------
# Surface 8: model ids written as LITERALS in production Python.
#
# The seven surfaces above are the ones a model id is *declared* on. This one is
# where it gets written a second time, and it is the surface that let seven
# end-of-life defaults survive every check here: `code_defaults` reads the
# Pydantic declared and resolved defaults out of `idp_common.config.models`, so a
# model id spelled into an `except` handler in `idp_common/agents/**` was a model
# default in every sense that matters at runtime and in none that the fixture
# could see. The configured path had been repointed to a live model; the fallback
# path still named Claude 3.7 Sonnet, which Bedrock answers for with
# `ResourceNotFoundException`. So an agent that could not read its configuration
# reported the wrong failure.
#
# This is a DENYLIST, not a closure: it does not care which models are written
# here, only that none of them is retired. The set of legitimate literals is
# large and grows normally (aliases, probe lists, docstring examples), so
# requiring each to be registered would be noise. Being retired is the property
# that matters.
# ---------------------------------------------------------------------------

#: Per-LINE exemptions, `<path>:<substring of the line>` — the shape
#: `ARN_PARTITION_EXEMPT` and `scripts/sdlc/retired_services.json` use. A file-wide
#: or directory-wide entry is not available on purpose: each of these lines names a
#: dead model for its own reason, and one shared reason covering a file would be
#: the exact defect this repo has shipped four times.
RETIRED_LITERAL_EXEMPT = {
    # The registry itself. Its keys ARE the retired ids.
    "lib/idp_common_pkg/idp_common/config/retired_models.py": "*",
    # The end-of-life -> live rewrite map, applied to a stored configuration when a
    # stack is deployed or updated. Its KEYS must be the dead ids or the rewrite
    # cannot match the config it exists to repair.
    "src/lambda/update_configuration/index.py": '": "',
    # Developer tooling, not shipped and not customer-reachable: a limits-discovery
    # probe list (asking Bedrock about a retired model is a valid probe) and a
    # benchmark alias. Both fail loudly at the API if run, for the caller only.
    "scripts/discover_model_limits.py": "*",
    "benchmarks/harness/run_classification_bench.py": '"haiku3":',
}

_MODEL_LITERAL = re.compile(
    r"[\"']((?:us|eu|apac|global)\.(?:anthropic|amazon|meta|mistral|deepseek|writer)"
    r"\.[A-Za-z0-9.\-]+(?::[0-9]+)?)[\"']"
)
_LITERAL_SKIP = re.compile(r"(^|/)(tests?|notebooks|scratch)/|(^|/)test_|conftest")


def _retired_literals() -> dict[str, list[tuple[int, str, str]]]:
    """Every retired model id written as a string literal in production Python."""
    found: dict[str, list[tuple[int, str, str]]] = {}
    for rel in _tracked_files():
        if not rel.endswith(".py") or _LITERAL_SKIP.search(rel):
            continue
        exempt = RETIRED_LITERAL_EXEMPT.get(rel)
        text = (REPO_ROOT / rel).read_text(errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            for model in _MODEL_LITERAL.findall(line):
                if _base_model(model) not in EOL_BASE_MODELS:
                    continue
                if exempt == "*" or (exempt and exempt in line):
                    continue
                found.setdefault(rel, []).append((lineno, model, line.strip()[:100]))
    return found


@pytest.mark.unit
def test_no_retired_model_is_written_as_a_literal_in_production_python():
    offenders = _retired_literals()
    assert not offenders, (
        "these production Python lines name an end-of-life model that Bedrock "
        "answers for with ResourceNotFoundException. A literal on an error path is "
        "still a default: it decides what runs when the configured model cannot be "
        "read, and no other check here sees it.\n"
        + json.dumps(offenders, indent=2, sort_keys=True)
    )


@pytest.mark.unit
def test_the_literal_scan_reads_something():
    """Non-vacuity: the scan must actually find model literals to filter."""
    seen = 0
    for rel in _tracked_files():
        if not rel.endswith(".py") or _LITERAL_SKIP.search(rel):
            continue
        seen += len(
            _MODEL_LITERAL.findall((REPO_ROOT / rel).read_text(errors="ignore"))
        )
    assert seen >= 40, (
        f"the literal scan found only {seen} model ids across production Python. "
        "It found 79 when written. A collapse means the regex or the file filter "
        "stopped matching, and this gate is reporting clean because it is blind."
    )


#: How many retired literals each exemption shielded when it was written. Pinned
#: because non-vacuity alone does not constrain an exemption's WIDTH: widening an
#: entry to "*" keeps it shielding something while silently pre-exempting every new
#: retired literal the file gains. Measured, not chosen — see the test below.
RETIRED_LITERAL_EXEMPT_COUNTS = {
    "benchmarks/harness/run_classification_bench.py": 1,
    "lib/idp_common_pkg/idp_common/config/retired_models.py": 9,
    "scripts/discover_model_limits.py": 4,
    "src/lambda/update_configuration/index.py": 6,
}


def _shield_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for rel, pattern in RETIRED_LITERAL_EXEMPT.items():
        path = REPO_ROOT / rel
        if not path.exists():
            continue
        n = 0
        for line in path.read_text(errors="ignore").splitlines():
            for model in _MODEL_LITERAL.findall(line):
                if _base_model(model) in EOL_BASE_MODELS and (
                    pattern == "*" or pattern in line
                ):
                    n += 1
        counts[rel] = n
    return counts


@pytest.mark.unit
def test_every_literal_exemption_still_shields_something():
    """Non-vacuity per entry: a dead exemption pre-exempts whatever lands next."""
    dead = []
    for rel, pattern in sorted(RETIRED_LITERAL_EXEMPT.items()):
        if not (REPO_ROOT / rel).exists():
            dead.append(f"{rel} (file is gone)")
            continue
        if not _shield_counts().get(rel):
            dead.append(f"{rel}:{pattern} (shields no retired literal)")
    assert not dead, (
        "these entries in RETIRED_LITERAL_EXEMPT no longer shield anything, so "
        f"they only pre-exempt whatever next occupies the path: {dead}"
    )


@pytest.mark.unit
def test_literal_exemptions_do_not_shield_more_than_when_they_were_written():
    """Count pinning: a NEW retired literal inside an exempt file still fails.

    Without this, the honest way to silence the denylist is to widen an existing
    entry, which leaves every other ratchet here green. A count that has grown
    means a retired model id was added to a file whose exemption was justified for
    the ids already in it — which is a different claim, and needs its own.
    """
    counts = _shield_counts()
    assert set(counts) == set(RETIRED_LITERAL_EXEMPT_COUNTS), (
        "RETIRED_LITERAL_EXEMPT and RETIRED_LITERAL_EXEMPT_COUNTS name different "
        f"files: only-in-exempt={sorted(set(counts) - set(RETIRED_LITERAL_EXEMPT_COUNTS))}, "
        f"only-in-counts={sorted(set(RETIRED_LITERAL_EXEMPT_COUNTS) - set(counts))}"
    )
    grown = {
        rel: {"pinned": RETIRED_LITERAL_EXEMPT_COUNTS[rel], "now": n}
        for rel, n in sorted(counts.items())
        if n > RETIRED_LITERAL_EXEMPT_COUNTS[rel]
    }
    assert not grown, (
        "these exempt files now name MORE retired models than when the exemption "
        "was written, so a new dead model id has been added behind an exemption "
        f"that was not justified for it: {json.dumps(grown, indent=2, sort_keys=True)}"
    )
    shrunk = {
        rel: {"pinned": RETIRED_LITERAL_EXEMPT_COUNTS[rel], "now": n}
        for rel, n in sorted(counts.items())
        if n < RETIRED_LITERAL_EXEMPT_COUNTS[rel]
    }
    assert not shrunk, (
        "these counts are stale — the files shield FEWER retired literals than "
        "pinned, so the pin has stopped constraining the difference. Re-pin: "
        f"{json.dumps(shrunk, indent=2, sort_keys=True)}"
    )


# ---------------------------------------------------------------------------
# 10. "A Canada Region" is defined twice — the two must agree
# ---------------------------------------------------------------------------


_CA_CONDITION = "UseCanadaKnowledgeBaseModel"
_UPDATE_CONFIG_HANDLER = "src/lambda/update_configuration/index.py"


def _template_canada_regions() -> set:
    """The Region literals the ``UseCanadaKnowledgeBaseModel`` condition names."""
    text = (REPO_ROOT / "template.yaml").read_text(encoding="utf-8")
    block = re.search(
        rf"^  {_CA_CONDITION}:.*?(?=^  [A-Za-z]|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert block, f"{_CA_CONDITION} is not a Conditions entry in template.yaml"
    return set(re.findall(r'AWS::Region",\s*"([a-z0-9-]+)"', block.group(0)))


def _handler_canada_prefix() -> str:
    """The Region prefix ``is_ca_region`` tests, read from the handler source."""
    text = (REPO_ROOT / _UPDATE_CONFIG_HANDLER).read_text(encoding="utf-8")
    rule = re.search(
        r"def is_ca_region\(region: str\) -> bool:.*?"
        r'return region\.startswith\("([a-z0-9-]+)"\)',
        text,
        re.DOTALL,
    )
    assert rule, (
        "is_ca_region is no longer a single startswith() prefix test, so this "
        f"check cannot compare the two. The {_CA_CONDITION} condition in "
        "template.yaml enumerates Regions to match that rule, so a change of "
        "shape there has to be reflected in the condition."
    )
    return rule.group(1)


@pytest.mark.unit
def test_the_template_canada_regions_match_the_handler_rule():
    """Two definitions of "a Canada Region", held to each other.

    The ``UpdateConfiguration`` custom resource resolves a stack to its own region
    type with a prefix test (``is_ca_region``), the shape every region type here
    uses — ``us-``, ``eu-``, and ``us-gov-`` in the CLI. CloudFormation
    ``Conditions`` cannot do prefix matching, so ``UseCanadaKnowledgeBaseModel``
    enumerates the Regions instead. That condition is the one Canada surface with
    no fallback: a Canada stack it does not name keeps
    ``us.amazon.nova-pro-v1:0`` for its Knowledge Base — a model with no inference
    profile in Canada, so ``RetrieveAndGenerate`` fails at query time — while the
    picklists and the default swaps adapt to the Region on their own.

    Checked here is the drift an offline test can see: a Region named by the
    condition that the handler would not call Canada, or a handler rule narrowed
    away from the Regions the condition names. What no offline test can see is AWS
    launching another ``ca-`` Region, since the handler's rule accepts an
    open-ended prefix while the condition is a closed list — that case needs the
    Region added to the condition by hand.
    """
    prefix = _handler_canada_prefix()
    regions = _template_canada_regions()
    assert regions, (
        f"{_CA_CONDITION} names no Region literal, so the Canada Knowledge Base "
        "default could never apply"
    )
    wrong = sorted(r for r in regions if not r.startswith(prefix))
    assert not wrong, (
        f"{_CA_CONDITION} names {wrong}, which is_ca_region does not treat as "
        f"Canada (it tests startswith({prefix!r})). The condition would hand the "
        "Canada Knowledge Base model to a stack whose picklists and default swaps "
        "are not the Canada ones."
    )
