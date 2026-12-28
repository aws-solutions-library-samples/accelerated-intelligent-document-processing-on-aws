# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review results in hook events (issue #1980).

A run after a questionnaire review carries references to the document's results.
The dispatcher reads each result from the review table when it builds a hook's
event, inline as ``reviewResults`` or through the working bucket as
``reviewResultsUri`` when they are large. A document that names none gets the
event it always got, and a hook cannot change which results the run carries.
"""

import importlib
import io
import json
import os
import sys

import pytest

from idp_common.review_queues import keys

LAMBDA_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../patterns/unified/src/pipeline_hooks_function",
    )
)
_LOCAL_MODULES = ("index", "hook_errors", "hook_point_reachability", "review_results")
DOC_KEY = "claims/acme-0042.pdf"
CYCLE = "1762944128000a3f9c2e1"
REF = {"queue": "customer-changes", "cycle_id": CYCLE}
RESULT = {"queue": "customer-changes", "cycle_id": CYCLE, "answers": {"ok": True}}


@pytest.fixture(autouse=True)
def _path_setup():
    sys.path.insert(0, LAMBDA_DIR)
    yield
    sys.path.remove(LAMBDA_DIR)
    for name in _LOCAL_MODULES:
        sys.modules.pop(name, None)


def _reload(monkeypatch, hitl="HITLTable"):
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "ConfigTable")
    monkeypatch.setenv("HITL_TABLE_NAME", hitl)
    monkeypatch.setenv("WORKING_BUCKET", "working")
    for name in _LOCAL_MODULES:
        sys.modules.pop(name, None)
    return importlib.import_module("index")


class _HitlTable:
    def __init__(self, rows):
        self.rows = rows
        self.reads = []

    def get_item(self, Key, ConsistentRead=False):
        self.reads.append((Key, ConsistentRead))
        row = self.rows.get(Key["SK"])
        return {"Item": row} if row else {}


class _S3:
    def __init__(self):
        self.puts = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)

    def get_object(self, Bucket, Key):  # noqa: N803 - boto3's keyword names
        """The body the dispatcher reads to check a returned document's identity:
        this document's, which every wrapper in this file names."""
        body = json.dumps({"id": DOC_KEY, "input_key": DOC_KEY}).encode("utf-8")
        return {"Body": io.BytesIO(body)}


def _dispatch(mod, monkeypatch, document, *, rows=None, hook_result=None):
    hooks = [{"featureId": "f", "arn": "arn:f", "onError": "fail"}]
    table = _HitlTable(rows or {})
    s3 = _S3()
    monkeypatch.setattr(mod, "_read_hooks_from_config", lambda *a, **k: hooks)
    monkeypatch.setattr(mod, "_resolve_active_version", lambda *a, **k: "default")
    monkeypatch.setattr(
        mod._dynamodb, "Table", lambda name: table if name == "HITLTable" else object()
    )
    monkeypatch.setattr(mod, "_s3", s3)
    seen = []

    def _capture(h, payload):
        seen.append(json.loads(json.dumps(payload)))
        return {"featureId": "f", "arn": "arn:f", "ok": True, "result": hook_result}

    monkeypatch.setattr(mod, "_invoke_hook", _capture)
    out = mod.lambda_handler(
        {"hookPoint": "postprocessing", "document": document}, None
    )
    return seen, out, table, s3


def _row(result):
    return {"ResultJson": json.dumps(result)}


def _wrapper(refs=(REF,)):
    wrapper = {
        "compressed": True,
        "document_id": DOC_KEY,
        "s3_uri": f"s3://working/compressed_documents/{DOC_KEY}/x.json",
        "status": "COMPLETED",
        "num_pages": 1,
        "sections": ["1"],
    }
    if refs:
        wrapper["review_results"] = list(refs)
    return wrapper


@pytest.mark.unit
class TestTheEvent:
    def test_the_hook_receives_the_results_themselves(self, monkeypatch):
        mod = _reload(monkeypatch)
        seen, _, table, _ = _dispatch(
            mod, monkeypatch, _wrapper(), rows={f"RESULT#{CYCLE}": _row(RESULT)}
        )
        assert seen[0]["reviewResults"] == [RESULT]
        assert table.reads == [(keys.result_key(DOC_KEY, CYCLE), True)]

    def test_results_are_read_from_the_item_each_time(self, monkeypatch):
        mod = _reload(monkeypatch)
        rows = {f"RESULT#{CYCLE}": _row(RESULT)}
        _, _, first, _ = _dispatch(mod, monkeypatch, _wrapper(), rows=rows)
        _, _, again, _ = _dispatch(mod, monkeypatch, _wrapper(), rows=rows)
        assert len(first.reads) == len(again.reads) == 1

    def test_a_document_with_no_references_gets_the_event_it_always_got(
        self, monkeypatch
    ):
        mod = _reload(monkeypatch)
        seen, _, table, _ = _dispatch(mod, monkeypatch, _wrapper(refs=()))
        assert "reviewResults" not in seen[0]
        assert "reviewResultsUri" not in seen[0]
        assert table.reads == []

    def test_large_results_go_through_the_working_bucket(self, monkeypatch):
        mod = _reload(monkeypatch)
        big = {**RESULT, "answers": {"note": "x" * 40_000}}
        refs = [REF, {"queue": "q2", "cycle_id": "1762944128000a3f9c2e2"}]
        rows = {f"RESULT#{CYCLE}": _row(big), "RESULT#1762944128000a3f9c2e2": _row(big)}
        seen, _, _, s3 = _dispatch(mod, monkeypatch, _wrapper(refs), rows=rows)
        assert "reviewResults" not in seen[0]
        assert seen[0]["reviewResultsUri"].startswith("s3://working/review_results/")
        assert json.loads(s3.puts[0]["Body"]) == [big, big]

    def test_a_referenced_result_with_no_table_fails_a_fail_hook(self, monkeypatch):
        import review_results

        mod = _reload(monkeypatch, hitl="")
        monkeypatch.setattr(review_results.time, "sleep", lambda s: None)
        with pytest.raises(Exception) as exc:
            _dispatch(mod, monkeypatch, _wrapper())
        assert type(exc.value).__name__ == "HookFatalError"

    def test_the_key_layout_matches_the_review_queues_package(self):
        import review_results

        assert review_results.result_key(DOC_KEY, CYCLE) == keys.result_key(
            DOC_KEY, CYCLE
        )


@pytest.mark.unit
class TestAHookCannotChangeTheReferences:
    @pytest.mark.parametrize(
        "returned_refs",
        [[], [REF, {"queue": "forged", "cycle_id": "1762944128000a3f9c2e9"}], None],
    )
    def test_a_returned_document_keeps_the_runs_references(
        self, monkeypatch, returned_refs
    ):
        mod = _reload(monkeypatch)
        returned = _wrapper(refs=())
        returned["s3_uri"] = f"s3://working/compressed_documents/{DOC_KEY}/hook.json"
        if returned_refs is not None:
            returned["review_results"] = returned_refs
        _, out, _, _ = _dispatch(
            mod,
            monkeypatch,
            _wrapper(),
            rows={f"RESULT#{CYCLE}": _row(RESULT)},
            hook_result={"updatedDocument": returned},
        )
        assert out["document"]["s3_uri"].endswith("hook.json")  # the update landed
        assert out["document"]["review_results"] == [REF]

    def test_a_hook_cannot_add_references_to_a_document_with_none(self, monkeypatch):
        mod = _reload(monkeypatch)
        returned = _wrapper(refs=[REF])
        returned["s3_uri"] = f"s3://working/compressed_documents/{DOC_KEY}/hook.json"
        _, out, _, _ = _dispatch(
            mod,
            monkeypatch,
            _wrapper(refs=()),
            hook_result={"updatedDocument": returned},
        )
        assert "review_results" not in out["document"]


@pytest.mark.unit
class TestTheBodyAHookReturnsInline:
    def test_the_spilled_body_carries_the_runs_references(self, monkeypatch):
        mod = _reload(monkeypatch)
        inline = {"id": DOC_KEY, "input_key": DOC_KEY, "status": "COMPLETED"}
        _, out, _, s3 = _dispatch(
            mod,
            monkeypatch,
            _wrapper(),
            rows={f"RESULT#{CYCLE}": _row(RESULT)},
            hook_result={"updatedDocument": inline},
        )
        body = json.loads(s3.puts[-1]["Body"])
        assert body["review_results"] == [REF]
        assert out["document"]["review_results"] == [REF]


class _FailingTable:
    def get_item(self, **kwargs):
        raise RuntimeError("ProvisionedThroughputExceededException")


@pytest.mark.unit
class TestAResultThatCannotBeRead:
    def _dispatch(self, mod, monkeypatch, on_error):
        import review_results

        monkeypatch.setattr(review_results.time, "sleep", lambda s: None)
        hooks = [{"featureId": "f", "arn": "arn:f", "onError": on_error}]
        monkeypatch.setattr(mod, "_read_hooks_from_config", lambda *a, **k: hooks)
        monkeypatch.setattr(mod, "_resolve_active_version", lambda *a, **k: "default")
        monkeypatch.setattr(
            mod._dynamodb,
            "Table",
            lambda name: _FailingTable() if name == "HITLTable" else object(),
        )
        invoked = []
        monkeypatch.setattr(
            mod, "_invoke_hook", lambda h, p: invoked.append(p) or {"ok": True}
        )
        return invoked, lambda: mod.lambda_handler(
            {"hookPoint": "postprocessing", "document": _wrapper()}, None
        )

    def test_a_fail_gate_fails_the_dispatch_instead_of_being_skipped(self, monkeypatch):
        mod = _reload(monkeypatch)
        invoked, run = self._dispatch(mod, monkeypatch, "fail")
        with pytest.raises(Exception) as exc:
            run()
        assert type(exc.value).__name__ == "HookFatalError"
        assert invoked == []

    def test_a_continue_hook_is_reported_failed_and_not_invoked(self, monkeypatch):
        mod = _reload(monkeypatch)
        invoked, run = self._dispatch(mod, monkeypatch, "continue")
        out = run()
        assert invoked == []
        assert out["results"][0]["ok"] is False
        assert "could not be read" in out["results"][0]["error"]
