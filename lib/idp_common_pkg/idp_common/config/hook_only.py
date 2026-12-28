# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Hook-only configuration profiles (``model_routing.require_lambda_hook``).

A hook-only profile is one whose every model call must go through a LambdaHook.
This module holds the rules, all derived from the coverage inventory in
:mod:`idp_common.config.lambda_hook_coverage`, so the save-time check, the
Configuration page and the routes that refuse cannot disagree with the coverage
test as hook support grows:

* :func:`hook_only_violations` lists what a hook-only profile must not select:
  a hookable setting that would call something other than ``LambdaHook`` (or that
  names ``LambdaHook`` with no hook ARN), a class-schema model override that is
  not ``LambdaHook``, and an option whose model call has no hook path
  (:data:`REJECTED_OPTIONS`). Every save path calls it: the API and the web UI
  through ``ConfigurationManager``, ``idp-cli config-validate`` and
  ``config-upload`` through ``merge_utils.validate_config``.
* :data:`REFUSED_FEATURES` lists the features whose model calls cannot use a hook
  at all. While the **active** profile is hook-only their routes refuse with
  :func:`refusal_message`, before any model is called
  (:func:`active_profile_requires_lambda_hook`).
* :data:`HOOK_ONLY_TREATMENT` says, for every entry of the inventory's two
  "cannot use a hook" lists, which of those applies, or why neither does. A test
  fails when an inventory entry has no treatment here, so a new model call cannot
  be added without deciding what a hook-only profile does about it.

Off (the default) none of this applies, and a profile may mix the hook and
Bedrock as before. This is a configuration check and a route refusal, not an IAM
control: a deployment that must never reach Bedrock denies it in IAM as well.
"""

from __future__ import annotations

import copy
import logging
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal, Optional

from .flags import blueprint_mode_value, flag_is_true
from .lambda_hook_coverage import (
    HOOKABLE_SCHEMA_KEYS,
    HOOKABLE_SETTINGS,
    LAMBDA_HOOK_MODEL,
    UNCOVERED_MODEL_FEATURES,
    UNCOVERED_MODEL_SETTINGS,
)

logger = logging.getLogger(__name__)

#: The setting that makes a profile hook-only.
REQUIRE_LAMBDA_HOOK_SETTING = "model_routing.require_lambda_hook"


@dataclass(frozen=True)
class Condition:
    """A configuration value: the setting at ``setting`` is one of ``values``.

    With ``negate`` the condition holds when the value is *not* one of them. A
    boolean setting is compared after ``flag_is_true``, so a stored ``"true"``
    reads as ``True``.
    """

    setting: str
    values: tuple[Any, ...]
    negate: bool = False


@dataclass(frozen=True)
class RefusedFeature:
    """A feature that cannot use a hook, refused while the active profile is hook-only."""

    key: str
    #: The feature, as messages and the Configuration page name it.
    name: str
    #: Where the refusal is made, for the hook guide.
    routes: tuple[str, ...]
    #: Settings whose model calls belong only to this feature. They are not
    #: checked on save, because the feature does not run in a hook-only profile.
    settings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RejectedOption:
    """An option with no hook path, refused on save in a hook-only profile."""

    #: An ``UNCOVERED_MODEL_FEATURES`` key.
    key: str
    #: The configuration that selects it.
    when: Condition
    reason: str


@dataclass(frozen=True)
class Treatment:
    """What a hook-only profile does about one entry of the inventory's uncovered lists."""

    kind: Literal[
        "refused_feature", "rejected_option", "no_model_call", "outside_the_stack"
    ]
    #: The ``REFUSED_FEATURES`` or ``REJECTED_OPTIONS`` key, for those kinds.
    ref: str = ""
    #: Why, for ``no_model_call`` and ``outside_the_stack``.
    reason: str = ""


@dataclass(frozen=True)
class HookOnlyViolation:
    """One thing a hook-only profile selects that is refused."""

    #: The dotted setting, or ``classes[<class>].<path>`` for a class-schema key.
    setting: str
    message: str


# ---------------------------------------------------------------------------
# Features refused while the active profile is hook-only
# ---------------------------------------------------------------------------

REFUSED_FEATURES: dict[str, RefusedFeature] = {
    f.key: f
    for f in (
        RefusedFeature(
            "quick_start",
            "Quick Start",
            (
                "the agent chat routes (POST /chat/agent and sendAgentChatMessage) "
                "for a Quick Start turn",
            ),
        ),
        RefusedFeature(
            "agent_companion_chat",
            "the agent companion chat",
            (
                "the agent chat routes for a chat turn",
                "Agent Analysis jobs (submitAgentQuery)",
                "the MCP gateway's search tool",
            ),
        ),
        RefusedFeature(
            "error_analyzer",
            "the error analyzer (Troubleshoot)",
            ("Agent Analysis jobs (submitAgentQuery) for the Error-Analyzer-Agent",),
        ),
        RefusedFeature(
            "multi_document_discovery",
            "multi-document discovery",
            ("startMultiDocDiscovery",),
            settings=(
                "discovery.multi_document.analysis_model_id",
                "discovery.multi_document.embedding_model_id",
            ),
        ),
        RefusedFeature(
            "knowledge_base_query",
            "the Knowledge Base query",
            ("queryKnowledgeBase",),
        ),
        RefusedFeature(
            "workflow_agent_steps",
            "workflow agent steps",
            ("each agent step of a workflow case, which refers the case",),
        ),
    )
}

# ---------------------------------------------------------------------------
# Options refused on save in a hook-only profile
# ---------------------------------------------------------------------------

REJECTED_OPTIONS: dict[str, RejectedOption] = {
    o.key: o
    for o in (
        RejectedOption(
            "blueprint_mode",
            Condition("use_aws_blueprints", (True,)),
            "Blueprint mode runs OCR, classification and extraction on a managed "
            "service that calls its own models, so they cannot go through a "
            "LambdaHook",
        ),
        RejectedOption(
            "bda_ocr_backend",
            Condition("ocr.backend", ("bda",)),
            "the Bedrock Data Automation OCR backend runs its own models on the "
            "document, so they cannot go through a LambdaHook",
        ),
        RejectedOption(
            "section_vectors",
            Condition("classification.section_vectors.enabled", (True,)),
            "section search embeds each section with the stack's pinned Bedrock "
            "embedding model, which no profile setting can route through a "
            "LambdaHook",
        ),
    )
}

_REVIEW_AGENT = (
    "deprecated and ignored: no review agent is run, so the setting names no model call"
)
_EXTERNAL_MODEL = (
    "an external model behind its own Lambda endpoint, not a Bedrock call, so it "
    "is allowed in a hook-only profile"
)

#: For every key of ``UNCOVERED_MODEL_SETTINGS`` and ``UNCOVERED_MODEL_FEATURES``.
HOOK_ONLY_TREATMENT: dict[str, Treatment] = {
    # Settings
    "discovery.multi_document.analysis_model_id": Treatment(
        "refused_feature", "multi_document_discovery"
    ),
    "extraction.agentic.review_agent_model": Treatment(
        "no_model_call", reason=_REVIEW_AGENT
    ),
    "discovery.rules.agentic.review_agent_model": Treatment(
        "no_model_call", reason=_REVIEW_AGENT
    ),
    "agents.chat_companion.model_id": Treatment(
        "refused_feature", "agent_companion_chat"
    ),
    "agents.error_analyzer.model_id": Treatment("refused_feature", "error_analyzer"),
    "classification.split_then_classify.splitting.boundary_model": Treatment(
        "no_model_call", reason=_EXTERNAL_MODEL
    ),
    "classification.split_then_classify.section_classification.decision_model": (
        Treatment("no_model_call", reason=_EXTERNAL_MODEL)
    ),
    "extraction.confidence.decision_model": Treatment(
        "no_model_call", reason=_EXTERNAL_MODEL
    ),
    # Features
    "quick_start_agent": Treatment("refused_feature", "quick_start"),
    "sample_calculator_agent": Treatment("refused_feature", "agent_companion_chat"),
    "workflow_agent_steps": Treatment("refused_feature", "workflow_agent_steps"),
    "knowledge_base_query": Treatment("refused_feature", "knowledge_base_query"),
    "blueprint_mode": Treatment("rejected_option", "blueprint_mode"),
    "bda_ocr_backend": Treatment("rejected_option", "bda_ocr_backend"),
    "section_vectors": Treatment("rejected_option", "section_vectors"),
    "sdk_local_discovery": Treatment(
        "outside_the_stack",
        reason=(
            "runs on the caller's machine against the shipped defaults and reads "
            "no configuration profile"
        ),
    ),
    "synthetic_test_set": Treatment(
        "outside_the_stack",
        reason=(
            "runs in idp-cli on the caller's machine; with --model-lambda-hook-arn "
            "bootstrap already skips it"
        ),
    ),
    "sagemaker_classifier": Treatment(
        "outside_the_stack",
        reason=(
            "no profile setting selects it and no stack function is given a "
            "SageMaker endpoint"
        ),
    ),
    "feature_platform_extensions": Treatment(
        "outside_the_stack",
        reason=(
            "separately deployed extensions with their own model clients; a "
            "hook-only deployment does not install the ones that call a model"
        ),
    ),
}

# ---------------------------------------------------------------------------
# When a hookable setting makes a call
# ---------------------------------------------------------------------------

#: A hookable setting listed here is checked only while every condition holds;
#: any other is checked always. Each condition is one under which the setting's
#: call cannot be made, so a profile is not refused over a model it never calls.
#: Every save re-checks the whole profile, so a later change that brings the
#: setting into use is checked then.
USED_ONLY_WHEN: dict[str, tuple[Condition, ...]] = {
    "ocr.model_id": (Condition("ocr.backend", ("bedrock",)),),
    "classification.combined.llm.model": (
        Condition("classification.strategy", ("combined",)),
    ),
    "classification.split_then_classify.splitting.llm.model": (
        Condition("classification.strategy", ("split_then_classify",)),
    ),
    "classification.split_then_classify.section_classification.llm.model": (
        Condition("classification.strategy", ("split_then_classify",)),
    ),
    "classification.split_then_classify.section_classification.embeddings.model": (
        Condition("classification.strategy", ("split_then_classify",)),
        Condition(
            "classification.split_then_classify.section_classification.method",
            ("embeddings",),
        ),
    ),
    "extraction.validation.escalation_model": (
        Condition("extraction.validation.fail_action", ("escalate",)),
    ),
    "extraction.agentic.correction_pass.model_id": (
        Condition("extraction.agentic.correction_pass.enabled", (True,)),
    ),
    "extraction.confidence.model": (
        Condition("extraction.confidence.mode", ("off",), negate=True),
    ),
    "extraction.confidence.escalation_model": (
        Condition("extraction.confidence.mode", ("off",), negate=True),
    ),
    "chat.model": (Condition("chat.enabled", (True,)),),
}

#: Hookable settings a hook-only profile does not check, each with why.
NOT_CHECKED: dict[str, str] = {
    "rule_validation.z3_value_extraction.model": (
        "used only by the notebook or standalone Z3 engine; the deployed pipeline "
        "extracts Z3 values with rule_validation.fact_extraction"
    ),
    **{
        path: f"belongs to {f.name}, which a hook-only profile turns off"
        for f in REFUSED_FEATURES.values()
        for path in f.settings
        if path in HOOKABLE_SETTINGS
    },
}

#: Hookable settings for which an empty value sends nothing to Bedrock, each with
#: what empty means.
EMPTY_IS_NOT_A_BEDROCK_CALL: dict[str, str] = {
    "extraction.validation.escalation_model": (
        "escalates on extraction.model, which is checked on its own"
    ),
    "extraction.confidence.escalation_model": "turns escalation off",
    "extraction.agentic.correction_pass.model_id": (
        "runs the correction pass on extraction.model, which is checked on its own"
    ),
}

#: ``evaluation.semantic_method.model_id`` is used only by a SEMANTIC field that
#: does not name its own model; checked by :func:`_semantic_fields_without_model`.
_SEMANTIC_SETTING = "evaluation.semantic_method.model_id"


# ---------------------------------------------------------------------------
# Reading a profile
# ---------------------------------------------------------------------------


def _get(config: Any, path: str) -> Any:
    value = config
    for part in path.split("."):
        if value is None:
            return None
        if isinstance(value, dict):
            value = value.get(part)
        else:
            value = getattr(value, part, None)
    return value


def _as_dict(config: Any) -> dict[str, Any]:
    if isinstance(config, dict):
        return config
    dump = getattr(config, "model_dump", None)
    if callable(dump):
        dumped = dump(mode="python")
        if isinstance(dumped, dict):
            return dumped
    return {}


def requires_lambda_hook(config: Any) -> bool:
    """Whether ``config`` (an ``IDPConfig`` or its dict form) is hook-only."""
    if config is None:
        return False
    return flag_is_true(_get(config, REQUIRE_LAMBDA_HOOK_SETTING))


#: Keys a stored profile body carries that are not settings: storage markers, the
#: format stamp the read path adds, and record metadata.
_NOT_SETTINGS = frozenset(
    {
        "_config_format",
        "_config_storage",
        "config_format_version",
        "config_type",
        "managed",
    }
)


def is_empty_profile_body(stored: Optional[dict[str, Any]]) -> bool:
    """Whether a stored profile body holds no setting of its own.

    True for no record at all (``None``) and for a record that holds only
    metadata, for example one an activation of a never-saved name left. Such a
    profile has nothing of its own, so it is ``default`` in every respect,
    hook-only setting included: the Configuration page shows ``default``'s value,
    the per-request check reads it, and a first save starts from ``default`` and
    is checked. This is the one exception to the setting not being inherited
    (:func:`with_own_model_routing`), and it fails closed.
    """
    return not stored or not (set(stored) - _NOT_SETTINGS)


def with_own_model_routing(stored: dict[str, Any]) -> dict[str, Any]:
    """``stored`` with ``model_routing.require_lambda_hook`` filled in as ``False``.

    The setting is not inherited from ``default``: a profile is hook-only only
    when its own stored configuration says so, because a profile stored without
    the setting was never checked. Every place that fills a stored profile in
    from ``default`` applies this first: the runtime merge
    (``_resolve_against_default``), the two legacy sparse-body merges
    (``_get_full_config_for_version`` and ``save_raw_configuration``) and the
    Configuration page's view (``getConfiguration``), so the page and the server
    agree. Save as, which deliberately copies ``default`` into a new profile, does
    not, and that profile is checked when it is saved. A body with no setting of
    its own (:func:`is_empty_profile_body`) is left alone, so it takes
    ``default``'s value. Modifies and returns ``stored``.
    """
    if is_empty_profile_body(stored):
        return stored
    section = stored.get("model_routing")
    if not isinstance(section, dict):
        section = {}
        stored["model_routing"] = section
    section.setdefault("require_lambda_hook", False)
    return stored


def _holds(config: dict[str, Any], condition: Condition) -> bool:
    if condition.setting == "use_aws_blueprints":
        value: Any = flag_is_true(blueprint_mode_value(config))
    else:
        value = _get(config, condition.setting)
    if any(isinstance(v, bool) for v in condition.values):
        value = flag_is_true(value)
        found = value in condition.values
    else:
        # The readers of these settings normalise case and whitespace
        # (`ocr.backend: BDA` runs Bedrock Data Automation), so the rules must too.
        def norm(v: Any) -> Any:
            return v.strip().lower() if isinstance(v, str) else v

        found = norm(value) in {norm(v) for v in condition.values}
    return not found if condition.negate else found


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _semantic_fields_without_model(config: dict[str, Any]) -> list[str]:
    """``classes[<id>].<path>`` of each SEMANTIC field that names no model_id."""
    from .schema_constants import (
        EVALUATION_METHOD_SEMANTIC,
        X_AWS_IDP_EVALUATION_METHOD,
    )

    found: list[str] = []
    for label, schema in _classes(config):
        for path, node in _walk(schema, ""):
            if node.get(X_AWS_IDP_EVALUATION_METHOD) != EVALUATION_METHOD_SEMANTIC:
                continue
            method_config = node.get("x-aws-idp-evaluation-method-config")
            own = (
                method_config.get("model_id")
                if isinstance(method_config, dict)
                else None
            )
            if _is_empty(own):
                found.append(f"classes[{label}]{path}")
    return found


def _classes(config: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for i, schema in enumerate(config.get("classes") or []):
        if isinstance(schema, dict):
            label = schema.get("$id") or schema.get("x-aws-idp-document-type") or i
            out.append((str(label), schema))
    return out


def _walk(node: Any, path: str):
    """Every dict node of a schema with its JSON path below the class."""
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from _walk(item, f"{path}[{i}]")


# ---------------------------------------------------------------------------
# The save-time check
# ---------------------------------------------------------------------------


def hook_only_violations(config: Any) -> list[HookOnlyViolation]:
    """What a hook-only ``config`` selects that is refused; empty when it is not hook-only.

    ``config`` is the merged profile about to be stored (an ``IDPConfig`` or its
    dict form). One entry per offending setting, each naming it. The settings a
    routing rule overrides for a run under this same profile
    are checked too (:func:`override_violations`).
    """
    data = _as_dict(config)
    if not requires_lambda_hook(data):
        return []
    return _setting_violations(data) + _routing_override_violations(data)


def override_violations(
    config: Any, overrides: Optional[Mapping[str, Any]]
) -> list[HookOnlyViolation]:
    """What ``overrides`` make a hook-only ``config`` select that is refused.

    ``overrides`` are dotted settings and their values, which a routing rule's
    ``run_from`` or ``override`` action changes for one run
    (``config.run_overrides``). Only what they add is returned: a violation
    ``config`` already has is not theirs. Empty when ``config`` is not hook-only.
    """
    data = _as_dict(config)
    if not overrides or not requires_lambda_hook(data):
        return []
    changed = copy.deepcopy(data)
    for key, value in overrides.items():
        *parents, leaf = str(key).split(".")
        node = changed
        for name in parents:
            child = node.get(name)
            if not isinstance(child, dict):
                child = node[name] = {}
            node = child
        node[leaf] = value
    before = set(_setting_violations(data))
    return [v for v in _setting_violations(changed) if v not in before]


def _routing_override_violations(data: dict[str, Any]) -> list[HookOnlyViolation]:
    """The violations of the actions whose overrides apply to this profile.

    A ``run_from`` action that names no other profile, and an ``override`` action,
    which changes the run in progress and so never names one.
    """
    found: list[HookOnlyViolation] = []
    for table in _get(data, "routing.tables") or []:
        outcomes = [("the default outcome", _get(table, "default_outcome.actions"))]
        outcomes += [
            (f"rule '{_get(rule, 'id')}'", _get(rule, "actions"))
            for rule in _get(table, "rules") or []
        ]
        for name, actions in outcomes:
            for action in actions or []:
                if _get(action, "profile"):
                    continue
                for violation in override_violations(data, _get(action, "overrides")):
                    found.append(
                        HookOnlyViolation(
                            f"routing.tables[{_get(table, 'id')}]",
                            f"with the overrides of {name} in routing table "
                            f"'{_get(table, 'id')}', {violation.message}",
                        )
                    )
    return found


def _setting_violations(data: dict[str, Any]) -> list[HookOnlyViolation]:
    """The violations of a hook-only profile's own settings."""
    found: list[HookOnlyViolation] = []

    for option in REJECTED_OPTIONS.values():
        if _holds(data, option.when):
            found.append(
                HookOnlyViolation(
                    option.when.setting,
                    f"{option.when.setting} selects "
                    f"{UNCOVERED_MODEL_FEATURES[option.key].name}: {option.reason}.",
                )
            )

    hooks_missing: dict[str, list[str]] = {}
    for path, setting in HOOKABLE_SETTINGS.items():
        if path in NOT_CHECKED:
            continue
        if not all(_holds(data, c) for c in USED_ONLY_WHEN.get(path, ())):
            continue
        semantic_fields: list[str] = []
        if path == _SEMANTIC_SETTING:
            semantic_fields = _semantic_fields_without_model(data)
            if not semantic_fields:
                continue
        value = _get(data, path)
        if value == LAMBDA_HOOK_MODEL:
            if _is_empty(_get(data, setting.hook_field)):
                hooks_missing.setdefault(setting.hook_field, []).append(path)
            continue
        if _is_empty(value):
            if path in EMPTY_IS_NOT_A_BEDROCK_CALL:
                continue
            if path == _SEMANTIC_SETTING:
                found.append(
                    HookOnlyViolation(
                        path,
                        f"{path} is empty, so the SEMANTIC fields that name no model "
                        f"({', '.join(semantic_fields)}) are compared with Bedrock's "
                        "default "
                        f"embeddings model. Set it to {LAMBDA_HOOK_MODEL}.",
                    )
                )
                continue
            found.append(
                HookOnlyViolation(
                    path,
                    f"{path} is not set, so {setting.step} uses its default Bedrock "
                    f"model. Set it to {LAMBDA_HOOK_MODEL}.",
                )
            )
            continue
        found.append(
            HookOnlyViolation(
                path,
                f"{path} is '{value}'. A hook-only profile must set it to "
                f"{LAMBDA_HOOK_MODEL}.",
            )
        )

    for hook_field, paths in hooks_missing.items():
        found.append(
            HookOnlyViolation(
                hook_field,
                f"{hook_field} is empty, but {', '.join(paths)} "
                f"{'is' if len(paths) == 1 else 'are'} {LAMBDA_HOOK_MODEL}. Set it "
                "to the ARN of a GENAIIDP- function.",
            )
        )

    for label, schema in _classes(data):
        for path, node in _walk(schema, ""):
            for key in HOOKABLE_SCHEMA_KEYS:
                container, _, member = key.partition(".")
                value = node.get(container)
                if member:
                    value = value.get(member) if isinstance(value, dict) else None
                if _is_empty(value) or value == LAMBDA_HOOK_MODEL:
                    continue
                where = f"classes[{label}]{path}.{key}"
                found.append(
                    HookOnlyViolation(
                        where,
                        f"{where} is '{value}'. A hook-only profile's class-schema "
                        f"model overrides must be {LAMBDA_HOOK_MODEL} or empty.",
                    )
                )
    return found


def format_violations(violations: list[HookOnlyViolation]) -> str:
    """One message naming every violation, for a refused save."""
    lines = "; ".join(v.message for v in violations)
    return (
        f"This profile is hook-only ({REQUIRE_LAMBDA_HOOK_SETTING}: true), so every "
        f"model call must go through a LambdaHook. {len(violations)} setting"
        f"{'' if len(violations) == 1 else 's'} would not: {lines}"
    )


class HookOnlyProfileError(ValueError):
    """A hook-only profile selects something with no hook path."""

    def __init__(self, violations: list[HookOnlyViolation]):
        self.violations = violations
        super().__init__(format_violations(violations))


def reject_hook_only_violations(config: Any) -> None:
    """Raise :class:`HookOnlyProfileError` when a hook-only ``config`` has violations."""
    violations = hook_only_violations(config)
    if violations:
        raise HookOnlyProfileError(violations)


# ---------------------------------------------------------------------------
# Route refusals
# ---------------------------------------------------------------------------


def refusal_message(feature_key: str) -> str:
    """The message a refused feature's route answers with."""
    feature = REFUSED_FEATURES[feature_key]
    name = feature.name[0].upper() + feature.name[1:]
    return (
        f"{name} is turned off because the active configuration profile is "
        f"hook-only ({REQUIRE_LAMBDA_HOOK_SETTING}: true) and this feature's model "
        "calls cannot go through a LambdaHook."
    )


#: The message of the backstop in ``create_strands_bedrock_model``, which refuses
#: any agent that would call Bedrock directly, whichever feature built it.
AGENT_REFUSAL_MESSAGE = (
    "This agent is turned off because the active configuration profile is "
    f"hook-only ({REQUIRE_LAMBDA_HOOK_SETTING}: true) and its model calls cannot "
    "go through a LambdaHook."
)


#: The refusal of a Strands agent built for a hook-only profile with a model that
#: is not ``LambdaHook`` (:func:`refuse_direct_agent_model_for_hook_only_profile`).
DIRECT_AGENT_MODEL_MESSAGE = (
    "This agent is turned off because its configuration profile is hook-only "
    f"({REQUIRE_LAMBDA_HOOK_SETTING}: true) and its model is '{{model_id}}', which "
    f"would be called on Bedrock. Set the model to {LAMBDA_HOOK_MODEL}."
)


class HookOnlyFeatureRefused(ValueError):
    """A feature that cannot use a hook was asked for while the active profile is hook-only.

    A ``ValueError``, not a ``PermissionError``: the caller may use the feature,
    the profile is what turns it off. The REST dispatcher sets the status from the
    exception's class *name*, so a resolver it invokes re-raises this as a plain
    ``ValueError`` (400, message kept); this class name would become a 500.
    ``feature_key`` is None for the agent backstop. ``message`` replaces the
    derived message.
    """

    def __init__(
        self,
        feature_key: Optional[str],
        *,
        pointer_missing: bool = False,
        default_missing: bool = False,
        message: Optional[str] = None,
    ):
        self.feature_key = feature_key
        self.pointer_missing = pointer_missing
        self.default_missing = default_missing
        if not message:
            if default_missing:
                message = DEFAULT_MISSING_MESSAGE.format(
                    name=_feature_name(feature_key)
                )
            elif pointer_missing:
                message = POINTER_MISSING_MESSAGE.format(
                    name=_feature_name(feature_key)
                )
            elif feature_key:
                message = refusal_message(feature_key)
            else:
                message = AGENT_REFUSAL_MESSAGE
        super().__init__(message)


#: The refusal while the hook-only state cannot be read and none is known.
POLICY_UNCONFIRMED_MESSAGE = (
    "{name} did not run: could not confirm the model-routing policy "
    f"({REQUIRE_LAMBDA_HOOK_SETTING}) of the configuration profile; retry."
)


class HookOnlyPolicyUnconfirmed(HookOnlyFeatureRefused):
    """The hook-only state could not be read, and none is known: refused, retryably.

    A read of the profile failed (a throttle, a network error) before any reading
    of it succeeded in this process, so whether it is hook-only is not known and
    the feature does not run (:data:`POLICY_UNCONFIRMED`). A subclass of
    :class:`HookOnlyFeatureRefused`, so a route that catches only that still
    refuses; a route that can say "retry" catches this first. ``retry_later`` is
    True, so ``is_transient_error`` reports it as transient and a Step Functions
    task re-raised as ``TransientError`` is retried. The REST dispatcher maps this
    class *name* to HTTP 503 (``CLIENT_ERROR_TYPES``), so a resolver lets it
    propagate rather than re-raising it as a ``ValueError``.
    """

    retry_later = True

    def __init__(self, feature_key: Optional[str]):
        self.feature_key = feature_key
        self.pointer_missing = False
        self.default_missing = False
        ValueError.__init__(
            self, POLICY_UNCONFIRMED_MESSAGE.format(name=_feature_name(feature_key))
        )


#: How long a reading of the active profile is reused. Short, because an Admin
#: who activates a hook-only profile expects the features to stop. A reading
#: older than this is read again; it is kept, as the last known state, for when
#: that read fails.
ACTIVE_PROFILE_TTL_SECONDS = 15.0

#: What a reading of the active profile found.
HOOK_ONLY_ON = "hook_only"
HOOK_ONLY_OFF = "not_hook_only"
#: The state could not be read (a throttle, a network error) and no earlier
#: reading of that profile is known, for example on a cold start. Refused with
#: :class:`HookOnlyPolicyUnconfirmed`, which says to retry. Never cached, so the
#: next request reads again.
POLICY_UNCONFIRMED = "policy_unconfirmed"
#: The stack has no active-profile pointer, so which profile is active cannot be
#: read without scanning the configuration table, which these per-request checks
#: never do. Treated as hook-only: refusing is never the wrong direction.
ACTIVE_PROFILE_UNKNOWN = "active_profile_unknown"

#: The ``default`` profile, which a profile with nothing stored follows, cannot
#: be found. Treated as hook-only, for the same reason.
DEFAULT_PROFILE_MISSING = "default_profile_missing"

#: The refusal while the default profile cannot be found.
DEFAULT_MISSING_MESSAGE = (
    "{name} is turned off because the default configuration profile cannot be "
    "found, so it cannot be told whether the active profile is hook-only "
    f"({REQUIRE_LAMBDA_HOOK_SETTING}). Update the stack to restore the default "
    "profile, then retry."
)

#: The refusal while the active profile cannot be read by key.
POINTER_MISSING_MESSAGE = (
    "{name} is turned off because this stack has no record of which configuration "
    "profile is active, so it cannot be told whether that profile is hook-only "
    f"({REQUIRE_LAMBDA_HOOK_SETTING}). Activate a configuration profile once "
    "(Configuration Profiles, Set as active), then retry."
)

#: The active profile's last reading per configuration table:
#: ``(fresh_until, state)``. An entry past ``fresh_until`` is read again, and
#: kept as the last known state for when that read fails.
_cache: dict[str, tuple[float, str]] = {}
_cache_lock = threading.Lock()

#: The last state a read of each profile found, per ``(table, profile)``. Kept
#: for when a later read of that profile fails. No freshness: a read that works
#: always replaces it.
_profile_states: dict[tuple[str, str], str] = {}
_profile_states_lock = threading.Lock()


def _read_profile_state(manager: Any, version: str) -> str:
    """:func:`profile_hook_only_state` without the fallback: read errors raise."""
    from .constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION

    raw = manager.get_raw_configuration(CONFIG_TYPE_CONFIG, version)
    if version != DEFAULT_VERSION and is_empty_profile_body(raw):
        version = DEFAULT_VERSION
        raw = manager.get_raw_configuration(CONFIG_TYPE_CONFIG, version)
    if not raw:
        logger.warning(
            "event=default_profile_missing setting=%s", REQUIRE_LAMBDA_HOOK_SETTING
        )
        return DEFAULT_PROFILE_MISSING
    config = manager.get_merged_configuration(version)
    if config is None:
        logger.warning(
            "event=profile_unresolved setting=%s version=%s",
            REQUIRE_LAMBDA_HOOK_SETTING,
            version,
        )
        return DEFAULT_PROFILE_MISSING
    return HOOK_ONLY_ON if requires_lambda_hook(config) else HOOK_ONLY_OFF


def profile_hook_only_state(manager: Any, version: str) -> str:
    """The hook-only state of profile ``version``, read with ``GetItem`` only.

    A profile with nothing stored of its own (no record, or a record with no
    settings, :func:`is_empty_profile_body`) is ``default`` in every respect, so
    ``default`` is read for it, as the Configuration page shows it and as its
    first save starts from. :data:`DEFAULT_PROFILE_MISSING` when ``default``
    itself cannot be found.

    A read that fails (a throttle, a network error) answers with the last state
    a read of this profile found in this process, however old, and
    :data:`POLICY_UNCONFIRMED` when none did. It never raises a read error, and
    it answers :data:`HOOK_ONLY_OFF` for a profile it could not read only when an
    earlier read of that profile found it.
    """
    key = (str(getattr(manager, "table_name", "") or ""), version)
    try:
        state = _read_profile_state(manager, version)
    except Exception as e:  # noqa: BLE001 - answered with the last known state, or refused
        with _profile_states_lock:
            known = _profile_states.get(key)
        logger.warning(
            "event=hook_only_state_unreadable setting=%s version=%s reason=%s "
            "answer=%s",
            REQUIRE_LAMBDA_HOOK_SETTING,
            version,
            type(e).__name__,
            known or POLICY_UNCONFIRMED,
        )
        return known or POLICY_UNCONFIRMED
    with _profile_states_lock:
        _profile_states[key] = state
    return state


def _read_active_state(table: str, region: Optional[str] = None) -> str:
    """The active profile's hook-only state, read with ``GetItem`` only.

    The active-profile pointer names the profile; that profile is then read by
    key and resolved against ``default`` (more ``GetItem`` calls,
    :func:`profile_hook_only_state`). No ``Scan``: without the pointer the answer
    is :data:`ACTIVE_PROFILE_UNKNOWN`. A failed read of the pointer is raised to
    :func:`active_profile_hook_only_state`, which answers with the last known
    state; a failed read of the profile is answered by
    :func:`profile_hook_only_state`.
    """
    from .configuration_manager import ConfigurationManager

    manager = ConfigurationManager(table_name=table, region=region)
    version = manager.active_version_from_pointer()
    if version is None:
        logger.warning(
            "event=active_profile_pointer_missing setting=%s: no active-profile "
            "pointer; features with no hook path are refused until a profile "
            "is activated",
            REQUIRE_LAMBDA_HOOK_SETTING,
        )
        return ACTIVE_PROFILE_UNKNOWN
    return profile_hook_only_state(manager, version)


def active_profile_hook_only_state(
    config_table_name: Optional[str] = None, region: Optional[str] = None
) -> str:
    """The active profile's state: :data:`HOOK_ONLY_ON`, :data:`HOOK_ONLY_OFF`, or why neither is known.

    ``region`` is the table's region; None (inside a Lambda) is the function's
    own ``AWS_REGION``.

    Reads ``config_table_name`` (default the ``CONFIGURATION_TABLE_NAME``
    environment variable), cached for :data:`ACTIVE_PROFILE_TTL_SECONDS`. A process
    with no configuration table (a local agent, a test) has no active profile and
    gets :data:`HOOK_ONLY_OFF` without any read. Only ``GetItem`` is ever called,
    so the per-request routes that use this cost a few key reads per cache window
    whatever the table holds.

    When the read fails (a throttle, a network error) the last known state is the
    answer, however long ago it was read, and it is reused for another window
    rather than read again on every request. With no state known, for example on
    a cold start, the answer is :data:`POLICY_UNCONFIRMED`, which is not cached,
    so the next request reads again. Besides those two, the answer may be
    :data:`ACTIVE_PROFILE_UNKNOWN` (no active-profile pointer) or
    :data:`DEFAULT_PROFILE_MISSING`; every answer but :data:`HOOK_ONLY_OFF` refuses.
    """
    import time

    from idp_common import deployment_env

    table = config_table_name or deployment_env.getenv("CONFIGURATION_TABLE_NAME", "")
    if not table:
        return HOOK_ONLY_OFF
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(table)
        if cached is not None and now < cached[0]:
            return cached[1]
        try:
            state = _read_active_state(table, region)
        except Exception as e:  # noqa: BLE001 - answered with the last known state, or refused
            known = cached[1] if cached is not None else None
            logger.warning(
                "event=active_profile_setting_unreadable setting=%s reason=%s "
                "answer=%s",
                REQUIRE_LAMBDA_HOOK_SETTING,
                type(e).__name__,
                known or POLICY_UNCONFIRMED,
            )
            if known is None:
                return POLICY_UNCONFIRMED
            state = known
        if state == POLICY_UNCONFIRMED:
            # The profile could not be read and nothing is known of it. Not
            # cached, and an earlier reading (of the profile that was active
            # before) is left as it was.
            return state
        _cache[table] = (now + ACTIVE_PROFILE_TTL_SECONDS, state)
        return state


def active_profile_requires_lambda_hook(
    config_table_name: Optional[str] = None,
) -> bool:
    """Whether the features with no hook path must be refused now.

    True when the active profile is hook-only, and when that is not known to be
    false: no active-profile pointer (:data:`ACTIVE_PROFILE_UNKNOWN`), no
    ``default`` profile (:data:`DEFAULT_PROFILE_MISSING`), or a read that failed
    with no earlier reading to fall back on (:data:`POLICY_UNCONFIRMED`).
    """
    return active_profile_hook_only_state(config_table_name) != HOOK_ONLY_OFF


def _feature_name(feature_key: Optional[str]) -> str:
    if not feature_key:
        return "This agent"
    name = REFUSED_FEATURES[feature_key].name
    return name[0].upper() + name[1:]


def _refusal(
    feature_key: Optional[str], config_table_name: Optional[str]
) -> Optional[HookOnlyFeatureRefused]:
    """The exception that refuses ``feature_key`` now, or None when it may run.

    The state is read once, so the refusal and its message come from the same
    reading. A state that is not :data:`HOOK_ONLY_OFF` refuses at once. For
    :data:`HOOK_ONLY_OFF`, which is either cached or needed no read,
    :func:`active_profile_requires_lambda_hook` is asked as well, so the
    predicate the rest of the stack uses has the last word.
    """
    state = active_profile_hook_only_state(config_table_name)
    if state == HOOK_ONLY_OFF and not active_profile_requires_lambda_hook(
        config_table_name
    ):
        return None
    logger.info(
        "event=hook_only_feature_refused feature=%s state=%s",
        feature_key or "agent",
        state,
    )
    if state == POLICY_UNCONFIRMED:
        return HookOnlyPolicyUnconfirmed(feature_key)
    return HookOnlyFeatureRefused(
        feature_key,
        pointer_missing=state == ACTIVE_PROFILE_UNKNOWN,
        default_missing=state == DEFAULT_PROFILE_MISSING,
    )


def refuse_if_active_profile_is_hook_only(
    feature_key: str, config_table_name: Optional[str] = None
) -> None:
    """Raise :class:`HookOnlyFeatureRefused` when the active profile is hook-only.

    Also when the stack has no active-profile pointer, with a message naming the
    remedy (activate a profile once), and :class:`HookOnlyPolicyUnconfirmed` (a
    subclass, saying to retry) when the profile could not be read and no earlier
    reading is known.
    """
    if feature_key not in REFUSED_FEATURES:
        raise KeyError(feature_key)
    refused = _refusal(feature_key, config_table_name)
    if refused is not None:
        raise refused


def job_profile_hook_only_state(
    version: Optional[str], region: Optional[str] = None
) -> str:
    """The hook-only state of the profile a pipeline job runs under.

    The active profile's state (:func:`active_profile_hook_only_state`) when the
    job names no profile, else that profile's (:func:`profile_hook_only_state`).
    With no configuration table there is no profile to read, as on the other
    routes, so the answer is :data:`HOOK_ONLY_OFF`. ``region`` is the
    configuration table's region; the pipeline's Lambda steps leave it unset,
    which reads the table in the function's own region.
    """
    if not version:
        return active_profile_hook_only_state(region=region)
    from .configuration_manager import ConfigurationManager

    try:
        manager = ConfigurationManager(region=region)
    except ValueError:  # no configuration table name: no profile to read
        return HOOK_ONLY_OFF
    return profile_hook_only_state(manager, version)


#: The refusal of a pipeline step whose job profile is hook-only.
JOB_PROFILE_REFUSAL_MESSAGE = (
    "{name} did not run for configuration profile '{version}': it is hook-only "
    f"({REQUIRE_LAMBDA_HOOK_SETTING}: true) and this feature's model calls cannot "
    "go through a LambdaHook."
)


def refuse_if_job_profile_is_hook_only(
    feature_key: str, version: Optional[str], region: Optional[str] = None
) -> None:
    """Refuse one step of a refused feature's pipeline job whose profile is hook-only.

    For a job that was allowed to start (its route refused a hook-only profile
    then) and whose profile was made hook-only while it ran. Each step that calls
    a model checks before it does, so a profile changed mid-job stops at the next
    such step. The job's own profile is checked, and then the active one, as the
    route checks both.

    Raises :class:`HookOnlyPolicyUnconfirmed` (retryable) when the state cannot be
    read and none is known, and :class:`HookOnlyFeatureRefused` for every other
    state but :data:`HOOK_ONLY_OFF`, each with its own message.
    """
    if feature_key not in REFUSED_FEATURES:
        raise KeyError(feature_key)
    state = job_profile_hook_only_state(version, region=region)
    if state != HOOK_ONLY_OFF:
        logger.info(
            "event=hook_only_feature_refused feature=%s state=%s target=job_profile",
            feature_key,
            state,
        )
    if state == POLICY_UNCONFIRMED:
        raise HookOnlyPolicyUnconfirmed(feature_key)
    if state == ACTIVE_PROFILE_UNKNOWN:
        raise HookOnlyFeatureRefused(feature_key, pointer_missing=True)
    if state == DEFAULT_PROFILE_MISSING:
        raise HookOnlyFeatureRefused(feature_key, default_missing=True)
    if state != HOOK_ONLY_OFF:
        raise HookOnlyFeatureRefused(
            feature_key,
            message=JOB_PROFILE_REFUSAL_MESSAGE.format(
                name=_feature_name(feature_key), version=version or "active"
            ),
        )
    refuse_if_active_profile_is_hook_only(feature_key)


def refuse_direct_agent_if_active_profile_is_hook_only(
    config_table_name: Optional[str] = None,
) -> None:
    """The backstop: raise :class:`HookOnlyFeatureRefused` for any Bedrock agent.

    Called where every Strands agent's Bedrock model is built, so an agent a
    route did not refuse (a new one, or one reached by a path the route checks do
    not cover) still makes no direct call while the active profile is hook-only,
    or while that cannot be confirmed (:class:`HookOnlyPolicyUnconfirmed`).
    """
    refused = _refusal(None, config_table_name)
    if refused is not None:
        raise refused


def refuse_direct_agent_model_for_hook_only_profile(config: Any, model_id: str) -> None:
    """Raise :class:`HookOnlyFeatureRefused` when ``config`` is hook-only and ``model_id`` is not the hook.

    For a Strands agent built for one known profile (agentic extraction and
    agentic policy discovery), rather than for the active one
    :func:`refuse_direct_agent_if_active_profile_is_hook_only` reads.
    Multi-document discovery's analysis agent does not use this: its handler
    refuses the job's profile whatever the model, through
    :func:`profile_hook_only_state`. The save-time check already refuses a hook-only profile whose model
    settings name Bedrock, so this is reached only by a profile stored without
    that check; it is here so that such a profile still makes no direct call.
    """
    if model_id == LAMBDA_HOOK_MODEL or not requires_lambda_hook(config):
        return
    logger.info(
        "event=hook_only_feature_refused feature=agent model_id=%s state=profile",
        model_id,
    )
    raise HookOnlyFeatureRefused(
        None, message=DIRECT_AGENT_MODEL_MESSAGE.format(model_id=model_id)
    )


def reset_cache() -> None:
    """Forget every cached reading (tests, and a process that just activated one)."""
    with _cache_lock:
        _cache.clear()
    with _profile_states_lock:
        _profile_states.clear()


# ---------------------------------------------------------------------------
# For the Configuration page
# ---------------------------------------------------------------------------


def hook_only_policy_as_dict() -> dict[str, Any]:
    """The rules the Configuration page applies, as JSON-serialisable data.

    ``scripts/generate_hook_only_policy.py`` writes this to
    ``src/ui/src/constants/hook-only-policy.json``, and a test fails when the two
    differ.
    """
    return {
        "setting": REQUIRE_LAMBDA_HOOK_SETTING,
        "lambdaHookModel": LAMBDA_HOOK_MODEL,
        "hookableSettings": {
            path: {"hookField": s.hook_field, "step": s.step}
            for path, s in sorted(HOOKABLE_SETTINGS.items())
        },
        "hookableSchemaKeys": sorted(HOOKABLE_SCHEMA_KEYS),
        "emptyAllowed": sorted(EMPTY_IS_NOT_A_BEDROCK_CALL),
        "uncoveredSettings": {
            path: {
                "reason": UNCOVERED_MODEL_SETTINGS[path].reason,
                **asdict(HOOK_ONLY_TREATMENT[path]),
            }
            for path in sorted(UNCOVERED_MODEL_SETTINGS)
        },
        "refusedFeatures": {
            k: {"name": f.name, "settings": list(f.settings)}
            for k, f in sorted(REFUSED_FEATURES.items())
        },
        "rejectedOptions": {
            k: {
                "setting": o.when.setting,
                "values": list(o.when.values),
                "reason": o.reason,
            }
            for k, o in sorted(REJECTED_OPTIONS.items())
        },
    }
