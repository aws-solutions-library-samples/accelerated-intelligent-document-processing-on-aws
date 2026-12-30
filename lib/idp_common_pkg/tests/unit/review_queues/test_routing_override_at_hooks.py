# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``override`` outcome of a table at a hook point (``decide_at_hook``).

It changes the settings of the steps still to run in this run. The answer is
``continue``; the overrides are merged over the document's ``config_overrides``,
key by key, where the step Lambdas read them. A later ``run_from`` starts the run
that follows with its own overrides alone. The values never reach a log line or
the error a refused outcome raises.
"""

import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from idp_common.config.models import IDPConfig
from idp_common.review_queues.routing_step import (
    HISTORY_OVERRIDE_EVENT,
    RoutingTableError,
    decide_at_hook,
    override_history_entries,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 17, 10, 0, 0, tzinfo=timezone.utc)
ARN = "arn:aws:states:us-east-1:111122223333:execution:sm:run-1"
PLAN = {"v": 1, "kind": "reprocess", "startAt": "beginning", "mode": "pipeline"}
SONNET = "us.anthropic.claude-sonnet-4-6"
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"


@pytest.fixture(autouse=True)
def metrics(monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric",
        lambda name, value=1, dimensions=None: None,
    )


def _document(**more):
    fields = dict(
        input_key="claim.pdf",
        sections=[],
        num_pages=30,
        config_version="fast",
        config_revision=2,
        config_overrides=None,
        output_bucket="out",
        submission_source=None,
        test_set_id=None,
        rule_validation_result=None,
    )
    fields.update(more)
    return SimpleNamespace(**fields)


def _override(overrides):
    return [{"type": "override", "overrides": overrides}]


def _table(table_id="escalate", stage="post_classification", actions=None, **over):
    """A table whose rule matches a long document."""
    return {
        "id": table_id,
        "stage": stage,
        "rules": [
            {
                "id": "long",
                "label": "Long documents",
                "conditions": [{"input": "page_count", "test": "> 20"}],
                "actions": actions
                if actions is not None
                else _override({"extraction.model": SONNET}),
            }
        ],
        **over,
    }


def _config(*tables):
    return IDPConfig(routing={"tables": [{"id": "review-routing"}, *tables]})


def _at_hook(config, *, stage="post_classification", table_id=None, **kwargs):
    kwargs.setdefault("run_plan", PLAN)
    kwargs.setdefault("rerun_check", lambda start_at, profile, overrides: "")
    return decide_at_hook(
        kwargs.pop("document", None) or _document(),
        config,
        stage=stage,
        table_id=table_id,
        mode="pipeline",
        execution_arn=ARN,
        s3=object(),
        now=NOW,
        **kwargs,
    )


class TestTheAnswer:
    def test_after_classification_it_sets_the_extraction_model_on_the_document(self):
        document = _document()

        decision = _at_hook(_config(_table()), document=document, table_id="escalate")

        assert (decision.decision, decision.reason, decision.rule_id) == (
            "continue",
            "rule",
            "long",
        )
        assert decision.overrides == {"extraction.model": SONNET}
        assert document.config_overrides == {"extraction.model": SONNET}

    def test_the_record_names_the_table_the_rule_and_what_it_set(self):
        decision = _at_hook(_config(_table()), table_id="escalate")

        (record,) = decision.override_records
        assert (record.stage, record.table_id, record.rule_id, record.rule_label) == (
            "post_classification",
            "escalate",
            "long",
            "Long documents",
        )
        assert record.overrides == {"extraction.model": SONNET}
        assert record.inputs == {"page_count": "30"}
        assert (record.profile, record.config_revision) == ("fast", 2)
        assert record.start_at is None and record.to_profile is None

    def test_no_match_changes_nothing(self):
        document = _document(num_pages=2)

        decision = _at_hook(_config(_table()), document=document)

        assert (decision.decision, decision.overrides) == ("continue", {})
        assert decision.override_records == []
        assert document.config_overrides is None

    def test_summarization_can_be_turned_off_for_this_document(self):
        document = _document()
        table = _table(
            stage="post_rule_validation",
            actions=_override({"summarization.enabled": False}),
        )

        _at_hook(_config(table), stage="post_rule_validation", document=document)

        assert document.config_overrides == {"summarization.enabled": False}

    def test_a_test_studio_document_is_not_routed(self):
        document = _document(test_set_id="set-1")

        decision = _at_hook(_config(_table()), document=document)

        assert (decision.decision, decision.reason) == ("continue", "test_studio")
        assert document.config_overrides is None

    @pytest.mark.parametrize("kind", ["routing_rerun", "review_completed"])
    def test_it_still_applies_on_the_run_that_follows_a_run_again(self, kind):
        """One run again per chain skips run_from rules; overrides run every time."""
        document = _document()

        _at_hook(_config(_table()), document=document, run_plan={**PLAN, "kind": kind})

        assert document.config_overrides == {"extraction.model": SONNET}


class TestTheMergeOrder:
    def test_it_merges_over_the_run_plans_overrides_key_by_key(self):
        document = _document(
            config_overrides={"extraction.model": HAIKU, "extraction.temperature": 0.0}
        )

        decision = _at_hook(_config(_table()), document=document)

        assert document.config_overrides == {
            "extraction.model": SONNET,
            "extraction.temperature": 0.0,
        }
        # The answer names what this point changed, not the run's whole set.
        assert decision.overrides == {"extraction.model": SONNET}

    def test_a_later_table_merges_over_an_earlier_one(self):
        first = _table(
            "first",
            stage="post_extraction",
            actions=_override({"summarization.model": HAIKU, "summarization.top_k": 5}),
        )
        second = _table(
            "second",
            stage="post_extraction",
            actions=_override({"summarization.model": SONNET}),
        )
        document = _document()

        decision = _at_hook(
            _config(first, second), stage="post_extraction", document=document
        )

        assert document.config_overrides == {
            "summarization.model": SONNET,
            "summarization.top_k": 5,
        }
        assert [record.table_id for record in decision.override_records] == [
            "first",
            "second",
        ]

    def test_each_table_is_credited_with_the_keys_it_changed(self):
        """S1-F1 for overrides: one post_extraction call evaluates several tables,
        so the answer credits each key to its table rather than to the call."""
        first = _table(
            "first",
            stage="post_extraction",
            actions=_override({"summarization.model": HAIKU, "summarization.top_k": 5}),
        )
        plain = _table("plain", stage="post_extraction", actions=[])
        second = _table(
            "second",
            stage="post_extraction",
            actions=_override({"summarization.model": SONNET}),
        )

        decision = _at_hook(_config(first, plain, second), stage="post_extraction")

        assert decision.table_id == ""
        assert sorted(decision.overrides) == [
            "summarization.model",
            "summarization.top_k",
        ]
        assert [(entry.table_id, entry.override_keys) for entry in decision.tables] == [
            ("first", ["summarization.model", "summarization.top_k"]),
            ("plain", None),
            ("second", ["summarization.model"]),
        ]

    def test_a_run_from_after_an_override_carries_its_own_overrides_only(self):
        override = _table(
            "first",
            stage="post_extraction",
            actions=_override({"summarization.enabled": False}),
        )
        again = _table(
            "second",
            stage="post_extraction",
            actions=[
                {
                    "type": "run_from",
                    "start_at": "extraction",
                    "overrides": {"extraction.model": SONNET},
                }
            ],
        )
        document = _document()

        decision = _at_hook(
            _config(override, again), stage="post_extraction", document=document
        )

        assert decision.decision == "rerun"
        assert decision.overrides == {"extraction.model": SONNET}
        # The run left behind ends here; its document is not given the override.
        assert document.config_overrides is None


class TestFailsClosed:
    def test_a_stored_override_of_a_step_that_has_run_stops_the_document(self):
        """A save refuses it; a revision that holds one is not followed."""
        config = _config(_table(stage="post_extraction"))
        config.routing.tables[1].rules[0].actions[0].overrides = {
            "extraction.model": SONNET
        }

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(config, stage="post_extraction")

        assert str(raised.value) == (
            "Routing table 'escalate' at post_extraction overrides settings, and it "
            "cannot: 'extraction.model' is a setting of extraction, which has run by "
            "post_extraction; an override there changes summarization, and a "
            "run_from action can run extraction again"
        )

    def test_a_value_the_configuration_refuses_stops_the_document(self):
        config = _config(_table(actions=_override({"extraction.temperature": 0.5})))
        config.routing.tables[1].rules[0].actions[0].overrides = {
            "extraction.temperature": 7.5
        }

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(config)

        assert "'extraction.temperature' is not valid" in str(raised.value)
        assert "7.5" not in str(raised.value)

    def test_an_override_with_no_setting_stops_the_document(self):
        config = _config(_table())
        config.routing.tables[1].rules[0].actions[0].overrides = {}

        with pytest.raises(RoutingTableError, match="names no setting"):
            _at_hook(config)

    def test_the_document_keeps_its_overrides_when_one_is_refused(self, monkeypatch):
        document = _document(config_overrides={"extraction.model": HAIKU})

        def refuse(config, overrides):
            from idp_common.config.configuration_manager import (
                ConfigurationValidationError,
            )

            raise ConfigurationValidationError("The overrides x do not apply")

        monkeypatch.setattr("idp_common.config.run_overrides.apply_overrides", refuse)

        with pytest.raises(RoutingTableError, match="do not apply"):
            _at_hook(_config(_table()), document=document)
        assert document.config_overrides == {"extraction.model": HAIKU}


class TestAHookOnlyProfile:
    """The next step of a hook-only run must not call a model without its hook."""

    HOOK = "arn:aws:lambda:us-east-1:111122223333:function:GENAIIDP-model"

    def _hook_only(self, overrides):
        config = _config(_table(actions=_override(overrides)))
        config.model_routing.require_lambda_hook = True
        config.extraction.model = "LambdaHook"
        config.extraction.model_lambda_hook_arn = self.HOOK
        return config

    def test_an_override_to_a_bedrock_model_stops_the_document(self):
        """A save refuses it; a revision that holds one is not followed."""
        document = _document(config_overrides={"extraction.temperature": 0.1})

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(
                self._hook_only({"extraction.model": SONNET}),
                document=document,
                table_id="escalate",
            )

        assert "hook-only" in str(raised.value)
        assert "extraction.model" in str(raised.value)
        assert document.config_overrides == {"extraction.temperature": 0.1}

    def test_an_override_that_keeps_the_hook_goes_on(self):
        document = _document()

        decision = _at_hook(
            self._hook_only({"extraction.temperature": 0.5}), document=document
        )

        assert decision.decision == "continue"
        assert document.config_overrides == {"extraction.temperature": 0.5}


class TestTheValuesStayOut:
    def test_the_log_names_the_keys_and_not_the_values(self, caplog):
        caplog.set_level(logging.DEBUG)

        _at_hook(_config(_table()))

        line = next(
            r.getMessage()
            for r in caplog.records
            if "routing_decision" in r.getMessage()
        )
        assert line == (
            "event=routing_decision stage=post_classification table=escalate "
            "decision=continue reason=rule rule=long overrides=extraction.model"
        )
        assert not any(SONNET in r.getMessage() for r in caplog.records)

    def test_a_refusal_logs_the_keys_only(self, caplog):
        caplog.set_level(logging.DEBUG)
        config = _config(_table(stage="post_extraction"))
        config.routing.tables[1].rules[0].actions[0].overrides = {
            "extraction.model": SONNET
        }

        with pytest.raises(RoutingTableError):
            _at_hook(config, stage="post_extraction")

        assert any(
            "event=routing_table_override_refused" in r.getMessage()
            and "overrides=extraction.model" in r.getMessage()
            for r in caplog.records
        )
        assert not any(SONNET in r.getMessage() for r in caplog.records)

    def test_the_decision_dump_holds_no_record(self):
        decision = _at_hook(_config(_table()))

        assert "override_records" not in decision.model_dump()


class TestTheHistory:
    def test_one_entry_per_outcome_with_the_keys(self):
        document = _document()
        decision = _at_hook(_config(_table()), document=document)

        (entry,) = override_history_entries(document, decision, execution_arn=ARN)

        assert entry.event == HISTORY_OVERRIDE_EVENT == "overridden_by_routing"
        assert (entry.object_key, entry.source) == ("claim.pdf", "run")
        # S2-F7: no run id while the run goes on, and never the execution ARN.
        assert entry.run_id is None
        assert entry.source_id == f"{ARN}/post_classification/escalate"
        assert entry.details["override_keys"] == ["extraction.model"]
        assert (entry.details["stage"], entry.details["table_id"]) == (
            "post_classification",
            "escalate",
        )
        assert (entry.details["rule_id"], entry.details["rule_label"]) == (
            "long",
            "Long documents",
        )
        assert entry.details["routed_by"]["overrides"] == {"extraction.model": SONNET}

    def test_the_stored_entry_has_no_run_id(self):
        """S2-F7: the item carries no ``RunId``, so the API answers ``runId: null``
        and the History report and ``idp-cli document-history`` show no run."""
        from idp_common.document_history.keys import from_item, to_item

        document = _document()
        decision = _at_hook(_config(_table()), document=document)
        (entry,) = override_history_entries(document, decision, execution_arn=ARN)

        item = to_item(entry, None)

        assert "RunId" not in item
        assert from_item(item).run_id is None
        assert entry.to_api()["runId"] is None

    def test_no_override_writes_no_entry(self):
        document = _document(num_pages=2)
        decision = _at_hook(_config(_table()), document=document)

        assert override_history_entries(document, decision, execution_arn=ARN) == []

    def test_the_event_is_declared(self):
        from idp_common.document_history.events import DOCUMENT_EVENTS, EVENT_LABELS

        assert HISTORY_OVERRIDE_EVENT in DOCUMENT_EVENTS
        assert (
            EVENT_LABELS[HISTORY_OVERRIDE_EVENT] == "Settings changed by a routing rule"
        )
