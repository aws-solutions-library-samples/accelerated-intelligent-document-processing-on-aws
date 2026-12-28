# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Routing tables at hook points: the model and what a save checks.

A section holds up to 20 tables with unique ids, and at most one enabled table at
the Review Routing step. A table at a hook stage reads the inputs its stage has,
runs the document again, overrides later steps or does nothing, and is at a stage the profile's
processing mode reaches. ``test_routing_validation.py`` covers what a table at the
Review Routing step is held to, and ``test_routing_override_action.py`` the
``override`` action.
"""

import copy

import pytest

from idp_common.config import routing_models
from idp_common.config.configuration_manager import ConfigurationValidationError
from idp_common.config.models import IDPConfig
from idp_common.config.routing_models import (
    HOOK_STAGES,
    STAGE_AFTER_POLICY_RULE_VALIDATION,
    STAGES,
    RoutingConfig,
    RoutingTable,
    tables_at,
)
from idp_common.config.routing_validation import (
    ALL_STAGES,
    FROM_CLASSIFICATION,
    FROM_EXTRACTION,
    FROM_RULE_VALIDATION,
    HOOK_ROUTING_INPUTS,
    HOOK_STAGES_ONLY,
    MAX_LABEL_BYTES,
    MAX_TABLES,
    REVIEW_ROUTING_STEP_ONLY,
    ROUTING_INPUTS,
    hooks_before,
    inputs_at,
    routing_input,
    routing_warnings,
    run_from_starts,
    validate_routing,
)

pytestmark = pytest.mark.unit

_CLASSES = [
    {
        "$id": "Invoice",
        "x-aws-idp-document-type": "Invoice",
        "type": "object",
        "properties": {"Total": {"type": "number"}},
    }
]
_POLICY_CLASSES = [
    {
        "$id": "invoice_controls",
        "x-aws-idp-policy-type": "invoice_controls",
        "rule_properties": {"total_matches_lines": {"description": "Totals"}},
    }
]

#: A condition on each input that the save accepts at a stage that has it.
_CONDITION_OF = {
    "document_class": {"input": "document_class", "test": '"Invoice"'},
    "section_classes": {"input": "section_classes", "test": '"Invoice"'},
    "class_present": {"input": "class_present", "path": "Invoice", "test": "true"},
    "page_count": {"input": "page_count", "test": "> 1"},
    "section_count": {"input": "section_count", "test": "> 1"},
    "confidence_alert_count": {"input": "confidence_alert_count", "test": "> 0"},
    "missing_required_field_count": {
        "input": "missing_required_field_count",
        "test": "> 0",
    },
    "extraction_failed_count": {"input": "extraction_failed_count", "test": "> 0"},
    "route_missing_required_fields": {
        "input": "route_missing_required_fields",
        "test": "true",
    },
    "field_value": {"input": "field_value", "path": "Invoice:Total", "test": "> 1"},
    "policy_rule_verdict": {
        "input": "policy_rule_verdict",
        "path": "invoice_controls.total_matches_lines",
        "test": '"fail"',
    },
    "failed_policy_rule_count": {"input": "failed_policy_rule_count", "test": "> 0"},
    "reviewed": {"input": "reviewed", "test": "false"},
    "review_result": {"input": "review_result", "test": '"accepted"'},
    "review_reason": {"input": "review_reason", "test": '"x"'},
    "processing_mode": {"input": "processing_mode", "test": '"pipeline"'},
    "hook_result": {
        "input": "hook_result",
        "path": "ocr-scorer.ocr_quality",
        "test": '"LOW"',
    },
}

_RUN_FROM = {"type": "run_from", "start_at": "classification", "profile": "careful"}


def _review_table(**over):
    """The Review Routing step's table, which holds no hook-stage rule."""
    return {"id": "review-routing", "rules": [], **over}


def _hook_table(stage="post_ocr", conditions=None, actions=None, **over):
    return {
        "id": "ocr-quality",
        "stage": stage,
        "order": 20,
        "rules": [
            {
                "id": "low",
                "conditions": conditions if conditions is not None else [],
                "actions": [_RUN_FROM] if actions is None else actions,
            }
        ],
        **over,
    }


def _config(*tables, blueprint=False, hooks=None):
    config = {
        "classes": copy.deepcopy(_CLASSES),
        "policy_classes": copy.deepcopy(_POLICY_CLASSES),
        "routing": {"tables": list(tables)},
        "use_aws_blueprints": blueprint,
    }
    config.update(hooks or {})
    return IDPConfig(**config)


def _refused(config) -> str:
    with pytest.raises(ConfigurationValidationError) as raised:
        validate_routing(config)
    return str(raised.value)


class TestTheModel:
    def test_a_table_has_a_label_a_switch_and_an_order(self):
        table = RoutingTable.model_validate(
            {"id": "t", "label": "After OCR", "enabled": False, "order": 20}
        )

        assert (table.label, table.enabled, table.order) == ("After OCR", False, 20)

    def test_the_defaults_are_left_out_of_a_dump(self):
        """A table that does not use the new fields is stored as before."""
        dumped = RoutingTable().model_dump()

        assert {"label", "enabled", "order"}.isdisjoint(dumped)

    def test_a_table_that_sets_them_keeps_them(self):
        dumped = RoutingTable(label="x", enabled=False, order=5).model_dump()

        assert (dumped["label"], dumped["enabled"], dumped["order"]) == ("x", False, 5)

    def test_an_order_the_row_stores_as_text_is_read(self):
        """Configuration rows store numbers as text."""
        assert RoutingTable.model_validate({"order": "20"}).order == 20

    def test_tables_at_lists_the_enabled_tables_of_a_stage_in_order(self):
        routing = RoutingConfig(
            tables=[
                RoutingTable(id="a", stage="post_ocr"),
                RoutingTable(id="b", stage="post_ocr", enabled=False),
                RoutingTable(id="c"),
                RoutingTable(id="d", stage="post_ocr", order=1),
            ]
        )

        assert [t.id for t in tables_at(routing, "post_ocr")] == ["a", "d"]
        assert tables_at(None, "post_ocr") == []

    def test_the_stage_literals_of_the_catalogue_are_the_models_stages(self):
        """The catalogue generator reads literals, so they are written out twice."""
        assert ALL_STAGES == STAGES
        assert HOOK_STAGES_ONLY == HOOK_STAGES
        assert REVIEW_ROUTING_STEP_ONLY == (STAGE_AFTER_POLICY_RULE_VALIDATION,)
        for later in (FROM_CLASSIFICATION, FROM_EXTRACTION, FROM_RULE_VALIDATION):
            assert later == STAGES[STAGES.index(later[0]) :]

    def test_every_hook_stage_names_a_hook_point(self):
        assert set(routing_models.HOOK_POINT_OF_STAGE) == set(HOOK_STAGES)


class TestTheLimits:
    def test_twenty_tables_are_accepted(self):
        """The figure of the contract (#2571), written out rather than read from
        the module, so a changed limit fails here."""
        tables = [_review_table()] + [
            _hook_table(id=f"t{n}", actions=[]) for n in range(19)
        ]

        validate_routing(_config(*tables))
        assert MAX_TABLES == 20

    def test_a_twenty_first_table_is_refused(self):
        tables = [_review_table()] + [
            _hook_table(id=f"t{n}", actions=[]) for n in range(20)
        ]

        assert _refused(_config(*tables)) == (
            "The routing section holds 21 tables; the limit is 20"
        )

    def test_a_table_id_used_twice_is_refused(self):
        message = _refused(_config(_review_table(), _review_table(enabled=False)))

        assert message == (
            "Routing table 'review-routing': the table id is used by another table"
        )

    def test_a_long_label_is_refused(self):
        message = _refused(_config(_review_table(label="l" * (MAX_LABEL_BYTES + 1))))

        assert "the table label is longer than" in message

    def test_a_stage_that_does_not_exist_is_refused_naming_the_stages(self):
        message = _refused(_config(_hook_table(stage="post_assessment")))

        assert "the stage 'post_assessment' is not supported" in message
        assert ", ".join(STAGES) in message


class TestTheReviewRoutingStep:
    def test_one_enabled_table_there_and_one_off_are_accepted(self):
        validate_routing(
            _config(_review_table(), _review_table(id="spare", enabled=False))
        )

    def test_two_enabled_tables_there_are_refused(self):
        message = _refused(_config(_review_table(), _review_table(id="second")))

        assert message.startswith("Routing table 'second': tables 'review-routing',")
        assert "at most one table there can be enabled" in message

    def test_a_section_with_only_hook_tables_is_accepted(self):
        validate_routing(_config(_hook_table()))


class TestInputsByStage:
    def test_the_catalogue_of_each_input_is_the_one_documented(self):
        """The stages each input has a value at, checked against what
        ``routing_inputs`` computes from the document at that point."""
        stages = {
            entry.name: entry.stages for entry in ROUTING_INPUTS + HOOK_ROUTING_INPUTS
        }

        assert stages == {
            "document_class": FROM_CLASSIFICATION,
            "section_classes": FROM_CLASSIFICATION,
            "class_present": FROM_CLASSIFICATION,
            "section_count": FROM_CLASSIFICATION,
            "page_count": ALL_STAGES,
            "processing_mode": ALL_STAGES,
            "route_missing_required_fields": ALL_STAGES,
            "confidence_alert_count": FROM_EXTRACTION,
            "missing_required_field_count": FROM_EXTRACTION,
            "extraction_failed_count": FROM_EXTRACTION,
            "field_value": FROM_EXTRACTION,
            "reviewed": FROM_EXTRACTION,
            "policy_rule_verdict": FROM_RULE_VALIDATION,
            "failed_policy_rule_count": FROM_RULE_VALIDATION,
            "review_result": REVIEW_ROUTING_STEP_ONLY,
            "review_reason": REVIEW_ROUTING_STEP_ONLY,
            "hook_result": HOOK_STAGES_ONLY,
        }
        assert set(_CONDITION_OF) == set(stages)

    def test_hook_result_is_left_out_of_the_editor_catalogue(self):
        """The rule editor does not offer it yet; the server knows it."""
        assert "hook_result" not in {entry.name for entry in ROUTING_INPUTS}
        assert routing_input("hook_result") is not None

    @pytest.mark.parametrize("stage", STAGES)
    @pytest.mark.parametrize("name", sorted(_CONDITION_OF))
    def test_a_save_accepts_an_input_exactly_where_its_stage_has_it(self, name, stage):
        condition = _CONDITION_OF[name]
        actions = (
            [] if stage in HOOK_STAGES else [{"type": "review_queue", "queue": "a"}]
        )
        table = _hook_table(stage=stage, conditions=[condition], actions=actions)
        tables = [table] if stage in HOOK_STAGES else [dict(table, id="review-routing")]
        config = _config(*tables)

        if stage in routing_input(name).stages:
            validate_routing(config)
        else:
            message = _refused(config)
            assert f"'{name}' has no value at {stage}" in message
            assert f"inputs at {stage}:" in message

    def test_field_value_at_post_ocr_is_refused_naming_the_input_and_the_stage(self):
        """The acceptance case of #2578."""
        message = _refused(
            _config(_hook_table(conditions=[_CONDITION_OF["field_value"]]))
        )

        assert message == (
            "Routing table 'ocr-quality', rule 'low', input 'field_value "
            "Invoice:Total': 'field_value' has no value at post_ocr, so a table "
            "there cannot read it (inputs at post_ocr: page_count, "
            "route_missing_required_fields, processing_mode, hook_result)"
        )

    def test_inputs_at_lists_the_stage_inputs_in_catalogue_order(self):
        assert [entry.name for entry in inputs_at("post_ocr")] == [
            "page_count",
            "route_missing_required_fields",
            "processing_mode",
            "hook_result",
        ]

    @pytest.mark.parametrize(
        "path",
        ["ocr-scorer", "ocr-scorer.", ".quality", "ocr scorer.q", "a.b.c.d.e.f"],
    )
    def test_a_hook_result_path_that_names_no_key_is_refused(self, path):
        condition = {"input": "hook_result", "path": path, "test": '"LOW"'}

        message = _refused(_config(_hook_table(conditions=[condition])))

        assert "<featureId>.<key>" in message

    def test_a_hook_result_inside_an_object_is_accepted(self):
        condition = {"input": "hook_result", "path": "scorer.page.grade", "test": "-"}

        validate_routing(_config(_hook_table(conditions=[condition])))

    def test_a_hook_result_takes_any_kind_of_literal(self):
        """A hook's result is text, a number or true/false."""
        for test in ('"LOW"', "< 0.5", "true"):
            condition = {"input": "hook_result", "path": "s.q", "test": test}
            validate_routing(_config(_hook_table(conditions=[condition])))


class TestActionsAtAHookStage:
    def test_a_review_queue_action_is_refused(self):
        actions = [{"type": "review_queue", "queue": "default"}]

        message = _refused(_config(_hook_table(actions=actions)))

        assert message == (
            "Routing table 'ocr-quality', rule 'low', action 1: a review_queue action "
            "holds the document for review, which only a table at the Review Routing "
            "step (after_policy_rule_validation) does; at post_ocr use run_from, "
            "override, or no action"
        )

    @pytest.mark.parametrize("stage", STAGES)
    def test_an_override_action_is_taken_at_a_hook_stage_only(self, stage):
        """``test_routing_override_action.py`` holds the override's own checks."""
        actions = [{"type": "override", "overrides": {"summarization.enabled": False}}]
        table = _hook_table(stage=stage, actions=actions)
        if stage not in HOOK_STAGES:
            table["id"] = "review-routing"
            assert "put the table at post_rule_validation" in _refused(_config(table))
        else:
            validate_routing(_config(table))

    def test_a_table_that_does_nothing_is_accepted(self):
        validate_routing(_config(_hook_table(actions=[])))

    @pytest.mark.parametrize("stage", STAGES)
    @pytest.mark.parametrize(
        "start_at",
        ["classification", "extraction", "assessment", "policy_rule_validation"],
    )
    def test_run_from_starts_at_a_step_the_document_has_the_inputs_of(
        self, stage, start_at
    ):
        action = dict(_RUN_FROM, start_at=start_at)
        table = _hook_table(stage=stage, actions=[action])
        if stage not in HOOK_STAGES:
            table["id"] = "review-routing"

        if start_at in run_from_starts(stage):
            validate_routing(_config(table))
        else:
            message = _refused(_config(table))
            assert (
                f"'{start_at}' needs the output of a step that has not run" in message
            )

    def test_the_starts_grow_with_the_stage(self):
        assert run_from_starts("post_ocr") == ("classification",)
        assert run_from_starts("post_classification") == (
            "classification",
            "extraction",
        )
        assert len(run_from_starts("post_extraction")) == 4

    def test_a_disabled_table_is_checked_like_any_other(self):
        """So turning it on later needs no other change."""
        actions = [{"type": "review_queue", "queue": "default"}]

        message = _refused(_config(_hook_table(actions=actions, enabled=False)))

        assert "a review_queue action holds the document" in message


class TestTheProcessingMode:
    @pytest.mark.parametrize(
        "stage", ["post_ocr", "post_classification", "post_extraction"]
    )
    def test_blueprint_mode_refuses_a_stage_it_never_reaches(self, stage):
        message = _refused(
            _config(_hook_table(stage=stage, actions=[]), blueprint=True)
        )

        assert message == (
            f"Routing table 'ocr-quality': this profile processes in Blueprint mode, "
            f"which never reaches {stage}; a table there can be at "
            f"post_rule_validation or after_policy_rule_validation"
        )

    def test_blueprint_mode_accepts_policy_rule_validation(self):
        action = dict(_RUN_FROM, start_at="policy_rule_validation")
        table = _hook_table(stage="post_rule_validation", actions=[action])

        validate_routing(_config(table, blueprint=True))

    @pytest.mark.parametrize("stage", HOOK_STAGES)
    def test_pipeline_mode_reaches_every_hook_stage(self, stage):
        validate_routing(_config(_hook_table(stage=stage, actions=[])))


class TestAStackWithNoEngine:
    """C17: a headless stack deploys no DMN engine. A table at a hook stage fails
    closed, so one that names ``kie`` there would stop every document; the save
    refuses it when the caller says which engines the stack has."""

    @pytest.mark.parametrize("enabled", [True, False])
    @pytest.mark.parametrize("stage", HOOK_STAGES)
    def test_kie_at_a_hook_stage_is_refused(self, stage, enabled):
        table = _hook_table(stage=stage, actions=[], engine="kie", enabled=enabled)

        with pytest.raises(ConfigurationValidationError) as raised:
            validate_routing(_config(table), engines=("builtin",))

        assert str(raised.value) == (
            f"Routing table 'ocr-quality': the engine 'kie' is not deployed on this "
            f"stack, and a table at {stage} stops every document it cannot "
            f"evaluate; the engines here are builtin"
        )

    def test_builtin_at_a_hook_stage_is_accepted(self):
        validate_routing(_config(_hook_table(actions=[])), engines=("builtin",))

    def test_kie_at_the_review_routing_step_is_accepted(self):
        """There a missing engine sends documents to the Default queue, and a
        headless stack does not route there."""
        validate_routing(_config(_review_table(engine="kie")), engines=("builtin",))

    def test_without_the_engines_kie_is_accepted_as_registered(self):
        validate_routing(_config(_hook_table(actions=[], engine="kie")))


def _ocr_hook(feature_id="ocr-scorer", order=10, **over):
    return {"featureId": feature_id, "arn": f"arn:{feature_id}", "order": order, **over}


class TestHookResultWarnings:
    def _warnings(self, hooks, table=None):
        table = table or _hook_table(conditions=[_CONDITION_OF["hook_result"]])
        return [w for w in routing_warnings(_config(table, hooks=hooks)) if "hook" in w]

    def test_a_hook_ordered_before_the_table_gives_no_warning(self):
        assert self._warnings({"ocr": {"postHook": [_ocr_hook(order=10)]}}) == []

    def test_a_hook_of_the_same_order_runs_first(self):
        assert self._warnings({"ocr": {"postHook": [_ocr_hook(order=20)]}}) == []

    def test_a_hook_ordered_after_the_table_is_warned_about(self):
        warnings = self._warnings({"ocr": {"postHook": [_ocr_hook(order=30)]}})

        assert warnings == [
            "Routing table 'ocr-quality', rule 'low': no enabled hook 'ocr-scorer' "
            "runs before this table, so hook_result ocr-scorer.ocr_quality has no "
            "value there."
        ]

    def test_a_disabled_hook_is_warned_about(self):
        hooks = {"ocr": {"postHook": [_ocr_hook(enabled=False)]}}

        assert len(self._warnings(hooks)) == 1

    def test_a_hook_at_an_earlier_point_runs_before(self):
        table = _hook_table(
            stage="post_rule_validation", conditions=[_CONDITION_OF["hook_result"]]
        )

        assert (
            self._warnings({"ocr": {"postHook": [_ocr_hook(order=500)]}}, table) == []
        )

    def test_a_hook_at_a_later_point_does_not(self):
        hooks = {"classification": {"postHook": [_ocr_hook()]}}

        assert len(self._warnings(hooks)) == 1

    def test_the_preprocessing_hook_runs_before_every_point(self):
        hooks = {
            "preprocessing": {
                "enabled": True,
                "arn": "arn:ocr-scorer",
                "featureId": "ocr-scorer",
            }
        }

        assert self._warnings(hooks) == []

    def test_hooks_before_a_post_extraction_table_leave_out_the_section_hooks(self):
        hooks = {
            "classification": {"postHook": [_ocr_hook("classifier-check")]},
            "extraction": {"postHook": [_ocr_hook("section-hook")]},
        }
        config = _config(_hook_table(stage="post_extraction", actions=[]), hooks=hooks)

        assert hooks_before(config, config.routing.tables[0]) == ["classifier-check"]

    def test_a_save_with_the_warning_is_accepted(self):
        """Removing a hook a table reads stays possible."""
        table = _hook_table(conditions=[_CONDITION_OF["hook_result"]])

        validate_routing(_config(table))


class TestOverridesAtAHookStage:
    """A ``run_from`` at a hook stage follows the overrides rules (an override
    changes a step at or after ``start_at``) and the stage's start limits."""

    def _table(self, stage, start_at, overrides, profile="careful"):
        action = {"type": "run_from", "start_at": start_at, "overrides": overrides}
        if profile:
            action["profile"] = profile
        return _hook_table(stage=stage, actions=[action])

    def test_a_profile_and_overrides_are_accepted(self):
        table = self._table(
            "post_ocr", "classification", {"extraction.temperature": 0.2}
        )

        validate_routing(_config(table))

    def test_overrides_alone_keep_the_profile(self):
        table = self._table(
            "post_classification",
            "extraction",
            {"extraction.temperature": 0.2},
            profile="",
        )

        validate_routing(_config(table))

    def test_an_override_of_a_step_before_the_start_is_refused(self):
        overrides = {"classification.combined.llm.temperature": 0.1}
        table = self._table("post_classification", "extraction", overrides)

        message = _refused(_config(table))

        assert "is a setting of classification, which comes before extraction" in (
            message
        )

    def test_the_stage_still_limits_the_start(self):
        table = self._table(
            "post_ocr", "extraction", {"extraction.temperature": 0.2}, profile=""
        )

        message = _refused(_config(table))

        assert "'extraction' needs the output of a step that has not run at" in message

    def test_the_models_the_stack_offers_are_checked_for_a_hook_table(self):
        overrides = {"extraction.model": "us.anthropic.claude-sonnet-4-6"}
        config = _config(self._table("post_ocr", "classification", overrides))

        with pytest.raises(ConfigurationValidationError) as raised:
            validate_routing(config, model_choices=lambda key: ["some-other-model"])

        assert "not a model this deployment offers" in str(raised.value)
        validate_routing(
            config, model_choices=lambda key: ["us.anthropic.claude-sonnet-4-6"]
        )


class TestOverridesTheProfileDoesNotUse:
    """A save accepts an override this profile's settings leave idle, and says so."""

    _MODEL = "us.anthropic.claude-sonnet-4-6"

    def _warnings(self, overrides, settings, action=None, more=()):
        action = {"type": "override", **(action or {}), "overrides": overrides}
        table = _hook_table(actions=[action])
        config = _config(table, *more, hooks=settings)
        validate_routing(config)
        return [w for w in routing_warnings(config) if "no effect" in w]

    @pytest.mark.parametrize(
        "key, settings, reason",
        [
            (
                "classification.combined.llm.model",
                {"classification": {"strategy": "split_then_classify"}},
                "this profile classifies with split_then_classify, which uses its "
                "own models",
            ),
            (
                "extraction.confidence.model",
                {"extraction": {"confidence": {"mode": "off"}}},
                "confidence scoring is off for this profile",
            ),
            (
                "extraction.confidence.model",
                {
                    "extraction": {
                        "confidence": {
                            "method": "decision_model",
                            "decision_model": {
                                "endpoint": "arn:aws:lambda:us-east-1:123456789012:"
                                "function:GENAIIDP-decider"
                            },
                        }
                    }
                },
                "a decision model scores confidence in this profile",
            ),
            (
                "summarization.model",
                {"summarization": {"enabled": False}},
                "summarization is off for this profile",
            ),
        ],
    )
    def test_the_save_warns(self, key, settings, reason):
        assert self._warnings({key: self._MODEL}, settings) == [
            f"Routing table 'ocr-quality', rule 'low': the override of {key} has no "
            f"effect, because {reason}."
        ]
        assert self._warnings({key: self._MODEL}, {}) == []

    def test_confidence_in_the_extraction_call_gives_no_warning(self):
        """A section can still be scored in a separate pass there."""
        settings = {"extraction": {"confidence": {"mode": "integrated"}}}

        assert (
            self._warnings({"extraction.confidence.model": self._MODEL}, settings) == []
        )

    def test_an_outcome_that_turns_summarization_on_gives_no_warning(self):
        overrides = {"summarization.enabled": True, "summarization.model": self._MODEL}

        assert self._warnings(overrides, {"summarization": {"enabled": False}}) == []

    @pytest.mark.parametrize("enabled, count", [(True, 0), (False, 1)])
    def test_another_table_that_is_on_can_turn_summarization_on(self, enabled, count):
        on = _hook_table(
            stage="post_rule_validation",
            actions=[
                {"type": "override", "overrides": {"summarization.enabled": True}}
            ],
            id="summarize",
            enabled=enabled,
        )

        warnings = self._warnings(
            {"summarization.model": self._MODEL},
            {"summarization": {"enabled": False}},
            more=(on,),
        )

        assert len(warnings) == count

    def test_a_run_from_that_keeps_the_profile_is_checked_and_another_is_not(self):
        overrides = {"classification.combined.llm.model": self._MODEL}
        settings = {"classification": {"strategy": "split_then_classify"}}
        run_from = {"type": "run_from", "start_at": "classification"}

        assert len(self._warnings(overrides, settings, run_from)) == 1
        assert (
            self._warnings(overrides, settings, {**run_from, "profile": "careful"})
            == []
        )


_TOKENIZER = "arn:aws:lambda:us-east-1:111122223333:function:tokenizer"


def _pii_config(
    table_order=20,
    hook=None,
    action=_RUN_FROM,
    default=(),
    **over,
):
    table = _hook_table(actions=[action] if action else [], order=table_order, **over)
    table["default_outcome"] = {"actions": list(default)}
    hook = {"arn": _TOKENIZER, "featureId": "pii-anonymizer", **(hook or {})}
    return IDPConfig.model_validate(
        {
            "classes": _CLASSES,
            "ocr": {"postHook": [hook]},
            "routing": {"tables": [_review_table(), table]},
        }
    )


class TestATableBeforeThePiiTokenizer:
    """A table after OCR that runs the document again ends the run before a later
    tokenizer hook, and the next run starts with the untokenized text."""

    @pytest.mark.parametrize(
        "action",
        [
            _RUN_FROM,
            {
                "type": "run_from",
                "start_at": "classification",
                "overrides": {"extraction.top_p": 0.2},
            },
        ],
        ids=["another profile", "overrides only"],
    )
    def test_it_is_refused_with_the_order_to_use(self, action):
        with pytest.raises(ConfigurationValidationError) as raised:
            validate_routing(_pii_config(action=action))

        message = str(raised.value)
        assert "ocr-quality" in message
        assert "order is 20 and the tokenizer's 100" in message
        assert "order 100 or higher" in message

    @pytest.mark.parametrize("order", [100, 101])
    def test_the_same_order_or_a_higher_one_is_accepted(self, order):
        """On a tie the dispatcher runs the hook first."""
        validate_routing(_pii_config(table_order=order))

    def test_the_default_outcome_counts(self):
        with pytest.raises(ConfigurationValidationError, match="PII tokenizer"):
            validate_routing(_pii_config(action=None, default=[_RUN_FROM]))

    def test_the_value_protection_function_is_the_tokenizer_too(self):
        config = _pii_config(hook={"featureId": "renamed"})
        validate_routing(config)
        config.value_protection.arn = _TOKENIZER + ":live"

        with pytest.raises(ConfigurationValidationError, match="PII tokenizer"):
            validate_routing(config)

    @pytest.mark.parametrize(
        "over",
        [
            {"enabled": False},
            {"hook": {"enabled": False}},
            {"hook": {"featureId": "ocr-scorer"}},
            {"action": None},
        ],
        ids=["table off", "tokenizer off", "another hook", "never runs again"],
    )
    def test_what_cannot_pass_the_tokenizer_is_accepted(self, over):
        validate_routing(_pii_config(**over))

    def test_a_save_that_only_moves_the_tokenizer_is_checked(self):
        """`routing` is not in the write, and the stored table now comes first."""
        from idp_common.config.configuration_manager import ConfigurationManager

        config = _pii_config()
        check = ConfigurationManager._validate_routing

        with pytest.raises(ConfigurationValidationError, match="PII tokenizer"):
            check(config, {"ocr": {"postHook": [{"arn": _TOKENIZER}]}}, None)
        check(config, {"ocr": {"backend": "textract"}}, None)
