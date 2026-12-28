# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Calibration: the workflow test runner (SPEC section 9, decision D-23).

A **calibration set** belongs to a workflow or to a rule set. It is a list of named
**cases**, each with the outcome it should reach (``expected``). A **run** checks one
revision (a draft or an approved one) against every case of the set, and records per
case what it actually reached and how that differs. A run is information for whoever
activates the revision; activating needs none.

``WorkflowsTable`` holds:

* ``CAL#<kind>#<id>`` / ``META``: the set's ``version``, bumped by every change to a case;
* ``CAL#<kind>#<id>`` / ``CASE#<name>``: one case, its body as JSON text;
* ``CAL#<kind>#<id>`` / ``VER#<n>``: version n of the set, written by the change that
  made it: per case its name, a hash of its content and its expected outcome;
* ``CAL#<kind>#<id>`` / ``RUN#<startedAt>#<runId>``: the set's runs, newest last;
* ``CALRUN#<runId>`` / ``META``: a run: what it ran, its counts and its status;
* ``CALRUN#<runId>`` / ``CASE#<name>``: one case of the run: its expected outcome, the
  case it started, what it reached and the mismatches.

The step function writes only ``CALRUN#`` items (its role is limited to them); the
Workflow API function writes the rest.

A **workflow** run starts one test case per calibration case on the revision's state
machine, isolated from production (``docs/workflows-design.md``, "Calibration"): its
policy lookups and running totals read the case's fixture through
``SandboxPolicyStore``, whose totals live in the case table under ``CALRUN#<runId>#…`` and
expire with the case; its human tasks, correlated documents and record lookups are
answered from the case's script; its actions are captured; its documents are
submitted as Test Studio documents. The step function records each case's result when
the case reaches its verdict (or when its execution fails), and the run's status when
the last case is in.

A **rule set** run evaluates the rule set's DMN model on each case's ``facts`` with the
KIE engine, in the request, and records every result before it answers. The revision's
parameters fill ``facts.Parameters`` where the facts do not give them.

Amounts are compared as decimals: ``"486.00"`` and ``"486"`` are the same amount, and a
binary float is never an expected amount.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from .cases import now_iso
from .policies import PolicyError, PolicyNotFound, PolicyStore, validate_policy

KINDS = ("workflow", "ruleSet")
#: Cases in one set, and so in one run: a workflow run starts every case's execution in
#: one API request, which must finish inside API Gateway's 29 seconds.
MAX_CASES = 50
MAX_CASE_CHARS = 64 * 1024
#: A version item's cases, as UTF-8 JSON, under DynamoDB's 400 KB item limit.
MAX_VERSION_BYTES = 350 * 1024
#: How long a run's cases (and every item they write) are kept.
CASE_TTL_SECONDS = 7 * 24 * 3600
#: The ``CASE#<caseId>`` item holding a calibration case's script.
SCRIPT_SK = "CALIBRATION"
#: The error type a step raises when the script is missing an answer it needs; a case
#: whose events carry it fails with the message as a mismatch, whatever its verdict.
SCRIPT_ERROR = "CalibrationScriptError"
#: The decisions a rule-set case reads its verdict and amount from, unless it names
#: others in ``outputs``.
DEFAULT_VERDICT_DECISION = "Outcome"
DEFAULT_AMOUNT_DECISION = "Payable amount"
RUN_STATUSES = ("running", "passed", "failed")
CASE_STATUSES = ("running", "passed", "failed", "error")
CALIBRATION_ACTOR_KIND = "calibration"

_NAME = re.compile(r"^[^#\x00-\x1f]{1,128}$")
_DECIMAL_TEXT = re.compile(r"^-?\d+(\.\d+)?$")
_STEP_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


class CalibrationError(ValueError):
    """A case or request the calibration store cannot accept as given."""


class CalibrationNotFound(LookupError):
    pass


class CalibrationConflict(RuntimeError):
    """A concurrent change to the same case or set."""


class CalibrationScriptError(Exception):
    """A calibration case's script lacks, or has an unusable, answer a step needs.
    Raised from the step function, so the step's error task records it (with this
    class's name as the code) and the case refers; the case then fails its run."""


def set_pk(kind: str, item_id: str) -> str:
    return f"CAL#{kind}#{item_id}"


def run_pk(run_id: str) -> str:
    return f"CALRUN#{run_id}"


def case_sk(name: str) -> str:
    return f"CASE#{name}"


def version_sk(version: int) -> str:
    return f"VER#{version:08d}"


def new_run_id() -> str:
    """Sortable and unguessable: ``cr-`` + 12 hex time + 16 hex random."""
    millis = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    return f"cr-{millis:012x}{uuid.uuid4().hex[:16]}"


# ---------------------------------------------------------------------------
# Case shapes
# ---------------------------------------------------------------------------


def _amount_text(value: Any, where: str) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise CalibrationError(
            f'{where} must be decimal text ("486.00"), not a JSON number with a fraction'
        )
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and _DECIMAL_TEXT.match(value.strip()):
        return value.strip()
    raise CalibrationError(f"{where} is not a decimal amount")


def validate_expected(expected: Any) -> dict[str, Any]:
    """``{verdict, amount?, missing?, ruleHits?}``. ``rules`` (``"<decision>/<rule>"`` or a
    rule id) is accepted and kept as given."""
    if not isinstance(expected, Mapping):
        raise CalibrationError("expected must be an object")
    unknown = sorted(
        set(expected) - {"verdict", "amount", "missing", "ruleHits", "rules"}
    )
    if unknown:
        raise CalibrationError("expected has unknown fields: " + ", ".join(unknown))
    verdict = expected.get("verdict")
    if not isinstance(verdict, str) or not verdict.strip() or len(verdict) > 64:
        raise CalibrationError("expected.verdict is required: a verdict name")
    out: dict[str, Any] = {"verdict": verdict.strip()}
    if "amount" in expected:
        out["amount"] = _amount_text(expected["amount"], "expected.amount")
    if "missing" in expected:
        missing = expected["missing"]
        if not isinstance(missing, list) or not all(
            isinstance(m, str) and m for m in missing
        ):
            raise CalibrationError("expected.missing must be a list of item names")
        out["missing"] = list(missing)
    if "ruleHits" in expected:
        hits = expected["ruleHits"]
        if not isinstance(hits, list) or not all(
            isinstance(h, Mapping)
            and isinstance(h.get("decision"), str)
            and isinstance(h.get("rule"), str)
            and set(h) <= {"decision", "rule"}
            for h in hits
        ):
            raise CalibrationError(
                "expected.ruleHits must be a list of {decision, rule}"
            )
        out["ruleHits"] = [{"decision": h["decision"], "rule": h["rule"]} for h in hits]
    if "rules" in expected:
        rules = expected["rules"]
        if not isinstance(rules, list) or not all(
            isinstance(r, str) and r for r in rules
        ):
            raise CalibrationError("expected.rules must be a list of rule names")
        out["rules"] = list(rules)
    return out


def _object(case: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = case.get(name)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise CalibrationError(f"{name} must be an object")
    return dict(value)


def _by_step(
    case: Mapping[str, Any], name: str, *, text: bool = False
) -> dict[str, Any]:
    value = case.get(name)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise CalibrationError(f"{name} must be an object keyed by step id")
    for step_id, entry in value.items():
        if not isinstance(step_id, str) or not _STEP_ID.match(step_id):
            raise CalibrationError(f"{name} has a key that is not a step id")
        if not isinstance(entry, Mapping) and not (text and isinstance(entry, str)):
            raise CalibrationError(f"{name}.{step_id} must be an object")
    return dict(value)


def _documents(case: Mapping[str, Any]) -> dict[str, Any]:
    value = case.get("documents")
    if value is None or value == []:
        return {}
    if isinstance(value, list):
        raise CalibrationError(
            "documents must be an object keyed by step id: a list does not say which "
            "step each document is for"
        )
    documents = _by_step(case, "documents", text=True)
    for step_id, entry in documents.items():
        if isinstance(entry, str):
            if not entry.startswith("s3://"):
                raise CalibrationError(f"documents.{step_id} must be an s3:// URI")
            continue
        if "uri" in entry:
            if not isinstance(entry["uri"], str) or not entry["uri"].startswith(
                "s3://"
            ):
                raise CalibrationError(f"documents.{step_id}.uri must be an s3:// URI")
        elif not isinstance(entry.get("facts"), Mapping):
            raise CalibrationError(
                f"documents.{step_id} needs uri (a document to process) or facts "
                "(the result to answer with)"
            )
        if "class" in entry and not isinstance(entry["class"], str):
            raise CalibrationError(f"documents.{step_id}.class must be text")
        sections = entry.get("sections") or []
        if not isinstance(sections, list) or not all(
            isinstance(section, Mapping)
            and isinstance(section.get("class"), str)
            and isinstance(section.get("pages"), list)
            and isinstance(section.get("facts"), Mapping)
            for section in sections
        ):
            raise CalibrationError(
                f"documents.{step_id}.sections must be a list of {{class, pages, facts}}"
            )
    return documents


def validate_case(kind: str, case: Any) -> dict[str, Any]:
    """A calibration case as stored. A field the set's kind does not read (``facts`` in a
    workflow set, ``inputs`` in a rule-set set, ``description``) is kept as given."""
    if kind not in KINDS:
        raise CalibrationError(f"unknown kind {kind!r}")
    if not isinstance(case, Mapping):
        raise CalibrationError("case must be an object")
    name = case.get("name")
    if not isinstance(name, str) or not _NAME.match(name.strip() or "#"):
        raise CalibrationError(
            "case.name is required: 1 to 128 characters, no '#' or control characters"
        )
    out: dict[str, Any] = dict(case)
    out["name"] = name.strip()
    out["expected"] = validate_expected(case.get("expected"))
    if "description" in case and not isinstance(case["description"], str):
        raise CalibrationError("description must be text")
    if kind == "workflow":
        out["inputs"] = _object(case, "inputs")
        out["documents"] = _documents(case)
        out["answers"] = _by_step(case, "answers")
        out["agentOutputs"] = _by_step(case, "agentOutputs")
        out["records"] = _by_step(case, "records")
        policy = case.get("policy")
        if policy is not None:
            if not isinstance(policy, Mapping):
                raise CalibrationError(
                    "policy must be a policy record (the fixture policy lookups read)"
                )
            try:
                out["policy"] = validate_policy(policy)
            except PolicyError as error:
                raise CalibrationError(f"policy: {error}") from error
        before = _object(case, "accumulatorsBefore")
        out["accumulatorsBefore"] = {
            str(k): _amount_text(v, f"accumulatorsBefore.{k}") or "0"
            for k, v in before.items()
        }
    else:
        out["facts"] = _object(case, "facts")
        model = case.get("model")
        if model is not None and not isinstance(model, str):
            raise CalibrationError("model must name a model of the rule set")
        outputs = _object(case, "outputs")
        if set(outputs) - {"verdict", "amount"} or not all(
            isinstance(v, str) and v for v in outputs.values()
        ):
            raise CalibrationError(
                "outputs names the decisions the verdict and amount are read from: "
                "{verdict?, amount?}"
            )
        out["outputs"] = outputs
        # Read only by lookup parameters (api._evaluate_rule_set_case), so any object
        # will do: a policy record, or just {declarations}.
        if "policy" in case and not isinstance(case["policy"], Mapping):
            raise CalibrationError(
                "policy must be an object: the policy record (or its declarations) "
                "lookup parameters read"
            )
    text = json.dumps(out, separators=(",", ":"), default=str)
    if len(text) > MAX_CASE_CHARS:
        raise CalibrationError(f"a case is at most {MAX_CASE_CHARS} characters")
    return out


def _floatless(value: Any) -> Any:
    """JSON values with every Decimal back as int or decimal text."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else format(value, "f")
    if isinstance(value, Mapping):
        return {k: _floatless(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_floatless(v) for v in value]
    return value


def json_text(value: Any) -> str:
    return json.dumps(_floatless(value), separators=(",", ":"), ensure_ascii=False)


def version_entry(body: str) -> dict[str, Any]:
    """A stored case (its body) as a set version keeps it: its name, a hash of the case
    (keys sorted, so their order does not count) and its expected outcome."""
    case = json.loads(body)
    content = json.dumps(
        case, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return {
        "name": case["name"],
        "hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "expected": case["expected"],
    }


def diff_versions(
    old: list[Mapping[str, Any]], new: list[Mapping[str, Any]]
) -> dict[str, Any]:
    """The cases ``new`` adds and removes, by name, and the ones whose content hash
    differs, each with ``expected: {from, to}`` when its expected outcome changed."""
    before = {c["name"]: c for c in old}
    after = {c["name"]: c for c in new}
    changed = []
    for name in sorted(before.keys() & after.keys()):
        if before[name]["hash"] == after[name]["hash"]:
            continue
        entry: dict[str, Any] = {"name": name}
        if before[name]["expected"] != after[name]["expected"]:
            entry["expected"] = {
                "from": before[name]["expected"],
                "to": after[name]["expected"],
            }
        changed.append(entry)
    return {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": changed,
    }


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def _same_amount(expected: Optional[str], actual: Optional[str]) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    try:
        return Decimal(str(expected)) == Decimal(str(actual))
    except InvalidOperation:
        return False


def compare(expected: Mapping[str, Any], actual: Mapping[str, Any]) -> list[str]:
    """Every way ``actual`` differs from ``expected``. A field ``expected`` does not
    name is not compared; ``"amount": null`` expects no amount."""
    out: list[str] = []
    if actual.get("verdict") != expected.get("verdict"):
        out.append(
            f"verdict: expected {expected.get('verdict')}, got "
            f"{actual.get('verdict') or 'none'}"
        )
    if "amount" in expected and not _same_amount(
        expected.get("amount"), actual.get("amount")
    ):
        out.append(
            f"amount: expected {expected.get('amount') or 'none'}, got "
            f"{actual.get('amount') or 'none'}"
        )
    if "missing" in expected:
        want = sorted(set(expected["missing"]))
        got = sorted(set(actual.get("missing") or []))
        if want != got:
            out.append(f"missing: expected [{', '.join(want)}], got [{', '.join(got)}]")
    hits = [
        (str(h.get("decision", "")), str(h.get("rule", "")))
        for h in actual.get("ruleHits") or []
    ]
    for hit in expected.get("ruleHits") or []:
        if (hit["decision"], hit["rule"]) not in hits:
            out.append(f"rule hit: {hit['decision']} / {hit['rule']} did not match")
    names = {rule for _, rule in hits} | {f"{d}/{r}" for d, r in hits}
    for rule in expected.get("rules") or []:
        if rule not in names:
            out.append(f"rule hit: {rule} did not match")
    return out


def rule_hits(decisions: Any) -> list[dict[str, str]]:
    """``[{decision, rule}]`` from a ``decision_evaluated`` event's ``decisions``."""
    out = []
    for entry in decisions or []:
        if not isinstance(entry, Mapping):
            continue
        for rule in entry.get("matched_rules") or []:
            hit = {"decision": str(entry.get("name", "")), "rule": str(rule)}
            if hit not in out:
                out.append(hit)
    return out


def workflow_actual(
    events: list[Mapping[str, Any]],
) -> tuple[dict[str, Any], list[str], list[str]]:
    """What a calibration case reached, from its events; the script problems its steps
    reported (an ``error`` event whose code is ``CalibrationScriptError``); and the
    models the decision engine refused (a ``decision_evaluated`` event with an
    ``error``), whose rules never ran."""
    verdict = next((e for e in reversed(events) if e["type"] == "verdict"), None)
    data = (verdict or {}).get("output") or {}
    amount = data.get("amount") or {}
    hits: list[dict[str, str]] = []
    for event in events:
        if event["type"] == "decision_evaluated":
            for hit in rule_hits((event.get("output") or {}).get("decisions")):
                if hit not in hits:
                    hits.append(hit)
    actual = {
        "verdict": data.get("verdict"),
        "amount": (
            str(_floatless(amount.get("value")))
            if isinstance(amount, Mapping) and amount.get("value") is not None
            else None
        ),
        "missing": [
            str(m.get("item", ""))
            for m in data.get("missing") or []
            if isinstance(m, Mapping)
        ],
        "ruleHits": hits,
    }
    problems = [
        f"script: {(e.get('output') or {}).get('message') or 'an answer is missing'}"
        for e in events
        if e["type"] == "error" and (e.get("output") or {}).get("code") == SCRIPT_ERROR
    ]
    refusals = [
        str(e["output"]["reason"])
        for e in events
        if e["type"] == "decision_evaluated" and (e.get("output") or {}).get("error")
    ]
    return actual, problems, refusals


# ---------------------------------------------------------------------------
# Scripts (what the step function answers from instead of the outside world)
# ---------------------------------------------------------------------------


def script_item(
    case_id: str, run_id: str, case: Mapping[str, Any], expires_at: int
) -> dict[str, Any]:
    script = {
        "answers": case.get("answers") or {},
        "documents": case.get("documents") or {},
        "agentOutputs": case.get("agentOutputs") or {},
        "records": case.get("records") or {},
        "policy": case.get("policy"),
        "accumulatorsBefore": case.get("accumulatorsBefore") or {},
    }
    return {
        "PK": f"CASE#{case_id}",
        "SK": SCRIPT_SK,
        "runId": run_id,
        "name": str(case["name"]),
        "script": json_text(script),
        "expiresAt": int(expires_at),
    }


def load_script(table: Any, case_id: str) -> Optional[dict[str, Any]]:
    """A calibration case's script, ``{runId, name, caseId, expiresAt, answers,
    documents, agentOutputs, records, policy, accumulatorsBefore}``, or None."""
    item = table.get_item(
        Key={"PK": f"CASE#{case_id}", "SK": SCRIPT_SK}, ConsistentRead=True
    ).get("Item")
    if not item:
        return None
    script = json.loads(str(item.get("script") or "{}"))
    script.update(
        runId=str(item["runId"]),
        name=str(item["name"]),
        caseId=case_id,
        expiresAt=int(item.get("expiresAt") or 0),
    )
    return script


def scripted_answers(
    script: Mapping[str, Any], step_id: str
) -> Optional[tuple[dict[str, Any], dict[str, str]]]:
    """``(answers, drafts)`` the script gives a human task, or None. An entry is either
    ``{answers, drafts?}`` or the answers themselves."""
    entry = (script.get("answers") or {}).get(step_id)
    if not isinstance(entry, Mapping):
        return None
    if isinstance(entry.get("answers"), Mapping) and set(entry) <= {
        "answers",
        "drafts",
    }:
        drafts = entry.get("drafts") or {}
        return dict(entry["answers"]), {str(k): str(v) for k, v in dict(drafts).items()}
    return dict(entry), {}


# ---------------------------------------------------------------------------
# The sandboxed policy provider
# ---------------------------------------------------------------------------


class SandboxPolicyStore(PolicyStore):
    """The policy provider a calibration case reads. It serves exactly one policy, the
    case's fixture, and keeps its running totals in the **case** table under
    ``CALRUN#<runId>#CASE#<caseId>#ACC#…``, each with the case's time to live,
    starting from the case's ``accumulatorsBefore``. It never reads or writes the
    policies table.

    The totals are scoped to the one case, not to the run: every case starts from its
    own ``accumulatorsBefore``, so cases of one run that share a policy number must
    neither see each other's deltas nor contend for the same items."""

    def __init__(
        self,
        table: Any,
        run_id: str,
        policy: Optional[Mapping[str, Any]],
        before: Optional[Mapping[str, Any]],
        expires_at: int,
        case_id: str,
    ) -> None:
        super().__init__(table)
        if not case_id or "#" in case_id:
            raise PolicyError(f"calibration case id {case_id!r} is not usable")
        self.run_id = run_id
        self.case_id = case_id
        self.policy = dict(policy) if policy else None
        self.before = {str(k): Decimal(str(v)) for k, v in (before or {}).items()}
        self.expires_at = int(expires_at)

    def _initial_value(self, name: str) -> Decimal:
        return self.before.get(name, Decimal(0))

    def _item_fields(self) -> dict[str, Any]:
        return {"expiresAt": self.expires_at}

    def _acc_key(self, policy: Mapping[str, Any], period: str, name: str):
        key = super()._acc_key(policy, period, name)
        return {**key, "PK": f"CALRUN#{self.run_id}#CASE#{self.case_id}#{key['PK']}"}

    def get_policy(
        self, policy_number: str, as_of: Optional[str] = None
    ) -> dict[str, Any]:
        del as_of
        if not self.policy or self.policy.get("policyNumber") != policy_number:
            raise PolicyNotFound(policy_number)
        return {**self._policy_out(self.policy), "updatedAt": ""}

    def put_policy(self, record, *, by):  # pragma: no cover - never called by a step
        raise PolicyError("a calibration case writes no policy")

    def list_policies(self, *, limit=100, start_key=None):  # pragma: no cover
        raise PolicyError("a calibration case lists no policies")

    def reverse(self, policy_number, on, case_id, names):  # pragma: no cover
        raise PolicyError("a calibration case reverses no totals")


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


def _conditional_failed(error: Any) -> bool:
    return (
        error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
    )


class CalibrationStore:
    """Calibration sets and runs in ``WorkflowsTable``."""

    def __init__(self, table: Any) -> None:
        self.table = table

    # --- sets ---------------------------------------------------------------------

    def set_version(self, kind: str, item_id: str) -> int:
        item = self.table.get_item(
            Key={"PK": set_pk(kind, item_id), "SK": "META"}, ConsistentRead=True
        ).get("Item")
        return int((item or {}).get("version") or 0)

    def _state(self, kind: str, item_id: str) -> tuple[int, dict[str, dict[str, Any]]]:
        """The set's version and its case items by name, read in that order: a change
        that commits only while the set is still at that version (``_new_version``)
        was made to exactly these cases."""
        version = self.set_version(kind, item_id)
        return version, {str(i["name"]): i for i in self._case_items(kind, item_id)}

    def _case_items(self, kind: str, item_id: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(set_pk(kind, item_id))
            & Key("SK").begins_with("CASE#"),
            "ConsistentRead": True,
        }
        while True:
            page = self.table.query(**kwargs)
            out.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def rule_sets_named(self, workflow_id: str) -> set[str]:
        """The rule set ids a workflow's calibration cases bind through their fixture
        policy (``policy.ruleSet.id``): the rule sets the workflow is recorded as used
        with."""
        out: set[str] = set()
        for item in self._case_items("workflow", workflow_id):
            reference = (json.loads(str(item["body"])).get("policy") or {}).get(
                "ruleSet"
            ) or {}
            if isinstance(reference, Mapping) and reference.get("id"):
                out.add(str(reference["id"]))
        return out

    @staticmethod
    def _case_out(item: Mapping[str, Any]) -> dict[str, Any]:
        case = json.loads(str(item["body"]))
        case.update(
            updatedBy=item.get("updatedBy") or {},
            updatedAt=item.get("updatedAt", ""),
        )
        if item.get("editedAt"):
            case.update(editedBy=item.get("editedBy") or {}, editedAt=item["editedAt"])
        return case

    def list_cases(self, kind: str, item_id: str) -> tuple[list[dict[str, Any]], int]:
        version = self.set_version(kind, item_id)
        cases = sorted(
            (self._case_out(i) for i in self._case_items(kind, item_id)),
            key=lambda c: c["name"],
        )
        return cases, version

    def get_case(self, kind: str, item_id: str, name: str) -> dict[str, Any]:
        item = self.table.get_item(
            Key={"PK": set_pk(kind, item_id), "SK": case_sk(name)},
            ConsistentRead=True,
        ).get("Item")
        if not item:
            raise CalibrationNotFound(f"calibration case {name!r} of {item_id}")
        return self._case_out(item)

    def _new_version(
        self,
        kind: str,
        item_id: str,
        version: int,
        items: Mapping[str, Mapping[str, Any]],
        name: str,
        body: Optional[str],
        by: Mapping[str, str],
        now: str,
    ) -> list[dict[str, Any]]:
        """The writes that make a change to case ``name`` (its new body, or None when it
        is deleted) the set's next version: META's version, conditional on the set still
        being at ``version`` (so ``items``, which ``_state`` read with it, are its other
        cases as they are), and the new version's item."""
        bodies = {n: str(i["body"]) for n, i in items.items() if n != name}
        if body is not None:
            bodies[name] = body
        cases = json_text([version_entry(bodies[n]) for n in sorted(bodies)])
        if len(cases.encode("utf-8")) > MAX_VERSION_BYTES:
            raise CalibrationError(
                "the set's expected outcomes are too large to keep as a version "
                f"(over {MAX_VERSION_BYTES // 1024} KB together); shorten one"
            )
        pk = set_pk(kind, item_id)
        return [
            {
                "Update": {
                    "Key": {"PK": pk, "SK": "META"},
                    "UpdateExpression": (
                        "SET calKind = :kind, calId = :id, updatedAt = :now, "
                        "updatedBy = :by, version = :next"
                    ),
                    "ConditionExpression": (
                        "attribute_not_exists(version) OR version = :seen"
                    ),
                    "ExpressionAttributeValues": {
                        ":kind": kind,
                        ":id": item_id,
                        ":now": now,
                        ":by": dict(by),
                        ":next": version + 1,
                        ":seen": version,
                    },
                }
            },
            {
                "Put": {
                    "Item": {
                        "PK": pk,
                        "SK": version_sk(version + 1),
                        "setVersion": version + 1,
                        "at": now,
                        "by": dict(by),
                        "cases": cases,
                    }
                }
            },
        ]

    def _transact(self, entries: list[dict[str, Any]], conflict: str) -> None:
        from botocore.exceptions import ClientError

        try:
            self.table.meta.client.transact_write_items(
                TransactItems=[
                    {op: {**body, "TableName": self.table.name}}
                    for entry in entries
                    for op, body in entry.items()
                ]
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "TransactionCanceledException"
            ):
                raise CalibrationConflict(conflict) from error
            raise

    def put_case(
        self,
        kind: str,
        item_id: str,
        case: Any,
        *,
        by: Mapping[str, str],
        keep_edited_expected: bool = False,
    ) -> dict[str, Any]:
        """Store a case, replacing one of the same name. With ``keep_edited_expected``
        a stored case whose ``expected`` a person edited (``updateCalibrationCase``)
        keeps that ``expected``. Returns the stored case."""
        value = validate_case(kind, case)
        name = value["name"]
        current = self.table.get_item(
            Key={"PK": set_pk(kind, item_id), "SK": case_sk(name)},
            ConsistentRead=True,
        ).get("Item")
        edited = {}
        if current and current.get("editedAt"):
            edited = {
                "editedBy": current.get("editedBy") or {},
                "editedAt": current["editedAt"],
            }
            if keep_edited_expected:
                value["expected"] = json.loads(str(current["body"]))["expected"]
            else:
                edited = {}
        if current is not None:
            stored = json.loads(str(current["body"]))
            if stored == json.loads(json_text(value)):
                return self._case_out(current)  # unchanged: no new set version
        version, items = self._state(kind, item_id)
        if current is None and len(items) >= MAX_CASES:
            raise CalibrationError(f"a calibration set holds at most {MAX_CASES} cases")
        now = now_iso()
        item = {
            "PK": set_pk(kind, item_id),
            "SK": case_sk(name),
            "name": name,
            "body": json_text(value),
            "rev": int((current or {}).get("rev") or 0) + 1,
            "updatedBy": dict(by),
            "updatedAt": now,
            **edited,
        }
        condition = (
            {"ConditionExpression": "attribute_not_exists(PK)"}
            if current is None
            else {
                "ConditionExpression": "rev = :rev",
                "ExpressionAttributeValues": {":rev": int(current.get("rev") or 0)},
            }
        )
        self._transact(
            [
                {"Put": {"Item": item, **condition}},
                *self._new_version(
                    kind, item_id, version, items, name, item["body"], by, now
                ),
            ],
            f"calibration case {name!r} or its set changed concurrently",
        )
        return self._case_out(item)

    def update_expected(
        self,
        kind: str,
        item_id: str,
        name: str,
        expected: Any,
        *,
        by: Mapping[str, str],
    ) -> dict[str, Any]:
        """Replace one case's ``expected`` only, and record who edited it."""
        value = validate_expected(expected)
        current = self.table.get_item(
            Key={"PK": set_pk(kind, item_id), "SK": case_sk(name)},
            ConsistentRead=True,
        ).get("Item")
        if not current:
            raise CalibrationNotFound(f"calibration case {name!r} of {item_id}")
        version, items = self._state(kind, item_id)
        body = json.loads(str(current["body"]))
        body["expected"] = value
        now = now_iso()
        item = {
            **current,
            "body": json_text(body),
            "rev": int(current.get("rev") or 0) + 1,
            "updatedBy": dict(by),
            "updatedAt": now,
            "editedBy": dict(by),
            "editedAt": now,
        }
        self._transact(
            [
                {
                    "Put": {
                        "Item": item,
                        "ConditionExpression": "rev = :rev",
                        "ExpressionAttributeValues": {
                            ":rev": int(current.get("rev") or 0)
                        },
                    }
                },
                *self._new_version(
                    kind, item_id, version, items, name, item["body"], by, now
                ),
            ],
            f"calibration case {name!r} or its set changed concurrently",
        )
        return self._case_out(item)

    def delete_case(
        self, kind: str, item_id: str, name: str, *, by: Mapping[str, str]
    ) -> bool:
        current = self.table.get_item(
            Key={"PK": set_pk(kind, item_id), "SK": case_sk(name)},
            ConsistentRead=True,
        ).get("Item")
        if not current:
            return False
        version, items = self._state(kind, item_id)
        self._transact(
            [
                {
                    "Delete": {
                        "Key": {"PK": set_pk(kind, item_id), "SK": case_sk(name)},
                        "ConditionExpression": "rev = :rev",
                        "ExpressionAttributeValues": {
                            ":rev": int(current.get("rev") or 0)
                        },
                    }
                },
                *self._new_version(
                    kind, item_id, version, items, name, None, by, now_iso()
                ),
            ],
            f"calibration case {name!r} or its set changed concurrently",
        )
        return True

    @staticmethod
    def _version_out(item: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "setVersion": int(item["setVersion"]),
            "at": item["at"],
            "by": item.get("by") or {},
            "cases": json.loads(str(item["cases"])),
        }

    def list_versions(
        self, kind: str, item_id: str, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        """The set's kept versions, newest first."""
        from boto3.dynamodb.conditions import Key

        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(set_pk(kind, item_id))
            & Key("SK").begins_with("VER#"),
            "ScanIndexForward": False,
            "ConsistentRead": True,
            "Limit": limit,
        }
        while len(out) < limit:
            page = self.table.query(**kwargs)
            out.extend(self._version_out(i) for i in page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return out[:limit]

    def get_version(self, kind: str, item_id: str, version: int) -> dict[str, Any]:
        """One kept version. ``CalibrationNotFound`` says which versions the set has
        when it has not reached ``version``, or when its counter is past ``version`` with
        no version item for it, which the store's own writes never leave: each change
        writes the counter and its version item in one transaction."""
        from boto3.dynamodb.conditions import Key

        item = self.table.get_item(
            Key={"PK": set_pk(kind, item_id), "SK": version_sk(version)},
            ConsistentRead=True,
        ).get("Item")
        if item:
            return self._version_out(item)
        current = self.set_version(kind, item_id)
        if version > current:
            raise CalibrationNotFound(
                f"the calibration set of {item_id} has no version {version}; it is at "
                f"version {current}"
            )
        oldest = self.table.query(
            KeyConditionExpression=Key("PK").eq(set_pk(kind, item_id))
            & Key("SK").begins_with("VER#"),
            ProjectionExpression="setVersion",
            ConsistentRead=True,
            Limit=1,
        ).get("Items")
        raise CalibrationNotFound(
            f"version {version} of the calibration set of {item_id} is from before "
            "versions were kept; "
            + (
                f"the oldest kept is version {int(oldest[0]['setVersion'])}"
                if oldest
                else "none is kept yet, and the next change to the set keeps one"
            )
        )

    def diff(self, kind: str, item_id: str, old: int, new: int) -> dict[str, Any]:
        """What changed in the set from version ``old`` to version ``new``."""
        return diff_versions(
            self.get_version(kind, item_id, old)["cases"],
            self.get_version(kind, item_id, new)["cases"],
        )

    # --- runs -----------------------------------------------------------------------

    def create_run(
        self,
        *,
        run_id: str,
        kind: str,
        item_id: str,
        revision: int,
        revision_updated_at: str,
        set_version: int,
        cases: list[Mapping[str, Any]],
        partial: bool,
        started_by: Mapping[str, str],
        started_at: str,
    ) -> None:
        meta = {
            "PK": run_pk(run_id),
            "SK": "META",
            "runId": run_id,
            "calKind": kind,
            "calId": item_id,
            "revision": int(revision),
            "revisionUpdatedAt": revision_updated_at,
            "setVersion": int(set_version),
            "status": "running",
            "startedAt": started_at,
            "startedBy": dict(started_by),
            "partial": bool(partial),
            "total": len(cases),
            "pending": len(cases),
            "passed": 0,
            "failed": 0,
            "errors": 0,
        }
        # One put per item rather than BatchWriteItem, which the API role is not
        # granted; a set holds at most MAX_CASES cases.
        for index, case in enumerate(cases):
            self.table.put_item(
                Item={
                    "PK": run_pk(run_id),
                    "SK": case_sk(str(case["name"])),
                    "name": str(case["name"]),
                    "order": index,
                    "expected": json_text(case["expected"]),
                    "status": "running",
                }
            )
        self.table.put_item(
            Item={
                "PK": set_pk(kind, item_id),
                "SK": f"RUN#{started_at}#{run_id}",
                "runId": run_id,
                "revision": int(revision),
            }
        )
        # The META last: a run is listed only once every case of it exists.
        self.table.put_item(Item=meta)

    def set_case_id(self, run_id: str, name: str, case_id: str) -> None:
        self.table.update_item(
            Key={"PK": run_pk(run_id), "SK": case_sk(name)},
            UpdateExpression="SET caseId = :c",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":c": case_id},
        )

    def expected_of(self, run_id: str, name: str) -> Optional[dict[str, Any]]:
        item = self.table.get_item(
            Key={"PK": run_pk(run_id), "SK": case_sk(name)}, ConsistentRead=True
        ).get("Item")
        return json.loads(str(item["expected"])) if item else None

    def record_result(
        self,
        run_id: str,
        name: str,
        *,
        status: str,
        actual: Mapping[str, Any],
        mismatches: list[str],
    ) -> bool:
        """Record one case's result, once: False when it was already recorded. The run's
        status is set when its last case is recorded."""
        from botocore.exceptions import ClientError

        if status not in CASE_STATUSES[1:]:
            raise CalibrationError(f"unknown case status {status!r}")
        now = now_iso()
        try:
            self.table.update_item(
                Key={"PK": run_pk(run_id), "SK": case_sk(name)},
                UpdateExpression=(
                    "SET #s = :s, actual = :a, mismatches = :m, finishedAt = :now"
                ),
                ConditionExpression="#s = :running",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": status,
                    ":a": json_text(actual),
                    ":m": [str(m)[:500] for m in mismatches[:20]],
                    ":now": now,
                    ":running": "running",
                },
            )
        except ClientError as error:
            if _conditional_failed(error):
                return False
            raise
        counter = {"passed": "passed", "failed": "failed", "error": "errors"}[status]
        updated = self.table.update_item(
            Key={"PK": run_pk(run_id), "SK": "META"},
            UpdateExpression="ADD pending :minus, #c :one",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#c": counter},
            ExpressionAttributeValues={":minus": -1, ":one": 1},
            ReturnValues="ALL_NEW",
        )["Attributes"]
        if int(updated.get("pending") or 0) <= 0:
            final = (
                "passed"
                if int(updated.get("failed") or 0) == 0
                and int(updated.get("errors") or 0) == 0
                else "failed"
            )
            try:
                self.table.update_item(
                    Key={"PK": run_pk(run_id), "SK": "META"},
                    UpdateExpression="SET #s = :s, finishedAt = :now",
                    ConditionExpression="#s = :running",
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={
                        ":s": final,
                        ":now": now,
                        ":running": "running",
                    },
                )
            except ClientError as error:
                if not _conditional_failed(error):
                    raise
        return True

    def finish_case(
        self, run_id: str, name: str, events: list[Mapping[str, Any]]
    ) -> bool:
        """Compare a workflow case's verdict with its expected outcome and record it."""
        expected = self.expected_of(run_id, name)
        if expected is None:
            return False
        actual, problems, refusals = workflow_actual(events)
        mismatches = refusals + problems + compare(expected, actual)
        return self.record_result(
            run_id,
            name,
            status="error" if refusals else ("failed" if mismatches else "passed"),
            actual=actual,
            mismatches=mismatches,
        )

    def _run_out(self, meta: Mapping[str, Any], cases: list[Mapping[str, Any]]):
        kind = str(meta["calKind"])
        out: dict[str, Any] = {
            "runId": meta["runId"],
            "kind": kind,
            "id": meta["calId"],
            "workflowId" if kind == "workflow" else "ruleSetId": meta["calId"],
            "revision": int(meta["revision"]),
            "setVersion": int(meta.get("setVersion") or 0),
            "status": meta["status"],
            "startedAt": meta["startedAt"],
            "finishedAt": meta.get("finishedAt"),
            "startedBy": meta.get("startedBy") or {},
            "partial": bool(meta.get("partial")),
            "counts": {
                "total": int(meta.get("total") or 0),
                "passed": int(meta.get("passed") or 0),
                "failed": int(meta.get("failed") or 0),
                "error": int(meta.get("errors") or 0),
                "running": max(int(meta.get("pending") or 0), 0),
            },
        }
        if kind == "ruleSet":
            out["ruleSet"] = f"{meta['calId']}@{int(meta['revision'])}"
        out["cases"] = [
            {
                "name": c["name"],
                "caseId": c.get("caseId"),
                "expected": json.loads(str(c["expected"])),
                "actual": json.loads(str(c["actual"])) if c.get("actual") else None,
                "mismatches": list(c.get("mismatches") or []),
                "status": c["status"],
                "passed": c["status"] == "passed",
            }
            for c in sorted(cases, key=lambda c: int(c.get("order") or 0))
        ]
        return out

    def get_run(self, run_id: str) -> dict[str, Any]:
        from boto3.dynamodb.conditions import Key

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(run_pk(run_id)),
            "ConsistentRead": True,
        }
        while True:
            page = self.table.query(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        meta = next((i for i in items if i["SK"] == "META"), None)
        if meta is None:
            raise CalibrationNotFound(f"calibration run {run_id}")
        return self._run_out(meta, [i for i in items if i["SK"].startswith("CASE#")])

    def list_runs(
        self,
        kind: str,
        item_id: str,
        *,
        revision: Optional[int] = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Runs of a set, newest first, optionally of one revision."""
        from boto3.dynamodb.conditions import Key

        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(set_pk(kind, item_id))
            & Key("SK").begins_with("RUN#"),
            "ScanIndexForward": False,
        }
        while len(out) < limit:
            page = self.table.query(**kwargs)
            for item in page.get("Items", []):
                if revision is not None and int(item["revision"]) != revision:
                    continue
                try:
                    out.append(self.get_run(str(item["runId"])))
                except CalibrationNotFound:
                    continue  # its META was never written: the start failed part-way
                if len(out) >= limit:
                    break
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return out
