# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The routing step's handler (``processresults_function/routing_handler.py``).

The real handler with the real ``decide``, against a moto review table and output
bucket: what it answers, what it wrote, and what it handed to ``decide``.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError

from idp_common.config.models import IDPConfig
from idp_common.config.routing_models import RoutingAction
from idp_common.models import Document
from idp_common.review_queues.routing_step import RoutingDecision
from idp_common.review_queues.statuses import QueueItemState
from idp_common.utils.transient_errors import TransientError
from tests.unit.lambdas._goldens import load_handler
from tests.unit.lambdas._review_env import (
    EXEC,
    INVOICE,
    KEY,
    LAMBDA_CONTEXT,
    config,
    document,
    finalizing_item,
    section,
    swapped,
)

pytestmark = pytest.mark.unit

routing_index = load_handler(
    "routing_handler_index", "processresults_function/routing_handler.py"
)

RESPONSE_KEYS = {"document", "decision", "reason", "queue", "cycle_id", "rule_id"}
PLAN = {
    "v": 1,
    "kind": "reprocess",
    "startStep": "beginning",
    "startAt": "beginning",
    "mode": "pipeline",
    "reviewed": False,
}
FINALIZE_PLAN = {
    "v": 1,
    "kind": "review_completed",
    "startStep": "apply_review_changes",
    "startAt": "apply_review_changes",
    "mode": "pipeline",
    "reviewed": True,
}


def _event(doc, execution_input="absent", more=None):
    event = {"execution_arn": EXEC, "document": doc.to_dict(), **(more or {})}
    if execution_input != "absent":
        event["execution_input"] = execution_input
    return event


def _run(env, doc, execution_input="absent", *, cfg=None, event=None, **swaps):
    """Run the handler; returns (response, the configuration reads)."""
    reads = []

    def get_config(**kwargs):
        reads.append(kwargs)
        return cfg if cfg is not None else config()

    attributes = dict(
        get_config=get_config,
        create_document_service=lambda *a, **kw: MagicMock(),
        _REVIEW_STORE=env.store,
    )
    attributes.update(swaps)
    with swapped(routing_index, **attributes):
        response = routing_index.handler(
            _event(doc, execution_input, event), LAMBDA_CONTEXT
        )
    return response, reads


def _spy():
    """A ``decide`` that records its arguments and lets the run continue."""
    calls = []

    def decide(doc, cfg, **kwargs):
        calls.append((doc, cfg, kwargs))
        return RoutingDecision(decision="continue", reason="default_outcome")

    return decide, calls


class TestTheAnswer:
    def test_a_document_with_an_alert_is_held(self, review_env):
        doc = document(section(review_env, "1", alert=True))

        response, _ = _run(review_env, doc, {"runPlan": PLAN})

        assert set(response) == RESPONSE_KEYS
        item = review_env.store.get_item(KEY)
        assert item.state == QueueItemState.HOLDING.value
        assert item.phase1_execution_arn == EXEC
        assert response["decision"] == "hold"
        assert response["queue"] == "default"
        assert response["cycle_id"] == item.cycle_id
        assert response["reason"] == "rule"
        assert response["rule_id"] == item.routed_by.rule_id != ""

    def test_a_document_nothing_asks_a_review_for_continues(self, review_env):
        doc = document(section(review_env, "1"))

        response, _ = _run(review_env, doc, {"runPlan": PLAN})

        assert set(response) == RESPONSE_KEYS
        assert response["decision"] == "continue"
        assert response["queue"] == ""
        assert response["cycle_id"] == ""
        assert review_env.store.get_item(KEY) is None

    def test_the_finalize_run_of_a_rejected_review_is_rejected(self, review_env):
        """A finalize message that carried no plan: the run ends as rejected."""
        finalizing_item(review_env, disposition="rejected")
        doc = document(section(review_env, "1", alert=True))

        response, _ = _run(review_env, doc)

        assert response["decision"] == "rejected"
        assert response["reason"] == "review_rejected"

    def test_the_document_goes_on_as_it_came(self, review_env):
        doc = document(section(review_env, "1"), section(review_env, "2"))

        response, _ = _run(review_env, doc, {"runPlan": PLAN})

        returned = Document.from_dict(response["document"])
        assert returned.input_key == KEY
        assert [s.section_id for s in returned.sections] == ["1", "2"]


class TestWhyNothingIsHeld:
    """The reasons the step logs for a document it does not route."""

    def test_a_stack_with_no_review_table(self, review_env):
        doc = document(section(review_env, "1", alert=True))

        response, _ = _run(review_env, doc, {"runPlan": PLAN}, _REVIEW_STORE=None)

        assert (response["decision"], response["reason"]) == (
            "continue",
            "no_review_store",
        )

    def test_review_routing_off_for_the_profile(self, review_env):
        doc = document(section(review_env, "1", alert=True))

        response, _ = _run(review_env, doc, {"runPlan": PLAN}, cfg=config(hitl=False))

        assert (response["decision"], response["reason"]) == ("continue", "hitl_off")
        assert review_env.store.get_item(KEY) is None


def _watch_list_config():
    """A profile whose routing rule's reason quotes an extracted value."""
    return IDPConfig.model_validate(
        {
            "hitl": {"enabled": True, "confidence_threshold": 0.8},
            "classes": [INVOICE],
            "routing": {
                "tables": [
                    {
                        "rules": [
                            {
                                "id": "watch-list",
                                "label": "Vendors on the watch list",
                                "conditions": [
                                    {
                                        "input": "field_value",
                                        "path": "Invoice:Vendor",
                                        "test": '"ACME"',
                                    }
                                ],
                                "actions": [
                                    {"type": "review_queue", "queue": "default"}
                                ],
                                "reason": (
                                    "Vendor {field_value:Invoice:Vendor} is on the "
                                    "watch list"
                                ),
                            }
                        ]
                    }
                ]
            },
        }
    )


class TestTheReason:
    def test_it_is_on_the_item_and_in_neither_the_answer_nor_the_log(
        self, review_env, caplog
    ):
        """The reason can hold extracted values, and the handler logs its answer."""
        doc = document(section(review_env, "1"))

        with caplog.at_level(logging.INFO):
            response, _ = _run(
                review_env, doc, {"runPlan": PLAN}, cfg=_watch_list_config()
            )

        routed = review_env.store.get_item(KEY).routed_by
        assert routed.reason == "Vendor ACME is on the watch list"
        assert (routed.reason_source, routed.rule_id) == ("admin", "watch-list")
        # The answer is what it was: ``reason`` is why the step decided.
        assert set(response) == RESPONSE_KEYS
        assert (response["decision"], response["reason"]) == ("hold", "rule")
        assert "watch list" not in json.dumps(response, default=str)
        logged = [record.getMessage() for record in caplog.records]
        assert [m for m in logged if m.startswith("Response: ")]
        assert [m for m in logged if "reason_source=admin" in m]
        assert not [m for m in logged if "watch list" in m]


class TestThePlan:
    def test_it_is_read_from_the_execution_input(self, review_env):
        """A completed review continues unplanned, and is routed with a plan."""
        finalizing_item(review_env)
        doc = document(section(review_env, "1"))

        unplanned, _ = _run(review_env, doc, {"document": {}})
        planned, _ = _run(review_env, doc, {"runPlan": FINALIZE_PLAN})

        assert unplanned["reason"] == "unplanned_finalize"
        assert planned["decision"] == "continue"
        assert planned["reason"] != "unplanned_finalize"

    def test_decide_gets_the_plan_the_store_and_the_execution(self, review_env):
        decide, calls = _spy()
        doc = document(section(review_env, "1"))

        _run(review_env, doc, {"runPlan": PLAN}, decide=decide)

        (passed, cfg, kwargs) = calls[0]
        assert passed.input_key == KEY
        assert kwargs["run_plan"] == PLAN
        assert kwargs["execution_arn"] == EXEC
        assert kwargs["store"] is review_env.store
        assert kwargs["output_bucket"] == review_env.bucket
        assert kwargs["mode"] == "pipeline"

    @pytest.mark.parametrize("execution_input", ["absent", None, {}, {"document": {}}])
    def test_a_run_without_a_plan_is_unplanned(self, review_env, execution_input):
        """A run that started before the state machine passed its input."""
        decide, calls = _spy()

        response, _ = _run(
            review_env,
            document(section(review_env, "1")),
            execution_input,
            decide=decide,
        )

        assert calls[0][2]["run_plan"] is None
        assert calls[0][2]["mode"] == "pipeline"
        assert response["decision"] == "continue"

    @pytest.mark.parametrize(
        "execution_input, mode",
        [
            ({"runPlan": {**PLAN, "mode": "bda"}}, "bda"),
            # The plan's mode wins over the flag the run started with.
            ({"runPlan": PLAN, "document": {"use_aws_blueprints": True}}, "pipeline"),
            # No plan: the flag on the document the run started with.
            ({"document": {"use_aws_blueprints": True}}, "bda"),
            ({"document": {"use_aws_blueprints": False}}, "pipeline"),
            ({"document": {"use_aws_blueprints": "true"}}, "pipeline"),
        ],
    )
    def test_the_mode(self, review_env, execution_input, mode):
        decide, calls = _spy()

        _run(
            review_env,
            document(section(review_env, "1")),
            execution_input,
            decide=decide,
        )

        assert calls[0][2]["mode"] == mode


class TestTheConfiguration:
    def test_it_is_the_revision_the_document_is_pinned_to(self, review_env):
        doc = document(section(review_env, "1"))
        doc.config_version = "lending"
        doc.config_revision = 4

        _, reads = _run(review_env, doc, {"runPlan": PLAN})

        assert reads == [{"as_model": True, "version": "lending", "revision": 4}]


class TestMetering:
    def test_the_step_is_metered_as_routing(self, review_env):
        doc = document(section(review_env, "1"))
        doc.metering = {"Extraction/bedrock/m": {"inputTokens": 7}}

        response, _ = _run(review_env, doc, {"runPlan": PLAN})

        metering = response["document"]["metering"]
        assert metering["Routing/lambda/requests"] == {"requests": 1}
        assert "gb_seconds" in metering["Routing/lambda/duration"]
        # What the document carried is kept.
        assert metering["Extraction/bedrock/m"] == {"inputTokens": 7}


class TestTheEngineRetry:
    """``decide`` retries an engine that could not answer only while the state will:
    the state passes its retry count and its ``TransientError`` retrier's limit."""

    @pytest.mark.parametrize(
        "more, retries_left",
        [
            ({"retry_count": 0, "transient_retry_limit": 8}, True),
            ({"retry_count": 7, "transient_retry_limit": 8}, True),
            ({"retry_count": 8, "transient_retry_limit": 8}, False),
            ({"retry_count": 9, "transient_retry_limit": 8}, False),
            ({"transient_retry_limit": 8}, False),
            ({"retry_count": 0}, False),
            ({}, False),
            ({"retry_count": False, "transient_retry_limit": True}, False),
            ({"retry_count": "0", "transient_retry_limit": 8}, False),
        ],
    )
    def test_decide_is_told_whether_the_state_retries(
        self, review_env, more, retries_left
    ):
        decide, calls = _spy()

        _run(review_env, document(section(review_env, "1")), decide=decide, event=more)

        assert calls[0][2]["retry_engine_errors"] is retries_left


class TestFailures:
    def test_a_transient_cause_is_raised_under_the_name_the_state_retries(
        self, review_env
    ):
        def throttled(*args, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "slow down"}},
                "GetItem",
            )

        with pytest.raises(TransientError):
            _run(review_env, document(section(review_env, "1")), decide=throttled)

    def test_a_throttled_queue_definition_read_is_retried_not_skipped(
        self, review_env, monkeypatch
    ):
        """The real ``decide``: a queue that could not be read for a moment is
        not a queue that is off, so the state retries and nothing continues."""

        def throttled(*args, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "slow down"}},
                "Query",
            )

        monkeypatch.setattr(review_env.store.queue_defs, "list", throttled)
        doc = document(section(review_env, "1", alert=True))

        with pytest.raises(TransientError, match="Default review queue definition"):
            _run(review_env, doc, {"runPlan": PLAN})

        assert review_env.store.get_item(KEY) is None

    def test_a_fault_fails_the_run_as_itself(self, review_env):
        def broken(*args, **kwargs):
            raise ValueError("not a table")

        with pytest.raises(ValueError, match="not a table"):
            _run(review_env, document(section(review_env, "1")), decide=broken)


#: A value a routing rule reads from the document: it must never reach the
#: execution's state, its log or its output.
_READ_VALUE = "ZETA-CORP-771"


def _rescan_config():
    """A profile whose routing rule reruns an invoice from a given vendor."""
    return IDPConfig.model_validate(
        {
            "hitl": {"enabled": True, "confidence_threshold": 0.8},
            "classes": [INVOICE],
            "routing": {
                "tables": [
                    {
                        "rules": [
                            {
                                "id": "rescan",
                                "conditions": [
                                    {
                                        "input": "field_value",
                                        "path": "Invoice:Vendor",
                                        "test": f'"{_READ_VALUE}"',
                                    }
                                ],
                                "actions": [
                                    {
                                        "type": "run_from",
                                        "start_at": "extraction",
                                        "profile": "careful",
                                    }
                                ],
                            }
                        ]
                    }
                ]
            },
        }
    )


class TestARerun:
    """A run_from outcome: what the state machine carries, and what it does not."""

    @pytest.fixture(autouse=True)
    def no_configuration_table(self, monkeypatch):
        """The profile check is swapped below; its manager reads no table."""
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )

    def _rerun(self, review_env, caplog=None):
        documents = MagicMock()
        doc = document(
            section(
                review_env,
                "1",
                result={"inference_result": {"Vendor": _READ_VALUE, "Total": 100}},
            )
        )
        with caplog.at_level(logging.INFO) if caplog else _nothing():
            response, _ = _run(
                review_env,
                doc,
                {"runPlan": PLAN},
                cfg=_rescan_config(),
                create_document_service=lambda *a, **kw: documents,
                rerun_check=lambda document, manager: lambda start_at, profile, _: "",
            )
        return response, documents

    def test_no_value_the_routing_rule_read_is_in_the_state_output(
        self, review_env, caplog
    ):
        """The answer becomes $.RoutingResult and, through MarkRoutingRerun, the
        execution output: the value is in neither, nor in the log."""
        response, documents = self._rerun(review_env, caplog)

        assert response["decision"] == "rerun"
        assert _READ_VALUE not in json.dumps(response, default=str)
        logged = [record.getMessage() for record in caplog.records]
        assert not [m for m in logged if _READ_VALUE in m]
        # It was read: the routing record on the tracking row holds it.
        ((key, attributes), _kwargs) = documents.update_review_attributes.call_args
        assert key == KEY
        assert _READ_VALUE in json.dumps(attributes["RoutingRerun"])

    def test_the_answer_carries_only_what_queueing_the_next_run_needs(self, review_env):
        from idp_common.run_plan.routing_rerun import rerun_token

        response, documents = self._rerun(review_env)

        assert set(response) == RESPONSE_KEYS | {"rerun"}
        assert response["rerun"] == {
            "start_at": "extraction",
            "profile": "careful",
            "run_kind": "routing_rerun",
            "token": rerun_token(EXEC),
            "record": "RoutingRerun",
        }
        ((_, attributes), _kwargs) = documents.update_review_attributes.call_args
        stored = attributes["RoutingRerun"]
        assert stored["token"] == rerun_token(EXEC)
        assert stored["routed_by"]["rule_id"] == "rescan"
        assert (stored["routed_by"]["start_at"], stored["routed_by"]["to_profile"]) == (
            "extraction",
            "careful",
        )

    def test_a_record_that_cannot_be_stored_fails_the_step_for_a_retry(
        self, review_env
    ):
        documents = MagicMock()
        documents.update_review_attributes.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem"
        )
        doc = document(
            section(
                review_env,
                "1",
                result={"inference_result": {"Vendor": _READ_VALUE, "Total": 100}},
            )
        )

        with pytest.raises(TransientError):
            _run(
                review_env,
                doc,
                {"runPlan": PLAN},
                cfg=_rescan_config(),
                create_document_service=lambda *a, **kw: documents,
                rerun_check=lambda document, manager: lambda start_at, profile, _: "",
            )

    def test_the_profile_check_reads_the_configuration_only_when_asked(
        self, review_env, monkeypatch
    ):
        calls = []
        built = []
        doc = document(section(review_env, "1"))
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: built.append(1) or MagicMock(),
        )
        monkeypatch.setattr(
            routing_index,
            "rerun_check",
            lambda document, manager: (
                lambda start_at, profile, overrides: f"{start_at}>{profile}>{overrides}"
            ),
        )

        def decide(doc, cfg, **kwargs):
            calls.append(kwargs)
            return RoutingDecision(decision="continue", reason="default_outcome")

        _run(review_env, doc, {"runPlan": PLAN}, decide=decide)
        (kwargs,) = calls
        assert built == []

        assert (
            kwargs["rerun_check"]("extraction", "careful") == "extraction>careful>None"
        )
        assert built == [1]


#: The larger model a routing rule escalates extraction to.
_LARGE_MODEL = "us.anthropic.claude-sonnet-4-6"


def _escalation_config():
    """A profile whose routing rule extracts again on a larger model."""
    config = _rescan_config()
    action = config.routing.tables[0].rules[0].actions[0]
    action.profile = ""
    action.overrides = {"extraction.model": _LARGE_MODEL, "extraction.top_k": 3}
    return config


class TestARerunWithOverrides:
    """The overrides travel in the answer, and the log names their keys only."""

    @pytest.fixture(autouse=True)
    def no_configuration_table(self, monkeypatch):
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )

    def test_the_answer_carries_them_and_the_log_does_not(self, review_env, caplog):
        documents = MagicMock()
        doc = document(
            section(
                review_env,
                "1",
                result={"inference_result": {"Vendor": _READ_VALUE, "Total": 100}},
            )
        )
        checked = []

        with caplog.at_level(logging.INFO):
            response, _ = _run(
                review_env,
                doc,
                {"runPlan": PLAN},
                cfg=_escalation_config(),
                create_document_service=lambda *a, **kw: documents,
                rerun_check=lambda document, manager: (
                    lambda *args: checked.append(args) or ""
                ),
            )

        overrides = {"extraction.model": _LARGE_MODEL, "extraction.top_k": 3}
        assert response["rerun"]["overrides"] == overrides
        assert response["rerun"]["profile"] == ""
        assert checked == [("extraction", "", overrides)]
        logged = [record.getMessage() for record in caplog.records]
        (answer,) = [m for m in logged if m.startswith("Response: ")]
        assert '"overrides": ["extraction.model", "extraction.top_k"]' in answer
        assert not [m for m in logged if _LARGE_MODEL in m]
        # The routing record on the row holds them too, for the history entry.
        ((_, attributes), _kwargs) = documents.update_review_attributes.call_args
        assert attributes["RoutingRerun"]["routed_by"]["overrides"] == overrides


class TestARerunWithAFloatOverride:
    """C1: a number that is not an integer (a temperature) reaches DynamoDB.

    Through the real document service on a moto tracking table, where boto3
    refuses a float: the doubles above accept anything."""

    @pytest.fixture(autouse=True)
    def no_configuration_table(self, monkeypatch):
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )

    def test_the_routing_record_is_stored_and_read_back(self, review_env):
        from idp_common.dynamodb.service import DocumentDynamoDBService
        from idp_common.run_plan.routing_rerun import read_record, rerun_token

        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName="tracking",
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
        documents = DocumentDynamoDBService(table_name="tracking")
        documents.client.put_item({"PK": f"doc#{KEY}", "SK": "none"})
        config = _rescan_config()
        action = config.routing.tables[0].rules[0].actions[0]
        action.profile = ""
        action.overrides = {"extraction.temperature": 0.2, "extraction.top_p": 0.9}
        doc = document(
            section(
                review_env,
                "1",
                result={"inference_result": {"Vendor": _READ_VALUE, "Total": 100}},
            )
        )

        response, _ = _run(
            review_env,
            doc,
            {"runPlan": PLAN},
            cfg=config,
            create_document_service=lambda *a, **kw: documents,
            rerun_check=lambda document, manager: lambda *args: "",
        )

        assert response["decision"] == "rerun"
        routed_by = read_record(documents, KEY, rerun_token(EXEC))
        assert routed_by["overrides"] == {
            "extraction.temperature": 0.2,
            "extraction.top_p": 0.9,
        }


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


#: A value an OCR scoring hook returned, read by a table after OCR. It can be
#: personal data, as an extracted value can.
_HOOK_VALUE = "LOW-SCAN-4111"

HOOK_RESPONSE_KEYS = {"decision", "reason", "rule_id", "table_id", "stage", "tables"}


def _post_ocr_config(test=f'"{_HOOK_VALUE}"'):
    """A profile whose table after OCR reruns a poor scan from classification."""
    return IDPConfig.model_validate(
        {
            "hitl": {"enabled": True, "confidence_threshold": 0.8},
            "classes": [INVOICE],
            "routing": {
                "tables": [
                    {"id": "review-routing"},
                    {
                        "id": "ocr-quality",
                        "stage": "post_ocr",
                        "order": 20,
                        "rules": [
                            {
                                "id": "poor-scan",
                                "conditions": [
                                    {
                                        "input": "hook_result",
                                        "path": "ocr-scorer.ocr_quality",
                                        "test": test,
                                    }
                                ],
                                "actions": [
                                    {
                                        "type": "run_from",
                                        "start_at": "classification",
                                        "profile": "careful",
                                    }
                                ],
                            }
                        ],
                    },
                ]
            },
        }
    )


def _hook_event(doc, *, value=_HOOK_VALUE, **over):
    event = {
        "hook_stage": "post_ocr",
        "table_id": "ocr-quality",
        "execution_arn": EXEC,
        "execution_input": {"runPlan": PLAN},
        "document": doc.to_dict(),
        "hook_results": [
            {
                "hookPoint": "postOcr",
                "featureId": "ocr-scorer",
                "ok": True,
                "result": {"ocr_quality": value},
            }
        ],
    }
    event.update(over)
    return event


class TestAtAHookPoint:
    """An event with ``hook_stage``: the dispatcher's table, or the tables after
    the section map."""

    @pytest.fixture(autouse=True)
    def no_configuration_table(self, monkeypatch):
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )

    def _call(self, review_env, event, *, cfg=None, documents=None, check="", **swaps):
        documents = documents or MagicMock()
        attributes = dict(
            get_config=lambda **kwargs: cfg or _post_ocr_config(),
            create_document_service=lambda *a, **kw: documents,
            _REVIEW_STORE=review_env.store,
            _HISTORY_STORE=None,
            rerun_check=lambda document, manager: lambda start_at, profile, _: check,
        )
        attributes.update(swaps)
        with swapped(routing_index, **attributes):
            return routing_index.handler(event, LAMBDA_CONTEXT), documents

    def test_a_poor_scan_answers_rerun_and_the_record_goes_to_the_row(
        self, review_env, caplog
    ):
        from idp_common.run_plan.routing_rerun import rerun_token

        caplog.set_level(logging.INFO)

        response, documents = self._call(review_env, _hook_event(document()))

        assert set(response) == HOOK_RESPONSE_KEYS | {"rerun", "document"}
        assert (response["decision"], response["stage"], response["table_id"]) == (
            "rerun",
            "post_ocr",
            "ocr-quality",
        )
        assert response["rerun"] == {
            "start_at": "classification",
            "profile": "careful",
            "run_kind": "routing_rerun",
            "token": rerun_token(EXEC),
            "record": "RoutingRerun",
        }
        ((key, attributes), _kwargs) = documents.update_review_attributes.call_args
        stored = attributes["RoutingRerun"]["routed_by"]
        assert key == KEY
        assert (stored["stage"], stored["table_id"]) == ("post_ocr", "ocr-quality")
        # The value is on the row, and in neither the answer nor the log.
        assert _HOOK_VALUE in json.dumps(stored)
        assert _HOOK_VALUE not in json.dumps(response, default=str)
        assert _HOOK_VALUE not in caplog.text

    def test_a_good_scan_continues_with_the_calls_usage_on_the_document(
        self, review_env
    ):
        """S2-F6: a continue costs a routing invocation too, so the document the
        run goes on with carries it, as a rerun's does."""
        doc = document()
        doc.metering = {"OCR/textract/analyze_document": {"pages": 1}}

        response, documents = self._call(review_env, _hook_event(doc, value="HIGH"))

        assert set(response) == HOOK_RESPONSE_KEYS | {"document"}
        assert response["decision"] == "continue"
        metering = response["document"]["metering"]
        assert metering["Routing/lambda/requests"] == {"requests": 1}
        assert metering["OCR/textract/analyze_document"] == {"pages": 1}
        documents.update_review_attributes.assert_not_called()

    def test_the_review_routing_step_is_not_asked(self, review_env, monkeypatch):
        monkeypatch.setattr(routing_index, "decide", None)  # never called

        response, _ = self._call(review_env, _hook_event(document(), value="HIGH"))

        assert response["decision"] == "continue"

    def test_the_tables_after_the_section_map_read_the_state_machines_results(
        self, review_env
    ):
        """No table id: every table at the stage, with $.HookResults as it is."""
        cfg = _post_ocr_config()
        cfg.routing.tables[1].stage = "post_extraction"
        event = _hook_event(
            document(),
            hook_stage="post_extraction",
            hook_results={
                "postOcr": {
                    "Payload": {
                        "results": [
                            {
                                "featureId": "ocr-scorer",
                                "ok": True,
                                "result": {"ocr_quality": _HOOK_VALUE},
                            }
                        ]
                    }
                }
            },
        )
        del event["table_id"]

        response, _ = self._call(review_env, event, cfg=cfg)

        assert (response["decision"], response["stage"]) == ("rerun", "post_extraction")
        # Each table's decision is in the answer ($.RoutingResult), no value.
        assert response["tables"] == [
            {
                "table_id": "ocr-quality",
                "decision": "rerun",
                "reason": "rule",
                "rule_id": response["rule_id"],
            }
        ]

    def test_a_table_that_cannot_be_evaluated_fails_the_invocation(
        self, review_env, caplog
    ):
        from idp_common.review_queues.routing_step import RoutingTableError

        caplog.set_level(logging.INFO)
        cfg = _post_ocr_config(test='"a" and > 1')

        with pytest.raises(RoutingTableError) as raised:
            self._call(review_env, _hook_event(document()), cfg=cfg)

        assert "Routing table 'ocr-quality' at post_ocr could not be evaluated" in str(
            raised.value
        )
        assert _HOOK_VALUE not in caplog.text

    @pytest.mark.parametrize("check", ["", "gone"], ids=["unevaluable", "refused"])
    def test_the_reason_goes_onto_the_documents_row(self, review_env, check):
        """S2-F2: the row names why the table stopped the document, not only the
        execution's failure."""
        from idp_common.models import ProcessingIssue
        from idp_common.review_queues.routing_step import RoutingTableError

        documents = MagicMock()
        row = document()
        row.processing_issues = [
            ProcessingIssue(stage="ingest", severity="warning", code="x", message="m")
        ]
        documents.get_document.return_value = row
        cfg = None if check else _post_ocr_config(test='"a" and > 1')

        with pytest.raises(RoutingTableError) as raised:
            self._call(
                review_env,
                _hook_event(document()),
                cfg=cfg,
                documents=documents,
                check=check,
            )

        ((key, attributes), _) = documents.update_review_attributes.call_args
        assert key == KEY
        issues = attributes["ProcessingIssues"]
        assert [issue["code"] for issue in issues] == ["x", "routing_table_failed"]
        assert issues[1]["stage"] == "routing"
        assert issues[1]["severity"] == "error"
        assert issues[1]["message"] == str(raised.value)
        assert json.loads(issues[1]["details"]) == {
            "stage": "post_ocr",
            "table_id": "ocr-quality",
        }
        assert attributes["ProcessingIssueCount"] == 2
        assert _HOOK_VALUE not in json.dumps(attributes)

    def test_a_row_that_cannot_be_written_still_stops_the_document(self, review_env):
        from idp_common.review_queues.routing_step import RoutingTableError

        documents = MagicMock()
        documents.get_document.side_effect = RuntimeError("throttled")

        with pytest.raises(RoutingTableError, match="and it cannot: gone"):
            self._call(
                review_env, _hook_event(document()), documents=documents, check="gone"
            )

    def test_a_profile_it_cannot_run_again_under_fails_the_invocation(self, review_env):
        from idp_common.review_queues.routing_step import RoutingTableError

        with pytest.raises(RoutingTableError, match="and it cannot: gone"):
            self._call(review_env, _hook_event(document()), check="gone")

    def test_the_request_carries_the_overrides_and_the_log_their_keys(
        self, review_env, caplog
    ):
        caplog.set_level(logging.INFO)
        cfg = _post_ocr_config()
        action = cfg.routing.tables[1].rules[0].actions[0]
        action.overrides = {"extraction.temperature": 0.35}

        response, documents = self._call(review_env, _hook_event(document()), cfg=cfg)

        assert response["rerun"]["overrides"] == {"extraction.temperature": 0.35}
        ((_, attributes), _kwargs) = documents.update_review_attributes.call_args
        assert attributes["RoutingRerun"]["routed_by"]["overrides"] == {
            "extraction.temperature": 0.35
        }
        logged = next(
            r.getMessage()
            for r in caplog.records
            if r.getMessage().startswith("Response")
        )
        assert '"overrides": ["extraction.temperature"]' in logged
        assert "0.35" not in logged

    def _override_config(self, overrides):
        cfg = _post_ocr_config()
        cfg.routing.tables[1].rules[0].actions[0] = RoutingAction(
            type="override", overrides=overrides
        )
        return cfg

    def test_an_override_continues_with_the_document_that_carries_it(
        self, review_env, caplog
    ):
        caplog.set_level(logging.INFO)
        history = MagicMock()
        cfg = self._override_config({"extraction.model": _OVERRIDE_MODEL})

        response, documents = self._call(
            review_env, _hook_event(document()), cfg=cfg, _HISTORY_STORE=history
        )

        assert set(response) == HOOK_RESPONSE_KEYS | {"document", "override_keys"}
        assert response["decision"] == "continue"
        assert response["override_keys"] == ["extraction.model"]
        carried = Document.load_document(response["document"], None)
        assert carried.config_overrides == {"extraction.model": _OVERRIDE_MODEL}
        # The values are in the document only: not in the answer's other keys,
        # nor in the log, nor on the row as a rerun record.
        answer = {k: v for k, v in response.items() if k != "document"}
        assert _OVERRIDE_MODEL not in json.dumps(answer)
        assert _OVERRIDE_MODEL not in caplog.text
        documents.update_review_attributes.assert_not_called()
        ((entry,), _kwargs) = history.record.call_args
        assert entry.event == "overridden_by_routing"
        assert entry.details["override_keys"] == ["extraction.model"]

    def test_the_answer_credits_the_keys_to_the_table_that_changed_them(
        self, review_env
    ):
        """$.RoutingResult: each table in ``tables`` names its own keys, and a table
        with no override outcome names none."""
        cfg = self._override_config({"extraction.model": _OVERRIDE_MODEL})

        response, _ = self._call(review_env, _hook_event(document()), cfg=cfg)

        [entry] = response["tables"]
        assert entry["table_id"] == response["table_id"]
        assert entry["override_keys"] == ["extraction.model"]
        assert _OVERRIDE_MODEL not in json.dumps(response["tables"])

    def test_an_override_without_a_history_store_still_continues(self, review_env):
        cfg = self._override_config({"summarization.enabled": False})

        response, _ = self._call(review_env, _hook_event(document()), cfg=cfg)

        assert response["override_keys"] == ["summarization.enabled"]


_OVERRIDE_MODEL = "us.anthropic.claude-sonnet-4-6"


class TestSkippingSummarization:
    """The Review Routing step tells the state machine to skip summarization when
    the run's overrides turn it off."""

    @pytest.mark.parametrize(
        "overrides, skips",
        [
            ({"summarization.enabled": False}, True),
            ({"summarization.enabled": True}, False),
            ({"extraction.model": _OVERRIDE_MODEL}, False),
            (None, False),
        ],
    )
    def test_the_answer_says_so(self, review_env, overrides, skips):
        doc = document(section(review_env, "1"))
        doc.config_overrides = overrides

        response, _ = _run(review_env, doc, {"runPlan": PLAN})

        assert response.get("skip_summarization", False) is skips
        assert ("skip_summarization" in response) is skips

    def test_the_log_names_the_documents_override_keys_only(self, review_env, caplog):
        caplog.set_level(logging.INFO)
        doc = document(section(review_env, "1"))
        doc.config_overrides = {"summarization.model": _OVERRIDE_MODEL}

        _run(review_env, doc, {"runPlan": PLAN})

        logged = next(
            r.getMessage()
            for r in caplog.records
            if r.getMessage().startswith("Response")
        )
        assert '"config_overrides": ["summarization.model"]' in logged
        assert _OVERRIDE_MODEL not in caplog.text


class TestTheLastTryAfterTheSectionMap:
    """The state gives its retry count and its limit; on the last try the reason goes
    to the document's row, and the document stops."""

    def _failing(self, review_env, monkeypatch, error, **over):
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )

        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(routing_index, "decide_at_hook", fail)
        documents = MagicMock()
        recorded = []
        monkeypatch.setattr(
            routing_index,
            "record_table_failure",
            lambda docs, key, failure, **kw: recorded.append((key, str(failure), kw)),
        )
        event = _hook_event(document(), hook_stage="post_extraction", **over)
        del event["table_id"]
        with pytest.raises(Exception) as raised:
            TestAtAHookPoint()._call(review_env, event, documents=documents)
        return raised.value, recorded

    @staticmethod
    def _throttled():
        return TransientError(RuntimeError("the engine is busy"), where="table big")

    def test_a_try_before_it_is_tried_again_and_records_nothing(
        self, review_env, monkeypatch
    ):
        error, recorded = self._failing(
            review_env,
            monkeypatch,
            self._throttled(),
            retry_count=4,
            transient_retry_limit=5,
        )

        assert isinstance(error, TransientError)
        assert recorded == []

    def test_the_last_one_records_the_reason(self, review_env, monkeypatch):
        error, recorded = self._failing(
            review_env,
            monkeypatch,
            self._throttled(),
            retry_count=5,
            transient_retry_limit=5,
        )

        assert type(error).__name__ == "RoutingTableError"
        ((key, reason, where),) = recorded
        assert key == KEY
        assert "after 6 tries" in reason and "the engine is busy" in reason
        assert where["stage"] == "post_extraction"

    def test_an_error_that_is_not_the_tables_is_named_by_its_type(
        self, review_env, monkeypatch
    ):
        error, recorded = self._failing(
            review_env,
            monkeypatch,
            ConnectionError("value 12345"),
            retry_count=5,
            transient_retry_limit=5,
        )

        ((_key, reason, _where),) = recorded
        assert "ConnectionError" in reason
        assert "12345" not in reason + str(error)

    def test_the_dispatcher_counts_its_own_tries(self, review_env, monkeypatch):
        """Its event has no count: the error stays the one it tries again on."""
        error, recorded = self._failing(review_env, monkeypatch, self._throttled())

        assert isinstance(error, TransientError)
        assert recorded == []
