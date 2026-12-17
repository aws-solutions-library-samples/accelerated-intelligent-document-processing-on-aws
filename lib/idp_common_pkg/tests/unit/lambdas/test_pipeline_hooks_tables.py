# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Routing tables at hook points, in the pipeline-hooks dispatcher.

The dispatcher reads a profile's tables at a point's stage from the same row as
its hooks, runs each one as a built-in entry among the Lambda hooks by ``order``
(lower first, the Lambda hooks first on a tie), and invokes the Review Routing
function for it. A table entry fails closed. A table that answers ``rerun`` ends
the point there, and the result carries ``routing`` for the state machine.

The configuration row, the hook Lambdas and the Review Routing function are
fakes; the ordering, the invocation and the failure handling are the
dispatcher's own. The #2558 case at the end runs the real Review Routing handler
behind the fake invoke.
"""

import importlib
import io
import json
import os
import sys

import pytest

LAMBDA_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../patterns/unified/src/pipeline_hooks_function",
    )
)
ROUTING_ARN = "arn:aws:lambda:us-east-1:111122223333:function:stack-RoutingFunction-x"

pytestmark = pytest.mark.unit


@pytest.fixture
def mod(monkeypatch):
    sys.path.insert(0, LAMBDA_DIR)
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "ConfigTable")
    monkeypatch.setenv("ROUTING_FUNCTION_ARN", ROUTING_ARN)
    for name in ("index", "hook_errors", "hook_point_reachability"):
        sys.modules.pop(name, None)
    module = importlib.import_module("index")
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    yield module
    sys.path.remove(LAMBDA_DIR)
    for name in ("index", "hook_errors", "hook_point_reachability"):
        sys.modules.pop(name, None)


class _Row:
    """The configuration table: one row, read with get_item."""

    def __init__(self, payload):
        self.payload = payload
        self.reads = 0

    def get_item(self, Key, **kwargs):
        self.reads += 1
        return {"Item": {"Configuration": Key["Configuration"], **self.payload}}


class _Lambda:
    """Invokes by function name. A handler returns the answer, or raises
    ``_FunctionError`` for a function error, or any exception for an invoke
    that did not complete."""

    def __init__(self, handlers):
        self.handlers = handlers
        self.calls = []

    def invoke(self, FunctionName, InvocationType, Payload):
        event = json.loads(Payload)
        self.calls.append((FunctionName, event))
        try:
            body, error = self.handlers[FunctionName](event), None
        except _FunctionError as raised:
            body, error = raised.body, "Unhandled"
        response = {"Payload": io.BytesIO(json.dumps(body).encode("utf-8"))}
        if error:
            response["FunctionError"] = error
        return response

    def names(self):
        return [name for name, _ in self.calls]


class _FunctionError(Exception):
    def __init__(self, error_type, message="", trace=None):
        super().__init__(message)
        self.body = {
            "errorType": error_type,
            "errorMessage": message,
            "stackTrace": trace or ["  File index.py, line 1"],
        }


def _hook(feature_id, order, **over):
    return {
        "featureId": feature_id,
        "arn": f"arn:{feature_id}",
        "order": order,
        "onError": "continue",
        **over,
    }


def _table(table_id="ocr-quality", stage="post_ocr", order=20, **over):
    return {"id": table_id, "stage": stage, "order": order, "rules": [], **over}


def _row(hooks=(), tables=(), section="ocr"):
    return {
        section: {"postHook": list(hooks)},
        "routing": {"tables": [{"id": "review-routing"}, *tables]},
    }


def _wire(monkeypatch, mod, payload, handlers):
    row = _Row(payload)
    monkeypatch.setattr(mod._dynamodb, "Table", lambda name: row)
    client = _Lambda(handlers)
    monkeypatch.setattr(mod, "_lambda", client)
    return client, row


def _echo(result):
    return lambda event: result


def _continue(event):
    return {"decision": "continue", "reason": "default_outcome", "rule_id": ""}


_DOC = {"document_id": "scan.pdf", "config_version": "fast", "compressed": True}


def _dispatch(mod, point="postOcr", **event):
    return mod.lambda_handler(
        {
            "hookPoint": point,
            "executionArn": "arn:exec",
            "executionInput": {"runPlan": {"kind": "reprocess"}},
            "document": _DOC,
            **event,
        },
        None,
    )


class TestReadingTheTables:
    def test_the_tables_of_the_points_stage_are_entries_of_its_list(self, mod):
        payload = _row(
            tables=[
                _table("a"),
                _table("b", enabled=False),
                _table("c", stage="post_classification"),
                _table("d", order="5"),  # a row stores numbers as text
            ]
        )

        entries = mod._hooks_from_payload(payload, "postOcr", strict=True)

        assert [(e["tableId"], e["order"], e["onError"]) for e in entries] == [
            ("d", 5, "fail"),
            ("a", 20, "fail"),
        ]

    def test_a_table_with_no_order_has_the_hooks_default(self, mod):
        payload = _row(tables=[{"id": "t", "stage": "post_ocr"}])

        (entry,) = mod._hooks_from_payload(payload, "postOcr", strict=True)

        assert entry["order"] == 100

    @pytest.mark.parametrize("point", ["postExtraction", "postSummarization"])
    def test_no_table_runs_at_a_point_with_no_stage(self, mod, point):
        """post_extraction tables run after the section map, not per section."""
        payload = _row(tables=[_table(stage="post_extraction")], section="extraction")

        assert mod._hooks_from_payload(payload, point, strict=True) == []

    @pytest.mark.parametrize(
        "routing",
        [{"tables": "x"}, {"tables": [{"stage": "post_ocr"}]}, "x"],
    )
    def test_a_section_of_the_wrong_shape_is_unreadable_not_empty(self, mod, routing):
        with pytest.raises(mod.HookConfigUnreadable):
            mod._hooks_from_payload({"routing": routing}, "postOcr", strict=True)

    def test_a_table_with_an_order_that_is_no_number_is_unreadable(self, mod):
        payload = _row(tables=[_table(order="soon")])

        with pytest.raises(mod.HookConfigUnreadable):
            mod._hooks_from_payload(payload, "postOcr", strict=True)


class TestTheOrder:
    def test_lower_runs_first_and_a_hook_runs_before_a_table_of_its_order(
        self, monkeypatch, mod
    ):
        payload = _row(
            hooks=[_hook("late", 30), _hook("tie", 20), _hook("early", 10)],
            tables=[_table("first", order=5), _table("second", order=20)],
        )
        seen = []

        def table(event):
            seen.append(event["table_id"])
            return _continue(event)

        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {
                ROUTING_ARN: table,
                "arn:early": _echo({}),
                "arn:tie": _echo({}),
                "arn:late": _echo({}),
            },
        )

        out = _dispatch(mod)

        assert [r["featureId"] for r in out["results"]] == [
            "routing-table:first",
            "early",
            "tie",
            "routing-table:second",
            "late",
        ]
        assert seen == ["first", "second"]
        assert "routing" not in out

    def test_two_tables_of_one_order_run_as_the_section_lists_them(
        self, monkeypatch, mod
    ):
        payload = _row(tables=[_table("zz", order=20), _table("aa", order=20)])
        client, _ = _wire(monkeypatch, mod, payload, {ROUTING_ARN: _continue})

        _dispatch(mod)

        assert [event["table_id"] for _, event in client.calls] == ["zz", "aa"]


class TestTheInvocation:
    def test_the_table_is_told_its_stage_and_what_ran_before_it(self, monkeypatch, mod):
        payload = _row(
            hooks=[_hook("scorer", 10), _hook("after", 30)],
            tables=[_table(order=20)],
        )
        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {
                ROUTING_ARN: _continue,
                "arn:scorer": _echo({"ocr_quality": "LOW"}),
                "arn:after": _echo({"ocr_quality": "late"}),
            },
        )
        state = {
            "preprocessing": {
                "Payload": {
                    "results": [
                        {
                            "featureId": "pre",
                            "arn": "arn:pre",
                            "ok": True,
                            "result": {"k": 1},
                        }
                    ]
                }
            }
        }

        _dispatch(mod, hookResults=state)

        (event,) = [event for name, event in client.calls if name == ROUTING_ARN]
        assert event == {
            "hook_stage": "post_ocr",
            "table_id": "ocr-quality",
            "execution_arn": "arn:exec",
            "execution_input": {"runPlan": {"kind": "reprocess"}},
            "document": _DOC,
            "hook_results": [
                {
                    "hookPoint": "preprocessing",
                    "featureId": "pre",
                    "ok": True,
                    "result": {"k": 1},
                },
                {
                    "hookPoint": "postOcr",
                    "featureId": "scorer",
                    "ok": True,
                    "result": {"ocr_quality": "LOW"},
                },
            ],
        }

    def test_a_later_points_results_are_not_passed(self, monkeypatch, mod):
        payload = _row(tables=[_table()])
        client, _ = _wire(monkeypatch, mod, payload, {ROUTING_ARN: _continue})
        state = {
            "postRuleValidation": {
                "Payload": {"results": [{"featureId": "x", "ok": True, "result": {}}]}
            }
        }

        _dispatch(mod, hookResults=state)

        assert client.calls[0][1]["hook_results"] == []

    def test_the_result_records_the_decision_and_no_value(self, monkeypatch, mod):
        payload = _row(tables=[_table()])
        answer = {
            "decision": "continue",
            "reason": "rule",
            "rule_id": "r1",
            "table_id": "ocr-quality",
            "stage": "post_ocr",
        }
        _wire(monkeypatch, mod, payload, {ROUTING_ARN: _echo(answer)})

        out = _dispatch(mod)

        assert out["results"] == [
            {
                "featureId": "routing-table:ocr-quality",
                "routingTable": "ocr-quality",
                "ok": True,
                "result": {"decision": "continue", "reason": "rule", "rule_id": "r1"},
            }
        ]
        assert out["document"] == _DOC

    def test_a_point_with_no_table_invokes_nothing_new(self, monkeypatch, mod):
        payload = _row(tables=[_table(stage="post_classification")])
        client, row = _wire(monkeypatch, mod, payload, {})

        out = _dispatch(mod)

        assert client.calls == []
        assert out["invoked"] == 0
        assert row.reads == 1

    def test_a_table_still_runs_after_a_hook_that_skips_the_remaining_hooks(
        self, monkeypatch, mod
    ):
        payload = _row(
            hooks=[
                _hook("broken", 10, onError="skip-remaining"),
                _hook("skipped", 15),
            ],
            tables=[_table(order=20)],
        )

        def broken(event):
            raise _FunctionError("RuntimeError", "down")

        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {ROUTING_ARN: _continue, "arn:broken": broken, "arn:skipped": _echo({})},
        )

        _dispatch(mod)

        assert client.names() == ["arn:broken", ROUTING_ARN]


class TestARerun:
    def _rerun(self, event):
        return {
            "decision": "rerun",
            "reason": "rule",
            "rule_id": "poor-scan",
            "table_id": "ocr-quality",
            "stage": "post_ocr",
            "rerun": {"start_at": "classification", "profile": "careful"},
            "document": {"document_id": "scan.pdf", "s3_uri": "s3://w/c/x"},
        }

    def test_it_ends_the_point_and_carries_routing(self, monkeypatch, mod):
        payload = _row(hooks=[_hook("after", 30)], tables=[_table(order=20)])
        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {ROUTING_ARN: self._rerun, "arn:after": _echo({})},
        )

        out = _dispatch(mod)

        assert client.names() == [ROUTING_ARN]
        assert out["routing"] == {
            "decision": "rerun",
            "stage": "post_ocr",
            "table_id": "ocr-quality",
            "rule_id": "poor-scan",
            "reason": "rule",
            "document": {"document_id": "scan.pdf", "s3_uri": "s3://w/c/x"},
            "rerun": {"start_at": "classification", "profile": "careful"},
        }
        # The point's own document is unchanged; the run ends with the table's.
        assert out["document"] == _DOC

    def test_an_answer_with_no_request_fails_closed(self, monkeypatch, mod):
        payload = _row(tables=[_table()])
        _wire(
            monkeypatch,
            mod,
            payload,
            {ROUTING_ARN: _echo({"decision": "rerun", "reason": "rule"})},
        )

        with pytest.raises(mod.HookFatalError, match="no document or request"):
            _dispatch(mod)


class TestFailsClosed:
    def test_a_table_that_cannot_be_evaluated_stops_the_document(
        self, monkeypatch, mod
    ):
        payload = _row(
            hooks=[_hook("observer", 10, onError="continue")], tables=[_table()]
        )

        def broken(event):
            raise _FunctionError(
                "RoutingTableError",
                "Routing table 'ocr-quality' at post_ocr could not be evaluated "
                "(UnaryTestSyntaxError)",
                trace=["  secret line"],
            )

        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {ROUTING_ARN: broken, "arn:observer": _echo({})},
        )

        with pytest.raises(mod.HookFatalError) as raised:
            _dispatch(mod)

        message = str(raised.value)
        assert message == (
            "Routing table ocr-quality at postOcr could not be evaluated, and a "
            "routing table fails closed: RoutingTableError: Routing table "
            "'ocr-quality' at post_ocr could not be evaluated (UnaryTestSyntaxError)"
        )
        # The stack trace is not copied into the execution history.
        assert "secret line" not in message
        # Not tried again: the answer is not transient.
        assert client.names().count(ROUTING_ARN) == 1

    def test_a_transient_answer_is_tried_again(self, monkeypatch, mod):
        payload = _row(tables=[_table()])
        answers = [_FunctionError("TransientError", "throttled"), None]

        def flaky(event):
            answer = answers.pop(0)
            if answer is not None:
                raise answer
            return _continue(event)

        client, _ = _wire(monkeypatch, mod, payload, {ROUTING_ARN: flaky})

        out = _dispatch(mod)

        assert client.names() == [ROUTING_ARN, ROUTING_ARN]
        assert out["results"][0]["result"]["decision"] == "continue"

    def test_an_invoke_that_does_not_complete_is_tried_again_then_fails_closed(
        self, monkeypatch, mod
    ):
        payload = _row(tables=[_table()])

        def throttled(event):
            raise ConnectionError("read timed out")

        client, _ = _wire(monkeypatch, mod, payload, {ROUTING_ARN: throttled})

        with pytest.raises(mod.HookFatalError, match="ConnectionError: read timed out"):
            _dispatch(mod)

        assert client.names() == [ROUTING_ARN] * mod._TABLE_ATTEMPTS

    def test_an_answer_with_no_decision_fails_closed(self, monkeypatch, mod):
        payload = _row(tables=[_table()])
        _wire(monkeypatch, mod, payload, {ROUTING_ARN: _echo({"hello": 1})})

        with pytest.raises(mod.HookFatalError, match="no decision"):
            _dispatch(mod)

    def test_with_no_routing_function_a_table_fails_closed(self, monkeypatch, mod):
        monkeypatch.setattr(mod, "_ROUTING_FUNCTION_ARN", "")
        _wire(monkeypatch, mod, _row(tables=[_table()]), {})

        with pytest.raises(mod.HookFatalError, match="ROUTING_FUNCTION_ARN is not set"):
            _dispatch(mod)

    def test_the_policy_check_counts_a_table_as_a_gate(self, monkeypatch, mod):
        """After a dispatch that did not complete, a point with a table fails."""
        _wire(monkeypatch, mod, _row(tables=[_table()]), {})

        out = _dispatch(mod, policyCheck=True)

        assert out["failClosed"] is True
        assert out["failClosedHooks"] == ["routing-table:ocr-quality"]

    def test_the_policy_check_of_a_point_with_no_table_stays_open(
        self, monkeypatch, mod
    ):
        _wire(monkeypatch, mod, _row(tables=[_table(stage="post_classification")]), {})

        assert _dispatch(mod, policyCheck=True)["failClosed"] is False

    def test_the_unreachable_hook_audit_leaves_tables_out(self, mod):
        """A save refuses a table at a stage its mode does not reach."""
        report = mod._unreachable_hook_report(
            _row(tables=[_table()]), {"use_bda": True}
        )

        assert report == []


# ---------------------------------------------------------------------------
# #2558: an OCR scorer hook, then a table that moves a poor scan to another
# profile from classification. The real Review Routing handler answers.
# ---------------------------------------------------------------------------


class TestAPoorScanAfterOcr:
    @pytest.fixture
    def routing(self, review_env, monkeypatch):
        from unittest.mock import MagicMock

        from idp_common.config.models import IDPConfig
        from tests.unit.lambdas._goldens import load_handler

        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )
        handler = load_handler(
            "routing_handler_at_hooks", "processresults_function/routing_handler.py"
        )
        documents = MagicMock()
        config = IDPConfig.model_validate(
            {
                "routing": {
                    "tables": [
                        {"id": "review-routing"},
                        {
                            "id": "ocr-quality",
                            "label": "Poor scans",
                            "stage": "post_ocr",
                            "order": 20,
                            "rules": [
                                {
                                    "id": "poor-scan",
                                    "conditions": [
                                        {
                                            "input": "hook_result",
                                            "path": "ocr-scorer.ocr_quality",
                                            "test": '"LOW"',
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
                }
            }
        )
        monkeypatch.setattr(handler, "get_config", lambda **kwargs: config)
        monkeypatch.setattr(handler, "create_document_service", lambda: documents)
        monkeypatch.setattr(handler, "_REVIEW_STORE", review_env.store)
        monkeypatch.setattr(
            handler,
            "rerun_check",
            lambda document, manager: lambda start_at, profile, _: "",
        )
        return handler, documents

    def test_the_document_runs_again_from_classification_under_the_other_profile(
        self, monkeypatch, mod, routing
    ):
        from tests.unit.lambdas._review_env import LAMBDA_CONTEXT, document

        handler, documents = routing
        payload = _row(
            hooks=[_hook("ocr-scorer", 10), _hook("later-hook", 30)],
            tables=[_table(order=20)],
        )
        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {
                "arn:ocr-scorer": _echo({"ocr_quality": "LOW"}),
                ROUTING_ARN: lambda event: json.loads(
                    json.dumps(handler.handler(event, LAMBDA_CONTEXT), default=str)
                ),
                "arn:later-hook": _echo({}),
            },
        )
        inbound = document().to_dict()

        out = mod.lambda_handler(
            {
                "hookPoint": "postOcr",
                "executionArn": "arn:aws:states:us-east-1:111122223333:execution:sm:r1",
                "executionInput": {"runPlan": {"kind": "reprocess"}},
                "document": inbound,
                "hookResults": {"preprocessing": {"Payload": {"results": []}}},
            },
            None,
        )

        # The scorer ran first, the table second, and nothing after it.
        assert client.names() == ["arn:ocr-scorer", ROUTING_ARN]
        routing_block = out["routing"]
        assert routing_block["decision"] == "rerun"
        assert routing_block["rerun"]["start_at"] == "classification"
        assert routing_block["rerun"]["profile"] == "careful"
        assert routing_block["rerun"]["run_kind"] == "routing_rerun"
        # The record of the decision, with the value it read, is on the row.
        ((_, attributes), _) = documents.update_review_attributes.call_args
        record = attributes["RoutingRerun"]["routed_by"]
        assert (record["stage"], record["rule_id"]) == ("post_ocr", "poor-scan")
        assert record["inputs"] == {'hook_result("ocr-scorer.ocr_quality")': '"LOW"'}

    def test_a_good_scan_goes_on_to_the_later_hook(self, monkeypatch, mod, routing):
        from tests.unit.lambdas._review_env import LAMBDA_CONTEXT, document

        handler, _ = routing
        payload = _row(
            hooks=[_hook("ocr-scorer", 10), _hook("later-hook", 30)],
            tables=[_table(order=20)],
        )
        client, _ = _wire(
            monkeypatch,
            mod,
            payload,
            {
                "arn:ocr-scorer": _echo({"ocr_quality": "HIGH"}),
                ROUTING_ARN: lambda event: handler.handler(event, LAMBDA_CONTEXT),
                "arn:later-hook": _echo({}),
            },
        )

        out = _dispatch(mod, document=document().to_dict())

        assert client.names() == ["arn:ocr-scorer", ROUTING_ARN, "arn:later-hook"]
        assert "routing" not in out


_WORKING = "work-bucket"


def _overridden(event):
    """The Review Routing function's answer to an override outcome: continue, with
    the document saved again (it carries the overrides) and their keys."""
    return {
        "decision": "continue",
        "reason": "rule",
        "rule_id": "long",
        "table_id": "escalate",
        "stage": "post_classification",
        "override_keys": ["extraction.model"],
        "document": {
            "document_id": "scan.pdf",
            "s3_uri": f"s3://{_WORKING}/compressed_documents/scan.pdf/2_routing_state.json",
            "num_pages": 3,
            "status": "CLASSIFYING",
            "sections": ["1"],
            "config_version": "fast",
            "config_revision": 2,
            "compressed": True,
        },
    }


class TestAnOverride:
    """A table whose override outcome changed later steps hands back the document
    that carries them, and the point goes on with it."""

    @pytest.fixture(autouse=True)
    def working_bucket(self, monkeypatch, mod):
        monkeypatch.setattr(mod, "_WORKING_BUCKET", _WORKING)

    def _payload(self):
        return _row(
            hooks=[_hook("later", 30)],
            tables=[_table("escalate", stage="post_classification", order=20)],
            section="classification",
        )

    def test_the_later_entries_and_the_next_step_get_its_document(
        self, monkeypatch, mod
    ):
        client, _ = _wire(
            monkeypatch,
            mod,
            self._payload(),
            {ROUTING_ARN: _overridden, "arn:later": _echo({})},
        )

        out = _dispatch(mod, point="postClassification")

        assert client.names() == [ROUTING_ARN, "arn:later"]
        expected = _overridden({})["document"]
        assert client.calls[1][1]["document"] == expected
        assert out["document"] == expected
        assert out["documentUpdatedBy"] == ["routing-table:escalate"]
        assert "routing" not in out
        (entry, _later) = out["results"]
        assert entry["documentUpdated"] is True
        assert entry["result"] == {
            "decision": "continue",
            "reason": "rule",
            "rule_id": "long",
            "override_keys": ["extraction.model"],
        }

    def test_the_runs_fields_are_held_on_it(self, monkeypatch, mod):
        """The state machine's control fields and the profile pin are the run's."""
        _wire(
            monkeypatch,
            mod,
            self._payload(),
            {ROUTING_ARN: _overridden, "arn:later": _echo({})},
        )
        inbound = {**_DOC, "config_revision": 2, "use_bda": False}

        out = _dispatch(mod, point="postClassification", document=inbound)

        assert out["document"]["use_bda"] is False
        assert out["document"]["config_version"] == "fast"

    @pytest.mark.parametrize(
        "change, why",
        [
            ({"document_id": "other.pdf"}, "document identity changed"),
            ({"s3_uri": f"s3://{_WORKING}/scan.pdf/sections/1/result.json"}, "outside"),
            (
                {"s3_uri": "s3://elsewhere/compressed_documents/x"},
                "not the working bucket",
            ),
        ],
    )
    def test_a_document_it_cannot_take_fails_closed(
        self, monkeypatch, mod, change, why
    ):
        def answer(event):
            body = _overridden(event)
            body["document"] = {**body["document"], **change}
            return body

        client, _ = _wire(
            monkeypatch,
            mod,
            self._payload(),
            {ROUTING_ARN: answer, "arn:later": _echo({})},
        )

        with pytest.raises(mod.HookFatalError, match=f"refused: .*{why}"):
            _dispatch(mod, point="postClassification")
        assert client.names() == [ROUTING_ARN]

    def test_a_continue_without_a_document_leaves_it_as_it_was(self, monkeypatch, mod):
        _wire(
            monkeypatch,
            mod,
            self._payload(),
            {ROUTING_ARN: _continue, "arn:later": _echo({})},
        )

        out = _dispatch(mod, point="postClassification")

        assert out["document"] == _DOC
        assert out["documentUpdatedBy"] == []
        assert "override_keys" not in out["results"][0]["result"]

    def test_a_second_table_reads_the_first_ones_document(self, monkeypatch, mod):
        """The merge is the Review Routing function's: it reads the document it is
        given, so the second override merges over the first."""
        payload = _row(
            tables=[
                _table("first", stage="post_classification", order=10),
                _table("second", stage="post_classification", order=20),
            ],
            section="classification",
        )
        client, _ = _wire(monkeypatch, mod, payload, {ROUTING_ARN: _overridden})

        _dispatch(mod, point="postClassification")

        (first, second) = [event for _, event in client.calls]
        assert first["document"] == _DOC
        assert second["document"] == _overridden({})["document"]


class TestAnOverrideEndToEnd:
    """The real dispatcher, Review Routing handler and step handlers, with the
    configuration table stubbed: the acceptance cases of the override action."""

    SMALL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    LARGE = "us.anthropic.claude-sonnet-4-6"

    def _profile(self, stage, overrides):
        from idp_common.config.models import IDPConfig

        return IDPConfig.model_validate(
            {
                "extraction": {"model": self.SMALL},
                "summarization": {"model": self.SMALL},
                "routing": {
                    "tables": [
                        {"id": "review-routing", "rules": []},
                        {
                            "id": "escalate",
                            "stage": stage,
                            "rules": [
                                {
                                    "id": "long",
                                    "conditions": [
                                        {"input": "page_count", "test": "> 2"}
                                    ],
                                    "actions": [
                                        {"type": "override", "overrides": overrides}
                                    ],
                                }
                            ],
                        },
                    ]
                },
            }
        )

    @pytest.fixture
    def stack(self, review_env, monkeypatch):
        """The routing handler and a configuration loader that reads ``profile``."""
        from unittest.mock import MagicMock

        from tests.unit.lambdas._goldens import load_handler

        holder = {}

        class _Manager:
            def __init__(self, *args, **kwargs):
                pass

            def get_merged_configuration(self, version=None, revision=None):
                return holder["profile"]

        monkeypatch.setattr("idp_common.config.ConfigurationManager", _Manager)
        monkeypatch.setattr(
            "idp_common.config.configuration_manager.ConfigurationManager",
            lambda *a, **k: MagicMock(),
        )
        monkeypatch.setenv("WORKING_BUCKET", "")
        handler = load_handler(
            "routing_handler_override", "processresults_function/routing_handler.py"
        )
        history = MagicMock()
        monkeypatch.setattr(handler, "create_document_service", lambda: MagicMock())
        monkeypatch.setattr(handler, "_REVIEW_STORE", review_env.store)
        monkeypatch.setattr(handler, "_HISTORY_STORE", history)
        return handler, holder, history

    def _dispatch_to(self, monkeypatch, mod, handler, point, section, inbound):
        from tests.unit.lambdas._review_env import LAMBDA_CONTEXT

        payload = _row(
            tables=[_table("escalate", stage=_STAGE_OF[point])], section=section
        )
        _wire(
            monkeypatch,
            mod,
            payload,
            {
                ROUTING_ARN: lambda event: json.loads(
                    json.dumps(handler.handler(event, LAMBDA_CONTEXT), default=str)
                )
            },
        )
        return mod.lambda_handler(
            {
                "hookPoint": point,
                "executionArn": "arn:aws:states:us-east-1:111122223333:execution:sm:r1",
                "executionInput": {"runPlan": {"kind": "reprocess"}},
                "document": inbound,
                "hookResults": {},
            },
            None,
        )

    def _document(self, **fields):
        from idp_common.models import Document, Section, Status

        document = Document(
            id="doc.pdf",
            input_bucket="in",
            input_key="doc.pdf",
            output_bucket="out",
            status=Status.CLASSIFYING,
            num_pages=3,
            pages={},
            sections=[
                Section(section_id="1", classification="Invoice", page_ids=["1"])
            ],
            config_version="lending",
            config_revision=4,
        )
        for name, value in fields.items():
            setattr(document, name, value)
        return document

    def test_after_classification_extraction_runs_on_the_overridden_model(
        self, monkeypatch, mod, stack
    ):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from tests.unit._handler_loading import load_with_xray_stubbed

        handler, holder, history = stack
        holder["profile"] = self._profile(
            "post_classification", {"extraction.model": self.LARGE}
        )
        out = self._dispatch_to(
            monkeypatch,
            mod,
            handler,
            "postClassification",
            "classification",
            self._document().to_dict(),
        )
        assert out["results"][0]["result"]["override_keys"] == ["extraction.model"]
        ((entry,), _) = history.record.call_args
        assert entry.event == "overridden_by_routing"

        # ApplyPostClassificationHookDocument hands this document to the section map.
        extraction = load_with_xray_stubbed(
            "extraction_index_in_run_override",
            os.path.join(LAMBDA_DIR, "..", "extraction_function", "index.py"),
        )
        built = []

        class _Stop(Exception):
            pass

        def service(**kwargs):
            built.append(kwargs["config"])
            stub = MagicMock()
            stub.process_document_section.side_effect = _Stop()
            return stub

        monkeypatch.setattr(
            extraction, "extraction", SimpleNamespace(ExtractionService=service)
        )
        monkeypatch.setattr(
            extraction, "create_document_service", lambda *a, **k: MagicMock()
        )
        context = SimpleNamespace(
            function_name="step",
            memory_limit_in_mb=1024,
            invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:step",
            aws_request_id="req-1",
            get_remaining_time_in_millis=lambda: 300_000,
        )
        with pytest.raises(_Stop):
            extraction.handler(
                {"document": out["document"], "section_id": "1"}, context
            )

        (config,) = built
        assert config.extraction.model == self.LARGE

    def test_summarization_turned_off_after_policy_rule_validation_is_skipped(
        self, monkeypatch, mod, stack
    ):
        from tests.unit.lambdas._review_env import LAMBDA_CONTEXT

        handler, holder, _ = stack
        holder["profile"] = self._profile(
            "post_rule_validation", {"summarization.enabled": False}
        )
        out = self._dispatch_to(
            monkeypatch,
            mod,
            handler,
            "postRuleValidation",
            "rule_validation",
            self._document().to_dict(),
        )

        # ApplyPostRuleValidationHookDocument hands it to RoutingStep, whose answer
        # CheckSummarizationSkipped reads.
        answer = handler.handler(
            {
                "execution_arn": "arn:aws:states:us-east-1:111122223333:execution:sm:r1",
                "document": out["document"],
                "execution_input": {
                    "runPlan": {"kind": "reprocess", "mode": "pipeline"}
                },
            },
            LAMBDA_CONTEXT,
        )

        assert answer["decision"] == "continue"
        assert answer["skip_summarization"] is True


_STAGE_OF = {
    "postOcr": "post_ocr",
    "postClassification": "post_classification",
    "postRuleValidation": "post_rule_validation",
}
