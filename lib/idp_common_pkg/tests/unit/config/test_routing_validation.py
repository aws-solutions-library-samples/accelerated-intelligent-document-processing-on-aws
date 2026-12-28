# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Save-time validation of the ``routing`` section.

Every rule ``validate_routing`` enforces has a failing case here whose message
names the table, the rule and the input or the reason placeholder, and the
write-boundary cases drive the real ``ConfigurationManager`` to show when the
validation runs and when it does not. ``routing_warnings`` is the other thing a
save reports: what an accepted section will not do.
"""

import copy

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.merge_utils import deep_update
from idp_common.config.models import IDPConfig
from idp_common.config.routing_validation import (
    MAX_CONDITIONS,
    MAX_LABEL_BYTES,
    MAX_PATH_BYTES,
    MAX_REASON_BYTES,
    MAX_REASON_PLACEHOLDERS,
    MAX_RULES,
    MAX_SECTION_BYTES,
    MAX_TEST_BYTES,
    MODE_CHOICES,
    PATH_CLASS,
    ROUTING_INPUTS,
    VERDICT_CHOICES,
    ProfileInfo,
    QueueInfo,
    class_names,
    policy_input,
    policy_rule_ids,
    refuse_single_outcome_shape,
    routing_input,
    routing_warnings,
    validate_routing,
)

pytestmark = pytest.mark.unit

_CLASSES = [
    {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "Invoice",
        "x-aws-idp-document-type": "Invoice",
        "type": "object",
        "properties": {
            "Total": {"type": "number"},
            "Vendor": {"type": "string"},
            "Paid": {"type": "boolean"},
            "Address": {
                "type": "object",
                "properties": {"City": {"type": "string"}},
            },
            "Lines": {
                "type": "array",
                "items": {"$ref": "#/$defs/Line"},
            },
        },
        "$defs": {
            "Line": {
                "type": "object",
                "properties": {"Amount": {"type": "number"}, "Sku": {"type": "string"}},
            }
        },
    },
    {
        "$id": "W2",
        "x-aws-idp-document-type": "W2",
        "type": "object",
        "properties": {"Wages": {"type": "number"}, "Vendor": {"type": "number"}},
    },
]

_POLICY_CLASSES = [
    {
        "$id": "invoice_controls",
        "x-aws-idp-policy-type": "invoice_controls",
        "rule_properties": {
            "total_matches_lines": {"description": "The total equals the line sum"},
            "vendor_is_approved": {"description": "The vendor is on the list"},
        },
    },
    {
        # The legacy discriminator still names a policy type.
        "$id": "legacy_policy",
        "x-aws-idp-rule-type": "legacy_policy",
        "rule_properties": {"signed": {"description": "The form is signed"}},
    },
]


def _condition(input_name, test="-", path="", aggregate="any"):
    return {"input": input_name, "path": path, "aggregate": aggregate, "test": test}


def _queue(queue="approvals"):
    """The actions that send a document to ``queue``."""
    return [{"type": "review_queue", "queue": queue}]


def _rule(rule_id="r1", conditions=None, actions=None, **extra):
    return {
        "id": rule_id,
        "conditions": conditions or [],
        "actions": _queue() if actions is None else actions,
        **extra,
    }


def _config(rules=None, policy_classes=None, rule_validation=None, **table):
    body = {"rules": rules if rules is not None else [_rule()], **table}
    return IDPConfig(
        classes=copy.deepcopy(_CLASSES),
        policy_classes=copy.deepcopy(
            _POLICY_CLASSES if policy_classes is None else policy_classes
        ),
        routing={"tables": [body]},
        **({"rule_validation": rule_validation} if rule_validation else {}),
    )


def _refused(config, **kwargs) -> str:
    with pytest.raises(ConfigurationValidationError) as raised:
        validate_routing(config, **kwargs)
    return str(raised.value)


def _condition_refused(condition) -> str:
    message = _refused(_config([_rule("the-rule", [condition])]))
    # Every condition problem names the table, the rule and the input.
    assert message.startswith(
        f"Routing table 'review-routing', rule 'the-rule', input '{condition['input']}"
    ), message
    return message


class TestAcceptedTables:
    def test_the_built_in_table_is_valid(self):
        validate_routing(IDPConfig())

    def test_a_table_using_every_input_is_valid(self):
        conditions = [
            _condition("document_class", '"Invoice"'),
            _condition("section_classes", '"Invoice", "W2"', aggregate="all"),
            _condition("section_classes", "> 1", aggregate="count"),
            _condition("page_count", "[1..50]"),
            _condition("section_count", ">= 1"),
            _condition("confidence_alert_count", "> 0"),
            _condition("missing_required_field_count", "0"),
            _condition("route_missing_required_fields", "true"),
        ]
        more = [
            _condition("field_value", "> 1000", path="Invoice:Total"),
            _condition("field_value", '"Acme"', path="Invoice:Vendor"),
            _condition("field_value", "true", path="Invoice:Paid"),
            _condition("field_value", '"Paris"', path="Invoice:Address.City"),
            _condition("field_value", "> 5", path="Invoice:Lines[0].Amount"),
            _condition("field_value", "> 2", path="Invoice:Lines", aggregate="count"),
            _condition(
                "policy_rule_verdict",
                '"fail"',
                path="invoice_controls.total_matches_lines",
            ),
            _condition(
                "policy_rule_verdict", 'not("pass")', path="legacy_policy.signed"
            ),
        ]
        last = [
            _condition("failed_policy_rule_count", "> 0"),
            _condition("failed_policy_rule_count", "> 0", path="invoice_controls"),
            _condition("reviewed", "false"),
            _condition("processing_mode", '"bda"'),
            _condition("class_present", "true", path="W2"),
            _condition("field_value", "null", path="Wages"),
            _condition("field_value", '< date("2026-01-01")', path="Invoice:Vendor"),
        ]
        config = _config(
            [
                _rule("first", conditions),
                _rule("second", more),
                _rule("third", last, actions=[]),
            ],
            default_outcome={"actions": _queue("default")},
        )

        validate_routing(config)

    def test_a_reason_using_every_kind_of_placeholder_is_valid(self):
        conditions = [
            _condition("field_value", "> 1000", path="Invoice:Total"),
            _condition("document_class", '"Invoice"'),
        ]
        reason = (
            "{{Held}}: total {field_value:Invoice:Total} is over "
            "{condition_1.value} for a {condition_2.value} of {page_count} pages; "
            "{policy_rule_verdict:invoice_controls.total_matches_lines}, "
            "{failed_policy_rule_count} failed, "
            "{failed_policy_rule_count:invoice_controls} of them invoice controls; "
            "W2 present: {class_present:W2}; classes {section_classes}; "
            "threshold {confidence_threshold}."
        )
        config = _config(
            [_rule("first", conditions, reason=reason)],
            default_outcome={
                "actions": _queue("default"),
                "reason": "No routing rule matched; {page_count} pages.",
            },
        )

        validate_routing(config)

    def test_a_rule_with_no_conditions_is_valid(self):
        validate_routing(_config([_rule(conditions=[])]))

    def test_the_catalogue_covers_what_the_built_in_rules_use(self):
        used = {
            condition.input
            for rule in IDPConfig().routing.tables[0].rules
            for condition in rule.conditions
        }
        assert used <= {entry.name for entry in ROUTING_INPUTS}
        assert routing_input("field_value").needs_path is True
        assert routing_input("failed_policy_rule_count").path_optional is True
        assert routing_input("nope") is None

    def test_the_catalogue_entries_this_release_adds(self):
        present = routing_input("class_present")
        assert (
            present.label,
            present.type,
            present.needs_path,
            present.is_list,
            present.path_kind,
        ) == ("Class is present", "boolean", True, False, PATH_CLASS)
        assert PATH_CLASS == "class"
        # It follows the section classes in the order the editor offers them.
        names = [entry.name for entry in ROUTING_INPUTS]
        assert names.index("class_present") == names.index("section_classes") + 1

    def test_the_inputs_with_a_fixed_set_of_values(self):
        assert routing_input("policy_rule_verdict").choices == VERDICT_CHOICES
        assert routing_input("processing_mode").choices == MODE_CHOICES
        assert MODE_CHOICES == ("pipeline", "bda")
        assert routing_input("review_result").choices == ("accepted", "rerouted")
        # A reason key is a queue's own: entered freely, not offered from a list.
        assert routing_input("review_reason").choices == ()
        with_choices = {entry.name for entry in ROUTING_INPUTS if entry.choices}
        assert with_choices == {
            "policy_rule_verdict",
            "processing_mode",
            "review_result",
        }

    def test_the_verdict_choices_are_the_verdicts_of_policy_rule_validation(self):
        """Restated in the routing module, which must not load the solver."""
        from idp_common.rule_validation.orchestrator import VERDICTS

        assert VERDICT_CHOICES == VERDICTS

    def test_which_inputs_read_a_policy_rule_result(self):
        assert {entry.name for entry in ROUTING_INPUTS if policy_input(entry.name)} == {
            "policy_rule_verdict",
            "failed_policy_rule_count",
        }
        assert policy_input("nope") is False

    def test_the_class_names_of_a_configuration(self):
        assert class_names(_config().classes) == ["Invoice", "W2"]
        assert class_names(None) == []
        assert class_names([{"x-aws-idp-document-type": True}, "not a schema"]) == []


class TestTableLevelRules:
    def test_a_section_with_no_table_is_accepted(self):
        """The Review Routing step then uses the built-in table, as a profile
        with no routing section does (see test_routing_tables_at_hooks.py)."""
        validate_routing(IDPConfig(routing={"tables": []}))

    def test_two_enabled_tables_at_the_review_routing_step_are_refused(self):
        """A section can hold up to 20 tables; one of them routes at the step."""
        config = IDPConfig(routing={"tables": [{"id": "a"}, {"id": "b"}]})

        assert "at most one table there can be enabled" in _refused(config)

    def test_a_bad_table_id_is_refused(self):
        message = _refused(_config(id="Review Routing"))

        assert message.startswith("Routing table 'Review Routing': the table id")

    def test_another_stage_is_refused(self):
        message = _refused(_config(stage="after_extraction"))

        assert message.startswith("Routing table 'review-routing': the stage")
        assert "'after_extraction'" in message
        assert "after_policy_rule_validation" in message

    @pytest.mark.parametrize("hit_policy", ["UNIQUE", "COLLECT", "first"])
    def test_another_hit_policy_is_refused_by_name(self, hit_policy):
        message = _refused(_config(hit_policy=hit_policy))

        assert message.startswith("Routing table 'review-routing': the hit policy")
        assert f"'{hit_policy}'" in message
        assert "FIRST" in message

    def test_an_unregistered_engine_is_refused(self):
        message = _refused(_config(engine="camunda"))

        assert "the engine 'camunda' is not registered" in message
        assert "builtin" in message


class TestRuleLevelRules:
    @pytest.mark.parametrize(
        "rule_id", ["", "Has Space", "UPPER", "-leading", "x" * 65]
    )
    def test_a_bad_rule_id_is_refused(self, rule_id):
        message = _refused(_config([_rule(rule_id)]))

        # A rule with no id is named by its position in the table.
        named = rule_id or "#1"
        assert message.startswith(f"Routing table 'review-routing', rule '{named}':")
        assert "rule id" in message

    def test_a_duplicate_rule_id_is_refused(self):
        message = _refused(_config([_rule("same"), _rule("other"), _rule("same")]))

        assert message == (
            "Routing table 'review-routing', rule 'same': the rule id is used more "
            "than once"
        )

    def test_a_long_label_is_refused_by_bytes_not_characters(self):
        fits = "é" * (MAX_LABEL_BYTES // 2)
        validate_routing(_config([_rule(label=fits)]))

        message = _refused(_config([_rule(label=fits + "é")]))

        assert f"the label is longer than {MAX_LABEL_BYTES} bytes" in message


class TestActionRules:
    def test_no_action_is_no_review(self):
        validate_routing(_config([_rule(actions=[])]))
        validate_routing(_config(default_outcome={"actions": []}))

    def test_an_unknown_action_type_is_refused_by_name(self):
        message = _refused(
            _config([_rule(actions=[{"type": "lambda", "queue": "approvals"}])])
        )

        assert message == (
            "Routing table 'review-routing', rule 'r1', action 1: the action type "
            "'lambda' is not supported; the action types are 'review_queue', "
            "'run_from', 'override'"
        )

    def test_the_unsupported_action_is_named_by_its_position(self):
        actions = _queue() + [{"type": "notify", "queue": ""}]

        message = _refused(_config([_rule(actions=actions)]))

        assert message.startswith(
            "Routing table 'review-routing', rule 'r1', action 2:"
        )
        assert "'notify'" in message

    def test_two_queue_actions_are_refused(self):
        message = _refused(
            _config([_rule(actions=_queue("approvals") + _queue("compliance"))])
        )

        assert message == (
            "Routing table 'review-routing', rule 'r1': an outcome holds one "
            "action; this outcome has 2"
        )

    def test_a_queue_action_needs_a_queue(self):
        message = _refused(_config([_rule(actions=_queue(""))]))

        assert message == (
            "Routing table 'review-routing', rule 'r1': the review_queue action "
            "names no queue"
        )

    def test_a_queue_id_must_have_the_queue_id_form(self):
        message = _refused(_config([_rule(actions=_queue("Approvals Team"))]))

        assert "'Approvals Team' is not a review queue id" in message

    def test_the_default_outcome_is_checked_too(self):
        message = _refused(_config(default_outcome={"actions": _queue("")}))

        assert message == (
            "Routing table 'review-routing', default outcome: the review_queue "
            "action names no queue"
        )

    def test_the_default_outcomes_action_type_is_checked(self):
        message = _refused(
            _config(default_outcome={"actions": [{"type": "lambda", "queue": "q"}]})
        )

        assert message.startswith(
            "Routing table 'review-routing', default outcome, action 1: the action "
            "type 'lambda' is not supported"
        )

    def test_the_default_outcome_takes_one_queue_too(self):
        message = _refused(
            _config(default_outcome={"actions": _queue("a") + _queue("b")})
        )

        assert message.startswith("Routing table 'review-routing', default outcome:")
        assert "an outcome holds one action; this outcome has 2" in message


def _run_from(profile="detailed", start_at="extraction", **extra):
    """The actions that run a document again from ``start_at`` under ``profile``."""
    return [{"type": "run_from", "start_at": start_at, "profile": profile, **extra}]


def _blueprint(config):
    return config.model_copy(update={"use_aws_blueprints": True})


class TestRunFromRules:
    """A run_from action: what a save accepts and what it refuses."""

    @pytest.mark.parametrize(
        "start_at",
        ["classification", "extraction", "assessment", "policy_rule_validation"],
    )
    def test_each_start_is_accepted_in_pipeline_mode(self, start_at):
        validate_routing(
            _config([_rule(actions=_run_from(start_at=start_at))]), profile="lean"
        )

    def test_the_default_outcome_can_run_a_document_again(self):
        validate_routing(_config(default_outcome={"actions": _run_from()}))

    def test_it_is_stored_without_the_fields_it_does_not_use(self):
        config = _config(
            [_rule(actions=_run_from()), _rule("r2", actions=_queue("approvals"))]
        )

        run_from, queue = (rule.actions[0] for rule in config.routing.tables[0].rules)

        assert run_from.model_dump() == {
            "type": "run_from",
            "start_at": "extraction",
            "profile": "detailed",
        }
        # A review_queue action is written as it was before run_from existed.
        assert queue.model_dump() == {"type": "review_queue", "queue": "approvals"}

    @pytest.mark.parametrize(
        "start_at",
        ["", "beginning", "ocr", "summarization", "evaluation", "Extraction"],
    )
    def test_a_start_a_document_cannot_run_again_from(self, start_at):
        message = _refused(_config([_rule(actions=_run_from(start_at=start_at))]))

        assert message == (
            f"Routing table 'review-routing', rule 'r1': '{start_at}' is not a step "
            f"a document can run again from; use one of classification, "
            f"extraction, assessment, policy_rule_validation"
        )

    @pytest.mark.parametrize("start_at", ["classification", "extraction", "assessment"])
    def test_blueprint_mode_has_no_earlier_start(self, start_at):
        config = _blueprint(_config([_rule(actions=_run_from(start_at=start_at))]))

        message = _refused(config)

        assert message == (
            f"Routing table 'review-routing', rule 'r1': this profile processes in "
            f"Blueprint mode, which has no '{start_at}' step to start again at; use "
            f"policy_rule_validation"
        )

    def test_blueprint_mode_starts_again_at_policy_rule_validation(self):
        validate_routing(
            _blueprint(
                _config([_rule(actions=_run_from(start_at="policy_rule_validation"))])
            )
        )

    def test_a_profile_or_overrides_are_required(self):
        message = _refused(_config([_rule(actions=_run_from(profile=""))]))

        assert message == (
            "Routing table 'review-routing', rule 'r1': the run_from action names "
            "neither a profile nor overrides; name a profile, overrides or both"
        )

    @pytest.mark.parametrize("profile", ["two words", "a/b", "x" * 51])
    def test_a_profile_name_must_have_the_form_of_one(self, profile):
        message = _refused(_config([_rule(actions=_run_from(profile=profile))]))

        assert f"'{profile}' is not a configuration profile name" in message

    def test_the_profile_must_be_another_one(self):
        message = _refused(
            _config([_rule(actions=_run_from(profile="lean"))]), profile="lean"
        )

        assert message == (
            "Routing table 'review-routing', rule 'r1': the run_from action names "
            "the profile it is saved in; name another profile, or leave the "
            "profile out to run under this one"
        )

    def test_a_run_from_action_takes_no_queue(self):
        message = _refused(_config([_rule(actions=_run_from(queue="approvals"))]))

        assert message.endswith("a run_from action takes no queue")

    def test_a_queue_action_takes_no_profile(self):
        actions = [{"type": "review_queue", "queue": "approvals", "profile": "lean"}]

        message = _refused(_config([_rule(actions=actions)]))

        assert message == (
            "Routing table 'review-routing', rule 'r1': start_at, profile and "
            "overrides belong to a run_from or override action; a review_queue "
            "action takes a queue only"
        )

    def test_an_outcome_cannot_both_hold_and_run_again(self):
        message = _refused(_config([_rule(actions=_queue("approvals") + _run_from())]))

        assert message.endswith("an outcome holds one action; this outcome has 2")

    def test_a_reason_is_refused_as_on_any_outcome_with_no_queue(self):
        message = _refused(
            _config([_rule(actions=_run_from(), reason="Nobody reads this")])
        )

        assert "sends the document to no review queue" in message

    def test_the_default_outcome_is_named_in_a_refusal(self):
        message = _refused(_config(default_outcome={"actions": _run_from(profile="")}))

        assert message == (
            "Routing table 'review-routing', default outcome: the run_from action "
            "names neither a profile nor overrides; name a profile, overrides or both"
        )


#: A model the shipped configuration schema offers, and a larger one.
_SMALL_MODEL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
_LARGE_MODEL = "us.anthropic.claude-sonnet-4-6"


def _overrides(overrides, start_at="extraction", profile=""):
    return _run_from(profile=profile, start_at=start_at, overrides=overrides)


class TestRunFromOverrides:
    """A run_from action's overrides: the allowlist, the values and the start."""

    def test_overrides_alone_are_saved(self):
        """No profile: the document runs again under its own, with the overrides."""
        config = _config(
            [_rule(actions=_overrides({"extraction.model": _LARGE_MODEL}))]
        )

        validate_routing(config, profile="lean")

        (action,) = config.routing.tables[0].rules[0].actions
        assert action.model_dump() == {
            "type": "run_from",
            "start_at": "extraction",
            "overrides": {"extraction.model": _LARGE_MODEL},
        }

    def test_a_profile_and_overrides_together_are_saved(self):
        validate_routing(
            _config(
                [
                    _rule(
                        actions=_overrides(
                            {"summarization.enabled": False}, profile="detailed"
                        )
                    )
                ]
            ),
            profile="lean",
        )

    def test_every_setting_of_the_allowlist_is_accepted_from_classification(self):
        from idp_common.config.run_overrides import (
            KIND_COUNT,
            KIND_FLAG,
            KIND_MODEL,
            OVERRIDE_KEYS,
        )

        sample = {KIND_MODEL: _LARGE_MODEL, KIND_COUNT: 4096, KIND_FLAG: False}
        overrides = {entry.key: sample.get(entry.kind, 0.5) for entry in OVERRIDE_KEYS}

        validate_routing(
            _config([_rule(actions=_overrides(overrides, start_at="classification"))])
        )

    def test_a_setting_outside_the_allowlist_is_refused(self):
        message = _refused(
            _config(
                [_rule(actions=_overrides({"extraction.system_prompt": "Be brief"}))]
            )
        )

        assert message.startswith(
            "Routing table 'review-routing', rule 'r1': 'extraction.system_prompt' "
            "is not a setting an override can change; the settings are "
            "classification.combined.llm.model, "
        )

    def test_extraction_has_no_max_tokens_to_override(self):
        message = _refused(
            _config([_rule(actions=_overrides({"extraction.max_tokens": 1000}))])
        )

        assert "'extraction.max_tokens' is not a setting an override" in message

    def test_a_setting_of_a_step_before_the_start_is_refused(self):
        """The run starts at extraction, so classification does not run again."""
        actions = _overrides({"classification.combined.llm.model": _LARGE_MODEL})

        message = _refused(_config([_rule(actions=actions)]))

        assert message == (
            "Routing table 'review-routing', rule 'r1': "
            "'classification.combined.llm.model' is a setting of classification, "
            "which comes before extraction, so the run does not do it again; start "
            "at classification or remove the override"
        )

    @pytest.mark.parametrize(
        ("start_at", "key"),
        [
            ("extraction", "extraction.model"),
            ("extraction", "extraction.confidence.model"),
            ("assessment", "extraction.confidence.model"),
            ("policy_rule_validation", "summarization.model"),
        ],
    )
    def test_a_setting_of_the_start_or_a_later_step_is_accepted(self, start_at, key):
        validate_routing(
            _config([_rule(actions=_overrides({key: _LARGE_MODEL}, start_at))])
        )

    @pytest.mark.parametrize(
        ("start_at", "key"),
        [
            ("assessment", "extraction.model"),
            ("policy_rule_validation", "extraction.confidence.top_k"),
            ("policy_rule_validation", "extraction.temperature"),
        ],
    )
    def test_each_earlier_step_is_refused(self, start_at, key):
        message = _refused(_config([_rule(actions=_overrides({key: 0.0}, start_at))]))

        assert f"'{key}' is a setting of " in message
        assert f"which comes before {start_at}" in message

    def test_blueprint_mode_overrides_summarization_only(self):
        config = _blueprint(
            _config(
                [
                    _rule(
                        actions=_overrides(
                            {"summarization.model": _LARGE_MODEL},
                            start_at="policy_rule_validation",
                        )
                    )
                ]
            )
        )

        validate_routing(config)

    @pytest.mark.parametrize(
        ("key", "value", "problem"),
        [
            (
                "extraction.temperature",
                1.5,
                "is not valid: Input should be less than or equal to 1",
            ),
            (
                "extraction.top_p",
                -0.1,
                "is not valid: Input should be greater than or equal to 0",
            ),
            (
                "extraction.top_k",
                -1,
                "is not valid: Input should be greater than or equal to 0",
            ),
            ("extraction.temperature", "0.5", "takes a number"),
            ("extraction.temperature", True, "takes a number"),
            ("extraction.temperature", float("nan"), "takes a number"),
            ("summarization.max_tokens", 0, "takes a whole number above 0"),
            ("summarization.max_tokens", 100.5, "takes a whole number above 0"),
            ("summarization.max_tokens", "4096", "takes a whole number above 0"),
            ("summarization.enabled", "false", "takes true or false"),
            ("summarization.enabled", 0, "takes true or false"),
            ("extraction.model", "", "takes a model id"),
            ("extraction.model", 7, "takes a model id"),
            ("extraction.model", f" {_LARGE_MODEL}", "takes a model id without spaces"),
            ("extraction.model", "m" * 257, "takes a model id of at most 256 bytes"),
        ],
    )
    def test_a_value_of_the_wrong_type_or_range_is_refused(self, key, value, problem):
        message = _refused(_config([_rule(actions=_overrides({key: value}))]))

        assert message.startswith(
            f"Routing table 'review-routing', rule 'r1': the override '{key}' {problem}"
        ), message

    def test_a_model_past_its_end_of_life_is_refused(self):
        from idp_common.config.retired_models import RETIRED_MODELS

        retired = next(iter(RETIRED_MODELS))

        message = _refused(
            _config([_rule(actions=_overrides({"extraction.model": retired}))])
        )

        assert (
            "the override 'extraction.model' names a model that reached end of life"
            in message
        )

    def test_a_hook_only_target_profile_keeps_its_hook(self):
        """The overrides may not make the named profile call Bedrock."""
        target = ProfileInfo(
            "detailed",
            False,
            False,
            config={"model_routing": {"require_lambda_hook": True}},
        )
        config = _config(
            [
                _rule(
                    actions=_overrides(
                        {"extraction.model": _LARGE_MODEL}, profile="detailed"
                    )
                )
            ]
        )

        with pytest.raises(ConfigurationValidationError) as refused:
            validate_routing(
                config, profile="lean", profile_lookup={"detailed": target}.get
            )

        assert "the profile the run uses is hook-only" in str(refused.value)

    def test_a_hook_only_profile_can_name_one_that_is_not(self):
        """Hook-only is a check on one profile. The run uses the named profile's own
        models, which docs/lambda-hook-inference.md says, so the save is accepted."""
        from idp_common.config.hook_only import hook_only_violations

        config = _config([_rule(actions=_run_from())])
        config.model_routing.require_lambda_hook = True
        target = ProfileInfo("detailed", False, False, config={})

        validate_routing(
            config, profile="lean", profile_lookup={"detailed": target}.get
        )

        assert [v for v in hook_only_violations(config) if "routing" in str(v)] == []

    def test_twenty_overrides_is_the_limit(self):
        from idp_common.config.run_overrides import MAX_OVERRIDES

        overrides = {f"extraction.setting_{n}": 0 for n in range(MAX_OVERRIDES + 1)}

        message = _refused(_config([_rule(actions=_overrides(overrides))]))

        assert message == (
            "Routing table 'review-routing', rule 'r1': the action has 21 overrides; "
            "the limit is 20"
        )

    def test_a_model_the_stack_does_not_offer_is_refused_with_its_list(self):
        offered = {"extraction.model": [_SMALL_MODEL, _LARGE_MODEL]}
        actions = _overrides({"extraction.model": "us.example.unknown-model-v1:0"})

        message = _refused(_config([_rule(actions=actions)]), model_choices=offered.get)

        assert message == (
            "Routing table 'review-routing', rule 'r1': the override "
            "'extraction.model' names 'us.example.unknown-model-v1:0', which is not "
            "a model this deployment offers for that setting"
        )
        validate_routing(
            _config([_rule(actions=_overrides({"extraction.model": _LARGE_MODEL}))]),
            model_choices=offered.get,
        )

    def test_a_setting_with_no_list_is_checked_for_its_form_only(self):
        validate_routing(
            _config([_rule(actions=_overrides({"extraction.model": "any.model-v1"}))]),
            model_choices=lambda key: None,
        )

    def test_the_default_outcome_is_checked_too(self):
        message = _refused(
            _config(
                default_outcome={"actions": _overrides({"extraction.temperature": 9})}
            )
        )

        assert message.startswith(
            "Routing table 'review-routing', default outcome: the override "
            "'extraction.temperature' is not valid"
        )

    def test_overrides_with_a_profile_still_check_the_profile(self):
        lookup = {"detailed": ProfileInfo("detailed", True, False)}.get

        message = _refused(
            _config(
                [
                    _rule(
                        actions=_overrides(
                            {"extraction.model": _LARGE_MODEL}, profile="detailed"
                        )
                    )
                ]
            ),
            profile_lookup=lookup,
        )

        assert (
            "processes in Blueprint mode and this profile in Pipeline mode" in message
        )

    def test_overrides_alone_need_no_profile_lookup(self):
        def lookup(name):
            raise AssertionError(f"looked up {name}")

        validate_routing(
            _config([_rule(actions=_overrides({"extraction.model": _LARGE_MODEL}))]),
            profile_lookup=lookup,
        )


class TestProfileLookup:
    """With a lookup, the named profile must be one the saving caller can use."""

    _PROFILES = {
        "detailed": ProfileInfo("detailed", False, False),
        "blueprints": ProfileInfo("blueprints", True, False),
        "redacting": ProfileInfo("redacting", False, True),
        "unreadable": ProfileInfo("unreadable", None, False),
    }

    def _lookup(self, name):
        return self._PROFILES.get(name)

    def test_a_profile_the_caller_can_use_is_accepted(self):
        validate_routing(
            _config([_rule(actions=_run_from())]),
            profile="lean",
            profile_lookup=self._lookup,
        )

    def test_a_profile_the_caller_cannot_use_is_refused(self):
        message = _refused(
            _config([_rule(actions=_run_from(profile="gone"))]),
            profile_lookup=self._lookup,
        )

        assert message == (
            "Routing table 'review-routing', rule 'r1': the profile 'gone' does not "
            "exist, or you cannot use it"
        )

    def test_a_profile_of_the_other_mode_is_refused(self):
        message = _refused(
            _config([_rule(actions=_run_from(profile="blueprints"))]),
            profile_lookup=self._lookup,
        )

        assert message == (
            "Routing table 'review-routing', rule 'r1': the profile 'blueprints' "
            "processes in Blueprint mode and this profile in Pipeline mode; a "
            "document runs again under a profile of the same mode"
        )

    def test_a_blueprint_profile_runs_again_under_a_blueprint_profile(self):
        actions = _run_from(profile="blueprints", start_at="policy_rule_validation")
        config = _blueprint(_config([_rule(actions=actions)]))

        validate_routing(config, profile_lookup=self._lookup)
        with pytest.raises(ConfigurationValidationError, match="Pipeline mode"):
            validate_routing(
                _blueprint(
                    _config(
                        [_rule(actions=_run_from(start_at="policy_rule_validation"))]
                    )
                ),
                profile_lookup=self._lookup,
            )

    def test_a_mode_that_cannot_be_read_is_not_refused(self):
        validate_routing(
            _config([_rule(actions=_run_from(profile="unreadable"))]),
            profile_lookup=self._lookup,
        )

    def test_a_profile_with_a_preprocessing_hook_is_refused(self):
        message = _refused(
            _config([_rule(actions=_run_from(profile="redacting"))]),
            profile_lookup=self._lookup,
        )

        assert message == (
            "Routing table 'review-routing', rule 'r1': the profile 'redacting' has "
            "a preprocessing hook, which a run starting at extraction would skip"
        )

    def test_each_profile_is_looked_up_once(self):
        asked = []

        def lookup(name):
            asked.append(name)
            return self._PROFILES.get(name)

        validate_routing(
            _config(
                [_rule("r1", actions=_run_from()), _rule("r2", actions=_run_from())],
                default_outcome={"actions": _run_from()},
            ),
            profile_lookup=lookup,
        )

        assert asked == ["detailed"]


class TestQueueLookup:
    _QUEUES = {
        "default": QueueInfo("default", "Default", True),
        "approvals": QueueInfo("approvals", "Approvals", True),
        "paused": QueueInfo("paused", "Paused", False),
    }

    def _lookup(self, queue_id):
        # A Test Studio queue is not a production queue, so the lookup has none.
        return self._QUEUES.get(queue_id)

    def test_an_existing_queue_is_accepted(self):
        validate_routing(_config(), queue_lookup=self._lookup)

    def test_a_missing_queue_is_refused_when_a_lookup_is_given(self):
        config = _config([_rule(actions=_queue("gone"))])

        message = _refused(config, queue_lookup=self._lookup)

        assert message.startswith("Routing table 'review-routing', rule 'r1':")
        assert "the review queue 'gone' does not exist" in message

    def test_a_missing_queue_is_accepted_when_no_lookup_is_given(self):
        validate_routing(_config([_rule(actions=_queue("gone"))]))

    def test_a_test_studio_queue_is_refused(self):
        config = _config([_rule(actions=_queue("ts-set-7"))])

        message = _refused(config, queue_lookup=self._lookup)

        assert "'ts-set-7' does not exist, or it is not a production queue" in message

    def test_a_disabled_queue_is_accepted(self):
        config = _config([_rule(actions=_queue("paused"))])

        validate_routing(config, queue_lookup=self._lookup)

    def test_the_default_outcomes_queue_is_looked_up(self):
        config = _config(default_outcome={"actions": _queue("gone")})

        message = _refused(config, queue_lookup=self._lookup)

        assert message.startswith("Routing table 'review-routing', default outcome:")

    def test_an_outcome_with_no_action_looks_nothing_up(self):
        asked = []

        def lookup(queue_id):
            asked.append(queue_id)
            return self._QUEUES.get(queue_id)

        validate_routing(_config([_rule(actions=[])]), queue_lookup=lookup)

        assert asked == []


def _reason_refused(reason, conditions=None, **rule) -> str:
    """The refusal of a routing rule's reason; it names the table and the rule."""
    message = _refused(
        _config([_rule("the-rule", conditions or [], reason=reason, **rule)])
    )
    assert message.startswith("Routing table 'review-routing', rule 'the-rule'"), (
        message
    )
    return message


def _placeholder_refused(placeholder, conditions=None) -> str:
    """The refusal of one placeholder; it names the table, the rule and it."""
    message = _reason_refused(f"Held: {placeholder}.", conditions)
    assert message.startswith(
        "Routing table 'review-routing', rule 'the-rule', reason placeholder "
        f"'{placeholder}': "
    ), message
    return message


class TestReasonRules:
    def test_an_empty_reason_is_valid_on_any_outcome(self):
        validate_routing(_config([_rule(reason="")]))
        validate_routing(_config([_rule(actions=[], reason="")]))

    def test_the_reason_limit_is_in_bytes_not_characters(self):
        fits = "é" * (MAX_REASON_BYTES // 2)
        validate_routing(_config([_rule(reason=fits)]))

        message = _reason_refused(fits + "é")

        assert message == (
            "Routing table 'review-routing', rule 'the-rule': the reason is "
            f"longer than {MAX_REASON_BYTES} bytes"
        )
        assert MAX_REASON_BYTES == 500

    def test_a_reason_on_an_outcome_with_no_queue_is_refused(self):
        message = _reason_refused("Nobody reads this.", actions=[])

        assert message == (
            "Routing table 'review-routing', rule 'the-rule': a reason is shown "
            "to a reviewer, and this outcome sends the document to no review "
            "queue; remove the reason or choose a queue"
        )

    @pytest.mark.parametrize(
        ("reason", "problem"),
        [
            ("Total {field_value", "an unmatched '{' at character 7"),
            ("Total 5}", "an unmatched '}' at character 8"),
            ("Total {}", "an empty placeholder at character 7"),
            ("Total {field_value:}", "has no path after ':'"),
        ],
    )
    def test_a_reason_that_does_not_parse_is_refused(self, reason, problem):
        message = _reason_refused(reason)

        assert message.startswith(
            "Routing table 'review-routing', rule 'the-rule', reason: "
        )
        assert problem in message

    def test_doubled_braces_are_text(self):
        validate_routing(_config([_rule(reason="Write {{page_count}} for the count.")]))

    def test_the_placeholder_limit(self):
        at_limit = " ".join(["{page_count}"] * MAX_REASON_PLACEHOLDERS)
        validate_routing(_config([_rule(reason=at_limit)]))

        message = _reason_refused(at_limit + " {section_count}")

        assert message == (
            "Routing table 'review-routing', rule 'the-rule': the reason has "
            f"{MAX_REASON_PLACEHOLDERS + 1} placeholders; the limit is "
            f"{MAX_REASON_PLACEHOLDERS}"
        )
        assert MAX_REASON_PLACEHOLDERS == 10

    def test_an_unknown_input(self):
        message = _placeholder_refused("{document_colour}")

        assert "'document_colour' is not a routing input (inputs: " in message
        assert "field_value" in message

    @pytest.mark.parametrize(
        "placeholder",
        ["{field_value}", "{policy_rule_verdict}", "{class_present}"],
    )
    def test_an_input_that_needs_a_path(self, placeholder):
        message = _placeholder_refused(placeholder)

        assert message.endswith(
            "this input needs a path, for example {field_value:Invoice:Total}"
        )

    def test_an_input_that_takes_no_path(self):
        message = _placeholder_refused("{page_count:Invoice}")

        assert message.endswith("this input takes no path")

    def test_a_field_path_in_an_unknown_class(self):
        message = _placeholder_refused("{field_value:Receipt:Total}")

        assert "'Receipt' is not a class of this profile (classes: Invoice, W2)" in (
            message
        )

    def test_a_field_path_the_class_does_not_have(self):
        message = _placeholder_refused("{field_value:Invoice:Totl}")

        assert "'Totl' is not a field of the class" in message

    def test_a_field_in_a_list_needs_a_row(self):
        message = _placeholder_refused("{field_value:Invoice:Lines.Amount}")

        assert "'Lines' is a list" in message

    def test_a_field_path_with_a_row_is_valid(self):
        validate_routing(
            _config([_rule(reason="First line: {field_value:Invoice:Lines[0].Amount}")])
        )

    def test_a_policy_rule_id_the_policy_schema_does_not_have(self):
        message = _placeholder_refused("{policy_rule_verdict:invoice_controls.missing}")

        assert message.endswith(
            "this policy rule id is not in the Policy Schema; an id is "
            "<policy type>.<rule key>"
        )

    def test_a_policy_type_the_policy_schema_does_not_have(self):
        message = _placeholder_refused("{failed_policy_rule_count:tax_controls}")

        assert message.endswith("this policy type is not in the Policy Schema")

    def test_a_class_the_profile_does_not_have(self):
        message = _placeholder_refused("{class_present:Receipt}")

        assert message.endswith(
            "'Receipt' is not a class of this profile (classes: Invoice, W2)"
        )

    def test_a_class_is_matched_without_regard_to_case(self):
        validate_routing(_config([_rule(reason="W2 present: {class_present:w2}")]))

    def test_a_condition_value_past_the_rules_conditions(self):
        conditions = [
            _condition("page_count", "> 5"),
            _condition("reviewed", "false"),
        ]
        validate_routing(
            _config(
                [
                    _rule(
                        conditions=conditions,
                        reason="Over {condition_1.value}, {condition_2.value}",
                    )
                ]
            )
        )

        message = _placeholder_refused("{condition_3.value}", conditions)

        assert message.endswith(
            "the placeholder names condition 3, and the routing rule has 2 conditions"
        )

    def test_a_condition_value_in_a_rule_with_no_conditions(self):
        message = _placeholder_refused("{condition_1.value}")

        assert "the routing rule has 0 conditions" in message

    def test_the_confidence_threshold_is_always_valid(self):
        validate_routing(_config([_rule(reason="Under {confidence_threshold}.")]))

    def test_the_default_outcomes_reason_is_checked(self):
        message = _refused(
            _config(
                default_outcome={
                    "actions": _queue("default"),
                    "reason": "Class {document_colour}",
                }
            )
        )

        assert message.startswith(
            "Routing table 'review-routing', default outcome reason placeholder "
            "'{document_colour}': 'document_colour' is not a routing input"
        )

    def test_a_condition_value_in_the_default_outcome(self):
        message = _refused(
            _config(
                [_rule(conditions=[_condition("page_count", "> 5")])],
                default_outcome={
                    "actions": _queue("default"),
                    "reason": "Not over {condition_1.value}",
                },
            )
        )

        assert message == (
            "Routing table 'review-routing', default outcome reason placeholder "
            "'{condition_1.value}': a condition value is not available in the "
            "default outcome's reason"
        )

    def test_the_default_outcomes_reason_needs_a_queue_too(self):
        message = _refused(
            _config(default_outcome={"actions": [], "reason": "No rule matched."})
        )

        assert message.startswith(
            "Routing table 'review-routing', default outcome: a reason is shown "
            "to a reviewer"
        )

    def test_the_default_outcomes_reason_must_parse(self):
        message = _refused(
            _config(default_outcome={"actions": _queue("default"), "reason": "{"})
        )

        assert message.startswith(
            "Routing table 'review-routing', default outcome reason: an unmatched '{'"
        )


class TestConditionRules:
    def test_an_unknown_input(self):
        message = _condition_refused(_condition("document_colour"))

        assert "'document_colour' is not a routing input" in message
        assert "field_value" in message

    def test_an_input_that_needs_a_path(self):
        assert "needs a path" in _condition_refused(_condition("field_value"))
        assert "needs a path" in _condition_refused(_condition("policy_rule_verdict"))

    def test_an_input_that_takes_no_path(self):
        message = _condition_refused(_condition("reviewed", "true", path="Total"))

        assert "input 'reviewed Total'" in message
        assert "takes no path" in message

    def test_an_unknown_aggregate(self):
        message = _condition_refused(
            _condition("section_classes", '"W2"', aggregate="median")
        )

        assert "the aggregate 'median' is not supported" in message

    @pytest.mark.parametrize("aggregate", ["all", "count"])
    def test_an_aggregate_on_a_single_value(self, aggregate):
        message = _condition_refused(
            _condition("page_count", "> 1", aggregate=aggregate)
        )

        assert "applies to an input that is a list" in message

    def test_a_test_that_does_not_parse(self):
        message = _condition_refused(_condition("page_count", "> "))

        assert "the test is not valid" in message
        assert "column 3" in message

    @pytest.mark.parametrize(
        ("input_name", "test", "kind"),
        [
            ("page_count", '"ten"', "string"),
            ("document_class", "> 5", "number"),
            ("reviewed", '"false"', "string"),
            ("reviewed", "0", "number"),
            ("processing_mode", "true", "boolean"),
        ],
    )
    def test_a_literal_of_the_wrong_type(self, input_name, test, kind):
        message = _condition_refused(_condition(input_name, test))

        assert f"compares with a {kind}" in message

    def test_a_count_takes_a_number(self):
        message = _condition_refused(
            _condition("section_classes", '"W2"', aggregate="count")
        )

        assert "compares with a string, but the value is a number" in message

    def test_a_field_literal_must_fit_the_fields_schema_type(self):
        message = _condition_refused(
            _condition("field_value", '"big"', path="Invoice:Total")
        )

        assert "input 'field_value Invoice:Total'" in message
        assert "compares with a string, but the value is a number" in message

    def test_a_field_two_classes_type_differently_accepts_either(self):
        # Vendor is a string in Invoice and a number in W2.
        for test in ('"Acme"', "> 5"):
            validate_routing(
                _config(
                    [_rule(conditions=[_condition("field_value", test, path="Vendor")])]
                )
            )

    def test_a_field_path_in_an_unknown_class(self):
        message = _condition_refused(
            _condition("field_value", "> 1", path="Receipt:Total")
        )

        assert "'Receipt' is not a class of this profile" in message
        assert "Invoice" in message

    def test_a_field_path_the_class_does_not_have(self):
        message = _condition_refused(
            _condition("field_value", "> 1", path="Invoice:Totl")
        )

        assert "'Totl' is not a field of the class" in message

    def test_a_nested_field_path_the_class_does_not_have(self):
        message = _condition_refused(
            _condition("field_value", '"x"', path="Invoice:Address.Town")
        )

        assert "'Town' is not a field of Address" in message

    def test_a_field_path_no_class_has(self):
        message = _condition_refused(_condition("field_value", "> 1", path="Totl"))

        assert "no class of this profile has the field 'Totl'" in message

    def test_a_field_in_a_list_needs_a_row(self):
        message = _condition_refused(
            _condition("field_value", "> 1", path="Invoice:Lines.Amount")
        )

        assert "'Lines' is a list" in message
        assert "Lines[0].Amount" in message

    def test_a_row_index_on_a_field_that_is_not_a_list(self):
        message = _condition_refused(
            _condition("field_value", "> 1", path="Invoice:Total[0]")
        )

        assert "'Total' is not a list" in message

    def test_a_malformed_field_path(self):
        message = _condition_refused(
            _condition("field_value", "> 1", path="Invoice:[0].x")
        )

        assert "Invalid list subscript" in message

    def test_a_field_path_with_a_class_and_no_field(self):
        message = _condition_refused(_condition("field_value", "> 1", path="Invoice:"))

        assert "names no field" in message

    def test_a_policy_rule_id_the_policy_schema_does_not_have(self):
        message = _condition_refused(
            _condition("policy_rule_verdict", '"fail"', path="invoice_controls.missing")
        )

        assert "input 'policy_rule_verdict invoice_controls.missing'" in message
        assert "not in the Policy Schema" in message

    def test_a_policy_type_the_policy_schema_does_not_have(self):
        message = _condition_refused(
            _condition("failed_policy_rule_count", "> 0", path="tax_controls")
        )

        assert "this policy type is not in the Policy Schema" in message

    def test_class_present_needs_a_class(self):
        assert "needs a path" in _condition_refused(_condition("class_present", "true"))

    def test_class_present_with_a_class_the_profile_does_not_have(self):
        message = _condition_refused(
            _condition("class_present", "false", path="Receipt")
        )

        assert "input 'class_present Receipt'" in message
        assert message.endswith(
            "'Receipt' is not a class of this profile (classes: Invoice, W2)"
        )

    @pytest.mark.parametrize("path", ["W2", "w2", "INVOICE", " invoice "])
    def test_class_present_matches_a_class_without_regard_to_case(self, path):
        validate_routing(
            _config(
                [_rule(conditions=[_condition("class_present", "false", path=path)])]
            )
        )

    def test_class_present_is_a_boolean(self):
        message = _condition_refused(_condition("class_present", '"yes"', path="W2"))

        assert "compares with a string, but the value is a boolean" in message

    def test_policy_rule_ids_are_type_dot_key(self):
        assert policy_rule_ids(_config()) == [
            "invoice_controls.total_matches_lines",
            "invoice_controls.vendor_is_approved",
            "legacy_policy.signed",
        ]


class TestLimits:
    def test_the_rule_limit(self):
        at_limit = [_rule(f"r{i}") for i in range(MAX_RULES)]
        validate_routing(_config(at_limit))

        message = _refused(_config(at_limit + [_rule("one-more")]))

        assert (
            f"the table has {MAX_RULES + 1} rules; the limit is {MAX_RULES}" in message
        )

    def test_the_condition_limit(self):
        conditions = [_condition("reviewed", "false")] * MAX_CONDITIONS
        validate_routing(_config([_rule(conditions=conditions)]))

        message = _refused(
            _config([_rule(conditions=conditions + [_condition("reviewed", "true")])])
        )

        assert message.startswith("Routing table 'review-routing', rule 'r1':")
        assert (
            f"{MAX_CONDITIONS + 1} conditions; the limit is {MAX_CONDITIONS}" in message
        )

    def test_the_test_limit(self):
        longest = '"' + "x" * (MAX_TEST_BYTES - 2) + '"'
        assert len(longest) == MAX_TEST_BYTES
        validate_routing(
            _config([_rule(conditions=[_condition("document_class", longest)])])
        )

        message = _condition_refused(
            _condition("document_class", '"' + "x" * (MAX_TEST_BYTES - 1) + '"')
        )

        assert f"the test is longer than {MAX_TEST_BYTES} bytes" in message

    def test_the_path_limit(self):
        message = _condition_refused(
            _condition("field_value", "> 1", path="Invoice:" + "x" * MAX_PATH_BYTES)
        )

        assert f"the path is longer than {MAX_PATH_BYTES} bytes" in message

    def test_limits_hold_the_item_budget(self):
        """The section cap is the binding limit; the per-field limits bound one value.

        A table at every per-field limit is far larger than a profile can afford
        beside its class schemas (a profile is one 400 KB item), so the section
        as a whole is capped too, and the refusal states both figures.
        """
        test = '"' + "x" * (MAX_TEST_BYTES - 2) + '"'
        conditions = [_condition("document_class", test)] * MAX_CONDITIONS
        rules = [
            _rule(f"r{i}", conditions, label="l" * MAX_LABEL_BYTES)
            for i in range(MAX_RULES)
        ]
        config = _config(rules)
        size = len(
            __import__("json")
            .dumps(config.routing.model_dump(), separators=(",", ":"))
            .encode("utf-8")
        )
        assert size > MAX_SECTION_BYTES

        message = _refused(config)

        # The cap is the section's, which holds up to 20 tables.
        assert message == (
            f"The routing section is {size} bytes; the limit is "
            f"{MAX_SECTION_BYTES} bytes"
        )

    def test_a_table_under_the_section_cap_is_accepted(self):
        rules = [
            _rule(f"r{i}", [_condition("page_count", "> 1")]) for i in range(MAX_RULES)
        ]

        validate_routing(_config(rules))


TABLE = "routing-validation-config"
BUCKET = "routing-validation-config-bucket"
PROFILE = "lending"

_STALE = {
    "tables": [
        {
            "rules": [
                {
                    "id": "stale",
                    "conditions": [
                        {"input": "field_value", "path": "Gone:Field", "test": "> 1"}
                    ],
                    "actions": [{"type": "review_queue", "queue": "deleted-queue"}],
                }
            ]
        }
    ]
}
_BAD_DELTA = {
    "routing": {
        "tables": [
            {
                "hit_policy": "UNIQUE",
                "rules": [],
            }
        ]
    }
}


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
        yield ConfigurationManager()


class TestTheWriteBoundary:
    def test_a_delta_without_routing_is_not_validated(self, manager):
        """A stale stored table must not stop an unrelated save."""
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(routing=_STALE), version=PROFILE
        )

        manager.handle_update_custom_configuration(
            {"notes": "an unrelated change"},
            version=PROFILE,
            routing_queue_lookup=lambda queue_id: None,
        )

        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.notes == "an unrelated change"
        assert saved.routing.tables[0].rules[0].id == "stale"

    def test_a_delta_with_a_bad_routing_raises_and_saves_nothing(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="before"), version=PROFILE
        )

        with pytest.raises(ConfigurationValidationError, match="'UNIQUE'"):
            manager.handle_update_custom_configuration(
                {**_BAD_DELTA, "notes": "after"}, version=PROFILE
            )

        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.notes == "before"
        assert saved.routing.tables[0].hit_policy == "FIRST"

    def test_a_valid_routing_delta_is_saved(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        delta = {
            "routing": {
                "tables": [
                    {
                        "rules": [
                            {
                                "id": "everything",
                                "conditions": [],
                                "actions": _queue("approvals"),
                                "reason": "Every document: {page_count} pages.",
                            }
                        ]
                    }
                ]
            }
        }

        manager.handle_update_custom_configuration(
            delta,
            version=PROFILE,
            routing_queue_lookup=lambda q: QueueInfo(q, q.title(), True),
        )

        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        (rule,) = saved.routing.tables[0].rules
        assert rule.id == "everything"
        assert [action.model_dump() for action in rule.actions] == _queue("approvals")
        assert rule.reason == "Every document: {page_count} pages."

    def test_the_queue_lookup_reaches_the_validation(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        delta = {
            "routing": {
                "tables": [
                    {
                        "rules": [
                            {
                                "id": "everything",
                                "actions": _queue("gone"),
                            }
                        ]
                    }
                ]
            }
        }

        with pytest.raises(ConfigurationValidationError, match="'gone' does not exist"):
            manager.handle_update_custom_configuration(
                delta, version=PROFILE, routing_queue_lookup=lambda queue_id: None
            )

    @pytest.mark.parametrize("flag", [None, "saveAsVersion", "saveAsDefault"])
    def test_the_engines_reach_the_validation(self, manager, flag):
        """C17: a stack with no DMN engine refuses kie at a hook stage."""
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        hook_table = {
            "id": "ocr-quality",
            "stage": "post_ocr",
            "engine": "kie",
            "rules": [],
        }
        delta = {"routing": {"tables": [{"rules": []}, hook_table]}}
        if flag:
            delta[flag] = True

        with pytest.raises(ConfigurationValidationError, match="'kie' is not deployed"):
            manager.handle_update_custom_configuration(
                delta, version=PROFILE, routing_engines=("builtin",)
            )

    @pytest.mark.parametrize("flag", ["saveAsVersion", "saveAsDefault"])
    def test_save_as_version_and_save_as_default_are_validated(self, manager, flag):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")

        with pytest.raises(ConfigurationValidationError, match="'UNIQUE'"):
            manager.handle_update_custom_configuration(
                {**_BAD_DELTA, flag: True}, version="new-profile"
            )

    def test_reset_to_default_is_not_validated(self, manager):
        """Reset is the escape hatch: it copies the default as it is stored."""
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(routing=_STALE), version="default"
        )
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)

        manager.handle_update_custom_configuration(
            {"resetToDefault": True},
            version=PROFILE,
            routing_queue_lookup=lambda queue_id: None,
        )

        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id == "stale"

    def test_restore_revision_is_not_validated(self, manager):
        """A revision was valid when it was saved; restoring it must stay possible."""
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(routing=_STALE), version=PROFILE
        )
        stale_revision = manager.resolve_published_revision(PROFILE)
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)

        manager.restore_revision(PROFILE, int(stale_revision))

        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id == "stale"


#: A routing rule that reads a class the profile no longer has: a save that
#: replaced the classes, and so did not carry `routing`, left it there (#2365).
_NAMES_A_REMOVED_CLASS = {
    "tables": [
        {
            "rules": [
                _rule(
                    "checks", [_condition("class_present", "true", path="Bank-checks")]
                )
            ]
        }
    ]
}


def _approvals_only(queue_id):
    return QueueInfo(queue_id, "Approvals", True) if queue_id == "approvals" else None


def _link_project(manager, profile):
    """Link a blueprint project to ``profile``, as a blueprint sync does."""
    manager.table.update_item(
        Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
        UpdateExpression="SET BdaProjectArn = :arn",
        ExpressionAttributeValues={
            ":arn": f"arn:aws:bedrock:us-east-1:123456789012:data-automation-project/{profile}"
        },
    )


def _run_from_delta(profile="detailed", start_at="extraction"):
    return {
        "routing": {
            "tables": [
                {"rules": [{"id": "rerun", "actions": _run_from(profile, start_at)}]}
            ]
        }
    }


class TestRunFromAtTheWriteBoundary:
    """A save looks the named profile up through the manager, in the caller's scope."""

    @pytest.fixture
    def profiles(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="detailed")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(use_aws_blueprints=True),
            version="blueprints",
        )
        _link_project(manager, "blueprints")
        # Selects Blueprint mode with no project linked: its documents run in
        # Pipeline mode, and a run decides so (run_plan.mode).
        manager.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(use_aws_blueprints=True),
            version="unlinked",
        )
        manager.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(
                preprocessing={
                    "enabled": True,
                    "arn": "arn:aws:lambda:us-east-1:123456789012:function:hook",
                }
            ),
            version="redacting",
        )
        return manager

    def test_an_existing_profile_of_the_same_mode_is_saved(self, profiles):
        profiles.handle_update_custom_configuration(_run_from_delta(), version=PROFILE)

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        (rule,) = saved.routing.tables[0].rules
        assert [action.model_dump() for action in rule.actions] == _run_from()

    @pytest.mark.parametrize(
        ("profile", "refusal"),
        [
            ("gone", "'gone' does not exist, or you cannot use it"),
            ("blueprints", "processes in Blueprint mode"),
            ("redacting", "has a preprocessing hook"),
            (PROFILE, "names the profile it is saved in"),
        ],
    )
    def test_a_profile_the_run_cannot_use_is_refused(self, profiles, profile, refusal):
        with pytest.raises(ConfigurationValidationError, match=refusal):
            profiles.handle_update_custom_configuration(
                _run_from_delta(profile), version=PROFILE
            )

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id != "rerun"

    def test_a_blueprint_profile_with_no_project_runs_in_pipeline_mode(self, profiles):
        """S2-F1: the save decides the mode as the run does."""
        profiles.handle_update_custom_configuration(
            _run_from_delta("unlinked"), version=PROFILE
        )

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id == "rerun"

    def test_this_profile_with_no_project_runs_in_pipeline_mode(self, profiles):
        """Its own Blueprint flag with no project linked: Pipeline-mode starts
        and Pipeline-mode profiles are accepted, as at run time."""
        profiles.handle_update_custom_configuration(
            {"use_aws_blueprints": True, **_run_from_delta(start_at="classification")},
            version=PROFILE,
        )

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id == "rerun"

    def test_this_profile_with_a_project_runs_in_blueprint_mode(self, profiles):
        _link_project(profiles, PROFILE)

        with pytest.raises(ConfigurationValidationError, match="Blueprint mode"):
            profiles.handle_update_custom_configuration(
                {
                    "use_aws_blueprints": True,
                    **_run_from_delta(start_at="classification"),
                },
                version=PROFILE,
            )

    def test_a_profile_outside_the_callers_scope_is_refused(self, profiles):
        with pytest.raises(ConfigurationValidationError, match="cannot use it"):
            profiles.handle_update_custom_configuration(
                _run_from_delta(),
                version=PROFILE,
                routing_allowed_profiles=[PROFILE],
            )

    def test_a_profile_inside_the_callers_scope_is_saved(self, profiles):
        profiles.handle_update_custom_configuration(
            _run_from_delta(),
            version=PROFILE,
            routing_allowed_profiles=[PROFILE, "detail*"],
        )

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id == "rerun"

    def test_a_save_as_names_the_new_profile(self, profiles):
        with pytest.raises(ConfigurationValidationError, match="saved in"):
            profiles.handle_update_custom_configuration(
                {**_run_from_delta("copy"), "saveAsVersion": True}, version="copy"
            )


def _overrides_delta(overrides, start_at="extraction"):
    action = {"type": "run_from", "start_at": start_at, "overrides": overrides}
    return {
        "routing": {"tables": [{"rules": [{"id": "escalate", "actions": [action]}]}]}
    }


def _schema(**enums):
    """A configuration schema that offers ``enums`` for the model settings named."""
    schema: dict = {"type": "object", "properties": {}}
    for key, models in enums.items():
        node = schema
        for part in key.split("__"):
            node = node["properties"].setdefault(
                part, {"type": "object", "properties": {}}
            )
        node["type"] = "string"
        node["enum"] = list(models)
        node.pop("properties")
    return schema


class TestOverridesAtTheWriteBoundary:
    """A save checks an override's model against the stack's configuration schema."""

    @pytest.fixture
    def profiles(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        return manager

    def test_a_model_the_schema_offers_is_saved(self, profiles):
        from idp_common.config.constants import CONFIG_TYPE_SCHEMA

        profiles.save_configuration(
            CONFIG_TYPE_SCHEMA,
            _schema(extraction__model=[_SMALL_MODEL, _LARGE_MODEL, "LambdaHook"]),
        )

        profiles.handle_update_custom_configuration(
            _overrides_delta({"extraction.model": _LARGE_MODEL}), version=PROFILE
        )

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        (action,) = saved.routing.tables[0].rules[0].actions
        assert action.overrides == {"extraction.model": _LARGE_MODEL}
        assert action.profile == ""

    def test_a_model_the_schema_does_not_offer_is_refused(self, profiles):
        from idp_common.config.constants import CONFIG_TYPE_SCHEMA

        profiles.save_configuration(
            CONFIG_TYPE_SCHEMA,
            _schema(extraction__confidence__model=[_SMALL_MODEL]),
        )

        with pytest.raises(
            ConfigurationValidationError, match="not a model this deployment offers"
        ):
            profiles.handle_update_custom_configuration(
                _overrides_delta({"extraction.confidence.model": _LARGE_MODEL}),
                version=PROFILE,
            )

        saved = profiles.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.routing.tables[0].rules[0].id != "escalate"

    def test_without_a_schema_record_the_model_is_checked_for_its_form(self, profiles):
        profiles.handle_update_custom_configuration(
            _overrides_delta({"extraction.model": "us.example.new-model-v1:0"}),
            version=PROFILE,
        )

    def test_a_value_out_of_range_is_refused_at_the_write(self, profiles):
        with pytest.raises(ConfigurationValidationError, match="less than or equal"):
            profiles.handle_update_custom_configuration(
                _overrides_delta({"summarization.temperature": 3}),
                version=PROFILE,
            )

    def test_the_schema_is_read_once_per_save(self, profiles, monkeypatch):
        from idp_common.config.constants import CONFIG_TYPE_SCHEMA

        reads = []
        read = profiles.get_configuration

        def counting(config_type, version=None):
            if config_type == CONFIG_TYPE_SCHEMA:
                reads.append(config_type)
            return read(config_type, version)

        monkeypatch.setattr(profiles, "get_configuration", counting)
        overrides = {
            "extraction.model": _LARGE_MODEL,
            "summarization.model": _LARGE_MODEL,
        }

        profiles.handle_update_custom_configuration(
            _overrides_delta(overrides), version=PROFILE
        )

        assert reads == [CONFIG_TYPE_SCHEMA]


class TestACopy:
    """Create profile sends the source's whole configuration with `copyOf`."""

    @pytest.fixture
    def source(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(classes=copy.deepcopy(_CLASSES), routing=_NAMES_A_REMOVED_CLASS),
            version=PROFILE,
        )
        return manager

    @staticmethod
    def _copy(manager, **change):
        """What the web UI sends: the source's Default merged with its Custom."""
        default = manager.get_configuration(CONFIG_TYPE_CONFIG, "default")
        full = default.model_dump(mode="python", exclude={"config_type"})
        deep_update(full, manager.get_raw_configuration(CONFIG_TYPE_CONFIG, PROFILE))
        return {**full, **change, "saveAsVersion": True, "copyOf": PROFILE}

    def test_routing_copied_unchanged_is_saved_with_a_warning(self, source):
        warnings = []

        source.handle_update_custom_configuration(
            self._copy(source),
            version="lending-copy",
            routing_queue_lookup=_approvals_only,
            warnings=warnings,
        )

        saved = source.get_configuration(CONFIG_TYPE_CONFIG, "lending-copy")
        assert saved.routing.tables[0].rules[0].id == "checks"
        (warning,) = warnings
        assert warning.startswith(
            "The routing rules copied unchanged from 'lending' do not pass the "
            "save checks: Routing table 'review-routing', rule 'checks'"
        )
        assert "'Bank-checks' is not a class of this profile" in warning
        raw = source.get_raw_configuration(CONFIG_TYPE_CONFIG, "lending-copy")
        assert "copyOf" not in raw

    def test_routing_changed_in_the_copy_is_refused(self, source):
        """`copyOf` names where to compare; it does not turn the check off."""
        changed = copy.deepcopy(_NAMES_A_REMOVED_CLASS)
        changed["tables"][0]["rules"][0]["id"] = "renamed"

        with pytest.raises(ConfigurationValidationError, match="'Bank-checks'"):
            source.handle_update_custom_configuration(
                self._copy(source, routing=changed),
                version="lending-copy",
                routing_queue_lookup=_approvals_only,
                warnings=[],
            )

        assert source.get_raw_configuration(CONFIG_TYPE_CONFIG, "lending-copy") is None

    def test_a_copy_of_a_profile_that_does_not_exist_is_refused(self, source):
        delta = {**self._copy(source), "copyOf": "no-such-profile"}

        with pytest.raises(ConfigurationValidationError, match="'Bank-checks'"):
            source.handle_update_custom_configuration(
                delta, version="lending-copy", routing_queue_lookup=_approvals_only
            )

    def test_a_copy_with_valid_routing_adds_no_warning(self, source):
        warnings = []
        valid = {"tables": [{"rules": [_rule("everything")]}]}
        source.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(routing=valid), version=PROFILE
        )

        source.handle_update_custom_configuration(
            self._copy(source),
            version="lending-copy",
            routing_queue_lookup=_approvals_only,
            warnings=warnings,
        )

        assert warnings == []


_ACTIONS_FORM = (
    "the outcome is a list of actions: write actions: [{type: review_queue, "
    "queue: <id>}], or actions: [] for no review"
)


class TestTheSingleOutcomeShape:
    """No release reads or writes the single outcome; a write that carries it is
    refused.

    The models drop the keys, so without the refusal the routing rule would be
    saved as "not reviewed" and nobody would be told.
    """

    def _refused(self, raw) -> str:
        with pytest.raises(ConfigurationValidationError) as raised:
            refuse_single_outcome_shape(raw)
        return str(raised.value)

    def test_a_rule_with_an_outcome_is_refused_by_name(self):
        raw = {
            "tables": [
                {
                    "id": "review-routing",
                    "rules": [
                        {"id": "fine", "actions": []},
                        {"id": "old", "outcome": {"kind": "queue", "queue": "q"}},
                    ],
                }
            ]
        }

        assert self._refused(raw) == (
            f"Routing table 'review-routing', rule 'old': {_ACTIONS_FORM}"
        )

    def test_a_table_and_a_rule_with_no_id_are_named_by_position(self):
        raw = {"tables": [{"rules": [{"actions": []}, {"outcome": {}}]}]}

        assert self._refused(raw) == f"Routing table '#1', rule '#2': {_ACTIONS_FORM}"

    def test_an_outcome_beside_actions_is_still_refused(self):
        raw = {"tables": [{"rules": [{"id": "both", "actions": [], "outcome": {}}]}]}

        assert "rule 'both'" in self._refused(raw)

    @pytest.mark.parametrize("key", ["kind", "queue"])
    def test_a_default_outcome_with_a_single_outcome_key_is_refused(self, key):
        raw = {"tables": [{"id": "t", "rules": [], "default_outcome": {key: "x"}}]}

        assert self._refused(raw) == (
            f"Routing table 't', default outcome: {_ACTIONS_FORM}"
        )

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            "routing",
            [],
            {},
            {"tables": None},
            {"tables": "one"},
            {"tables": ["not a table", None]},
            {"tables": [{"rules": None, "default_outcome": None}]},
            {"tables": [{"rules": ["not a rule", None], "default_outcome": "none"}]},
            {"max_consecutive_placements": 5},
        ],
    )
    def test_anything_else_is_left_to_the_validation(self, raw):
        refuse_single_outcome_shape(raw)

    def test_the_shape_of_this_release_is_not_refused(self):
        refuse_single_outcome_shape(
            {
                "tables": [
                    {
                        "rules": [_rule(reason="Held.")],
                        "default_outcome": {"actions": _queue("default"), "reason": ""},
                    }
                ]
            }
        )
        refuse_single_outcome_shape(IDPConfig().routing.model_dump())


class TestTheSingleOutcomeShapeAtTheWriteBoundary:
    def _delta(self, table) -> dict:
        return {"routing": {"tables": [table]}}

    def test_a_raw_outcome_is_refused_and_nothing_is_saved(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="before"), version=PROFILE
        )
        delta = self._delta(
            {
                "rules": [
                    {
                        "id": "everything",
                        "conditions": [],
                        "outcome": {"kind": "queue", "queue": "approvals"},
                    }
                ]
            }
        )

        with pytest.raises(ConfigurationValidationError) as raised:
            manager.handle_update_custom_configuration(
                {**delta, "notes": "after"}, version=PROFILE
            )

        assert str(raised.value) == (
            f"Routing table '#1', rule 'everything': {_ACTIONS_FORM}"
        )
        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.notes == "before"
        assert [rule.id for rule in saved.routing.tables[0].rules] == [
            "builtin-extraction-failed",
            "builtin-confidence-alerts",
            "builtin-missing-required",
        ]

    def test_a_raw_default_outcome_kind_is_refused(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        delta = self._delta(
            {
                "id": "review-routing",
                "rules": [],
                "default_outcome": {"kind": "queue", "queue": "default"},
            }
        )

        with pytest.raises(ConfigurationValidationError) as raised:
            manager.handle_update_custom_configuration(delta, version=PROFILE)

        assert str(raised.value) == (
            f"Routing table 'review-routing', default outcome: {_ACTIONS_FORM}"
        )

    @pytest.mark.parametrize("flag", ["saveAsVersion", "saveAsDefault"])
    def test_save_as_version_and_save_as_default_refuse_it_too(self, manager, flag):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        delta = self._delta(
            {"rules": [{"id": "old", "outcome": {"kind": "no_review"}}]}
        )

        with pytest.raises(ConfigurationValidationError, match="rule 'old'"):
            manager.handle_update_custom_configuration(
                {**delta, flag: True}, version="new-profile"
            )

    def test_a_delta_without_routing_is_not_checked_for_it(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)

        manager.handle_update_custom_configuration(
            {"notes": "an unrelated change"}, version=PROFILE
        )

        assert manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE).notes == (
            "an unrelated change"
        )


_VERDICT = _condition(
    "policy_rule_verdict", '"fail"', path="invoice_controls.total_matches_lines"
)
_FAILED = _condition("failed_policy_rule_count", "> 0")
_OFF = {"enabled": False}


def _tests_warning(rule_id, inputs) -> str:
    return (
        f"Routing table 'review-routing', rule '{rule_id}': this routing rule tests "
        f"a policy rule result ({inputs}), and policy rule validation is off for "
        f"this profile or it has no policies, so the routing rule never matches."
    )


def _shows_warning(where, placeholders) -> str:
    return (
        f"Routing table 'review-routing', {where}: the reason shows a policy rule "
        f"result ({placeholders}), which is empty while policy rule validation is "
        f"off."
    )


class TestRoutingWarnings:
    def _rules(self):
        return [
            _rule("by-verdict", [_VERDICT]),
            _rule("plain", [_condition("page_count", "> 5")]),
            _rule("by-count", [_condition("reviewed", "false"), _FAILED]),
        ]

    def test_one_warning_for_each_routing_rule_while_validation_is_off(self):
        config = _config(self._rules(), rule_validation=_OFF)

        assert routing_warnings(config) == [
            _tests_warning(
                "by-verdict", "policy_rule_verdict invoice_controls.total_matches_lines"
            ),
            _tests_warning("by-count", "failed_policy_rule_count"),
        ]

    def test_a_profile_with_no_policies_is_warned_too(self):
        rules = [_rule("by-count", [_FAILED])]
        config = _config(rules, policy_classes=[])

        assert routing_warnings(config) == [
            _tests_warning("by-count", "failed_policy_rule_count")
        ]

    def test_no_warning_while_validation_is_on(self):
        config = _config(self._rules())

        assert routing_warnings(config) == []

    def test_a_disabled_routing_rule_is_not_warned_about(self):
        rules = [
            _rule("by-verdict", [_VERDICT], enabled=False),
            _rule(
                "shows-it",
                reason="{failed_policy_rule_count} failed",
                enabled=False,
            ),
        ]

        assert routing_warnings(_config(rules, rule_validation=_OFF)) == []

    def test_a_reason_that_only_shows_a_policy_result(self):
        rules = [
            _rule(
                "shows-it",
                [_condition("page_count", "> 5")],
                reason=(
                    "{failed_policy_rule_count} failed of {page_count} pages; "
                    "{policy_rule_verdict:legacy_policy.signed}, again "
                    "{failed_policy_rule_count}"
                ),
            )
        ]

        assert routing_warnings(_config(rules, rule_validation=_OFF)) == [
            _shows_warning(
                "rule 'shows-it'",
                "{failed_policy_rule_count}, {policy_rule_verdict:legacy_policy.signed}",
            )
        ]

    def test_a_routing_rule_that_tests_and_shows_gets_the_one_about_the_test(self):
        rules = [_rule("both", [_FAILED], reason="{failed_policy_rule_count} failed")]

        assert routing_warnings(_config(rules, rule_validation=_OFF)) == [
            _tests_warning("both", "failed_policy_rule_count")
        ]

    def test_the_inputs_a_routing_rule_tests_are_named_once(self):
        rules = [_rule("twice", [_FAILED, _VERDICT, _FAILED])]

        assert routing_warnings(_config(rules, rule_validation=_OFF)) == [
            _tests_warning(
                "twice",
                "failed_policy_rule_count, policy_rule_verdict "
                "invoice_controls.total_matches_lines",
            )
        ]

    def test_the_default_outcomes_reason(self):
        config = _config(
            [_rule("plain")],
            rule_validation=_OFF,
            default_outcome={
                "actions": _queue("default"),
                "reason": "{failed_policy_rule_count:invoice_controls} failed",
            },
        )

        assert routing_warnings(config) == [
            _shows_warning(
                "default outcome", "{failed_policy_rule_count:invoice_controls}"
            )
        ]

    def test_a_reason_that_does_not_parse_is_ignored(self):
        rules = [_rule("broken", reason="{failed_policy_rule_count} of {")]

        assert routing_warnings(_config(rules, rule_validation=_OFF)) == []

    def test_a_table_with_no_policy_input_has_no_warning(self):
        assert routing_warnings(IDPConfig()) == []
        assert routing_warnings(_config(rule_validation=_OFF)) == []

    @pytest.mark.parametrize("config", [None, {}, object(), {"routing": "x"}])
    def test_it_never_raises(self, config):
        assert routing_warnings(config) == []

    def test_a_table_it_cannot_read_gives_what_it_had_and_is_logged(self, caplog):
        from types import SimpleNamespace

        readable = _config([_rule("by-count", [_FAILED])], rule_validation=_OFF)
        config = SimpleNamespace(
            rule_validation=_OFF,
            policy_classes=[],
            routing=SimpleNamespace(tables=[readable.routing.tables[0], object()]),
        )

        with caplog.at_level("WARNING"):
            warnings = routing_warnings(config)

        assert warnings == [_tests_warning("by-count", "failed_policy_rule_count")]
        assert "event=routing_warnings_failed" in caplog.text

    def test_a_warning_keeps_the_prefix_a_refusal_has(self):
        """The web UI reads the routing rule's id out of ``rule '<id>'``."""
        (warning,) = routing_warnings(
            _config([_rule("by-count", [_FAILED])], rule_validation=_OFF)
        )

        assert warning.startswith("Routing table 'review-routing', rule 'by-count': ")
        refusal = _refused(_config([_rule("by-count", [_condition("nope")])]))
        assert refusal.startswith("Routing table 'review-routing', rule 'by-count'")


_BY_COUNT = _tests_warning("by-count", "failed_policy_rule_count")


def _by_count_delta(**more) -> dict:
    """A write whose one routing rule tests a policy rule result."""
    return {"routing": {"tables": [{"rules": [_rule("by-count", [_FAILED])]}]}, **more}


class TestWarningsReturnedByASave:
    """``handle_update_custom_configuration`` adds them to the list it is given.

    The profiles here hold no policies unless a case says so, so policy rule
    validation does not run and a routing rule that tests its result is warned
    about.
    """

    def test_a_normal_update_collects_them_and_still_returns_a_bool(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        collected = []

        result = manager.handle_update_custom_configuration(
            _by_count_delta(), version=PROFILE, warnings=collected
        )

        assert result is True
        assert collected == [_BY_COUNT]
        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert [rule.id for rule in saved.routing.tables[0].rules] == ["by-count"]

    def test_a_save_that_leaves_routing_alone_collects_them_too(self, manager):
        """Turning policy rule validation off is what stops the rule matching."""
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, _config([_rule("by-count", [_FAILED])]), version=PROFILE
        )
        while_on, once_off = [], []

        manager.handle_update_custom_configuration(
            {"notes": "an unrelated change"}, version=PROFILE, warnings=while_on
        )
        manager.handle_update_custom_configuration(
            {"rule_validation": _OFF}, version=PROFILE, warnings=once_off
        )

        assert while_on == []
        assert once_off == [_BY_COUNT]

    @pytest.mark.parametrize("flag", ["saveAsVersion", "saveAsDefault"])
    def test_save_as_version_and_save_as_default_collect_them(self, manager, flag):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        collected = []

        result = manager.handle_update_custom_configuration(
            _by_count_delta(**{flag: True}), version="new-profile", warnings=collected
        )

        assert result is True
        assert collected == [_BY_COUNT]
        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, "new-profile")
        assert [rule.id for rule in saved.routing.tables[0].rules] == ["by-count"]

    def test_save_as_version_with_no_default_stored_collects_them(self, manager):
        """The branch that saves the write as it is, with nothing to merge onto."""
        collected = []

        manager.handle_update_custom_configuration(
            _by_count_delta(saveAsVersion=True),
            version="new-profile",
            warnings=collected,
        )

        assert manager.get_raw_configuration(CONFIG_TYPE_CONFIG, "default") is None
        assert collected == [_BY_COUNT]

    def test_reset_to_default_collects_none(self, manager):
        """Reset copies the default as it is stored and reports nothing about it."""
        default = IDPConfig(**_by_count_delta())
        assert routing_warnings(default) == [_BY_COUNT]
        manager.save_configuration(CONFIG_TYPE_CONFIG, default, version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        collected = []

        manager.handle_update_custom_configuration(
            {"resetToDefault": True}, version=PROFILE, warnings=collected
        )

        assert collected == []
        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert [rule.id for rule in saved.routing.tables[0].rules] == ["by-count"]

    def test_the_list_is_added_to_not_replaced(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        collected = ["from an earlier step"]

        manager.handle_update_custom_configuration(
            _by_count_delta(), version=PROFILE, warnings=collected
        )

        assert collected == ["from an earlier step", _BY_COUNT]

    def test_a_save_with_nothing_to_warn_about_leaves_the_list_empty(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)
        collected = []

        manager.handle_update_custom_configuration(
            {"notes": "an unrelated change"}, version=PROFILE, warnings=collected
        )

        assert collected == []

    def test_a_refused_save_raises_as_before(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)

        with pytest.raises(ConfigurationValidationError, match="'UNIQUE'"):
            manager.handle_update_custom_configuration(
                _BAD_DELTA, version=PROFILE, warnings=[]
            )

    def test_without_a_list_the_save_is_unchanged(self, manager):
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        manager.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version=PROFILE)

        assert (
            manager.handle_update_custom_configuration(
                _by_count_delta(), version=PROFILE
            )
            is True
        )


#: One condition per refusal ``check_routing_condition`` makes, both sizes included.
_REFUSED_CONDITIONS = {
    "path-too-long": _condition(
        "field_value", "> 1", path="Invoice:" + "x" * MAX_PATH_BYTES
    ),
    "test-too-long": _condition(
        "document_class", '"' + "x" * (MAX_TEST_BYTES - 1) + '"'
    ),
    "unknown-input": _condition("document_colour"),
    "needs-path": _condition("field_value"),
    "takes-no-path": _condition("reviewed", "true", path="Total"),
    "unknown-aggregate": _condition("section_classes", '"W2"', aggregate="median"),
    "aggregate-on-single": _condition("page_count", "> 1", aggregate="all"),
    "syntax": _condition("page_count", "> "),
    "field-class": _condition("field_value", "> 1", path="Receipt:Total"),
    "field-missing": _condition("field_value", "> 1", path="Invoice:Totl"),
    "policy-rule": _condition(
        "policy_rule_verdict", '"fail"', path="invoice_controls.missing"
    ),
    "policy-type": _condition("failed_policy_rule_count", "> 0", path="tax_x"),
    "class": _condition("class_present", "false", path="Receipt"),
    "literal-kind": _condition("page_count", '"ten"'),
    "count-literal": _condition("section_classes", '"W2"', aggregate="count"),
}


class TestCheckRoutingCondition:
    """``check_routing_condition``: one condition, the check Save runs (IDP-0015)."""

    @staticmethod
    def _checked(condition):
        from types import SimpleNamespace

        from idp_common.config.routing_models import RoutingCondition
        from idp_common.config.routing_validation import check_routing_condition

        # Only the classes and policy classes are read, as the Validate action
        # sends them.
        config = SimpleNamespace(
            classes=copy.deepcopy(_CLASSES),
            policy_classes=copy.deepcopy(_POLICY_CLASSES),
        )
        with pytest.raises(ConfigurationValidationError) as raised:
            check_routing_condition(
                config,
                RoutingCondition(**condition),
                table_id="review-routing",
                rule_id="the-rule",
            )
        return raised.value

    @pytest.mark.parametrize(
        "condition", list(_REFUSED_CONDITIONS.values()), ids=list(_REFUSED_CONDITIONS)
    )
    def test_same_message_as_validate_routing(self, condition):
        assert str(self._checked(condition)) == _condition_refused(condition)

    def test_column_reported(self):
        error = self._checked(_condition("page_count", "> "))
        assert error.column == 3
        assert "column 3" in str(error)
        assert self._checked(_condition("document_colour")).column is None

    def test_a_valid_condition_passes(self):
        from idp_common.config.routing_models import RoutingCondition
        from idp_common.config.routing_validation import check_routing_condition

        check_routing_condition(
            _config(),
            RoutingCondition(**_condition("field_value", "> 1", path="Invoice:Total")),
            table_id="review-routing",
            rule_id="r1",
        )

    def test_validate_routing_reports_the_column_too(self):
        with pytest.raises(ConfigurationValidationError) as raised:
            validate_routing(
                _config([_rule("the-rule", [_condition("page_count", "> ")])])
            )
        assert raised.value.column == 3
