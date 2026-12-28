# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Validation issues: every code's JSON Pointer lands on the offending member of the
document as posted, and ``problems`` stays exactly what it was."""

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable

import pytest

from idp_common.workflows import dmn_guard
from idp_common.workflows.definitions import (
    problems_of,
    validate_document,
    validate_document_issues,
)
from idp_common.workflows.issues import CODES, resolve, tokens_of
from idp_common.workflows.models import (
    Requirements,
    RuleSet,
    json_schemas,
    rule_set_issues,
    validate_rule_set,
)

from .conftest import model
from .workflow_fixtures import claim_definition, decision_model, rule_set

pytestmark = pytest.mark.unit

QUESTIONNAIRE = {
    "questions": [{"key": "ok", "label": "OK?", "type": "yes_no", "required": True}]
}
ABSENT = object()


def _parent(path: str) -> str:
    tokens = path.split("/")
    return "/".join(tokens[:-1])


def _landing(document: Any, path: str) -> Any:
    """The value ``path`` names, or ``ABSENT`` when it names a member that is absent
    from an object that exists (the pointer of a required member)."""
    try:
        return resolve(document, path)
    except LookupError:
        parent = resolve(document, _parent(path))
        assert isinstance(parent, dict), f"{path!r}: the parent is not an object"
        assert tokens_of(path)[-1] not in parent
        return ABSENT


def _set(document: dict, path: str, value: Any) -> None:
    *head, last = tokens_of(path)
    node: Any = document
    for token in head:
        node = node[int(token)] if isinstance(node, list) else node[token]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


def _delete(document: dict, path: str) -> None:
    *head, last = tokens_of(path)
    node: Any = document
    for token in head:
        node = node[int(token)] if isinstance(node, list) else node[token]
    del node[last]


def _merge(key: str, value: str = "1") -> str:
    return "{% $merge([$context, {'" + key + "': " + value + "}]) %}"


# Indices in claim_definition(): 0 policy (lookup), 1 gather (fork: branch 0 "totals"
# holding step "totals", branch 1 "cover" holding step "cover"), 2 route (switch),
# 3 assess (decision), 4 apply (accumulate), 5 approve (verdict), 6 decline (verdict).
TOTALS = "/steps/1/branches/0/steps/0"
COVER = "/steps/1/branches/1/steps/0"


def _wf(mutate: Callable[[dict], None]) -> dict:
    data = claim_definition()
    mutate(data)
    return data


def _rs(mutate: Callable[[dict], None]) -> dict:
    # The fixture shares one cite object between its terms, which deepcopy keeps.
    data = json.loads(json.dumps(rule_set()))
    mutate(data)
    return data


def _with_steps(*steps: dict) -> Callable[[dict], None]:
    """Insert steps before the final verdicts (at index 5), so the flow still ends."""

    def mutate(data: dict) -> None:
        for offset, step in enumerate(steps):
            data["steps"].insert(5 + offset, step)

    return mutate


def _task_step(**fields: Any) -> dict:
    return {"id": "ask", "type": "human_task", "taskType": "review", **fields}


def _with_task_type(**fields: Any) -> Callable[[dict], None]:
    def mutate(data: dict) -> None:
        data["taskTypes"] = {
            "review": {"title": "Review", "questionnaire": QUESTIONNAIRE, **fields}
        }

    return mutate


def _both(*mutations: Callable[[dict], None]) -> Callable[[dict], None]:
    def mutate(data: dict) -> None:
        for m in mutations:
            m(data)

    return mutate


def _agent(**fields: Any) -> dict:
    return {
        "id": "think",
        "type": "agent",
        "prompt": "Summarize {{ policy }}",
        "reads": ["policy"],
        "output": {"schema": {"type": "object", "properties": {"s": {}}}},
        **fields,
    }


#: (kind, document, code, pointer, the value the pointer must land on, stepId).
def _s3(trigger_id: str, prefix: str, inputs: Any = None) -> dict:
    return {
        "id": trigger_id,
        "kind": "s3",
        "prefix": prefix,
        **({"inputs": inputs} if inputs is not None else {}),
    }


def _with_triggers(*triggers: dict) -> Callable[[dict], None]:
    def mutate(d: dict) -> None:
        d["triggers"] = list(triggers)

    return mutate


def _record_lookup(**fields: Any) -> dict:
    return {
        "id": "read_load",
        "type": "lookup",
        "service": "record",
        "args": "{% {'id': $input.load_number} %}",
        **fields,
    }


def _term(**fields: Any) -> dict:
    return {"type": "money", "value": "1.00", "cite": {"section": "9"}, **fields}


def _computed(name: str) -> Callable[[dict], None]:
    """Make ``name`` a computed integer term (adding it when absent), with no decision."""

    def mutate(d: dict) -> None:
        d["terms"][name] = {
            "type": d["terms"].get(name, {}).get("type", "integer"),
            "source": "computed",
            "expression": "Date received - Date of service",
        }

    return mutate


def _with_decision(name: str) -> Callable[[dict], None]:
    def mutate(d: dict) -> None:
        d["dmn"]["computed"] = decision_model(name)

    return mutate


def _looked_up(name: str, service: str, field: str) -> Callable[[dict], None]:
    def mutate(d: dict) -> None:
        d["terms"][name].update(
            source="lookup", lookup={"service": service, "field": field}
        )

    return mutate


#: A DMN model whose definitions element has no name, which the engine needs.
NAMELESS_MODEL = (
    '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="m" '
    'namespace="urn:test:nameless"/>'
)

CASES = [
    # --- schema -------------------------------------------------------------------
    (
        "workflow",
        _wf(lambda d: _delete(d, "/steps/3/model")),
        "schema.required",
        "/steps/3/model",
        ABSENT,
        "assess",
    ),
    (
        "workflow",
        _wf(lambda d: _delete(d, COVER + "/model")),
        "schema.required",
        COVER + "/model",
        ABSENT,
        "cover",
    ),
    # The member is named like the step's discriminator tag, and is an extra one.
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/3/decision", "x")),
        "schema.extra",
        "/steps/3/decision",
        "x",
        "assess",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/4/next", 5)),
        "schema.type",
        "/steps/4/next",
        5,
        "apply",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/0/service", "elsewhere")),
        "schema.enum",
        "/steps/0/service",
        "elsewhere",
        "policy",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/6/type", "bogus")),
        "schema.discriminator",
        "/steps/6/type",
        "bogus",
        "decline",
    ),
    (
        "workflow",
        _wf(lambda d: _delete(d, COVER + "/type")),
        "schema.discriminator",
        COVER + "/type",
        ABSENT,
        "cover",
    ),
    (
        "workflow",
        _wf(lambda d: d.update(bindings={"q": {"kind": "smtp"}})),
        "schema.discriminator",
        "/bindings/q/kind",
        "smtp",
        None,
    ),
    (
        "workflow",
        _wf(lambda d: d.update(bindings={"q": {"kind": "sqs", "queueArn": "x"}})),
        "schema.pattern",
        "/bindings/q/queueArn",
        "x",
        None,
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/5/verdict", "Not A Word")),
        "schema.pattern",
        "/steps/5/verdict",
        "Not A Word",
        "approve",
    ),
    # A key that fails its pattern: the member whose key it is, escaped.
    (
        "workflow",
        _wf(
            lambda d: d.update(
                taskTypes={"a/b~c": {"title": "T", "questionnaire": QUESTIONNAIRE}}
            )
        ),
        "schema.pattern",
        "/taskTypes/a~1b~0c",
        {"title": "T", "questionnaire": QUESTIONNAIRE},
        None,
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/2/cases", [])),
        "schema.length",
        "/steps/2/cases",
        [],
        "route",
    ),
    (
        "workflow",
        _wf(_with_steps(_task_step(timeoutSeconds=1))),
        "schema.range",
        "/steps/5/timeoutSeconds",
        1,
        "ask",
    ),
    (
        "workflow",
        _wf(lambda d: d.update(input={"schema": {}, "ref": "x.json"})),
        "schema.value",
        "/input",
        {"schema": {}, "ref": "x.json"},
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/terms/annual_limit/value", 1.5)),
        "schema.value",
        "/terms/annual_limit",
        {"type": "money", "value": 1.5, "cite": {"section": "2.1", "page": 3}},
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/terms/annual_limit/cite/page", 0)),
        "schema.range",
        "/terms/annual_limit/cite/page",
        0,
        None,
    ),
    # --- references -----------------------------------------------------------------
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/2/cases/0/then", "nowhere")),
        "ref.unknown_step",
        "/steps/2/cases/0/then",
        "nowhere",
        "route",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, TOTALS + "/next", "nowhere")),
        "ref.unknown_step",
        TOTALS + "/next",
        "nowhere",
        "totals",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/3/onError", "nowhere")),
        "ref.unknown_step",
        "/steps/3/onError",
        "nowhere",
        "assess",
    ),
    # The field name in place of its alias: the pointer is to what was posted.
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/3/on_error", "nowhere")),
        "ref.unknown_step",
        "/steps/3/on_error",
        "nowhere",
        "assess",
    ),
    (
        "workflow",
        _wf(lambda d: d.update(refer="nowhere")),
        "ref.unknown_step",
        "/refer",
        "nowhere",
        None,
    ),
    (
        "workflow",
        _wf(lambda d: d.update(input={"ref": "missing.json"})),
        "ref.unknown_schema",
        "/input/ref",
        "missing.json",
        None,
    ),
    (
        "workflow",
        _wf(_with_steps(_agent(output={"ref": "missing.json"}))),
        "ref.unknown_schema",
        "/steps/5/output/ref",
        "missing.json",
        "think",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, COVER + "/model", "nope")),
        "ref.unknown_model",
        COVER + "/model",
        "nope",
        "cover",
    ),
    (
        "workflow",
        _wf(_both(_with_task_type(), _with_steps(_task_step(taskType="ghost")))),
        "ref.unknown_task_type",
        "/steps/5/taskType",
        "ghost",
        "ask",
    ),
    (
        "workflow",
        _wf(
            _with_steps(
                {
                    "id": "send",
                    "type": "action",
                    "target": "ghost",
                    "payload": "{% 1 %}",
                }
            )
        ),
        "ref.unknown_binding",
        "/steps/5/target",
        "ghost",
        "send",
    ),
    (
        "ruleSet",
        _rs(lambda d: d["declarationsOverride"].append("ghost")),
        "ref.unknown_term",
        "/declarationsOverride/1",
        "ghost",
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/accumulators/limit/term", "ghost")),
        "ref.unknown_term",
        "/accumulators/limit/term",
        "ghost",
        None,
    ),
    # --- structure ------------------------------------------------------------------
    (
        "workflow",
        _wf(lambda d: _set(d, COVER + "/id", "totals")),
        "id.duplicate",
        COVER + "/id",
        "totals",
        "totals",
    ),
    (
        "workflow",
        _wf(
            lambda d: d["steps"].append(
                {"id": "tail", "type": "accumulate", "deltas": "{% {} %}"}
            )
        ),
        "flow.no_end",
        "/steps/7",
        {"id": "tail", "type": "accumulate", "deltas": "{% {} %}"},
        "tail",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/1/branches/1/name", "totals")),
        "fork.duplicate_branch",
        "/steps/1/branches/1/name",
        "totals",
        "gather",
    ),
    (
        "workflow",
        _wf(
            lambda d: d["steps"][1]["branches"][0]["steps"].append(
                {"id": "stop", "type": "verdict", "verdict": "stop"}
            )
        ),
        "fork.verdict_in_branch",
        "/steps/1/branches/0/steps/1",
        {"id": "stop", "type": "verdict", "verdict": "stop"},
        "stop",
    ),
    (
        "workflow",
        _wf(
            lambda d: _set(
                d, TOTALS + "/export/as", "{% $merge([$context, $output]) %}"
            )
        ),
        "fork.dynamic_export",
        TOTALS + "/export/as",
        "{% $merge([$context, $output]) %}",
        "totals",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, COVER + "/export/as", _merge("decisions"))),
        "fork.writes_decisions",
        COVER + "/export/as",
        _merge("decisions"),
        "cover",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, COVER + "/export/as", _merge("totals"))),
        "fork.key_conflict",
        COVER + "/export/as",
        _merge("totals"),
        "cover",
    ),
    # --- values, expressions, exports -----------------------------------------------
    (
        "workflow",
        _wf(
            _with_steps(
                {"id": "wait", "type": "wait_document", "correlateBy": "Claim-No"}
            )
        ),
        "value.identifier",
        "/steps/5/correlateBy",
        "Claim-No",
        "wait",
    ),
    (
        "workflow",
        _wf(_both(_with_task_type(), _with_steps(_task_step(queue="Not A Queue")))),
        "value.queue",
        "/steps/5/queue",
        "Not A Queue",
        "ask",
    ),
    # A value with no {% … %}: the compiler would read its middle ("6." here).
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/5/amount", "486.00")),
        "expr.delimiters",
        "/steps/5/amount",
        "486.00",
        "approve",
    ),
    # The schema refuses one in an export or an override, with the same code.
    (
        "workflow",
        _wf(lambda d: _set(d, TOTALS + "/export/as", "486.00")),
        "expr.delimiters",
        TOTALS + "/export/as",
        "486.00",
        "totals",
    ),
    (
        "workflow",
        _wf(_with_task_type(override={"when": "true"})),
        "expr.delimiters",
        "/taskTypes/review/override/when",
        "true",
        None,
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/3/inputs", "{% $states.input %}")),
        "expr.states",
        "/steps/3/inputs",
        "{% $states.input %}",
        "assess",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/2/cases/0/when", "{% $states.x %}")),
        "expr.states",
        "/steps/2/cases/0/when",
        "{% $states.x %}",
        "route",
    ),
    (
        "workflow",
        _wf(
            _with_task_type(override={"when": "{% $states.x %}"}),
        ),
        "expr.states",
        "/taskTypes/review/override/when",
        "{% $states.x %}",
        None,
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/5/amount", "{% $output %}")),
        "expr.output",
        "/steps/5/amount",
        "{% $output %}",
        "approve",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/3/inputs", "{% {'Billed amount': $item} %}")),
        "expr.item",
        "/steps/3/inputs",
        "{% {'Billed amount': $item} %}",
        "assess",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/6/missing", "{% $output %}")),
        "expr.output",
        "/steps/6/missing",
        "{% $output %}",
        "decline",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/2/export/as", _merge("verdict"))),
        "export.reserved_key",
        "/steps/2/export/as",
        _merge("verdict"),
        "route",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/3/export/as", _merge("agentOutputs"))),
        "export.reserved_key",
        "/steps/3/export/as",
        _merge("agentOutputs"),
        "assess",
    ),
    # --- task types -----------------------------------------------------------------
    (
        "workflow",
        _wf(_with_task_type(questionnaire={"questions": []})),
        "task.no_questions",
        "/taskTypes/review/questionnaire",
        {"questions": []},
        None,
    ),
    (
        "workflow",
        _wf(
            _both(
                _with_task_type(sla_seconds=90000),
                _with_steps(_task_step(timeoutSeconds=3600)),
            )
        ),
        "task.sla_after_timeout",
        "/taskTypes/review/sla_seconds",
        90000,
        "ask",
    ),
    # --- actions, agents, JSON Schemas ----------------------------------------------
    (
        "workflow",
        _wf(
            _with_steps(
                {
                    "id": "send",
                    "type": "action",
                    "target": "ghost",
                    "payload": "{% 1 %}",
                    "payloadSchema": {"schema": {"type": 5}},
                }
            )
        ),
        "json_schema.invalid",
        "/steps/5/payloadSchema/schema",
        {"type": 5},
        "send",
    ),
    (
        "workflow",
        _wf(
            _both(
                lambda d: d.update(schemas={"out/v1.json": {"type": 5}}),
                _with_steps(_agent(output={"ref": "out/v1.json"})),
            )
        ),
        "json_schema.invalid",
        "/schemas/out~1v1.json",
        {"type": 5},
        "think",
    ),
    (
        "workflow",
        _wf(_with_steps(_agent(reads=["policy", "bill", "policy"]))),
        "agent.duplicate_read",
        "/steps/5/reads/2",
        "policy",
        "think",
    ),
    (
        "workflow",
        _wf(_with_steps(_agent(prompt="Read {{ bill }}"))),
        "agent.unknown_placeholder",
        "/steps/5/prompt",
        "Read {{ bill }}",
        "think",
    ),
    (
        "workflow",
        _wf(_with_steps(_agent(output={"schema": {"type": "string"}}))),
        "agent.output_not_object",
        "/steps/5/output/schema",
        {"type": "string"},
        "think",
    ),
    (
        "workflow",
        _wf(
            _with_steps(
                _agent(
                    output={
                        "schema": {
                            "type": "object",
                            "properties": {"ok": {}, "a/b": {"type": "string"}},
                        }
                    }
                )
            )
        ),
        "agent.output_property_name",
        "/steps/5/output/schema/properties/a~1b",
        {"type": "string"},
        "think",
    ),
    # --- triggers -------------------------------------------------------------------
    (
        "workflow",
        _wf(
            _with_triggers(
                _s3("a", "workflow-intake/a/"), _s3("a", "workflow-intake/b/")
            )
        ),
        "trigger.duplicate_id",
        "/triggers/1/id",
        "a",
        None,
    ),
    (
        "workflow",
        _wf(_with_triggers(_s3("a", "claims/"))),
        "trigger.prefix_outside_root",
        "/triggers/0/prefix",
        "claims/",
        None,
    ),
    (
        "workflow",
        _wf(_with_triggers(_s3("a", "workflow-intake/claims"))),
        "trigger.prefix_invalid",
        "/triggers/0/prefix",
        "workflow-intake/claims",
        None,
    ),
    (
        "workflow",
        _wf(
            _with_triggers(
                _s3("a", "workflow-intake/claims/"),
                _s3("b", "workflow-intake/claims/vet/"),
            )
        ),
        "trigger.prefix_overlap",
        "/triggers/1/prefix",
        "workflow-intake/claims/vet/",
        None,
    ),
    (
        "workflow",
        _wf(
            lambda d: (
                d.update(
                    input={
                        "schema": {
                            "type": "object",
                            "properties": {"policy_number": {"type": "string"}},
                        }
                    }
                ),
                _with_triggers(
                    _s3("a", "workflow-intake/a/", {"clam": {"from": "key"}})
                )(d),
            )
        ),
        "trigger.unknown_input",
        "/triggers/0/inputs/clam",
        {"from": "key"},
        None,
    ),
    (
        "workflow",
        _wf(
            lambda d: (
                d.update(
                    input={
                        "schema": {
                            "type": "object",
                            "properties": {"bill": {"type": "string"}},
                        }
                    }
                ),
                _with_triggers(
                    {
                        **_s3("a", "workflow-intake/a/"),
                        "body": {"documents": ["bill", "clam"]},
                    }
                )(d),
            )
        ),
        "trigger.unknown_input",
        "/triggers/0/body/documents/1",
        "clam",
        None,
    ),
    (
        "workflow",
        _wf(
            _with_triggers(
                {
                    **_s3("a", "workflow-intake/a/", {"bill": {"from": "object_uri"}}),
                    "body": {"documents": ["bill"]},
                }
            )
        ),
        "trigger.document_mapped",
        "/triggers/0/body/documents/0",
        "bill",
        None,
    ),
    (
        "workflow",
        _wf(_with_triggers({"id": "q", "kind": "sqs", "queue": "ghost"})),
        "ref.unknown_binding",
        "/triggers/0/queue",
        "ghost",
        None,
    ),
    (
        "workflow",
        _wf(
            lambda d: (
                d.update(
                    bindings={
                        "hook": {
                            "kind": "https",
                            "apiDestinationArn": "arn:aws:events:us-east-1:"
                            "111122223333:api-destination/hook",
                        }
                    }
                ),
                _with_triggers({"id": "q", "kind": "sqs", "queue": "hook"})(d),
            )
        ),
        "trigger.queue_not_sqs",
        "/triggers/0/queue",
        "hook",
        None,
    ),
    (
        "workflow",
        _wf(
            lambda d: (
                d.update(
                    bindings={
                        "intake": {
                            "kind": "sqs",
                            "queueArn": "arn:aws:sqs:us-east-1:111122223333:intake",
                        }
                    }
                ),
                _with_triggers(
                    {"id": "q", "kind": "sqs", "queue": "intake"},
                    {"id": "r", "kind": "sqs", "queue": "intake"},
                )(d),
            )
        ),
        "trigger.duplicate_queue",
        "/triggers/1/queue",
        "intake",
        None,
    ),
    # --- lookups --------------------------------------------------------------------
    (
        "workflow",
        _wf(_with_steps(_record_lookup())),
        "lookup.prefix_outside_root",
        "/steps/5/prefix",
        ABSENT,
        "read_load",
    ),
    (
        "workflow",
        _wf(_with_steps(_record_lookup(prefix="workflow-intake/loads/"))),
        "lookup.prefix_outside_root",
        "/steps/5/prefix",
        "workflow-intake/loads/",
        "read_load",
    ),
    (
        "workflow",
        _wf(_with_steps(_record_lookup(prefix="workflow-records/loads"))),
        "lookup.prefix_invalid",
        "/steps/5/prefix",
        "workflow-records/loads",
        "read_load",
    ),
    (
        "workflow",
        _wf(lambda d: _set(d, "/steps/0/prefix", "workflow-records/policies/")),
        "lookup.unused_prefix",
        "/steps/0/prefix",
        "workflow-records/policies/",
        "policy",
    ),
    # --- rule sets ------------------------------------------------------------------
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/accumulators/limit/term", "reimbursement_rate")),
        "accumulator.term_not_money",
        "/accumulators/limit/term",
        "reimbursement_rate",
        None,
    ),
    (
        "ruleSet",
        _rs(_both(_computed("annual_limit"), _with_decision("annual_limit"))),
        "accumulator.term_computed",
        "/accumulators/limit/term",
        "annual_limit",
        None,
    ),
    # --- rule set terms (parameters) -------------------------------------------------
    (
        "ruleSet",
        _rs(lambda d: d["terms"].update({"Bad-Name": _term()})),
        "term.name",
        "/terms/Bad-Name",
        _term(),
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _delete(d, "/terms/annual_limit/value")),
        "term.missing_value",
        "/terms/annual_limit/value",
        ABSENT,
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _delete(d, "/terms/reimbursement_rate/cite")),
        "term.missing_cite",
        "/terms/reimbursement_rate/cite",
        ABSENT,
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/terms/annual_limit/cite/section", " ")),
        "term.missing_cite",
        "/terms/annual_limit/cite/section",
        " ",
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/terms/reimbursement_rate/source", "owner")),
        "term.missing_note",
        "/terms/reimbursement_rate/note",
        ABSENT,
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/terms/annual_limit/source", "lookup")),
        "term.missing_lookup",
        "/terms/annual_limit/lookup",
        ABSENT,
        None,
    ),
    (
        "ruleSet",
        _rs(_looked_up("annual_limit", "claims", "declarations.annual_limit")),
        "term.lookup_service",
        "/terms/annual_limit/lookup/service",
        "claims",
        None,
    ),
    (
        "ruleSet",
        _rs(_looked_up("annual_limit", "policy", "declarations..annual_limit")),
        "term.lookup_field",
        "/terms/annual_limit/lookup/field",
        "declarations..annual_limit",
        None,
    ),
    (
        "ruleSet",
        _rs(
            _both(
                _computed("days_since_treatment"),
                lambda d: _set(d, "/terms/days_since_treatment/value", 3),
                _with_decision("days_since_treatment"),
            )
        ),
        "term.computed_value",
        "/terms/days_since_treatment/value",
        3,
        None,
    ),
    (
        "ruleSet",
        _rs(
            _both(
                _computed("days_since_treatment"),
                lambda d: _delete(d, "/terms/days_since_treatment/expression"),
                _with_decision("days_since_treatment"),
            )
        ),
        "term.missing_expression",
        "/terms/days_since_treatment/expression",
        ABSENT,
        None,
    ),
    (
        "ruleSet",
        _rs(_computed("days_since_treatment")),
        "term.missing_decision",
        "/terms/days_since_treatment",
        {
            "type": "integer",
            "source": "computed",
            "expression": "Date received - Date of service",
        },
        None,
    ),
    (
        "ruleSet",
        _rs(lambda d: _set(d, "/terms/reimbursement_rate/expression", "90")),
        "term.unused_member",
        "/terms/reimbursement_rate/expression",
        "90",
        None,
    ),
    (
        "ruleSet",
        _rs(
            lambda d: _set(
                d,
                "/terms/annual_limit/lookup",
                {"service": "policy", "field": "declarations.annual_limit"},
            )
        ),
        "term.unused_member",
        "/terms/annual_limit/lookup",
        {"service": "policy", "field": "declarations.annual_limit"},
        None,
    ),
    (
        "ruleSet",
        _rs(_looked_up("deductible_annual", "policy", "declarations.deductible")),
        "term.override_source",
        "/declarationsOverride/0",
        "deductible_annual",
        None,
    ),
    # --- DMN guard findings ---------------------------------------------------------
    (
        "ruleSet",
        _rs(lambda d: d["dmn"].update({"bad/m": model("malicious/external-feel.dmn")})),
        "dmn.EXTERNAL_FUNCTION",
        "/dmn/bad~1m",
        model("malicious/external-feel.dmn"),
        None,
    ),
    (
        "workflow",
        _wf(lambda d: d.update(models={"m": "<not xml"})),
        "dmn.NOT_XML",
        "/models/m",
        "<not xml",
        None,
    ),
    (
        "workflow",
        _wf(lambda d: d.update(models={"cover": NAMELESS_MODEL})),
        "dmn.NO_MODEL_NAME",
        "/models/cover",
        NAMELESS_MODEL,
        None,
    ),
    (
        "workflow",
        _wf(
            lambda d: d.update(
                models={"a": model("payable.dmn"), "b": model("payable.dmn")}
            )
        ),
        "dmn.DUPLICATE_MODEL_NAME",
        "/models/b",
        model("payable.dmn"),
        None,
    ),
]


def _single(issues, code):
    matching = [i for i in issues if i.code == code]
    assert len(matching) == 1, (code, [i.to_dict() for i in issues])
    return matching[0]


@pytest.mark.parametrize(
    "kind, document, code, path, landing, step_id",
    CASES,
    ids=[f"{c[2]}:{c[3]}" for c in CASES],
)
def test_the_pointer_lands_on_the_offending_member(
    kind, document, code, path, landing, step_id
):
    posted = copy.deepcopy(document)
    issues = validate_document_issues(kind, document)
    issue = _single(issues, code)
    assert issue.path == path
    assert _landing(posted, issue.path) == landing
    assert issue.step_id == step_id
    assert issue.code in CODES
    # One issue per problem, in the same order, with the same text.
    assert [i.message for i in issues] == validate_document(kind, document)
    assert document == posted, "validation must not change the document"


def test_requires_issues_point_at_the_terms_and_the_decision_has_no_location():
    data = rule_set()
    parsed = RuleSet.model_validate(data)
    requires = Requirements(
        terms={"ghost": "money", "annual_limit": "percent"}, decisions=["Nope"]
    )
    issues = rule_set_issues(parsed, requires)
    missing = _single(issues, "requires.missing_term")
    assert missing.path == "/terms/ghost"
    assert _landing(data, missing.path) is ABSENT
    typed = _single(issues, "requires.term_type")
    assert typed.path == "/terms/annual_limit/type"
    assert resolve(data, typed.path) == "money"
    # The decision check runs only when the terms are satisfied, and has no location.
    issues = rule_set_issues(parsed, Requirements(decisions=["Nope"]))
    decision = _single(issues, "requires.missing_decision")
    assert decision.path == ""
    assert [i.message for i in issues] == validate_rule_set(
        parsed, Requirements(decisions=["Nope"])
    )


def test_every_code_is_exercised_and_every_dmn_finding_has_a_code():
    exercised = {case[2] for case in CASES} | {
        "requires.missing_term",
        "requires.term_type",
        "requires.missing_decision",
    }
    source = Path(dmn_guard.__file__).read_text(encoding="utf-8")
    finding_codes = set(re.findall(r'Finding\(\s*name,\s*"([A-Z_]+)"', source))
    assert finding_codes, "the scan of dmn_guard found no finding codes"
    assert {c for c in CODES if c.startswith("dmn.")} == {
        f"dmn.{c}" for c in finding_codes
    }
    # schema.invalid is the fallback for a pydantic error type no other code names.
    untested = set(CODES) - exercised - {"schema.invalid"}
    assert {c for c in untested if not c.startswith("dmn.")} == set()


def test_a_document_that_is_not_an_object_has_the_empty_pointer():
    issues = validate_document_issues("workflow", [])  # type: ignore[arg-type]
    assert [(i.path, i.code) for i in issues] == [("", "schema.type")]


def test_every_issue_of_a_badly_broken_definition_resolves():
    """Many problems at once, in fork branches too: every pointer lands in the
    document, or names an absent member of an object that is there."""
    data = claim_definition()
    _set(data, TOTALS + "/next", "nowhere")
    _set(data, COVER + "/export/as", _merge("totals"))
    _set(data, "/steps/2/cases/0/then", "nowhere")
    _set(data, "/steps/3/inputs", "{% $states %}")
    data["refer"] = "nowhere"
    issues = validate_document_issues("workflow", data)
    assert len(issues) == 5
    for issue in issues:
        _landing(data, issue.path)
    assert [i.message for i in issues] == problems_of("workflow", data)[1]


def test_to_dict_is_the_wire_shape():
    data = _wf(lambda d: _set(d, "/steps/2/cases/0/then", "nowhere"))
    (issue,) = validate_document_issues("workflow", data)
    assert issue.to_dict() == {
        "path": "/steps/2/cases/0/then",
        "code": "ref.unknown_step",
        "message": "step 'route' cases[covered].then names 'nowhere', which is not a "
        "step in the same sequence",
        "stepId": "route",
    }
    data = _wf(lambda d: d.update(refer="nowhere"))
    (issue,) = validate_document_issues("workflow", data)
    assert "stepId" not in issue.to_dict()


# --- expression members --------------------------------------------------------------

#: The pattern the published schema gives a member that holds a JSONata expression.
EXPRESSION_PATTERN = r"^\{%[\s\S]*%\}$"


def _expression_members() -> list[tuple[str, str]]:
    """``(object, member)`` for each member the published idp-workflow/1 schema gives
    the expression pattern, such as ``("VerdictStep", "amount")``."""
    out = []
    for name, schema in json_schemas()["idp-workflow-1"]["$defs"].items():
        for member, spec in (schema.get("properties") or {}).items():
            patterns = [s.get("pattern") for s in [spec, *spec.get("anyOf", [])]]
            if EXPRESSION_PATTERN in patterns:
                out.append((name, member))
    return sorted(out)


EXPRESSION_MEMBERS = _expression_members()

#: Where ``_every_expression()`` holds an object of each kind with expression members.
HOLDERS = {
    "LookupStep": "/steps/0",
    "SwitchCase": "/steps/2/cases/0",
    "Export": "/steps/2/export",
    "DecisionStep": "/steps/3",
    "AccumulateStep": "/steps/4",
    "RunProfileStep": "/steps/5",
    "HumanTaskStep": "/steps/6",
    "ActionStep": "/steps/7",
    "VerdictStep": "/steps/8",
    "TaskOverride": "/taskTypes/review/override",
}


def _every_expression() -> dict:
    """The claim workflow with a step of each type that has expression members, and
    those members, optional ones too, written as valid expressions."""
    data = claim_definition()
    _set(data, "/steps/3/forEach", "{% $input.lines %}")
    _with_task_type(override={"when": "{% $output.answers.ok = true %}"})(data)
    data["bindings"] = {
        "q": {"kind": "sqs", "queueArn": "arn:aws:sqs:us-east-1:111122223333:q"}
    }
    _with_steps(
        {
            "id": "read",
            "type": "run_profile",
            "profile": "vet-bill",
            "document": "{% $input.claim_packet %}",
        },
        _task_step(context="{% {'billed': $input.billed} %}"),
        {"id": "send", "type": "action", "target": "q", "payload": "{% $context %}"},
    )(data)
    return data


def test_the_published_schema_marks_the_expression_members():
    assert {
        ("AccumulateStep", "deltas"),
        ("ActionStep", "payload"),
        ("DecisionStep", "forEach"),
        ("DecisionStep", "inputs"),
        ("Export", "as"),
        ("HumanTaskStep", "context"),
        ("LookupStep", "args"),
        ("RunProfileStep", "document"),
        ("SwitchCase", "when"),
        ("TaskOverride", "when"),
        ("VerdictStep", "amount"),
        ("VerdictStep", "reasons"),
    } <= set(EXPRESSION_MEMBERS)


def test_valid_expressions_in_the_expression_members_validate():
    assert validate_document_issues("workflow", _every_expression()) == []


@pytest.mark.parametrize(
    "holder, member",
    EXPRESSION_MEMBERS,
    ids=[f"{h}.{m}" for h, m in EXPRESSION_MEMBERS],
)
def test_every_expression_member_refuses_a_bare_value(holder, member):
    """Only the schema's pattern said so before: ``"amount": "486.00"`` validated, and
    compiled to the JSONata ``6.``, the characters between its first and last two."""
    assert holder in HOLDERS, f"give _every_expression a {holder} and add it to HOLDERS"
    data = _every_expression()
    path = f"{HOLDERS[holder]}/{member}"
    _set(data, path, "486.00")
    issues = validate_document_issues("workflow", data)
    assert [(i.code, i.path) for i in issues] == [("expr.delimiters", path)]


def test_a_bare_value_is_not_also_checked_for_what_its_middle_reads():
    data = _wf(
        lambda d: _set(d, "/steps/2/cases/0/when", "$context.ok and $states.input.ok")
    )
    issues = validate_document_issues("workflow", data)
    assert [(i.code, i.path, i.step_id) for i in issues] == [
        ("expr.delimiters", "/steps/2/cases/0/when", "route")
    ]
    assert issues[0].message == (
        "step 'route' cases[covered].when is not a JSONata expression written {% … %}"
    )


@pytest.mark.parametrize(
    "value, refused",
    [
        ("{% 486.00 %}", False),
        ("{%486.00%}", False),
        ("{%\n  486.00\n%}", False),
        ("", True),
        (" {% 486.00 %}", True),
        ("{% 486.00 %} ", True),
        ("{% 486.00", True),
        ("486.00 %}", True),
        ("{%}", True),
    ],
)
def test_an_expression_has_nothing_outside_its_delimiters(value, refused):
    """As the published schema's pattern says: nothing outside the delimiters."""
    data = _wf(lambda d: _set(d, "/steps/5/amount", value))
    codes = [i.code for i in validate_document_issues("workflow", data)]
    assert codes == (["expr.delimiters"] if refused else [])


# --- describing DMN models -----------------------------------------------------------


def test_describe_lists_each_decision_with_the_inputs_it_needs(payable_model):
    described = dmn_guard.describe_models({"payable": payable_model})
    decisions = {d["name"]: d for d in described["payable"]["decisions"]}
    assert list(decisions) == dmn_guard.decision_names(payable_model)
    assert decisions["Payable amount"] == {
        "name": "Payable amount",
        "typeRef": "number",
        "inputs": [
            {"name": "Billed amount", "typeRef": "number"},
            {"name": "Deductible remaining", "typeRef": "number"},
            {"name": "Reimbursement rate", "typeRef": "number"},
            {"name": "Limit remaining", "typeRef": "number"},
        ],
    }
    assert decisions["Coverage"] == {
        "name": "Coverage",
        "typeRef": "",
        "inputs": [{"name": "Category", "typeRef": "string"}],
        "outputs": [
            {"name": "covered", "typeRef": "boolean"},
            {"name": "sublimit", "typeRef": "number"},
        ],
    }
    assert decisions["Days since service"]["inputs"] == [
        {"name": "Date of service", "typeRef": "date"}
    ]


DMN15 = "https://www.omg.org/spec/DMN/20230324/MODEL/"


def test_describe_follows_a_requirement_into_an_imported_model():
    base = (
        f'<definitions xmlns="{DMN15}" id="b" name="base" namespace="urn:base">'
        '<inputData id="age" name="Age"><variable name="Age" typeRef="number"/></inputData>'
        "</definitions>"
    )
    user = (
        f'<definitions xmlns="{DMN15}" id="u" name="user" namespace="urn:user">'
        f'<import namespace="urn:base" name="base" importType="{DMN15}"/>'
        '<inputData id="name" name="Name"><variable name="Name" typeRef="string"/></inputData>'
        '<decision id="d" name="Adult"><variable name="Adult" typeRef="boolean"/>'
        '<informationRequirement><requiredInput href="urn:base#age"/></informationRequirement>'
        '<informationRequirement><requiredInput href="#name"/></informationRequirement>'
        "<literalExpression><text>base.Age &gt;= 18</text></literalExpression></decision>"
        "</definitions>"
    )
    described = dmn_guard.describe_models({"base": base, "user": user})
    assert described["base"] == {"decisions": []}
    assert described["user"]["decisions"] == [
        {
            "name": "Adult",
            "typeRef": "boolean",
            "inputs": [
                {"name": "Age", "typeRef": "number", "model": "base"},
                {"name": "Name", "typeRef": "string"},
            ],
        }
    ]


def test_an_unreadable_model_is_described_with_no_decisions():
    assert dmn_guard.describe_models({"m": "<not xml", "e": ""}) == {
        "m": {"decisions": []},
        "e": {"decisions": []},
    }
