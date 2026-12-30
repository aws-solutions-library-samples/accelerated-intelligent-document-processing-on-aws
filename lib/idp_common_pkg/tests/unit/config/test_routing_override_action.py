# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``override`` action: what a save checks.

At a hook stage, an outcome can change settings of the steps still to run in this
run. The settings are the allowlist of ``run_overrides``, held to the checks a
``run_from`` action's overrides are held to, from the first step after the table's
stage. The Review Routing step takes no override: only summarization is left
there, and a table at ``post_rule_validation`` overrides it.
"""

import copy

import pytest

from idp_common.config.configuration_manager import ConfigurationValidationError
from idp_common.config.models import IDPConfig
from idp_common.config.routing_models import (
    HOOK_STAGES,
    RoutingAction,
    override_of,
)
from idp_common.config.routing_validation import override_start, validate_routing
from idp_common.config.run_overrides import (
    KIND_COUNT,
    KIND_FLAG,
    KIND_MODEL,
    MAX_OVERRIDES,
    OVERRIDE_KEYS,
    merged,
    skips_summarization,
)
from idp_common.run_plan.steps import position

pytestmark = pytest.mark.unit

_MODEL = "us.anthropic.claude-sonnet-4-6"

#: A value each kind of setting takes.
_VALUE_OF_KIND = {KIND_MODEL: _MODEL, KIND_FLAG: False, KIND_COUNT: 100}


def _value(entry):
    return _VALUE_OF_KIND.get(entry.kind, 0.5)


def _override(overrides, **fields):
    return {"type": "override", "overrides": overrides, **fields}


def _table(stage="post_classification", actions=None, **over):
    return {
        "id": "escalate",
        "stage": stage,
        "rules": [
            {
                "id": "alerts",
                "conditions": [],
                "actions": actions
                if actions is not None
                else [_override({"extraction.model": _MODEL})],
            }
        ],
        **over,
    }


def _config(*tables, blueprint=False):
    return IDPConfig(
        **{
            "routing": {"tables": copy.deepcopy(list(tables))},
            "use_aws_blueprints": blueprint,
        }
    )


def _refused(config, **kwargs) -> str:
    with pytest.raises(ConfigurationValidationError) as raised:
        validate_routing(config, **kwargs)
    return str(raised.value)


class TestTheSteps:
    """An override changes a step that runs after its table's stage."""

    @pytest.mark.parametrize("stage", HOOK_STAGES)
    @pytest.mark.parametrize("entry", OVERRIDE_KEYS, ids=lambda entry: entry.key)
    def test_a_setting_is_taken_when_its_step_is_still_to_run(self, stage, entry):
        table = _table(stage, [_override({entry.key: _value(entry)})])

        if position(entry.step) >= position(override_start(stage)):
            validate_routing(_config(table))
        else:
            message = _refused(_config(table))
            assert f"'{entry.key}' is a setting of {entry.step}, which has run by" in (
                message
            )

    def test_the_first_step_still_to_run_of_each_stage(self):
        assert {stage: override_start(stage) for stage in HOOK_STAGES} == {
            "post_ocr": "classification",
            "post_classification": "extraction",
            "post_extraction": "policy_rule_validation",
            "post_rule_validation": "summarization",
        }
        assert override_start("after_policy_rule_validation") == ""

    def test_extraction_cannot_be_overridden_after_extraction(self):
        message = _refused(
            _config(
                _table("post_extraction", [_override({"extraction.model": _MODEL})])
            )
        )

        assert message == (
            "Routing table 'escalate', rule 'alerts': 'extraction.model' is a setting "
            "of extraction, which has run by post_extraction; an override there "
            "changes summarization, and a run_from action can run extraction again"
        )

    def test_after_classification_the_extraction_model_is_taken(self):
        validate_routing(_config(_table("post_classification")))

    def test_summarization_can_be_turned_off_after_policy_rule_validation(self):
        actions = [_override({"summarization.enabled": False})]

        validate_routing(_config(_table("post_rule_validation", actions)))

    def test_blueprint_mode_overrides_summarization_after_policy_rule_validation(self):
        actions = [_override({"summarization.model": _MODEL})]

        validate_routing(
            _config(_table("post_rule_validation", actions), blueprint=True)
        )


class TestTheReviewRoutingStep:
    def test_an_override_there_is_refused_with_where_to_put_it(self):
        table = _table(
            "after_policy_rule_validation",
            [_override({"summarization.enabled": False})],
            id="review-routing",
        )

        message = _refused(_config(table))

        assert message == (
            "Routing table 'review-routing', rule 'alerts', action 1: an override "
            "action changes settings of the steps still to run, which a table at a "
            "hook stage does; to override summarization, put the table at "
            "post_rule_validation, which runs just before the Review Routing step"
        )

    def test_a_default_outcome_there_is_refused_too(self):
        table = _table(
            "after_policy_rule_validation",
            [],
            id="review-routing",
            default_outcome={"actions": [_override({"summarization.enabled": False})]},
        )

        assert "put the table at post_rule_validation" in _refused(_config(table))


class TestTheAction:
    def test_it_names_a_setting(self):
        message = _refused(_config(_table(actions=[_override({})])))

        assert message.endswith("the override action names no setting to change")

    @pytest.mark.parametrize(
        "field", [{"queue": "default"}, {"start_at": "extraction"}, {"profile": "x"}]
    )
    def test_it_takes_overrides_only(self, field):
        actions = [_override({"extraction.model": _MODEL}, **field)]

        message = _refused(_config(_table(actions=actions)))

        assert "an override action takes overrides only" in message

    def test_a_key_off_the_list_is_refused(self):
        actions = [_override({"ocr.backend": "bedrock"})]

        assert "'ocr.backend' is not a setting an override can change" in _refused(
            _config(_table(actions=actions))
        )

    @pytest.mark.parametrize(
        "overrides, problem",
        [
            ({"extraction.temperature": "hot"}, "takes a number"),
            ({"extraction.temperature": 3}, "is not valid"),
            ({"summarization.enabled": "no"}, "takes true or false"),
            ({"summarization.max_tokens": 0}, "takes a whole number above 0"),
            ({"extraction.model": " m "}, "without spaces"),
        ],
    )
    def test_a_value_is_held_to_its_field(self, overrides, problem):
        message = _refused(_config(_table("post_ocr", [_override(overrides)])))

        assert problem in message

    def test_the_number_of_settings_is_bounded(self):
        """A run plan carries at most ``MAX_OVERRIDES``; a save holds an action to it."""
        overrides = {f"k{n}": 1 for n in range(MAX_OVERRIDES + 1)}

        message = _refused(_config(_table(actions=[_override(overrides)])))

        assert f"the limit is {MAX_OVERRIDES}" in message

    def test_the_models_the_stack_offers_are_checked(self):
        config = _config(_table())

        message = _refused(config, model_choices=lambda key: ["another-model"])

        assert "not a model this deployment offers" in message
        validate_routing(config, model_choices=lambda key: [_MODEL])

    def test_a_default_outcome_can_override(self):
        table = _table(
            rules=[],
            default_outcome={"actions": [_override({"extraction.model": _MODEL})]},
        )

        validate_routing(_config(table))

    def test_it_holds_one_action(self):
        actions = [_override({"extraction.model": _MODEL})] * 2

        assert _refused(_config(_table(actions=actions))).endswith(
            "an outcome holds one action; this outcome has 2"
        )


class TestTheModel:
    def test_it_is_stored_as_its_type_and_overrides(self):
        action = RoutingAction(
            type="override", overrides={"summarization.enabled": False}
        )

        assert action.model_dump() == {
            "type": "override",
            "overrides": {"summarization.enabled": False},
        }

    def test_override_of_finds_it(self):
        actions = [RoutingAction(type="override", overrides={"a": 1})]

        assert override_of(actions) is actions[0]
        assert override_of([RoutingAction(queue="q")]) is None


class TestTheHelpers:
    def test_a_later_override_merges_over_an_earlier_one_key_by_key(self):
        earlier = {"extraction.model": "small", "extraction.temperature": 0.0}
        later = {"extraction.model": "large", "summarization.enabled": False}

        assert merged(earlier, later) == {
            "extraction.model": "large",
            "extraction.temperature": 0.0,
            "summarization.enabled": False,
        }
        assert earlier == {"extraction.model": "small", "extraction.temperature": 0.0}

    @pytest.mark.parametrize(
        "overrides, skips",
        [
            ({"summarization.enabled": False}, True),
            ({"summarization.enabled": True}, False),
            ({"summarization.model": _MODEL}, False),
            ({}, False),
            (None, False),
        ],
    )
    def test_summarization_is_skipped_when_the_overrides_turn_it_off(
        self, overrides, skips
    ):
        assert skips_summarization(overrides) is skips
