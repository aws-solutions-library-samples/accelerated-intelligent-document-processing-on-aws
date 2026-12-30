# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Hook-only profiles (#2611): ``model_routing.require_lambda_hook``.

A hook-only profile must send every model call it selects through a LambdaHook.
The rules live in ``idp_common.config.hook_only`` and are derived from the
LambdaHook coverage inventory (``lambda_hook_coverage``), so these tests derive
their cases from that inventory too rather than restating it: every hookable
setting is driven, every uncovered entry must have a treatment, and the policy
file the web UI reads must be what the library says now.

The save paths are exercised for real: ``ConfigurationManager`` against moto (the
API and web UI path) and ``merge_utils.validate_config`` (``idp-cli
config-validate`` and ``config-upload``). With the setting off nothing changes,
which is asserted on the same profiles.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from idp_common.config import hook_only
from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION
from idp_common.config.hook_only import (
    EMPTY_IS_NOT_A_BEDROCK_CALL,
    HOOK_ONLY_TREATMENT,
    NOT_CHECKED,
    REFUSED_FEATURES,
    REJECTED_OPTIONS,
    USED_ONLY_WHEN,
    HookOnlyFeatureRefused,
    HookOnlyProfileError,
    hook_only_violations,
    override_violations,
    reject_hook_only_violations,
)
from idp_common.config.lambda_hook_coverage import (
    HOOKABLE_SCHEMA_KEYS,
    HOOKABLE_SETTINGS,
    LAMBDA_HOOK_MODEL,
    UNCOVERED_MODEL_FEATURES,
    UNCOVERED_MODEL_SETTINGS,
)
from idp_common.config.merge_utils import merge_config_with_defaults, validate_config
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[5]
ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"
BEDROCK = "us.anthropic.claude-sonnet-4-6"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _set(config: dict, path: str, value: Any) -> None:
    node = config
    parts = path.split(".")
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    node[parts[-1]] = value


def _get(config: dict, path: str) -> Any:
    node: Any = config
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _defaults(require: bool = True) -> dict:
    cfg = merge_config_with_defaults({})
    cfg = IDPConfig.model_validate(cfg).model_dump(mode="python")
    _set(cfg, "model_routing.require_lambda_hook", require)
    return cfg


def _satisfy_use_conditions(cfg: dict, path: str) -> None:
    """Make every condition under which ``path`` makes a call hold."""
    for condition in USED_ONLY_WHEN.get(path, ()):
        if condition.negate:
            current = _get(cfg, condition.setting)
            if current in condition.values:
                _set(cfg, condition.setting, "separate")
        else:
            _set(cfg, condition.setting, condition.values[0])


def _compliant() -> dict:
    """The shipped defaults, hook-only, with every hookable setting on the hook."""
    cfg = _defaults()
    for path, setting in HOOKABLE_SETTINGS.items():
        _set(cfg, path, LAMBDA_HOOK_MODEL)
        _set(cfg, setting.hook_field, ARN)
    return cfg


def _checked_settings() -> list[str]:
    return sorted(p for p in HOOKABLE_SETTINGS if p not in NOT_CHECKED)


def _semantic_class(own_model: str | None = None) -> dict:
    method_config = {} if own_model is None else {"model_id": own_model}
    return {
        "$id": "Invoice",
        "type": "object",
        "x-aws-idp-document-type": "Invoice",
        "properties": {
            "vendor": {
                "type": "string",
                "x-aws-idp-evaluation-method": "SEMANTIC",
                "x-aws-idp-evaluation-method-config": method_config,
            }
        },
    }


# ---------------------------------------------------------------------------
# Every inventory entry has a treatment (the closure that keeps UI, validation
# and the coverage test in step as hook support grows)
# ---------------------------------------------------------------------------


def _untreated(settings, features, treatments) -> set[str]:
    return (set(settings) | set(features)) ^ set(treatments)


def test_every_uncovered_inventory_entry_has_exactly_one_treatment():
    assert UNCOVERED_MODEL_SETTINGS and UNCOVERED_MODEL_FEATURES
    assert not _untreated(
        UNCOVERED_MODEL_SETTINGS, UNCOVERED_MODEL_FEATURES, HOOK_ONLY_TREATMENT
    )


def test_a_new_uncovered_entry_without_a_treatment_is_caught():
    """The closure above goes red on a model call nobody decided about."""
    features = dict(UNCOVERED_MODEL_FEATURES)
    features["new_agent"] = object()
    assert _untreated(UNCOVERED_MODEL_SETTINGS, features, HOOK_ONLY_TREATMENT) == {
        "new_agent"
    }
    # ...and on a treatment whose entry has since become hookable.
    treatments = dict(HOOK_ONLY_TREATMENT)
    treatments["chat.model"] = object()
    assert _untreated(
        UNCOVERED_MODEL_SETTINGS, UNCOVERED_MODEL_FEATURES, treatments
    ) == {"chat.model"}


def test_every_treatment_reference_resolves():
    for key, treatment in HOOK_ONLY_TREATMENT.items():
        if treatment.kind == "refused_feature":
            assert treatment.ref in REFUSED_FEATURES, key
        elif treatment.kind == "rejected_option":
            assert treatment.ref == key and key in REJECTED_OPTIONS, key
        else:
            assert treatment.reason, key
    referenced = {
        t.ref for t in HOOK_ONLY_TREATMENT.values() if t.kind == "refused_feature"
    }
    assert referenced == set(REFUSED_FEATURES)
    assert set(REJECTED_OPTIONS) <= set(UNCOVERED_MODEL_FEATURES)


def test_rule_tables_name_only_hookable_settings_and_real_fields():
    for table in (USED_ONLY_WHEN, NOT_CHECKED, EMPTY_IS_NOT_A_BEDROCK_CALL):
        assert set(table) <= set(HOOKABLE_SETTINGS)
    defaults = _defaults()
    conditions = [c for cs in USED_ONLY_WHEN.values() for c in cs]
    conditions += [o.when for o in REJECTED_OPTIONS.values()]
    for condition in conditions:
        head = condition.setting.split(".")[0]
        assert head in IDPConfig.model_fields, condition.setting
        assert _get(defaults, condition.setting) is not None, condition.setting
    for feature in REFUSED_FEATURES.values():
        for path in feature.settings:
            assert path in HOOKABLE_SETTINGS or path in UNCOVERED_MODEL_SETTINGS


# ---------------------------------------------------------------------------
# The setting off: nothing changes (acceptance criterion 4)
# ---------------------------------------------------------------------------


def _offending_profiles() -> list[dict]:
    bad = _defaults(require=False)
    _set(bad, "use_aws_blueprints", True)
    _set(bad, "ocr.backend", "bda")
    _set(bad, "extraction.mode", "advanced")
    bad["classes"] = [
        {**_semantic_class(BEDROCK), "x-aws-idp-extraction-model": BEDROCK}
    ]
    return [_defaults(require=False), bad, merge_config_with_defaults({})]


@pytest.mark.parametrize("profile", _offending_profiles())
def test_with_the_setting_off_nothing_is_refused(profile):
    assert hook_only_violations(profile) == []
    reject_hook_only_violations(profile)
    ConfigurationManager._reject_hook_only_violations(IDPConfig.model_validate(profile))


# ---------------------------------------------------------------------------
# Settings a routing rule overrides for a run
# ---------------------------------------------------------------------------


def _with_run_from(cfg: dict, overrides: dict, profile: str = "") -> dict:
    action = {"type": "run_from", "start_at": "extraction", "overrides": overrides}
    if profile:
        action["profile"] = profile
    _set(
        cfg,
        "routing.tables",
        [{"id": "review-routing", "rules": [{"id": "escalate", "actions": [action]}]}],
    )
    return cfg


def test_an_override_that_names_a_bedrock_model_is_refused():
    """The rule changes this profile's own model for a run, so it is checked here."""
    cfg = _with_run_from(_compliant(), {"extraction.model": BEDROCK})

    (violation,) = hook_only_violations(cfg)

    assert violation.setting == "routing.tables[review-routing]"
    assert "rule 'escalate'" in violation.message
    assert f"extraction.model is '{BEDROCK}'" in violation.message
    with pytest.raises(ConfigurationValidationError, match="rule 'escalate'"):
        ConfigurationManager._reject_hook_only_violations(IDPConfig.model_validate(cfg))


def test_the_default_outcomes_overrides_are_checked():
    cfg = _compliant()
    action = {
        "type": "run_from",
        "start_at": "extraction",
        "overrides": {"extraction.model": BEDROCK},
    }
    _set(cfg, "routing.tables", [{"id": "t", "default_outcome": {"actions": [action]}}])

    (violation,) = hook_only_violations(cfg)

    assert "the default outcome" in violation.message


@pytest.mark.parametrize(
    "overrides",
    [{"extraction.model": LAMBDA_HOOK_MODEL}, {"extraction.temperature": 0.2}],
)
def test_an_override_that_keeps_the_hook_is_accepted(overrides):
    assert hook_only_violations(_with_run_from(_compliant(), overrides)) == []


@pytest.mark.parametrize("where", ["rules", "default_outcome"])
def test_an_override_action_is_checked_as_a_run_from_is(where):
    """An ``override`` changes the steps still to run of the run in progress."""
    outcome = {
        "actions": [{"type": "override", "overrides": {"extraction.model": BEDROCK}}]
    }
    table = {"id": "escalate", "stage": "post_classification"}
    if where == "rules":
        table["rules"] = [{"id": "long", **outcome}]
    else:
        table["default_outcome"] = outcome
    cfg = _compliant()
    _set(cfg, "routing.tables", [table])

    (violation,) = hook_only_violations(cfg)

    assert violation.setting == "routing.tables[escalate]"
    assert f"extraction.model is '{BEDROCK}'" in violation.message
    with pytest.raises(ConfigurationValidationError, match="escalate"):
        ConfigurationManager._reject_hook_only_violations(IDPConfig.model_validate(cfg))


def test_an_override_for_another_profile_is_not_this_profiles():
    cfg = _with_run_from(_compliant(), {"extraction.model": BEDROCK}, profile="open")

    assert hook_only_violations(cfg) == []


def test_only_what_the_overrides_add_is_reported():
    cfg = _compliant()
    _set(cfg, "summarization.model", BEDROCK)

    assert override_violations(cfg, {"extraction.top_k": 5}) == []
    (added,) = override_violations(cfg, {"extraction.model": BEDROCK})
    assert added.setting == "extraction.model"
    # The profile given is not changed.
    assert _get(cfg, "extraction.model") == LAMBDA_HOOK_MODEL


@pytest.mark.parametrize("profile", _offending_profiles())
def test_with_the_setting_off_validate_config_is_unchanged(profile):
    result = validate_config(copy.deepcopy(profile))
    assert not [e for e in result["errors"] if e.startswith("Hook-only profile")]


# ---------------------------------------------------------------------------
# The setting on
# ---------------------------------------------------------------------------


def test_a_profile_with_every_hookable_setting_on_the_hook_is_accepted():
    assert hook_only_violations(_compliant()) == []


def test_string_flag_is_read_as_a_flag():
    cfg = _defaults(require=False)
    _set(cfg, "model_routing.require_lambda_hook", "true")
    assert hook_only.requires_lambda_hook(cfg)
    assert hook_only_violations(cfg)
    _set(cfg, "model_routing.require_lambda_hook", "false")
    assert not hook_only.requires_lambda_hook(cfg)
    assert hook_only_violations(cfg) == []


def test_the_shipped_defaults_are_refused_naming_each_bedrock_setting():
    cfg = _defaults()
    found = {v.setting for v in hook_only_violations(cfg)}
    expected = set()
    for path in _checked_settings():
        if not all(hook_only._holds(cfg, c) for c in USED_ONLY_WHEN.get(path, ())):
            continue
        value = _get(cfg, path)
        if path == "evaluation.semantic_method.model_id":
            continue  # no SEMANTIC field in the defaults
        if not value and path in EMPTY_IS_NOT_A_BEDROCK_CALL:
            continue
        expected.add(path)
    assert expected, "the defaults name Bedrock models, so this must not be empty"
    assert found == expected


@pytest.mark.parametrize("path", _checked_settings())
def test_each_hookable_setting_on_bedrock_is_refused_by_name(path):
    cfg = _compliant()
    _satisfy_use_conditions(cfg, path)
    if path == "evaluation.semantic_method.model_id":
        cfg["classes"] = [_semantic_class()]
    _set(cfg, path, BEDROCK)
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == [path]
    assert path in violations[0].message and BEDROCK in violations[0].message


@pytest.mark.parametrize("path", _checked_settings())
def test_each_hookable_setting_on_the_hook_with_no_arn_is_refused(path):
    cfg = _compliant()
    _satisfy_use_conditions(cfg, path)
    if path == "evaluation.semantic_method.model_id":
        cfg["classes"] = [_semantic_class()]
    hook_field = HOOKABLE_SETTINGS[path].hook_field
    _set(cfg, hook_field, "")
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == [hook_field]
    assert path in violations[0].message


def test_a_shared_hook_field_is_named_once():
    cfg = _compliant()
    _set(cfg, "extraction.validation.fail_action", "escalate")
    _set(cfg, "extraction.model_lambda_hook_arn", None)
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == ["extraction.model_lambda_hook_arn"]
    assert "extraction.model," in violations[0].message
    assert "extraction.validation.escalation_model" in violations[0].message


@pytest.mark.parametrize("path", sorted(EMPTY_IS_NOT_A_BEDROCK_CALL))
def test_an_empty_escalation_model_is_not_a_bedrock_call(path):
    cfg = _compliant()
    _satisfy_use_conditions(cfg, path)
    _set(cfg, path, None)
    assert hook_only_violations(cfg) == []


@pytest.mark.parametrize("path", sorted(NOT_CHECKED))
def test_settings_of_turned_off_features_are_not_checked(path):
    cfg = _compliant()
    _set(cfg, path, BEDROCK)
    assert hook_only_violations(cfg) == []


@pytest.mark.parametrize(
    ("path", "unused"),
    [
        (path, condition)
        for path, conditions in USED_ONLY_WHEN.items()
        for condition in conditions
    ],
)
def test_a_setting_whose_call_cannot_be_made_is_not_checked(path, unused):
    cfg = _compliant()
    _satisfy_use_conditions(cfg, path)
    _set(cfg, path, BEDROCK)
    assert hook_only_violations(cfg), "used: refused"
    if unused.negate:
        _set(cfg, unused.setting, unused.values[0])
    else:
        _set(cfg, unused.setting, "__not_" + str(unused.values[0]))
    assert hook_only_violations(cfg) == []


# Acceptance criterion 1, by name.


def test_agentic_extraction_on_a_bedrock_model_is_refused_and_on_the_hook_accepted():
    cfg = _compliant()
    _set(cfg, "extraction.mode", "advanced")
    assert hook_only_violations(cfg) == []
    _set(cfg, "extraction.model", BEDROCK)
    assert [v.setting for v in hook_only_violations(cfg)] == ["extraction.model"]


def test_semantic_evaluation_without_a_hooked_model_is_refused():
    cfg = _compliant()
    cfg["classes"] = [_semantic_class()]
    _set(cfg, "evaluation.semantic_method.model_id", "")
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == ["evaluation.semantic_method.model_id"]
    assert "classes[Invoice].properties.vendor" in violations[0].message
    _set(cfg, "evaluation.semantic_method.model_id", LAMBDA_HOOK_MODEL)
    assert hook_only_violations(cfg) == []


def test_a_semantic_field_naming_its_own_bedrock_model_is_refused_by_location():
    cfg = _compliant()
    cfg["classes"] = [_semantic_class(own_model="amazon.titan-embed-text-v2:0")]
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == [
        "classes[Invoice].properties.vendor.x-aws-idp-evaluation-method-config.model_id"
    ]


def test_embeddings_classification_without_the_hook_is_refused():
    path = "classification.split_then_classify.section_classification.embeddings.model"
    cfg = _compliant()
    _satisfy_use_conditions(cfg, path)
    _set(cfg, path, "")
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == [path]
    assert "default Bedrock model" in violations[0].message


@pytest.mark.parametrize("key", sorted(HOOKABLE_SCHEMA_KEYS))
def test_each_bedrock_schema_model_override_is_refused_by_name(key):
    cfg = _compliant()
    container, _, member = key.partition(".")
    value: Any = {member: BEDROCK} if member else BEDROCK
    cls = {
        "$id": "Invoice",
        "type": "object",
        "properties": {"total": {"type": "string"}},
    }
    if member:
        cls["properties"]["total"][container] = value
        where = f"classes[Invoice].properties.total.{key}"
    else:
        cls[container] = value
        where = f"classes[Invoice].{key}"
    cfg["classes"] = [cls]
    violations = hook_only_violations(cfg)
    assert [v.setting for v in violations] == [where]
    # LambdaHook and empty are allowed.
    for allowed in (LAMBDA_HOOK_MODEL, ""):
        if member:
            cls["properties"]["total"][container] = {member: allowed}
        else:
            cls[container] = allowed
        assert hook_only_violations(cfg) == []


@pytest.mark.parametrize("key", sorted(REJECTED_OPTIONS))
def test_each_option_with_no_hook_path_is_refused(key):
    option = REJECTED_OPTIONS[key]
    cfg = _compliant()
    _set(cfg, option.when.setting, option.when.values[0])
    violations = hook_only_violations(cfg)
    assert option.when.setting in [v.setting for v in violations]
    message = next(v.message for v in violations if v.setting == option.when.setting)
    assert UNCOVERED_MODEL_FEATURES[key].name in message


def test_blueprint_mode_read_from_its_old_name_and_as_a_string():
    cfg = _compliant()
    cfg.pop("use_aws_blueprints", None)
    cfg["use_bda"] = "true"
    assert "use_aws_blueprints" in [v.setting for v in hook_only_violations(cfg)]


def test_the_refusal_names_every_offending_setting():
    cfg = _defaults()
    _set(cfg, "use_aws_blueprints", True)
    with pytest.raises(HookOnlyProfileError) as excinfo:
        reject_hook_only_violations(cfg)
    text = str(excinfo.value)
    assert "model_routing.require_lambda_hook" in text
    for violation in excinfo.value.violations:
        assert violation.setting in text
    assert isinstance(excinfo.value, ValueError)


# ---------------------------------------------------------------------------
# The save paths
# ---------------------------------------------------------------------------


def test_validate_config_reports_each_violation_as_an_error():
    """`idp-cli config-validate` and `config-upload` (acceptance criterion 2)."""
    user = {
        "model_routing": {"require_lambda_hook": True},
        "extraction": {"model": BEDROCK},
    }
    result = validate_config(user)
    assert result["valid"] is False
    errors = [e for e in result["errors"] if e.startswith("Hook-only profile")]
    assert any("extraction.model is" in e for e in errors), errors
    assert len(errors) == len(hook_only_violations(result["merged_config"]))


TABLE = "hook-only-config-table"
BUCKET = "hook-only-config-bucket"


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
            IDPConfig.model_validate(_defaults(require=False)),
            version=DEFAULT_VERSION,
        )
        # What every deploy now does (UpdateDefaultConfig).
        assert mgr.ensure_active_pointer() == DEFAULT_VERSION
        hook_only.reset_cache()
        yield mgr
        hook_only.reset_cache()


def _listed(mgr, version):
    return next(v for v in mgr.list_config_versions() if v["versionName"] == version)


def test_the_api_save_refuses_turning_hook_only_on_over_bedrock_models(manager):
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.handle_update_custom_configuration(
            {"model_routing": {"require_lambda_hook": True}}, DEFAULT_VERSION
        )
    for path in ("extraction.model", "classification.combined.llm.model"):
        assert path in str(excinfo.value)
    stored = manager._get_full_config_for_version(DEFAULT_VERSION)
    assert stored is not None and stored.model_routing.require_lambda_hook is False
    assert _listed(manager, DEFAULT_VERSION)["requireLambdaHook"] is False


@pytest.mark.parametrize("mode", ["update", "save_as_version", "save_as_default"])
def test_every_write_mode_refuses_a_violating_hook_only_profile(manager, mode):
    body = _defaults()
    kwargs: dict = {}
    if mode == "save_as_version":
        body["saveAsVersion"] = True
    if mode == "save_as_default":
        body["saveAsDefault"] = True
    with pytest.raises(ConfigurationValidationError):
        manager.handle_update_custom_configuration(body, "p1", **kwargs)


def test_a_compliant_hook_only_profile_saves_and_is_listed_as_hook_only(manager):
    body = _compliant()
    body["saveAsVersion"] = True
    assert manager.handle_update_custom_configuration(body, "hooked")
    assert _listed(manager, "hooked")["requireLambdaHook"] is True
    assert _listed(manager, DEFAULT_VERSION)["requireLambdaHook"] is False
    # A later save that puts one setting back on Bedrock is refused, naming it.
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.handle_update_custom_configuration(
            {"summarization": {"model": BEDROCK}}, "hooked"
        )
    assert "summarization.model" in str(excinfo.value)
    # Turning the setting off accepts the same change, as before.
    assert manager.handle_update_custom_configuration(
        {
            "model_routing": {"require_lambda_hook": False},
            "summarization": {"model": BEDROCK},
        },
        "hooked",
    )
    assert _listed(manager, "hooked")["requireLambdaHook"] is False


def test_reset_to_default_is_not_refused(manager):
    """The escape hatch: it copies `default`, which was checked when it was saved."""
    body = _compliant()
    body["saveAsVersion"] = True
    manager.handle_update_custom_configuration(body, "hooked")
    assert manager.handle_update_custom_configuration(
        {"resetToDefault": True}, "hooked"
    )


# ---------------------------------------------------------------------------
# Route refusals read the active profile
# ---------------------------------------------------------------------------


def test_route_refusal_follows_the_active_profile(manager):
    assert hook_only.active_profile_requires_lambda_hook() is False
    hook_only.refuse_if_active_profile_is_hook_only("quick_start")

    body = _compliant()
    body["saveAsVersion"] = True
    manager.handle_update_custom_configuration(body, "hooked")
    manager.activate_version("hooked")
    hook_only.reset_cache()

    assert hook_only.active_profile_requires_lambda_hook() is True
    for key in REFUSED_FEATURES:
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            hook_only.refuse_if_active_profile_is_hook_only(key)
        assert excinfo.value.feature_key == key
        assert "hook-only" in str(excinfo.value)
        assert str(excinfo.value) == hook_only.refusal_message(key)
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_direct_agent_if_active_profile_is_hook_only()
    assert str(excinfo.value) == hook_only.AGENT_REFUSAL_MESSAGE

    manager.activate_version(DEFAULT_VERSION)
    hook_only.reset_cache()
    hook_only.refuse_if_active_profile_is_hook_only("quick_start")
    hook_only.refuse_direct_agent_if_active_profile_is_hook_only()


def test_route_refusal_is_cached_for_a_short_window(manager, monkeypatch):
    calls = []
    real = hook_only.requires_lambda_hook

    def counting(config):
        calls.append(1)
        return real(config)

    monkeypatch.setattr(hook_only, "requires_lambda_hook", counting)
    hook_only.reset_cache()
    hook_only.active_profile_requires_lambda_hook()
    hook_only.active_profile_requires_lambda_hook()
    assert len(calls) == 1
    assert 0 < hook_only.ACTIVE_PROFILE_TTL_SECONDS <= 60


def _no_scan(monkeypatch):
    """Fail the test on any scan of the configuration table."""
    scans = []

    def refuse(self, *args, **kwargs):
        scans.append(1)
        raise AssertionError("the per-request read scanned the configuration table")

    monkeypatch.setattr(ConfigurationManager, "list_config_versions", refuse)
    return scans


def test_the_route_check_reads_only_by_key(manager, monkeypatch):
    body = _compliant()
    body["saveAsVersion"] = True
    assert manager.handle_update_custom_configuration(body, "hooked")
    manager.activate_version("hooked")
    scans = _no_scan(monkeypatch)
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON
    assert scans == []


def test_without_the_pointer_features_are_refused_naming_the_remedy(
    manager, monkeypatch
):
    """Never wrong in the direction of letting a hook-only profile call Bedrock:
    without the pointer the active profile cannot be read by key, so the
    features are refused rather than the table scanned."""
    from idp_common.config.constants import ACTIVE_POINTER_KEY

    manager.table.delete_item(Key={"Configuration": ACTIVE_POINTER_KEY})
    scans = _no_scan(monkeypatch)
    hook_only.reset_cache()

    assert (
        hook_only.active_profile_hook_only_state() == hook_only.ACTIVE_PROFILE_UNKNOWN
    )
    assert hook_only.active_profile_requires_lambda_hook() is True
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_if_active_profile_is_hook_only("quick_start")
    assert excinfo.value.pointer_missing is True
    assert "Activate a configuration profile once" in str(excinfo.value)
    assert str(excinfo.value).startswith("Quick Start is turned off")
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_direct_agent_if_active_profile_is_hook_only()
    assert "Activate a configuration profile once" in str(excinfo.value)
    assert scans == []


# ---------------------------------------------------------------------------
# A failed read (#2765): the last known state, else a retryable refusal
# ---------------------------------------------------------------------------


def _throttle():
    from botocore.exceptions import ClientError

    return ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}},
        "GetItem",
    )


class _Reads:
    """Breaks the pointer read, the profile read, or both, while ``broken``."""

    def __init__(self, monkeypatch):
        self.broken: set[str] = set()
        self.pointer_reads = 0
        real_pointer = ConfigurationManager.active_version_from_pointer
        real_raw = ConfigurationManager.get_raw_configuration

        def pointer(mgr):
            self.pointer_reads += 1
            if "pointer" in self.broken:
                raise _throttle()
            return real_pointer(mgr)

        def raw(mgr, config_type, version):
            if "profile" in self.broken:
                raise _throttle()
            return real_raw(mgr, config_type, version)

        monkeypatch.setattr(
            ConfigurationManager, "active_version_from_pointer", pointer
        )
        monkeypatch.setattr(ConfigurationManager, "get_raw_configuration", raw)


@pytest.fixture
def clock(monkeypatch):
    import time

    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    return now


def _activate_hooked(manager):
    body = _compliant()
    body["saveAsVersion"] = True
    assert manager.handle_update_custom_configuration(body, "hooked")
    manager.activate_version("hooked")


@pytest.mark.parametrize("which", ["pointer", "profile"])
def test_a_read_error_with_no_known_state_refuses_retryably(
    manager, monkeypatch, which
):
    """Nothing is known (a cold start): the feature does not run, and the refusal
    is told apart from a hook-only one and says to retry."""
    reads = _Reads(monkeypatch)
    reads.broken = {which}
    hook_only.reset_cache()

    assert hook_only.active_profile_hook_only_state() == hook_only.POLICY_UNCONFIRMED
    assert hook_only.active_profile_requires_lambda_hook() is True
    for key in REFUSED_FEATURES:
        with pytest.raises(hook_only.HookOnlyPolicyUnconfirmed) as excinfo:
            hook_only.refuse_if_active_profile_is_hook_only(key)
        assert isinstance(excinfo.value, HookOnlyFeatureRefused)
        assert excinfo.value.feature_key == key
        assert excinfo.value.retry_later is True
        assert "could not confirm the model-routing policy" in str(excinfo.value)
        assert str(excinfo.value).endswith("retry.")
        assert "is hook-only" not in str(excinfo.value)
    with pytest.raises(hook_only.HookOnlyPolicyUnconfirmed):
        hook_only.refuse_direct_agent_if_active_profile_is_hook_only()


def test_an_unconfirmed_state_is_not_cached(manager, monkeypatch, clock):
    """The next request reads again, so a retry succeeds as soon as the read does."""
    reads = _Reads(monkeypatch)
    reads.broken = {"pointer"}
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.POLICY_UNCONFIRMED
    reads.broken = set()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF
    hook_only.refuse_if_active_profile_is_hook_only("quick_start")


@pytest.mark.parametrize("which", ["pointer", "profile"])
def test_a_read_error_with_a_fresh_state_uses_it(manager, monkeypatch, clock, which):
    """Within the window nothing is read; a direct read of the profile (the
    multi-document target check, which has no window) uses its last state too."""
    _activate_hooked(manager)
    reads = _Reads(monkeypatch)
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON
    reads.broken = {which}
    clock[0] += 1
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON
    assert hook_only.profile_hook_only_state(manager, "hooked") == (
        hook_only.HOOK_ONLY_ON
    )


@pytest.mark.parametrize("which", ["pointer", "profile"])
def test_a_read_error_with_an_expired_state_uses_it(manager, monkeypatch, clock, which):
    """A deployment with no hook-only profile keeps working through a throttle
    once any reading has succeeded, however long ago."""
    reads = _Reads(monkeypatch)
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF
    reads.broken = {which}
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS * 100
    before = reads.pointer_reads
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF
    assert reads.pointer_reads == before + 1, "an expired state is read again first"
    hook_only.refuse_if_active_profile_is_hook_only("quick_start")
    hook_only.refuse_direct_agent_if_active_profile_is_hook_only()
    # The fallback is reused for a window, not re-read on every request.
    assert reads.pointer_reads == before + 1


@pytest.mark.parametrize("which", ["pointer", "profile"])
def test_a_hook_only_state_under_a_read_error_still_refuses_as_hook_only(
    manager, monkeypatch, clock, which
):
    _activate_hooked(manager)
    reads = _Reads(monkeypatch)
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON
    reads.broken = {which}
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS + 1
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_if_active_profile_is_hook_only("quick_start")
    assert type(excinfo.value) is HookOnlyFeatureRefused
    assert str(excinfo.value) == hook_only.refusal_message("quick_start")
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_direct_agent_if_active_profile_is_hook_only()
    assert type(excinfo.value) is HookOnlyFeatureRefused


def test_a_successful_read_after_an_expired_state_replaces_it(
    manager, monkeypatch, clock
):
    reads = _Reads(monkeypatch)
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF
    reads.broken = {"pointer"}
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS + 1
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF

    _activate_hooked(manager)
    reads.broken = set()
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS + 1
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON
    # And the refreshed state is the one a later failed read falls back on.
    reads.broken = {"pointer", "profile"}
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS + 1
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON


def test_the_last_state_is_per_profile(manager, monkeypatch, clock):
    """A profile newly made active whose read fails is not answered with the
    state of the profile that was active before."""
    reads = _Reads(monkeypatch)
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF
    manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(notes="p"), version="p")
    manager.activate_version("p")
    reads.broken = {"profile"}
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS + 1
    assert hook_only.active_profile_hook_only_state() == hook_only.POLICY_UNCONFIRMED
    assert hook_only.profile_hook_only_state(manager, "p") == (
        hook_only.POLICY_UNCONFIRMED
    )
    assert hook_only.profile_hook_only_state(manager, DEFAULT_VERSION) == (
        hook_only.HOOK_ONLY_OFF
    )


def test_an_unconfirmed_refusal_is_transient_for_step_functions():
    """``retry_later`` is the verdict ``is_transient_error`` reads, so a Step
    Functions task re-raises the unconfirmed refusal as ``TransientError`` and
    retries it, and does not retry the hook-only refusal."""
    from idp_common.utils.transient_errors import is_transient_error

    assert is_transient_error(hook_only.HookOnlyPolicyUnconfirmed("quick_start"))
    assert not is_transient_error(HookOnlyFeatureRefused("quick_start"))


@pytest.mark.parametrize(
    ("body", "empty"),
    [
        (None, True),
        ({}, True),
        ({"config_format_version": "0.10"}, True),
        ({"_config_format": "full", "managed": False}, True),
        ({"notes": "x"}, False),
        ({"model_routing": {"require_lambda_hook": False}}, False),
    ],
)
def test_what_counts_as_a_body_with_nothing_of_its_own(body, empty):
    assert hook_only.is_empty_profile_body(body) is empty


def test_an_empty_body_takes_default_s_setting_and_a_real_one_does_not(manager):
    hooked_default = IDPConfig.model_validate(_compliant())
    for stored, expected in (
        ({}, True),
        ({"config_format_version": "0.10"}, True),
        ({"notes": "own"}, False),
        ({"model_routing": {"require_lambda_hook": False}}, False),
    ):
        resolved, _ = manager._resolve_against_default(
            "p", dict(stored), hooked_default, lambda: None
        )
        assert resolved is not None
        assert resolved.model_routing.require_lambda_hook is expected, stored


def test_making_default_hook_only_restricts_an_empty_active_profile_within_the_cache(
    manager, monkeypatch
):
    """The reverse transition: a profile with nothing stored follows `default`,
    so making `default` hook-only refuses its features once the cached reading
    expires, with the hook-only message."""
    import time

    manager.table.put_item(
        Item={"Configuration": f"{CONFIG_TYPE_CONFIG}#empty", "IsActive": True}
    )
    manager._write_active_pointer("empty")
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    hook_only.reset_cache()
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF

    assert manager.handle_update_custom_configuration(
        {**_compliant(), "saveAsDefault": True}, DEFAULT_VERSION
    )
    clock[0] += hook_only.ACTIVE_PROFILE_TTL_SECONDS - 1
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_OFF
    clock[0] += 2
    assert hook_only.active_profile_hook_only_state() == hook_only.HOOK_ONLY_ON
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_if_active_profile_is_hook_only("quick_start")
    assert str(excinfo.value) == hook_only.refusal_message("quick_start")


def test_a_merge_that_returns_nothing_is_refused(manager, monkeypatch):
    """Only the branch where resolving the profile returns no configuration; the
    redirection of a missing profile to `default` is covered by the resolver tests
    and by the missing-default test below."""
    monkeypatch.setattr(
        ConfigurationManager, "get_merged_configuration", lambda self, v: None
    )
    hook_only.reset_cache()
    assert (
        hook_only.active_profile_hook_only_state() == hook_only.DEFAULT_PROFILE_MISSING
    )


def test_a_missing_default_behind_a_profile_with_nothing_stored_is_refused(
    manager,
):
    """The profile follows `default`; without `default` the check cannot tell,
    so it refuses, with a remedy that applies (restore `default`)."""
    manager.table.delete_item(Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#default"})
    manager._write_active_pointer("gone")
    hook_only.reset_cache()
    assert (
        hook_only.active_profile_hook_only_state() == hook_only.DEFAULT_PROFILE_MISSING
    )
    with pytest.raises(HookOnlyFeatureRefused) as excinfo:
        hook_only.refuse_if_active_profile_is_hook_only("quick_start")
    assert excinfo.value.default_missing is True
    assert "default configuration profile cannot be found" in str(excinfo.value)
    assert "Update the stack" in str(excinfo.value)


def test_the_deploy_backfills_the_pointer_once(manager):
    """`ensure_active_pointer` records the IsActive profile when the pointer is
    absent (a stack deployed before it existed), and leaves one alone."""
    from idp_common.config.constants import ACTIVE_POINTER_KEY

    manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(notes="p"), version="p")
    manager.activate_version("p")
    manager.table.delete_item(Key={"Configuration": ACTIVE_POINTER_KEY})
    assert manager.active_version_from_pointer() is None

    assert manager.ensure_active_pointer() == "p"
    assert manager.active_version_from_pointer() == "p"

    manager._write_active_pointer("default")
    assert manager.ensure_active_pointer() == "default"


def test_an_unknown_feature_key_is_a_programming_error():
    with pytest.raises(KeyError):
        hook_only.refuse_if_active_profile_is_hook_only("no_such_feature")


def test_without_a_configuration_table_nothing_is_refused(monkeypatch):
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)
    hook_only.reset_cache()
    assert hook_only.active_profile_requires_lambda_hook() is False
    # No provider is built, so nothing is read or logged per agent.
    assert hook_only._cache == {}
    hook_only.reset_cache()


# ---------------------------------------------------------------------------
# An agent built for a known profile (#2739)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("flag", [True, "true"])
def test_an_agent_on_bedrock_for_a_hook_only_profile_is_refused(flag, monkeypatch):
    # The active profile is not read: there is no configuration table at all.
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)
    cfg = _compliant()
    _set(cfg, "model_routing.require_lambda_hook", flag)
    for config in (cfg, IDPConfig.model_validate(cfg)):
        with pytest.raises(HookOnlyFeatureRefused) as excinfo:
            hook_only.refuse_direct_agent_model_for_hook_only_profile(config, BEDROCK)
        assert str(excinfo.value) == hook_only.DIRECT_AGENT_MODEL_MESSAGE.format(
            model_id=BEDROCK
        )
        assert isinstance(excinfo.value, ValueError)
        # On the hook it is allowed.
        hook_only.refuse_direct_agent_model_for_hook_only_profile(
            config, LAMBDA_HOOK_MODEL
        )


def test_an_agent_on_bedrock_for_a_profile_that_is_not_hook_only_is_allowed():
    for config in (_defaults(require=False), merge_config_with_defaults({}), None):
        hook_only.refuse_direct_agent_model_for_hook_only_profile(config, BEDROCK)


# ---------------------------------------------------------------------------
# Review round 1
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["BDA", " bda ", "Bda"])
def test_a_capitalised_bda_backend_is_refused(backend):
    """The OCR service lowercases ``ocr.backend``, so the rule must too."""
    cfg = _compliant()
    _set(cfg, "ocr.backend", backend)
    assert "ocr.backend" in [v.setting for v in hook_only_violations(cfg)]


@pytest.mark.parametrize("backend", ["Bedrock", "BEDROCK"])
def test_a_capitalised_bedrock_backend_checks_the_ocr_model(backend):
    cfg = _compliant()
    _set(cfg, "ocr.backend", backend)
    _set(cfg, "ocr.model_id", BEDROCK)
    assert [v.setting for v in hook_only_violations(cfg)] == ["ocr.model_id"]


def _put_sparse(manager, version: str, body: dict) -> None:
    """Store ``body`` as a legacy sparse profile (no full-format marker), as
    releases up to v0.4.14 wrote them."""
    item = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}", **body}
    manager.table.put_item(Item=manager._compress_item(item))
    raw = manager.get_raw_configuration(CONFIG_TYPE_CONFIG, version) or {}
    assert "_config_format" not in raw and "model_routing" not in raw


def test_a_legacy_sparse_profile_does_not_inherit_hook_only_from_default(manager):
    sparse = {"notes": "sparse", "extraction": {"model": BEDROCK}}
    assert manager.handle_update_custom_configuration(
        {**_compliant(), "saveAsDefault": True}, DEFAULT_VERSION
    )

    # Read for a save: not hook-only, so an unrelated save is not refused.
    _put_sparse(manager, "sparse", sparse)
    full = manager._get_full_config_for_version("sparse")
    assert full is not None and full.model_routing.require_lambda_hook is False
    assert manager.handle_update_custom_configuration({"notes": "edited"}, "sparse")
    assert _listed(manager, "sparse")["requireLambdaHook"] is False

    # Written raw into a profile with nothing stored (the discovery and Test Set
    # Generator writers): it takes default's hook-only setting and is checked, so
    # a Bedrock model in it refuses the save rather than storing it unchecked.
    with pytest.raises(ConfigurationValidationError) as refused:
        manager.save_raw_configuration(CONFIG_TYPE_CONFIG, dict(sparse), version="raw")
    assert "'raw' was not saved" in str(refused.value)
    assert "extraction.model" in str(refused.value)
    assert manager.get_raw_configuration(CONFIG_TYPE_CONFIG, "raw") is None
    # Into the sparse profile that has settings of its own: not inherited.
    manager.save_raw_configuration(
        CONFIG_TYPE_CONFIG, {**sparse, "notes": "raw"}, version="sparse"
    )
    assert _listed(manager, "sparse")["requireLambdaHook"] is False


def test_a_profile_without_the_section_does_not_inherit_hook_only_from_default(
    manager,
):
    """A profile stored before the setting existed was never checked, so a
    hook-only `default` must not make it hook-only when it is resolved."""
    hooked_default = IDPConfig.model_validate(_compliant())
    for section in (None, {}):
        older = _defaults(require=False)
        older.pop("model_routing")
        if section is not None:
            older["model_routing"] = section
        resolved, _ = manager._resolve_against_default(
            "older", older, hooked_default, lambda: None
        )
        assert resolved is not None
        assert resolved.model_routing.require_lambda_hook is False, section
    # A profile that holds the setting keeps its own value.
    own = _defaults(require=True)
    resolved, _ = manager._resolve_against_default(
        "own", own, hooked_default, lambda: None
    )
    assert resolved is not None and resolved.model_routing.require_lambda_hook is True


# ---------------------------------------------------------------------------
# The policy file the web UI reads is what the library says now
# ---------------------------------------------------------------------------


def test_the_ui_policy_file_is_what_the_library_says():
    """``scripts/tests/test_generate_hook_only_policy.py`` checks the bytes."""
    path = REPO / "src" / "ui" / "src" / "constants" / "hook-only-policy.json"
    policy = json.loads(path.read_text(encoding="utf-8"))
    assert policy == json.loads(json.dumps(hook_only.hook_only_policy_as_dict())), (
        "Regenerate with: python3 scripts/generate_hook_only_policy.py"
    )
    assert set(policy["hookableSettings"]) == set(HOOKABLE_SETTINGS)
    assert set(policy["uncoveredSettings"]) == set(UNCOVERED_MODEL_SETTINGS)
    assert set(policy["refusedFeatures"]) == set(REFUSED_FEATURES)


# ---------------------------------------------------------------------------
# The hook guide lists exactly these rules
# ---------------------------------------------------------------------------

GUIDE = REPO / "docs" / "lambda-hook-inference.md"


def _guide_section(heading: str) -> str:
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index(heading) + len(heading)
    rest = text[start:]
    end = rest.find("\n### ")
    return rest if end < 0 else rest[:end]


def _first_column(section: str) -> list[str]:
    rows = [line for line in section.splitlines() if line.startswith("| ")]
    return [row.split("|")[1].strip().strip("`") for row in rows[1:]]


def test_the_guide_lists_exactly_the_rejected_options():
    rows = _first_column(_guide_section("### What a hook-only profile may not select"))
    assert sorted(rows) == sorted(o.when.setting for o in REJECTED_OPTIONS.values())


def test_the_guide_lists_exactly_the_refused_features():
    rows = _first_column(
        _guide_section("### Features turned off while the active profile is hook-only")
    )
    assert sorted(r.lower() for r in rows) == sorted(
        f.name.lower() for f in REFUSED_FEATURES.values()
    )


def test_the_correction_pass_model_is_checked_only_when_the_pass_is_on():
    """#2876: the shipped default (pass off, model empty) refuses nothing; an empty
    model runs the pass on extraction.model; a Bedrock model with the pass on is
    refused."""
    path = "extraction.agentic.correction_pass.model_id"
    cfg = _compliant()
    _set(cfg, path, "")
    assert hook_only_violations(cfg) == []
    _set(cfg, path, BEDROCK)
    assert hook_only_violations(cfg) == []  # the pass is off
    _set(cfg, "extraction.agentic.correction_pass.enabled", True)
    assert [v.setting for v in hook_only_violations(cfg)] == [path]
    _set(cfg, path, "")
    assert hook_only_violations(cfg) == []
