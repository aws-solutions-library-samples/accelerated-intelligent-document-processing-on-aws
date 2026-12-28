# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Routing tables at hook points (``routing_step.decide_at_hook``) and the hook
results they read (``hook_results``).

A table at a hook stage answers ``continue`` or ``rerun``, skips ``run_from`` on
the run that follows one and on the run after a review, and fails closed: a
table that cannot be evaluated, or whose ``run_from`` cannot be followed, raises
``RoutingTableError``. A ``hook_result`` value can be personal data, so it reaches
the routing record and nothing the step logs or answers.
"""

import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from idp_common.config.routing_models import (
    RoutingAction,
    RoutingCondition,
    RoutingConfig,
    RoutingDefaultOutcome,
    RoutingRule,
    RoutingTable,
    queue_actions,
)
from idp_common.config.routing_validation import MAX_HOOK_RESULT_BYTES
from idp_common.models import Section
from idp_common.review_queues import routing_step
from idp_common.review_queues.hook_results import HookResults
from idp_common.review_queues.routing_step import (
    RoutingOutcomeRefused,
    RoutingTableError,
    decide,
    decide_at_hook,
    routing_table,
    runs_tables_at,
    test_table,
)
from idp_common.review_queues.statuses import QueueItemState
from idp_common.utils.transient_errors import TransientError

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
ARN = "arn:aws:states:us-east-1:111122223333:execution:sm:run-1"
PLAN = {"v": 1, "kind": "reprocess", "startAt": "beginning", "mode": "pipeline"}
#: The value the OCR scorer returns. Personal data stands in for it in the
#: checks that it reaches no log or answer.
SECRET = "LOW-4111-1111-1111-1111"


@pytest.fixture(autouse=True)
def metrics(monkeypatch):
    published = []
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric",
        lambda name, value=1, dimensions=None: published.append((name, dimensions)),
    )
    return published


def _document(**more):
    fields = dict(
        input_key="scan.pdf",
        sections=[],
        num_pages=3,
        config_version="fast",
        config_revision=2,
        output_bucket="out",
        submission_source=None,
        test_set_id=None,
        rule_validation_result=None,
    )
    fields.update(more)
    return SimpleNamespace(**fields)


def _run_from(start_at="classification", profile="careful"):
    return [RoutingAction(type="run_from", start_at=start_at, profile=profile)]


def _quality_table(table_id="ocr-quality", stage="post_ocr", test=None, **over):
    """A table that runs a poor scan again under ``careful``."""
    return RoutingTable(
        id=table_id,
        stage=stage,
        order=over.pop("order", 20),
        rules=[
            RoutingRule(
                id="low-quality-scan",
                label="Poor scans",
                conditions=[
                    RoutingCondition(
                        input="hook_result",
                        path="ocr-scorer.ocr_quality",
                        test=test or f'"{SECRET}"',
                    )
                ],
                actions=over.pop("actions", _run_from()),
            )
        ],
        **over,
    )


def _config(*tables):
    return SimpleNamespace(
        classes=[],
        hitl=SimpleNamespace(enabled=True, confidence_threshold=0.8),
        routing=RoutingConfig(tables=[RoutingTable(), *tables]),
    )


def _scorer(value=SECRET, **more):
    return HookResults.from_event(
        [
            {
                "hookPoint": "postOcr",
                "featureId": "ocr-scorer",
                "ok": True,
                "result": {"ocr_quality": value, **more},
            }
        ]
    )


def _at_hook(config, *, stage="post_ocr", table_id="ocr-quality", **kwargs):
    kwargs.setdefault("hook_results", _scorer())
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
    def test_a_matching_run_from_answers_rerun_with_the_record(self):
        decision = _at_hook(_config(_quality_table()))

        assert (decision.decision, decision.reason) == ("rerun", "rule")
        assert (decision.start_at, decision.profile) == ("classification", "careful")
        assert (decision.stage, decision.table_id) == ("post_ocr", "ocr-quality")
        record = decision.routed_by
        assert record.stage == "post_ocr"
        assert record.table_id == "ocr-quality"
        assert record.rule_id == "low-quality-scan"
        assert (record.start_at, record.to_profile) == ("classification", "careful")
        assert (record.profile, record.config_revision) == ("fast", 2)
        # The value the routing rule read is on the record, for the row.
        assert record.inputs == {'hook_result("ocr-scorer.ocr_quality")': f'"{SECRET}"'}

    def test_no_matching_rule_continues(self):
        decision = _at_hook(_config(_quality_table()), hook_results=_scorer("HIGH"))

        assert (decision.decision, decision.reason) == ("continue", "default_outcome")
        assert decision.table_id == "ocr-quality"

    def test_a_hook_that_returned_nothing_continues(self):
        decision = _at_hook(_config(_quality_table()), hook_results=HookResults())

        assert decision.decision == "continue"

    def test_the_decision_is_logged_and_counted_by_stage(self, caplog, metrics):
        caplog.set_level(logging.INFO, logger=routing_step.__name__)

        _at_hook(_config(_quality_table()))

        line = next(
            r.getMessage()
            for r in caplog.records
            if "routing_decision" in r.getMessage()
        )
        assert line == (
            "event=routing_decision stage=post_ocr table=ocr-quality decision=rerun "
            "reason=rule rule=low-quality-scan start_at=classification profile=careful"
        )
        assert (
            "RoutingDecisions",
            [
                {"Name": "Decision", "Value": "rerun"},
                {"Name": "Stage", "Value": "post_ocr"},
            ],
        ) in metrics


class TestTheValueStaysOut:
    def test_it_is_in_no_log_line_and_not_in_the_answer(self, caplog):
        caplog.set_level(logging.DEBUG)

        decision = _at_hook(_config(_quality_table()))
        _at_hook(_config(_quality_table()), hook_results=_scorer(SECRET + "x"))

        assert SECRET not in caplog.text
        # The record is excluded from the dump the handler logs.
        assert SECRET not in decision.model_dump_json()

    def test_an_evaluation_error_names_its_type_and_no_value(self, caplog, monkeypatch):
        def boom(table, values):
            raise ValueError(f"cannot compare {values}")

        monkeypatch.setattr(routing_step, "evaluate_table", boom)
        caplog.set_level(logging.DEBUG)

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(_config(_quality_table()))

        assert str(raised.value) == (
            "Routing table 'ocr-quality' at post_ocr could not be evaluated "
            "(ValueError)"
        )
        # Raised from None: the traceback does not carry the error it replaced.
        assert raised.value.__suppress_context__ is True
        assert SECRET not in caplog.text


class TestFailsClosed:
    def test_a_refused_run_from_stops_the_document_with_the_reason(self):
        def check(start_at, profile, overrides):
            return "The profile careful does not exist."

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(_config(_quality_table()), rerun_check=check)

        assert str(raised.value) == (
            "Routing table 'ocr-quality' at post_ocr runs the document again from "
            "classification under the profile 'careful', and it cannot: The profile "
            "careful does not exist."
        )
        # Its own type: the dispatcher words it as a refusal (S2-F3).
        assert type(raised.value) is RoutingOutcomeRefused

    def test_a_stored_review_queue_outcome_is_not_followed(self):
        """A save refuses it; a row written some other way stops the document."""
        table = _quality_table(actions=queue_actions("default"))

        with pytest.raises(RoutingOutcomeRefused, match="only the Review Routing step"):
            _at_hook(_config(table))

    def test_a_table_that_cannot_be_evaluated_is_not_a_refusal(self, monkeypatch):
        monkeypatch.setattr(
            routing_step,
            "evaluate_table",
            lambda table, values: (_ for _ in ()).throw(ValueError("bad")),
        )

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(_config(_quality_table()))

        assert type(raised.value) is RoutingTableError

    def test_a_check_that_fails_for_a_moment_is_raised_as_it_is(self):
        """The handler re-raises a transient cause, so the dispatcher tries again."""

        def check(start_at, profile, overrides):
            raise TimeoutError("read timed out")

        with pytest.raises(TimeoutError):
            _at_hook(_config(_quality_table()), rerun_check=check)


class TestWhatIsNotEvaluated:
    @pytest.mark.parametrize(
        "stage",
        ["post_ocr", "post_classification", "post_extraction", "post_rule_validation"],
    )
    @pytest.mark.parametrize(
        "kind, start_at, expected",
        [
            ("reprocess", "beginning", "rerun"),
            ("routing_rerun", "beginning", "continue"),
            ("review_completed", "beginning", "continue"),
            # Process Changes, whose edits the run again would discard.
            ("saved_edits", "beginning", "continue"),
            ("saved_edits", "policy_rule_validation", "continue"),
            ("reprocess", "policy_rule_validation", "continue"),
        ],
    )
    def test_run_from_is_skipped_on_a_run_that_keeps_a_persons_work_or_ran_again(
        self, stage, kind, start_at, expected
    ):
        decision = _at_hook(
            _config(_quality_table(stage=stage)),
            stage=stage,
            run_plan={"kind": kind, "startAt": start_at},
        )

        assert decision.decision == expected

    def test_the_check_is_the_one_the_review_routing_step_asks(self, monkeypatch):
        """C19: a hook table skips run_from on the runs the Review Routing step
        does, because both ask ``skips_run_from`` (test_routing_step asks it of
        ``decide``)."""
        asked = []

        def recorded(run_plan, *, finalizing):
            asked.append((run_plan, finalizing))
            return True

        monkeypatch.setattr(routing_step, "skips_run_from", recorded)

        decision = _at_hook(_config(_quality_table()), run_plan=PLAN)

        assert decision.decision == "continue"
        assert asked == [(PLAN, False)]

    def test_a_test_studio_document_is_not_routed(self, monkeypatch):
        monkeypatch.setattr(routing_step, "evaluate_table", None)  # never called

        decision = _at_hook(
            _config(_quality_table()), document=_document(test_set_id="ts-1")
        )

        assert (decision.decision, decision.reason) == ("continue", "test_studio")

    def test_a_table_the_revision_does_not_have_continues(self, caplog):
        caplog.set_level(logging.WARNING)

        decision = _at_hook(_config(_quality_table()), table_id="gone")

        assert (decision.decision, decision.reason) == ("continue", "no_table")
        assert (
            "event=routing_table_not_in_revision stage=post_ocr table=gone"
            in caplog.text
        )

    def test_a_table_that_is_off_is_not_evaluated(self):
        decision = _at_hook(_config(_quality_table(enabled=False)))

        assert decision.reason == "no_table"

    def test_a_table_at_another_stage_is_not_evaluated(self):
        decision = _at_hook(_config(_quality_table()), stage="post_classification")

        assert decision.reason == "no_table"

    def test_runs_tables_at_says_whether_a_run_evaluates_one(self):
        config = _config(_quality_table(stage="post_extraction"))

        assert runs_tables_at(_document(), config, "post_extraction") is True
        assert runs_tables_at(_document(), config, "post_ocr") is False
        assert (
            runs_tables_at(
                _document(submission_source="test-studio"), config, "post_extraction"
            )
            is False
        )


class TestTheTablesAfterTheSectionMap:
    def test_they_run_in_list_order_and_the_first_rerun_decides(self):
        """``order`` places a table among a point's hooks; here there are none."""
        first = _quality_table("first", "post_extraction", order=50)
        second = _quality_table(
            "second", "post_extraction", order=10, actions=_run_from(profile="other")
        )

        decision = _at_hook(
            _config(first, second), stage="post_extraction", table_id=None
        )

        assert (decision.table_id, decision.profile) == ("first", "careful")

    def test_a_table_that_continues_hands_on_to_the_next(self):
        first = _quality_table("first", "post_extraction", test='"HIGH"')
        second = _quality_table(
            "second", "post_extraction", actions=_run_from(profile="other")
        )

        decision = _at_hook(
            _config(first, second), stage="post_extraction", table_id=None
        )

        assert (decision.table_id, decision.profile) == ("second", "other")

    def test_with_none_that_reruns_the_run_continues_and_names_no_table(self):
        """No one table decided, so the answer does not credit the last one."""
        tables = [
            _quality_table(f"t{n}", "post_extraction", test='"HIGH"') for n in (1, 2)
        ]

        decision = _at_hook(_config(*tables), stage="post_extraction", table_id=None)

        assert (decision.decision, decision.table_id, decision.rule_id) == (
            "continue",
            "",
            "",
        )
        assert [(t.table_id, t.decision) for t in decision.tables] == [
            ("t1", "continue"),
            ("t2", "continue"),
        ]

    def test_each_tables_decision_is_reported_logged_and_counted(self, caplog, metrics):
        """S1-F1: the first table's matched rule is not lost behind the last's."""
        caplog.set_level(logging.INFO, logger=routing_step.__name__)
        matches = _quality_table(
            "t-any", "post_extraction", actions=[]
        )  # matches, does nothing
        misses = _quality_table("t-count", "post_extraction", test='"HIGH"')

        decision = _at_hook(
            _config(matches, misses), stage="post_extraction", table_id=None
        )

        assert [t.model_dump(exclude_none=True) for t in decision.tables] == [
            {
                "table_id": "t-any",
                "decision": "continue",
                "reason": "rule",
                "rule_id": "low-quality-scan",
            },
            {
                "table_id": "t-count",
                "decision": "continue",
                "reason": "default_outcome",
                "rule_id": "",
            },
        ]
        assert decision.reason == "rule"
        lines = [
            r.getMessage()
            for r in caplog.records
            if "routing_decision" in r.getMessage()
        ]
        assert lines == [
            "event=routing_decision stage=post_extraction table=t-any "
            "decision=continue reason=rule rule=low-quality-scan",
            "event=routing_decision stage=post_extraction table=t-count "
            "decision=continue reason=default_outcome rule=-",
        ]
        counted = [d for name, d in metrics if name == "RoutingDecisions"]
        assert (
            counted
            == [
                [
                    {"Name": "Decision", "Value": "continue"},
                    {"Name": "Stage", "Value": "post_extraction"},
                ]
            ]
            * 2
        )

    def test_a_rerun_lists_the_tables_before_it(self, metrics):
        first = _quality_table("first", "post_extraction", test='"HIGH"')
        second = _quality_table(
            "second", "post_extraction", actions=_run_from(profile="other")
        )

        decision = _at_hook(
            _config(first, second), stage="post_extraction", table_id=None
        )

        assert (decision.decision, decision.table_id) == ("rerun", "second")
        assert [(t.table_id, t.decision) for t in decision.tables] == [
            ("first", "continue"),
            ("second", "rerun"),
        ]
        assert [d[0]["Value"] for name, d in metrics if name == "RoutingDecisions"] == [
            "continue",
            "rerun",
        ]

    def test_one_table_is_the_answer_as_before(self):
        decision = _at_hook(
            _config(_quality_table(test='"HIGH"')), hook_results=_scorer("LOW")
        )

        assert (decision.table_id, decision.reason) == (
            "ocr-quality",
            "default_outcome",
        )
        assert [t.table_id for t in decision.tables] == ["ocr-quality"]


class TestStaleReferencesPerTable:
    """S1-F2: tables at post_extraction share one reader; each names only the
    references its own conditions read."""

    def _stale_lines(self, caplog):
        return [
            r.getMessage()
            for r in caplog.records
            if "routing_stale_reference" in r.getMessage()
        ]

    def test_a_later_table_does_not_repeat_an_earlier_tables_reference(
        self, caplog, metrics
    ):
        caplog.set_level(logging.WARNING)
        reads_the_hook = _quality_table("t-any", "post_extraction")
        reads_pages = RoutingTable(
            id="t-count",
            stage="post_extraction",
            rules=[
                RoutingRule(
                    id="long",
                    conditions=[RoutingCondition(input="page_count", test="> 100")],
                    actions=_run_from(),
                )
            ],
        )

        _at_hook(
            _config(reads_the_hook, reads_pages),
            stage="post_extraction",
            table_id=None,
            hook_results=HookResults(),
        )

        assert self._stale_lines(caplog) == [
            "event=routing_stale_reference table=t-any "
            "references=hook_result:ocr-scorer.ocr_quality"
        ]
        assert [name for name, _ in metrics].count("RoutingStaleReference") == 1

    def test_two_tables_that_read_it_both_name_it(self, caplog):
        caplog.set_level(logging.WARNING)

        _at_hook(
            _config(
                _quality_table("a", "post_extraction", test='"HIGH"'),
                _quality_table("b", "post_extraction", test='"HIGH"'),
            ),
            stage="post_extraction",
            table_id=None,
            hook_results=HookResults(),
        )

        assert self._stale_lines(caplog) == [
            f"event=routing_stale_reference table={t} "
            "references=hook_result:ocr-scorer.ocr_quality"
            for t in ("a", "b")
        ]

    def test_a_cached_unreadable_section_is_each_readers(self):
        """The section read is cached, and a second table still names it."""
        from idp_common.review_queues.routing_inputs import InputReader

        reader = InputReader(_document(), _config().routing, "pipeline", s3=object())
        reader._facts = {"1": SimpleNamespace(readable=False)}

        with reader.stale_of() as first:
            reader.facts()
        with reader.stale_of() as second:
            reader.facts()

        assert first == second == ["section:1"]
        assert reader.stale == ["section:1"]


class _Store:
    def __init__(self, state):
        self.item = SimpleNamespace(
            state=state, finalize_execution_name=None, doc_key="scan.pdf"
        )

    def get_item(self, key):
        return self.item


class TestALiveReview:
    def test_a_rerun_withdraws_the_review_an_earlier_run_left(self, monkeypatch):
        withdrawn = []
        monkeypatch.setattr(
            routing_step, "_withdraw", lambda item, *args: withdrawn.append(args[-2])
        )

        _at_hook(_config(_quality_table()), store=_Store(QueueItemState.HOLDING.value))

        assert withdrawn == ["superseded_rerun"]

    def test_a_continue_leaves_it(self, monkeypatch):
        withdrawn = []
        monkeypatch.setattr(
            routing_step, "_withdraw", lambda item, *args: withdrawn.append(args)
        )

        _at_hook(
            _config(_quality_table()),
            hook_results=_scorer("HIGH"),
            store=_Store(QueueItemState.HOLDING.value),
        )

        assert withdrawn == []


class TestTheReviewRoutingStepTable:
    def test_an_off_table_there_is_not_evaluated(self):
        config = _config()
        config.routing.tables[0] = RoutingTable(enabled=False)

        assert routing_table(config) is None

    def test_a_section_with_no_table_there_uses_the_built_in_rules(self):
        config = _config()
        config.routing.tables[:] = [_quality_table()]

        assert [r.id for r in routing_table(config).rules] == [
            r.id for r in RoutingTable().rules
        ]

    def test_the_enabled_one_of_two_is_evaluated(self):
        config = _config()
        config.routing.tables[:] = [
            RoutingTable(id="spare", enabled=False),
            RoutingTable(id="live"),
        ]

        assert routing_table(config).id == "live"

    def test_the_step_continues_when_its_table_is_off(self, monkeypatch):
        config = _config()
        config.routing.tables[0] = RoutingTable(enabled=False)
        store = SimpleNamespace(get_item=lambda key: None)
        monkeypatch.setattr(
            routing_step,
            "default_queue",
            lambda store, strict=False: SimpleNamespace(enabled=True, id="default"),
        )

        decision = decide(
            _document(),
            config,
            mode="pipeline",
            execution_arn=ARN,
            run_plan=PLAN,
            store=store,
            s3=object(),
        )

        assert (decision.decision, decision.reason) == ("continue", "table_off")

    def test_a_test_of_an_off_table_continues(self):
        config = _config()
        config.routing.tables[0] = RoutingTable(enabled=False)
        store = SimpleNamespace(get_item=lambda key: None)

        result = test_table(
            _document(), config, mode="pipeline", store=store, s3=object()
        )

        assert (result.decision, result.outcome_kind) == ("continue", "no_review")


class TestHookResults:
    def test_the_dispatchers_list_is_read_by_feature(self):
        results = HookResults.from_event(
            [
                {"featureId": "a", "ok": True, "result": {"q": "1"}},
                {"featureId": "b", "ok": True, "result": {"q": 2}},
            ]
        )

        assert results.value("a.q") == ("1", True)
        assert results.value("b.q") == (2, True)

    def test_a_later_hook_with_the_same_id_is_read(self):
        results = HookResults.from_event(
            [
                {
                    "hookPoint": "preprocessing",
                    "featureId": "a",
                    "ok": True,
                    "result": {"q": "early"},
                },
                {
                    "hookPoint": "postOcr",
                    "featureId": "a",
                    "ok": True,
                    "result": {"q": "late"},
                },
            ]
        )

        assert results.value("a.q") == ("late", True)

    def test_a_failed_hook_a_table_and_a_result_that_is_no_object_are_left_out(self):
        results = HookResults.from_event(
            [
                {"featureId": "failed", "ok": False, "result": {"q": "x"}},
                {
                    "featureId": "routing-table:t",
                    "routingTable": "t",
                    "ok": True,
                    "result": {"decision": "continue"},
                },
                {"featureId": "text", "ok": True, "result": "LOW"},
                "not an entry",
            ]
        )

        assert not results
        assert results.value("routing-table:t.decision") == (None, False)

    def test_the_state_machines_hook_results_are_read_in_run_order(self):
        state = {
            "postClassification": {
                "Payload": {
                    "results": [{"featureId": "a", "ok": True, "result": {"q": "late"}}]
                }
            },
            "preprocessing": {
                "Payload": {
                    "results": [
                        {"featureId": "a", "ok": True, "result": {"q": "early"}}
                    ]
                }
            },
            # A policy check's answer has no results.
            "postOcr": {"Payload": {"policyCheck": True, "failClosed": False}},
            # Section hooks are not read: they belong to one section each.
            "postExtraction": {
                "Payload": {
                    "results": [{"featureId": "s", "ok": True, "result": {"q": "x"}}]
                }
            },
        }

        results = HookResults.from_event(state)

        assert results.value("a.q") == ("late", True)
        assert results.value("s.q") == (None, False)

    @pytest.mark.parametrize("value", ["LOW", 0.42, 3, True, False])
    def test_text_numbers_and_true_false_are_values(self, value):
        assert _scorer(value).value("ocr-scorer.ocr_quality") == (value, True)

    @pytest.mark.parametrize("value", [None, ["LOW"], {"grade": "LOW"}])
    def test_anything_else_is_no_value(self, value):
        assert _scorer(value).value("ocr-scorer.ocr_quality") == (None, False)

    def test_a_key_inside_an_object_is_read(self):
        results = _scorer("x", page={"grade": "B"})

        assert results.value("ocr-scorer.page.grade") == ("B", True)
        assert results.value("ocr-scorer.page.other") == (None, False)
        assert results.value("ocr-scorer.ocr_quality.deeper") == (None, False)

    def test_text_over_the_bound_is_no_value(self):
        at_bound = "a" * MAX_HOOK_RESULT_BYTES

        assert _scorer(at_bound).value("ocr-scorer.ocr_quality") == (at_bound, True)
        assert _scorer(at_bound + "a").value("ocr-scorer.ocr_quality") == (None, False)

    @pytest.mark.parametrize("path", ["ocr-scorer", "missing.q", ""])
    def test_a_path_with_no_key_or_no_hook_is_no_value(self, path):
        assert _scorer().value(path) == (None, False)

    @pytest.mark.parametrize("raw", [None, "text", 3])
    def test_an_event_with_none_has_none(self, raw):
        assert not HookResults.from_event(raw)

    def test_a_value_that_is_missing_is_named_as_stale_without_its_value(self, caplog):
        caplog.set_level(logging.WARNING)

        _at_hook(_config(_quality_table()), hook_results=HookResults())

        assert (
            "event=routing_stale_reference table=ocr-quality "
            "references=hook_result:ocr-scorer.ocr_quality"
        ) in caplog.text


def test_an_empty_default_outcome_is_no_action_at_a_hook():
    """``actions: []`` is how a table at a hook point does nothing."""
    table = _quality_table(test='"HIGH"')
    table.default_outcome = RoutingDefaultOutcome()

    assert _at_hook(_config(table)).decision == "continue"


def _overrides_table(profile="careful", **over):
    action = RoutingAction(
        type="run_from",
        start_at="classification",
        profile=profile,
        overrides={"extraction.temperature": 0.25},
    )
    return _quality_table(actions=[action], **over)


class TestOverrides:
    """A table at a hook point runs the document again with overrides, as the
    Review Routing step does: the check, the decision and the record carry them."""

    def test_the_rerun_carries_the_overrides(self, caplog):
        caplog.set_level(logging.INFO, logger=routing_step.__name__)
        asked = []

        decision = _at_hook(
            _config(_overrides_table()),
            rerun_check=lambda *args: asked.append(args) or "",
        )

        assert asked == [
            ("classification", "careful", {"extraction.temperature": 0.25})
        ]
        assert decision.overrides == {"extraction.temperature": 0.25}
        assert decision.routed_by.overrides == {"extraction.temperature": 0.25}
        line = next(
            r.getMessage()
            for r in caplog.records
            if "routing_decision" in r.getMessage()
        )
        # The keys are logged; the values stay in the record.
        assert line.endswith("overrides=extraction.temperature")
        assert "0.25" not in line

    def test_overrides_alone_keep_the_documents_profile(self):
        decision = _at_hook(_config(_overrides_table(profile="")))

        assert (decision.decision, decision.profile) == ("rerun", "")
        assert decision.routed_by.to_profile is None

    def test_a_refusal_says_the_run_keeps_its_profile(self):
        with pytest.raises(RoutingTableError) as raised:
            _at_hook(
                _config(_overrides_table(profile="")),
                rerun_check=lambda *args: "The override does not apply.",
            )

        assert str(raised.value) == (
            "Routing table 'ocr-quality' at post_ocr runs the document again from "
            "classification under its profile with overrides, and it cannot: The "
            "override does not apply."
        )


def _kie_answer(outcome="run_from", start_at="classification", profile="careful"):
    """What the kie engine answers for the table's model, its first rule matched."""
    matched = ["rule_1"] if outcome == "run_from" else []
    result = {"outcome": outcome, "queue": "", "reason": ""}
    result.update(
        start_at=start_at if outcome == "run_from" else "",
        profile=profile if outcome == "run_from" else "",
    )
    return {
        "ok": True,
        "decisions": [
            {
                "id": "decision",
                "name": "decision",
                "status": "SUCCEEDED",
                "result": result,
            }
        ],
        "trace": [
            {
                "kind": "decision_table",
                "node": "decision",
                "matchedRules": matched,
                "selectedRules": matched,
            }
        ],
        "messages": [],
    }


class TestOnTheKieEngine:
    """A table at a hook point runs in the Review Routing function, so
    ``engine: kie`` evaluates it as it evaluates the Review Routing step's table.
    An engine that could not answer stops the document, counted as at the step,
    and one that could not answer for a moment (``retry_later``) is tried again."""

    def _engine(self, monkeypatch, answer):
        from idp_common.decision_tables.engine import ENGINES
        from idp_common.decision_tables.kie import KieEngine

        requests = []

        def invoke(request):
            requests.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setitem(ENGINES, "kie", KieEngine(invoke=invoke))
        return requests

    def test_the_engine_decides_the_rerun(self, monkeypatch):
        requests = self._engine(monkeypatch, _kie_answer())

        decision = _at_hook(_config(_quality_table(engine="kie")))

        assert (decision.decision, decision.rule_id, decision.profile) == (
            "rerun",
            "low-quality-scan",
            "careful",
        )
        # The hook's value went to the engine, and nowhere else.
        [request] = requests
        assert SECRET in str(request["context"])

    def test_the_engine_lets_the_run_continue(self, monkeypatch):
        self._engine(monkeypatch, _kie_answer(outcome="no_review"))

        decision = _at_hook(_config(_quality_table(engine="kie")))

        assert (decision.decision, decision.reason) == ("continue", "default_outcome")

    def test_an_engine_that_cannot_answer_stops_the_document(
        self, monkeypatch, caplog, metrics
    ):
        failed = _kie_answer()
        failed["decisions"][0]["status"] = "FAILED"
        failed["decisions"][0]["messages"] = [{"text": f"cannot compare {SECRET}"}]
        self._engine(monkeypatch, failed)
        caplog.set_level(logging.DEBUG)

        with pytest.raises(RoutingTableError) as raised:
            _at_hook(_config(_quality_table(engine="kie")))

        assert str(raised.value) == (
            "Routing table 'ocr-quality' at post_ocr could not be evaluated (the kie "
            "engine could not answer: EVALUATION_FAILED)"
        )
        assert (
            "RoutingEngineErrors",
            [
                {"Name": "Engine", "Value": "kie"},
                {"Name": "Code", "Value": "EVALUATION_FAILED"},
            ],
        ) in metrics
        assert "cause=engine" in caplog.text
        # The engine's message quoted the value; it is neither logged nor kept.
        assert SECRET not in caplog.text and SECRET not in str(raised.value)

    def test_an_engine_that_cannot_be_called_is_tried_again(self, monkeypatch):
        from idp_common.utils.transient_errors import TransientError

        self._engine(monkeypatch, ConnectionError("engine unreachable"))

        with pytest.raises(
            TransientError, match=r"the kie engine could not answer \(INVOKE_FAILED\)"
        ) as raised:
            _at_hook(_config(_quality_table(engine="kie")))
        assert "at post_ocr" in str(raised.value)

    def test_a_failed_engine_environment_is_tried_again_too(self, monkeypatch):
        """The engine's own verdict (``retry_later``) decides, as at the Review
        Routing step: an environment that failed (``Runtime.``) can answer next."""
        from idp_common.decision_tables.kie import EngineRefusal
        from idp_common.utils.transient_errors import TransientError

        self._engine(
            monkeypatch,
            EngineRefusal("ENGINE_ERROR", f"Runtime exited {SECRET}", retry_later=True),
        )

        with pytest.raises(
            TransientError, match=r"the kie engine could not answer \(ENGINE_ERROR\)"
        ) as raised:
            _at_hook(_config(_quality_table(engine="kie")))
        assert SECRET not in str(raised.value)
        assert raised.value.__cause__ is None

    def test_an_engine_error_of_its_own_stops_the_document(self, monkeypatch):
        """The engine's own unhandled exception fails the same way on every try."""
        from idp_common.decision_tables.kie import EngineRefusal

        self._engine(
            monkeypatch, EngineRefusal("ENGINE_ERROR", "java.lang.NullPointerException")
        )

        with pytest.raises(RoutingTableError, match="could not answer: ENGINE_ERROR"):
            _at_hook(_config(_quality_table(engine="kie")))


class TestTheFailureOnTheRow:
    """S2-F2: a table at a hook point that stops the document leaves the reason on
    its tracking row as a processing issue, which the status and the UI read."""

    TABLE = "routing-failure-tracking"
    KEY = "batch/scan.pdf"

    @pytest.fixture
    def documents(self, monkeypatch):
        import boto3
        from moto import mock_aws

        from idp_common.dynamodb.client import DynamoDBClient
        from idp_common.dynamodb.service import DocumentDynamoDBService
        from idp_common.models import Document, Status

        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        with mock_aws():
            boto3.client("dynamodb", region_name="us-east-1").create_table(
                TableName=self.TABLE,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            service = DocumentDynamoDBService(
                dynamodb_client=DynamoDBClient(
                    table_name=self.TABLE, region="us-east-1"
                )
            )
            service.update_document(
                Document(id=self.KEY, input_key=self.KEY, status=Status.OCR)
            )
            yield service

    def test_the_issue_is_stored_and_a_second_one_is_added(self, documents):
        first = RoutingTableError(
            "Routing table 'a' at post_ocr could not be evaluated"
        )
        second = RoutingOutcomeRefused("Routing table 'b' at post_extraction ...")

        routing_step.record_table_failure(
            documents, self.KEY, first, stage="post_ocr", table_id="a"
        )
        routing_step.record_table_failure(
            documents, self.KEY, second, stage="post_extraction"
        )

        row = documents.get_document(self.KEY)
        assert [
            (issue.stage, issue.severity, issue.code, issue.message, issue.details)
            for issue in row.processing_issues
        ] == [
            (
                "routing",
                "error",
                "routing_table_failed",
                str(first),
                {"stage": "post_ocr", "table_id": "a"},
            ),
            (
                "routing",
                "error",
                "routing_table_failed",
                str(second),
                {"stage": "post_extraction"},
            ),
        ]
        assert row.processing_issue_count == 2

    def test_a_document_with_no_row_is_left_alone(self, documents):
        routing_step.record_table_failure(
            documents, "missing.pdf", RoutingTableError("x"), stage="post_ocr"
        )

        assert documents.get_document("missing.pdf") is None


class _SectionS3:
    """Section results by URI; an error stands for a read that failed."""

    def __init__(self, *results):
        self.results = {f"s3://o/{n}.json": r for n, r in enumerate(results, start=1)}

    def get_json_content(self, uri):
        result = self.results[uri]
        if isinstance(result, Exception):
            raise result
        return {"inference_result": result}


def _s3_error(code):
    return ClientError({"Error": {"Code": code, "Message": "secret"}}, "GetObject")


class TestAReadThatFailed:
    """A table at a hook point does not decide on a value it could not read: a cause
    that passes is tried again, any other stops the document."""

    def _decide(self, *results, conditions=None):
        document = _document()
        document.sections = [
            Section(
                section_id=str(n),
                classification=name,
                page_ids=["1"],
                extraction_result_uri=f"s3://o/{n}.json",
            )
            for n, name in enumerate(["Invoice", "W2"][: len(results)], start=1)
        ]
        table = RoutingTable(
            id="big",
            stage="post_extraction",
            rules=[
                RoutingRule(
                    id="over",
                    conditions=conditions
                    or [
                        RoutingCondition(
                            input="field_value", path="Invoice:Total", test="> 1000"
                        )
                    ],
                    actions=_run_from(),
                )
            ],
        )
        config = _config(table)
        config.classes = [
            {
                "$id": name,
                "x-aws-idp-document-type": name,
                "type": "object",
                "properties": {"Total": {"type": "number"}},
            }
            for name in ("Invoice", "W2")
        ]
        return decide_at_hook(
            document,
            config,
            stage="post_extraction",
            mode="pipeline",
            execution_arn="arn:run",
            run_plan=PLAN,
            s3=_SectionS3(*results),
            rerun_check=lambda *args: "",
        )

    def test_a_readable_section_decides(self):
        assert self._decide({"Total": 5000}).decision == "rerun"

    @pytest.mark.parametrize("code", ["SlowDown", "ServiceUnavailable"])
    def test_a_throttled_read_is_tried_again(self, code):
        with pytest.raises(TransientError) as raised:
            self._decide(_s3_error(code))

        assert code in str(raised.value)
        assert "secret" not in str(raised.value)

    @pytest.mark.parametrize("code", ["AccessDenied", "NoSuchKey"])
    def test_any_other_failed_read_stops_the_document(self, code):
        with pytest.raises(RoutingTableError) as raised:
            self._decide(_s3_error(code))

        assert "the result of section 1 could not be read" in str(raised.value)
        assert code in str(raised.value)
        assert "secret" not in str(raised.value)

    def test_a_section_of_another_class_is_not_needed(self):
        assert self._decide({"Total": 5000}, _s3_error("SlowDown")).decision == "rerun"

    def test_a_count_over_the_document_needs_every_section(self):
        with pytest.raises(TransientError):
            self._decide(
                {"Total": 5000},
                _s3_error("SlowDown"),
                conditions=[
                    RoutingCondition(input="extraction_failed_count", test="> 0")
                ],
            )

    def test_a_policy_summary_that_cannot_be_read_is_not_no_verdict(self):
        table = RoutingTable(
            id="failed",
            stage="post_rule_validation",
            rules=[
                RoutingRule(
                    id="any",
                    conditions=[
                        RoutingCondition(input="failed_policy_rule_count", test="> 0")
                    ],
                    actions=_run_from(),
                )
            ],
        )
        document = _document(
            rule_validation_result=SimpleNamespace(output_uri="s3://o/1.md")
        )

        with pytest.raises(TransientError, match="policy rule validation summary"):
            decide_at_hook(
                document,
                _config(table),
                stage="post_rule_validation",
                mode="pipeline",
                execution_arn="arn:run",
                run_plan=PLAN,
                s3=_SectionS3(_s3_error("SlowDown")),
                rerun_check=lambda *args: "",
            )

    def test_the_review_routing_step_still_reads_it_as_no_value(self):
        """That step has a queue to fall back to; its reader is not strict."""
        from idp_common.review_queues.routing_inputs import InputReader

        document = _document()
        document.sections = [
            Section(
                section_id="1",
                classification="Invoice",
                extraction_result_uri="s3://o/1.json",
            )
        ]
        reader = InputReader(
            document, _config(), "pipeline", s3=_SectionS3(_s3_error("SlowDown"))
        )

        assert reader.facts()["1"].readable is False
