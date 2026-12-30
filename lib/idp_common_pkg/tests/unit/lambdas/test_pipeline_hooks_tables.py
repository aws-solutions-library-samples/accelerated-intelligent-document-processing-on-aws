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
    monkeypatch.setattr(module, "_s3", _StoredDocuments())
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


# What a compressed reference carries of the document's identity, which the
# dispatcher holds a returned document to.
_IDENTITY = {
    "input_bucket": None,
    "input_key": "scan.pdf",
    "output_bucket": None,
    "workflow_execution_arn": None,
    "test_set_id": None,
    "submission_source": None,
}
_DOC = {
    "document_id": "scan.pdf",
    **_IDENTITY,
    "config_version": "fast",
    "compressed": True,
}


class _StoredDocuments:
    """The bodies compressed references point at: ``scan.pdf``'s at any key."""

    def get_object(self, Bucket, Key):
        body = {"id": "scan.pdf", "input_key": "scan.pdf"}
        return {"Body": io.BytesIO(json.dumps(body).encode("utf-8"))}


def _dispatch(mod, point="postOcr", **event):
    return mod.lambda_handler(
        {
            "hookPoint": point,
            "executionArn": "arn:exec",
            "executionInput": {
                "runPlan": {"kind": "reprocess", "startAt": "beginning"}
            },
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
            "execution_input": {
                "runPlan": {"kind": "reprocess", "startAt": "beginning"}
            },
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

    def test_a_continue_goes_on_with_the_document_the_table_returned(
        self, monkeypatch, mod
    ):
        """S2-F6: the routing call's usage is on the document it returns, so the
        hook after the table and the next step get that document."""
        monkeypatch.setattr(mod, "_WORKING_BUCKET", "work")
        inbound = {**_DOC, "use_bda": False}
        metered = {
            "document_id": "scan.pdf",
            "s3_uri": "s3://work/compressed_documents/scan.pdf/1_routing_state.json",
            "compressed": True,
            "num_pages": 1,
            "status": "OCR",
            "sections": [],
            "config_version": "fast",
        }
        answer = {"decision": "continue", "reason": "default_outcome", "rule_id": ""}
        client, _ = _wire(
            monkeypatch,
            mod,
            _row(hooks=[_hook("after", 30)], tables=[_table(order=20)]),
            {
                ROUTING_ARN: _echo({**answer, "document": metered}),
                "arn:after": _echo({}),
            },
        )

        out = _dispatch(mod, document=inbound)

        assert out["document"]["s3_uri"] == metered["s3_uri"]
        # The run's fields that are not Document fields are kept.
        assert out["document"]["use_bda"] is False
        ((_, after),) = [(n, e) for n, e in client.calls if n == "arn:after"]
        assert after["document"]["s3_uri"] == metered["s3_uri"]
        # The table's entry records the decision, not the document.
        assert out["results"][0]["result"] == {
            "decision": "continue",
            "reason": "default_outcome",
            "rule_id": "",
        }

    def test_the_tables_document_keeps_the_overrides_it_carries(self, monkeypatch, mod):
        """C6: a Lambda hook's document has the run's overrides held to the inbound
        ones; a routing table's answer is the entry that may change them, so the
        document it returns is taken with its own."""
        monkeypatch.setattr(mod, "_WORKING_BUCKET", "work")
        inbound = {**_DOC, "config_overrides": {"extraction.model": "small"}}
        returned = {
            "document_id": "scan.pdf",
            "s3_uri": "s3://work/compressed_documents/scan.pdf/1_routing_state.json",
            "compressed": True,
            "num_pages": 1,
            "status": "OCR",
            "sections": [],
            "config_version": "fast",
            "config_overrides": {"extraction.model": "larger"},
        }
        answer = {"decision": "continue", "reason": "rule", "rule_id": "r"}
        _wire(
            monkeypatch,
            mod,
            _row(tables=[_table()]),
            {ROUTING_ARN: _echo({**answer, "document": returned})},
        )

        out = _dispatch(mod, document=inbound)

        assert out["document"]["config_overrides"] == {"extraction.model": "larger"}

    def test_a_hooks_document_after_a_table_still_has_them_held(self, monkeypatch, mod):
        monkeypatch.setattr(mod, "_WORKING_BUCKET", "work")
        inbound = {**_DOC, "config_overrides": {"extraction.model": "small"}}
        changed = {
            **inbound,
            "s3_uri": "s3://work/compressed_documents/scan.pdf/2_hook_state.json",
            "num_pages": 1,
            "status": "OCR",
            "sections": [],
            "config_overrides": {"extraction.model": "any"},
        }
        _wire(
            monkeypatch,
            mod,
            _row(hooks=[_hook("after", 30)], tables=[_table(order=20)]),
            {
                ROUTING_ARN: _continue,
                "arn:after": _echo({"updatedDocument": changed}),
            },
        )

        out = _dispatch(mod, document=inbound)

        assert out["document"]["s3_uri"] == changed["s3_uri"]
        assert out["document"]["config_overrides"] == {"extraction.model": "small"}

    def test_a_returned_document_that_is_another_one_is_not_taken(
        self, monkeypatch, mod
    ):
        monkeypatch.setattr(mod, "_WORKING_BUCKET", "work")
        other = {
            "document_id": "other.pdf",
            "s3_uri": "s3://work/compressed_documents/other.pdf/1_routing_state.json",
            "compressed": True,
        }
        _wire(
            monkeypatch,
            mod,
            _row(tables=[_table()]),
            {ROUTING_ARN: _echo({"decision": "continue", "document": other})},
        )

        out = _dispatch(mod)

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


class _Rows:
    """The configuration table: one item per key, read with get_item."""

    def __init__(self, items):
        self.items = items
        self.keys = []

    def get_item(self, Key, **kwargs):
        self.keys.append(Key["Configuration"])
        item = self.items.get(Key["Configuration"])
        return {"Item": {"Configuration": Key["Configuration"], **item}} if item else {}


class _Bodies:
    """The Configuration bucket's revision bodies, as gzip-compressed JSON."""

    def __init__(self, bodies):
        self.bodies = bodies
        self.keys = []

    def get_object(self, Bucket, Key):
        import gzip

        from botocore.exceptions import ClientError

        self.keys.append((Bucket, Key))
        if Key not in self.bodies:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = gzip.compress(json.dumps(self.bodies[Key]).encode("utf-8"))
        return {"Body": io.BytesIO(body)}


class TestTheRevisionTheRunUses:
    """The tables at a point are the ones the Review Routing function evaluates
    for the run: those of the revision the document is pinned to, resolved against
    `default`. The Lambda hooks stay the head's."""

    BUCKET = "config-bucket"

    def _wire(self, monkeypatch, mod, items, bodies=None, handlers=None):
        rows = _Rows(items)
        s3 = _Bodies(bodies or {})
        monkeypatch.setattr(mod._dynamodb, "Table", lambda name: rows)
        monkeypatch.setattr(mod, "_s3", s3)
        monkeypatch.setattr(mod, "_CONFIG_BUCKET", self.BUCKET)
        client = _Lambda({ROUTING_ARN: _continue, **(handlers or {})})
        monkeypatch.setattr(mod, "_lambda", client)
        return client, rows, s3

    @staticmethod
    def _doc(revision):
        return {**_DOC, "config_revision": revision}

    @staticmethod
    def _asked(client):
        return [
            event["table_id"] for name, event in client.calls if name == ROUTING_ARN
        ]

    def test_a_table_only_the_pinned_revision_has_runs(self, monkeypatch, mod):
        """r3 has the table; the head (r5) has since removed it."""
        head = {**_row(), "PublishedRevision": 5}
        client, _, s3 = self._wire(
            monkeypatch,
            mod,
            {"Config#fast": head},
            {"config_revisions/fast/000003.json.gz": _row(tables=[_table("old")])},
        )

        out = _dispatch(mod, document=self._doc(3))

        assert self._asked(client) == ["old"]
        assert out["results"][0]["routingTable"] == "old"
        assert s3.keys == [(self.BUCKET, "config_revisions/fast/000003.json.gz")]

    def test_a_table_the_head_added_since_does_not_run(self, monkeypatch, mod):
        head = {**_row(tables=[_table("new")]), "PublishedRevision": 5}
        client, _, _ = self._wire(
            monkeypatch,
            mod,
            {"Config#fast": head},
            {
                "config_revisions/fast/000003.json.gz": _row(
                    tables=[_table("new", enabled=False)]
                )
            },
        )

        out = _dispatch(mod, document=self._doc(3))

        assert self._asked(client) == []
        assert out["invoked"] == 0

    @pytest.mark.parametrize("revision", [None, 5, "5"])
    def test_the_published_revision_and_no_pin_read_the_head(
        self, monkeypatch, mod, revision
    ):
        head = {**_row(tables=[_table("current")]), "PublishedRevision": 5}
        client, rows, s3 = self._wire(monkeypatch, mod, {"Config#fast": head})
        document = {**_DOC}
        if revision is not None:
            document["config_revision"] = revision

        _dispatch(mod, document=document)

        assert self._asked(client) == ["current"]
        assert s3.keys == []
        assert rows.keys == ["Config#fast"]

    def test_the_lambda_hooks_stay_the_heads(self, monkeypatch, mod):
        """The feature platform registers hooks on the head without a revision."""
        head = {**_row(hooks=[_hook("installed", 10)]), "PublishedRevision": 5}
        body = _row(hooks=[_hook("uninstalled", 10)], tables=[_table(order=20)])
        client, _, _ = self._wire(
            monkeypatch,
            mod,
            {"Config#fast": head},
            {"config_revisions/fast/000003.json.gz": body},
            {"arn:installed": _echo({}), "arn:uninstalled": _echo({})},
        )

        _dispatch(mod, document=self._doc(3))

        assert client.names() == ["arn:installed", ROUTING_ARN]

    def test_a_revision_whose_body_is_gone_is_unreadable(self, monkeypatch, mod):
        head = {**_row(), "PublishedRevision": 5}
        self._wire(monkeypatch, mod, {"Config#fast": head})

        with pytest.raises(
            mod.HookConfigUnreadable, match="r3 of 'fast' is not available"
        ):
            _dispatch(mod, document=self._doc(3))

    def test_the_policy_check_counts_the_pinned_revisions_table(self, monkeypatch, mod):
        head = {**_row(), "PublishedRevision": 5}
        self._wire(
            monkeypatch,
            mod,
            {"Config#fast": head},
            {"config_revisions/fast/000003.json.gz": _row(tables=[_table("old")])},
        )

        out = _dispatch(mod, document=self._doc(3), policyCheck=True)

        assert out["failClosedHooks"] == ["routing-table:old"]

    @pytest.mark.parametrize(
        "own",
        [{}, {"routing": {"max_consecutive_placements": 2}}],
        ids=["none", "no-tables"],
    )
    def test_a_profile_without_tables_takes_defaults(self, monkeypatch, mod, own):
        """As `_resolve_against_default` merges the routing section."""
        client, rows, _ = self._wire(
            monkeypatch,
            mod,
            {
                "Config#fast": {"ocr": {"postHook": []}, **own},
                "Config#default": _row(tables=[_table("shared")]),
            },
        )

        _dispatch(mod)

        assert self._asked(client) == ["shared"]
        assert rows.keys == ["Config#fast", "Config#default"]

    def test_a_profile_with_tables_does_not_read_defaults(self, monkeypatch, mod):
        client, rows, _ = self._wire(
            monkeypatch,
            mod,
            {
                "Config#fast": _row(),
                "Config#default": _row(tables=[_table("shared")]),
            },
        )

        _dispatch(mod)

        assert self._asked(client) == []
        assert rows.keys == ["Config#fast"]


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

    def test_a_refused_outcome_is_not_reported_as_one_that_could_not_be_evaluated(
        self, monkeypatch, mod
    ):
        """S2-F3: the table was evaluated; its run_from was refused."""
        inner = (
            "Routing table 'ocr-quality' at post_ocr runs the document again from "
            "classification under the profile 'careful', and it cannot: Revision "
            "r2 of 'careful' has a preprocessing hook"
        )

        def refused(event):
            raise _FunctionError("RoutingOutcomeRefused", inner)

        client, _ = _wire(
            monkeypatch, mod, _row(tables=[_table()]), {ROUTING_ARN: refused}
        )

        with pytest.raises(mod.HookFatalError) as raised:
            _dispatch(mod)

        assert str(raised.value) == (
            "Routing table ocr-quality at postOcr answered with an outcome the "
            "document cannot follow, and a routing table fails closed: "
            f"RoutingOutcomeRefused: {inner}"
        )
        assert client.names() == [ROUTING_ARN]

    def _tracking(self, monkeypatch, mod, rows):
        """The tracking table, beside the configuration row ``_wire`` serves."""
        writes = []

        class _Tracking:
            def update_item(self, **kwargs):
                writes.append(kwargs)

        monkeypatch.setattr(mod, "_TRACKING_TABLE", "Tracking")
        monkeypatch.setattr(
            mod._dynamodb,
            "Table",
            lambda name: _Tracking() if name == "Tracking" else rows,
        )
        return writes

    def test_a_failure_the_dispatcher_finds_goes_onto_the_row(self, monkeypatch, mod):
        """S2-F2: an engine that stayed unreachable leaves no reason anywhere but
        the execution, so the dispatcher puts it on the document's row."""
        _, rows = _wire(
            monkeypatch,
            mod,
            _row(tables=[_table()]),
            {ROUTING_ARN: lambda event: (_ for _ in ()).throw(ConnectionError("x"))},
        )
        writes = self._tracking(monkeypatch, mod, rows)

        with pytest.raises(mod.HookFatalError) as raised:
            _dispatch(mod)

        (write,) = writes
        assert write["Key"] == {"PK": "doc#scan.pdf", "SK": "none"}
        assert write["ConditionExpression"] == "attribute_exists(PK)"
        (issue,) = write["ExpressionAttributeValues"][":issue"]
        assert issue == {
            "stage": "routing",
            "severity": "error",
            "code": "routing_table_failed",
            "message": str(raised.value),
            "details": json.dumps({"stage": "post_ocr", "table_id": "ocr-quality"}),
        }

    def test_the_issue_reads_back_as_the_libraries_and_adds_to_the_count(
        self, monkeypatch, mod
    ):
        """The write against a real table, read through idp_common's reader."""
        import boto3
        from moto import mock_aws

        from idp_common.dynamodb.client import DynamoDBClient
        from idp_common.dynamodb.service import DocumentDynamoDBService
        from idp_common.models import (
            Document,
            ProcessingIssue,
            Status,
            serialize_issue_list,
        )

        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        with mock_aws():
            boto3.client("dynamodb", region_name="us-east-1").create_table(
                TableName="Tracking",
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
            documents = DocumentDynamoDBService(
                dynamodb_client=DynamoDBClient(
                    table_name="Tracking", region="us-east-1"
                )
            )
            earlier = ProcessingIssue(
                stage="ingest", severity="warning", code="x", message="m"
            )
            documents.update_document(
                Document(id="scan.pdf", input_key="scan.pdf", status=Status.OCR)
            )
            # An issue an earlier step left, and its count.
            documents.update_review_attributes(
                "scan.pdf",
                {
                    "ProcessingIssues": serialize_issue_list([earlier]),
                    "ProcessingIssueCount": 1,
                },
            )
            tracking = boto3.resource("dynamodb", region_name="us-east-1").Table(
                "Tracking"
            )
            monkeypatch.setattr(mod, "_TRACKING_TABLE", "Tracking")
            monkeypatch.setattr(mod._dynamodb, "Table", lambda name: tracking)
            entry = mod._tables_from_payload(_row(tables=[_table()]), "postOcr")[0]

            mod._record_table_failure(_DOC, entry, mod.HookFatalError("stopped"))

            row = documents.get_document("scan.pdf")
            raw = tracking.get_item(Key={"PK": "doc#scan.pdf", "SK": "none"})["Item"]
        assert [(i.code, i.message) for i in row.processing_issues] == [
            ("x", "m"),
            ("routing_table_failed", "stopped"),
        ]
        assert row.processing_issues[1].details == {
            "stage": "post_ocr",
            "table_id": "ocr-quality",
        }
        assert raw["HasProcessingIssues"] == "true"
        assert raw["ProcessingIssueCount"] == 2

    @pytest.mark.parametrize(
        "error_type", ["RoutingTableError", "RoutingOutcomeRefused"]
    )
    def test_one_the_routing_function_recorded_is_not_recorded_twice(
        self, monkeypatch, mod, error_type
    ):
        def failed(event):
            raise _FunctionError(error_type, "Routing table 'ocr-quality' ...")

        _, rows = _wire(
            monkeypatch, mod, _row(tables=[_table()]), {ROUTING_ARN: failed}
        )
        writes = self._tracking(monkeypatch, mod, rows)

        with pytest.raises(mod.HookFatalError):
            _dispatch(mod)

        assert writes == []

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

    @pytest.mark.parametrize(
        "code",
        [
            "AccessDeniedException",
            "KMSAccessDeniedException",
            "RequestTooLargeException",
        ],
    )
    def test_an_invoke_that_is_refused_is_not_tried_again(self, monkeypatch, mod, code):
        class _Refused(Exception):
            response = {"Error": {"Code": code}}

        def refused(event):
            raise _Refused("no")

        client, _ = _wire(
            monkeypatch, mod, _row(tables=[_table()]), {ROUTING_ARN: refused}
        )

        with pytest.raises(mod.HookFatalError):
            _dispatch(mod)

        assert client.names() == [ROUTING_ARN]

    def test_a_transient_failure_waits_on_the_post_extraction_schedule(
        self, monkeypatch, mod
    ):
        """C20: 10 s, then 2.5 times longer each time, as the state retries."""
        waits = []
        monkeypatch.setattr(mod.time, "sleep", waits.append)
        _wire(
            monkeypatch,
            mod,
            _row(tables=[_table()]),
            {ROUTING_ARN: lambda event: (_ for _ in ()).throw(ConnectionError("x"))},
        )

        with pytest.raises(mod.HookFatalError):
            _dispatch(mod)

        assert waits == [10.0 * 2.5**n for n in range(mod._TABLE_RETRIES)]

    def test_it_stops_waiting_when_the_dispatcher_is_out_of_time(
        self, monkeypatch, mod
    ):
        """The waits stay inside the dispatcher's own timeout, with a reserve."""
        clock = {"left": 100.0}
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            clock["left"] -= seconds

        class _Context:
            def get_remaining_time_in_millis(self):
                return int(clock["left"] * 1000)

        monkeypatch.setattr(mod.time, "sleep", sleep)
        client, _ = _wire(
            monkeypatch,
            mod,
            _row(tables=[_table()]),
            {ROUTING_ARN: lambda event: (_ for _ in ()).throw(ConnectionError("x"))},
        )

        with pytest.raises(mod.HookFatalError, match="no time is left"):
            mod.lambda_handler(
                {"hookPoint": "postOcr", "document": _DOC, "executionArn": "a"},
                _Context(),
            )

        # 100 s left: a 10 s wait leaves 90 and a 25 s one 65, over the 60 s
        # reserve; a 62.5 s one would leave 2.5, so the third attempt is the last.
        assert waits == [10.0, 25.0]
        assert client.names() == [ROUTING_ARN] * 3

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
                "executionInput": {
                    "runPlan": {"kind": "reprocess", "startAt": "beginning"}
                },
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
            **_IDENTITY,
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

    def test_a_lambda_hook_after_it_cannot_undo_the_override(self, monkeypatch, mod):
        """C6: the table's answer is the entry that may change the run's overrides;
        the Lambda hook after it has them held to the ones the table set."""
        answer = _overridden({})
        answer["document"] = {
            **answer["document"],
            "config_overrides": {"extraction.model": "larger"},
        }
        undone = {
            **answer["document"],
            "s3_uri": f"s3://{_WORKING}/compressed_documents/scan.pdf/3_hook_state.json",
            "config_overrides": {},
        }
        _wire(
            monkeypatch,
            mod,
            self._payload(),
            {
                ROUTING_ARN: _echo(answer),
                "arn:later": _echo({"updatedDocument": undone}),
            },
        )
        inbound = {**_DOC, "config_overrides": {"extraction.model": "small"}}

        out = _dispatch(mod, point="postClassification", document=inbound)

        assert out["document"]["s3_uri"] == undone["s3_uri"]
        assert out["document"]["config_overrides"] == {"extraction.model": "larger"}
        assert out["documentUpdatedBy"] == ["routing-table:escalate", "later"]

    def test_the_runs_fields_are_held_on_it(self, monkeypatch, mod):
        """The state machine's control fields and the profile pin are the run's."""
        _wire(
            monkeypatch,
            mod,
            # Revision 2 is the published one, so the head holds its tables.
            {**self._payload(), "PublishedRevision": 2},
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
    def stack(self, review_env, monkeypatch, mod):
        """The routing handler and a configuration loader that reads ``profile``.

        Documents travel compressed in the working bucket, here moto's, as they do
        in a run: the dispatcher takes a table's answer as a hook's document.
        """
        from unittest.mock import MagicMock

        monkeypatch.setattr(mod, "_WORKING_BUCKET", review_env.bucket)
        monkeypatch.setattr(mod, "_s3", review_env.s3)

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
        monkeypatch.setenv("WORKING_BUCKET", review_env.bucket)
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

        payload = {
            **_row(
                tables=[_table("escalate", stage=_STAGE_OF[point])], section=section
            ),
            # The document's revision is the published one, so the head holds its
            # tables (TestTheRevisionTheRunUses covers an earlier one).
            "PublishedRevision": inbound.get("config_revision"),
        }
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
