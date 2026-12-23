# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared fixtures for the runtime tests: moto tables, a claim workflow that uses every
executable step type (and a variant with a decision over a list), its rule set and
policy, an engine that answers with the DMN engine's recorded responses, the host's
review queues a human task meets, and a stub
Step Functions client."""

from __future__ import annotations

import copy
import io
import json
from decimal import Decimal
from typing import Any, Optional
from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from idp_common.decision_tables.kie import KieEngine
from idp_common.review_queues.api_models import CreateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.keys import case_item_key
from idp_common.review_queues.models import CallerContext
from idp_common.review_queues.queue_defs import DEFAULT_REJECT_REASONS
from idp_common.review_queues.results import case_result_key
from idp_common.review_queues.service import (
    ReviewQueueService,
    create_case_item_service,
)
from idp_common.workflows.documents import DocumentSignal, TaskTokens, s3_json_reader
from idp_common.workflows.metrics import METRICS, WorkflowMetrics

from .conftest import golden, model

STEP_FUNCTION_ARN = "arn:${Partition}:lambda:${Region}:${AccountId}:function:${StackName}-workflow-steps"
ARN_PREFIX = "arn:aws-test:states:us-east-1:111122223333:stateMachine:"


def make_table(resource: Any, name: str, gsi: bool = False) -> Any:
    attrs = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    kwargs: dict[str, Any] = dict(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attrs,
        BillingMode="PAY_PER_REQUEST",
    )
    if gsi:
        attrs += [
            {"AttributeName": "wfIndexPk", "AttributeType": "S"},
            {"AttributeName": "wfIndexSk", "AttributeType": "S"},
        ]
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "WorkflowCases",
                "KeySchema": [
                    {"AttributeName": "wfIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ]
    return resource.create_table(**kwargs)


def rule_set() -> dict[str, Any]:
    cite = {"section": "2.1", "page": 3}
    return {
        "schema": "idp-ruleset/1",
        "id": "hpm",
        "policyForm": "HPM-COMPLETE-2026",
        "terms": {
            "deductible_annual": {"type": "money", "value": "100.00", "cite": cite},
            "annual_limit": {"type": "money", "value": "15000.00", "cite": cite},
            "reimbursement_rate": {"type": "percent", "value": "90", "cite": cite},
        },
        "dmn": {"claim-assessment": model("payable.dmn")},
        "declarationsOverride": ["deductible_annual"],
        "accumulators": {
            "deductible": {"term": "deductible_annual"},
            "limit": {"term": "annual_limit"},
        },
    }


def decision_model(*names: str) -> str:
    """A small DMN model with one literal decision per name, each answering 1."""
    decisions = "".join(
        f'<decision id="d{i}" name="{name}">'
        f'<variable id="v{i}" name="{name}" typeRef="number"/>'
        f'<literalExpression id="e{i}"><text>1</text></literalExpression></decision>'
        for i, name in enumerate(names)
    )
    return (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" '
        'id="computed" name="computed" namespace="urn:idp:workflows:test:computed">'
        f"{decisions}</definitions>"
    )


def parameters_rule_set() -> dict[str, Any]:
    """A rule set with a parameter of every source: the deductible is looked up from
    the policy's declarations (default $100), the reimbursement rate is from the
    policy, the large-claim threshold is the owner's, the filing window is looked up
    with a default the record does not replace, and days since treatment is computed."""
    return {
        "schema": "idp-ruleset/1",
        "id": "hpm-params",
        "policyForm": "HPM-COMPLETE-2026",
        "terms": {
            "deductible_annual": {
                "type": "money",
                "value": "100.00",
                "label": "Annual deductible",
                "source": "lookup",
                "lookup": {
                    "service": "policy",
                    "field": "declarations.deductible_annual",
                },
                "cite": {"doc": "policy", "section": "2.1", "page": 2},
            },
            "annual_limit": {
                "type": "money",
                "value": "15000.00",
                "label": "Annual limit",
                "cite": {"section": "2.3"},
            },
            "reimbursement_rate": {
                "type": "percent",
                "value": "90",
                "label": "Reimbursement rate",
                "cite": {"section": "2.2", "quote": "We pay 90%."},
            },
            "large_claim_review_over": {
                "type": "money",
                "value": "5000.00",
                "label": "Large claims go to an adjuster above",
                "source": "owner",
                "note": "Internal practice: a second look at large payouts.",
                "setBy": "owner@example.com",
                "setAt": "2026-12-07T20:00:00Z",
            },
            "filing_window_days": {
                "type": "integer",
                "value": 90,
                "label": "Days allowed to send a claim",
                "source": "lookup",
                "lookup": {"service": "policy", "field": "declarations.filing_days"},
            },
            "days_since_treatment": {
                "type": "integer",
                "label": "Days from treatment to claim",
                "source": "computed",
                "expression": "Date received - Date of service",
            },
        },
        "dmn": {
            "claim-assessment": model("payable.dmn"),
            "computed": decision_model("days_since_treatment"),
        },
        "accumulators": {
            "deductible": {"term": "deductible_annual"},
            "limit": {"term": "annual_limit"},
        },
    }


def policy(**overrides: Any) -> dict[str, Any]:
    record = {
        "policyNumber": "HPM-1",
        "insured": {"id": "pet-1", "name": "Biscuit"},
        "holder": {"name": "A. Holder"},
        "startDate": "2026-01-01",
        "endDate": "2026-12-31",
        "status": "active",
        "policyFormId": "HPM-COMPLETE-2026",
        "declarations": {"deductible_annual": "250.00"},
        "ruleSet": {"id": "hpm", "revision": 1},
    }
    record.update(overrides)
    return record


def claim_definition() -> dict[str, Any]:
    """A small definition with every executable step type: lookup (policy and
    accumulator), fork, decision, switch with an export, accumulate and verdict."""
    return {
        "schema": "idp-workflow/1",
        "id": "claim",
        "name": "Claim",
        "identifiers": ["policy_number"],
        "steps": [
            {
                "id": "policy",
                "type": "lookup",
                "title": "Find the policy",
                "service": "policy",
                "args": "{% {'policyNumber': $input.policy_number} %}",
                "export": {"as": "{% $merge([$context, {'policy': $output}]) %}"},
            },
            {
                "id": "gather",
                "type": "fork",
                "branches": [
                    {
                        "name": "totals",
                        "steps": [
                            {
                                "id": "totals",
                                "type": "lookup",
                                "service": "accumulator",
                                "args": "{% {'policyNumber': $context.policy.policyNumber, 'on': $input.date_of_service} %}",
                                "export": {
                                    "as": "{% $merge([$context, {'totals': $output.accumulators}]) %}"
                                },
                            }
                        ],
                    },
                    {
                        "name": "cover",
                        "steps": [
                            {
                                "id": "cover",
                                "type": "decision",
                                "model": "ruleset:claim-assessment",
                                "decisions": ["Coverage"],
                                "required": ["Coverage"],
                                "inputs": "{% {'Category': $input.category} %}",
                                "export": {
                                    "as": "{% $merge([$context, {'coverage': $output.Coverage}]) %}"
                                },
                            }
                        ],
                    },
                ],
            },
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "covered",
                        "when": "{% $context.coverage.covered = true %}",
                        "then": "assess",
                    }
                ],
                "default": "decline",
                "export": {"as": "{% $merge([$context, {'routed': true}]) %}"},
            },
            {
                "id": "assess",
                "type": "decision",
                "model": "ruleset:claim-assessment",
                "decisions": ["Payable amount"],
                "required": ["Payable amount"],
                "inputs": "{% {'Billed amount': $input.billed, 'Deductible remaining': $context.totals.deductible.remaining, 'Reimbursement rate': $context.policy.terms.reimbursement_rate, 'Limit remaining': $context.totals.limit.remaining} %}",
                "export": {
                    "as": "{% $merge([$context, {'payable': $output.'Payable amount'}]) %}"
                },
            },
            {
                "id": "apply",
                "type": "accumulate",
                "deltas": "{% {'deductible': $context.decisions.assess.'Deductible applied', 'limit': $context.payable, 'wellness': '0'} %}",
                "next": "approve",
            },
            {
                "id": "approve",
                "type": "verdict",
                "verdict": "approve",
                "label": "Approve",
                "amount": "{% $context.payable %}",
                "reasons": "{% [{'text': 'Covered under the policy'}] %}",
            },
            {"id": "decline", "type": "verdict", "verdict": "decline"},
        ],
    }


def hold_definition() -> dict[str, Any]:
    """The claim workflow with a hold: a claim whose inputs list what it still needs
    (``needs``) is held, and the hold's ``missing`` names those items."""
    definition = claim_definition()
    definition["steps"][2]["cases"].insert(
        0,
        {"name": "incomplete", "when": "{% $exists($input.needs) %}", "then": "hold"},
    )
    definition["steps"].append(
        {
            "id": "hold",
            "type": "verdict",
            "verdict": "hold",
            "label": "Waiting for documents",
            "reasons": "{% [{'text': 'Send the documents the claim lacks'}] %}",
            "missing": "{% $input.needs %}",
        }
    )
    return definition


#: What a claim held by ``hold_definition`` needs: one item names what requires it.
HOLD_NEEDS = [
    {"item": "itemised invoice"},
    {"item": "referral letter", "required_by": "Coverage"},
]


CLAIM_INPUTS = {
    "policy_number": "HPM-1",
    "date_of_service": "2026-03-04",
    "billed": "640",
    "category": "dental_illness",
}


def record_rule_set_definition() -> dict[str, Any]:
    """A claim workflow whose rule set comes from a record rather than a policy: the
    clinic's record names it, and a decision reads its model with the record's terms."""
    return {
        "schema": "idp-workflow/1",
        "id": "claim",
        "name": "Claim",
        "steps": [
            {
                "id": "clinic",
                "type": "lookup",
                "service": "record",
                "prefix": "workflow-records/clinics/",
                "args": "{% {'id': $input.clinic_id} %}",
                "export": {"as": "{% $merge([$context, {'clinic': $output}]) %}"},
            },
            {
                "id": "cover",
                "type": "decision",
                "model": "ruleset:claim-assessment",
                "decisions": ["Coverage"],
                "required": ["Coverage"],
                "inputs": "{% {'Category': $input.category, 'Parameters': $context.clinic.terms} %}",
                "export": {
                    "as": "{% $merge([$context, {'coverage': $output.Coverage}]) %}"
                },
            },
            {"id": "approve", "type": "verdict", "verdict": "approve"},
        ],
    }


def for_each_definition() -> dict[str, Any]:
    """``claim_definition`` with ``lines`` between the route and the assessment: a
    decision with forEach that works out the payable amount of each of ``$input.lines``
    and exports the list as ``linePayable``."""
    definition = claim_definition()
    definition["steps"][2]["cases"][0]["then"] = "lines"
    definition["steps"].insert(
        3,
        {
            "id": "lines",
            "type": "decision",
            "title": "Assess each line",
            "model": "ruleset:claim-assessment",
            "decisions": ["Payable amount"],
            "required": ["Payable amount"],
            "forEach": "{% $input.lines %}",
            "inputs": "{% {'Billed amount': $item.billed, 'Deductible remaining': $context.totals.deductible.remaining, 'Reimbursement rate': $context.policy.terms.reimbursement_rate, 'Limit remaining': $context.totals.limit.remaining} %}",
            "export": {
                "as": "{% $merge([$context, {'linePayable': $output.'Payable amount'}]) %}"
            },
        },
    )
    return definition


class GoldenEngine:
    """Answers each engine request with the recorded response for the decisions it asks
    for (the engine's own golden files), and keeps the requests."""

    def __init__(self, by_decisions: Optional[dict[tuple[str, ...], str]] = None):
        self.by_decisions = by_decisions or {
            ("Coverage",): "coverage-dental",
            ("Payable amount",): "claim-b-complete",
        }
        self.requests: list[dict] = []
        self.fail_with: Optional[Exception] = None

    def __call__(self, request: dict) -> dict:
        self.requests.append(request)
        if self.fail_with is not None:
            raise self.fail_with
        if request.get("action") == "validate":
            return {"ok": True, "models": []}
        name = self.by_decisions[tuple(request.get("decisions") or ())]
        return copy.deepcopy(golden(name)["response"])

    def engine(self) -> KieEngine:
        return KieEngine(invoke=self)


class ReviewDesk:
    """The host's review queues as a human task meets them, in moto: the review table
    with queues asking the questions given, a Reviewer who works their items, the
    Output bucket a result is written to, and the document signal that reads it and
    resumes the step. Build it inside ``mock_aws``; ``items`` is what the step
    function writes review items with."""

    PERSON = CallerContext(
        reviewer_key="r@example.com",
        email="r@example.com",
        groups=frozenset({"Reviewer"}),
    )

    def __init__(self, monkeypatch, cases, callbacks, queues: dict[str, Any]) -> None:
        from tests.unit.review_queues._table import create_review_table

        monkeypatch.setenv("HITL_TABLE_NAME", create_review_table())
        self.items = create_case_item_service()
        store = self.items.store
        self.service = ReviewQueueService(
            store,
            QueueDirectory(store.queue_defs),
            notifier=MagicMock(),
            s3=self,
            output_bucket="out",
        )
        self.admin = CallerContext(
            reviewer_key="admin@example.com",
            email="admin@example.com",
            groups=frozenset({"Admin"}),
            is_admin=True,
        )
        for queue, questionnaire in queues.items():
            self.service.create_queue(
                self.admin, CreateQueueArgs(id=queue, questionnaire=questionnaire)
            )
        self.objects: dict[str, str] = {}
        self.signal = DocumentSignal(
            cases=cases,
            tokens=TaskTokens(callbacks),
            tracking=lambda key: None,
            read_json=s3_json_reader(self),
            output_bucket="out",
        )

    # The Output bucket: the review queues write to it and the signal reads it.
    def write_content(self, content, bucket, key, content_type=None, **_):
        self.objects[key] = content

    def get_object(self, *, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key].encode())}

    def item(self, case_id: str, step_id: str) -> Any:
        return self.items.store.get_item(case_item_key(case_id, step_id))

    def content(self, case_id: str, step_id: str) -> list[dict[str, Any]]:
        """The content parts the step's item shows."""
        item = self.item(case_id, step_id)
        return self.items.store.get_content(item.doc_key, item.cycle_id)

    def answer(
        self,
        case_id: str,
        step_id: str,
        answers: Any,
        *,
        reject: bool = False,
        drafts: Any = None,
    ) -> str:
        """The Reviewer claims the step's item and submits (or rejects) it, with
        ``drafts`` when given, and the result's Object Created event reaches the
        signal; returns its outcome."""
        item = self.item(case_id, step_id)
        self.service.claim(self.PERSON, item.doc_key, item.cycle_id)
        if reject:
            reason = DEFAULT_REJECT_REASONS[0]
            self.service.reject(
                self.PERSON,
                item.doc_key,
                item.cycle_id,
                reason,
                answers=answers,
                drafts=drafts,
            )
        else:
            self.service.complete(
                self.PERSON, item.doc_key, item.cycle_id, answers=answers, drafts=drafts
            )
        return self.deliver(item)

    def deliver(self, item: Any) -> str:
        """The Object Created event of ``item``'s result, again if need be."""
        return self.signal.on_object("out", case_result_key(item))


class LineEngine(GoldenEngine):
    """``GoldenEngine``, answering ``Payable amount`` from each request as payable.dmn
    works it out, less its rounding to the cent: the bill less the deductible it uses,
    times the rate, at most the limit remaining. A request with no bill gets the
    recorded missing-input answer, one whose bill is text the recorded FEEL error, and
    one for ``fail_on`` an error."""

    def __init__(self, fail_on: Optional[Decimal] = None) -> None:
        super().__init__()
        self.fail_on = fail_on

    def __call__(self, request: dict) -> dict:
        if tuple(request.get("decisions") or ()) != ("Payable amount",):
            return super().__call__(request)
        self.requests.append(request)
        context = request["context"]
        billed = context.get("Billed amount")
        if not isinstance(billed, Decimal):
            name = "missing-billed-amount" if billed is None else "feel-error"
            return copy.deepcopy(golden(name)["response"])
        if billed == self.fail_on:
            raise RuntimeError("engine unavailable")
        applied = min(billed, context["Deductible remaining"])
        reimbursed = (billed - applied) * context["Reimbursement rate"] / 100
        payable = min(reimbursed, context["Limit remaining"]).normalize()
        decisions = [
            {"name": "Deductible applied", "status": "SUCCEEDED", "result": applied},
            {"name": "Payable amount", "status": "SUCCEEDED", "result": payable},
        ]
        return {"ok": True, "decisions": decisions, "trace": []}


class StubStepFunctions:
    """The four Step Functions calls the runtime makes, in memory."""

    def __init__(self) -> None:
        self.machines: dict[str, dict[str, Any]] = {}
        self.executions: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.fail_start: Optional[str] = None

    @staticmethod
    def _error(code: str, operation: str) -> ClientError:
        return ClientError({"Error": {"Code": code, "Message": code}}, operation)

    def describe_state_machine(self, stateMachineArn: str) -> dict[str, Any]:
        self.calls.append("describe")
        if stateMachineArn not in self.machines:
            raise self._error("StateMachineDoesNotExist", "DescribeStateMachine")
        return dict(self.machines[stateMachineArn])

    def create_state_machine(self, *, name: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("create")
        arn = ARN_PREFIX + name
        self.machines[arn] = {"stateMachineArn": arn, "name": name, **kwargs}
        return {"stateMachineArn": arn}

    def update_state_machine(self, *, stateMachineArn: str, **kwargs: Any) -> dict:
        self.calls.append("update")
        self.machines[stateMachineArn].update(kwargs)
        return {}

    def start_execution(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("start")
        if self.fail_start:
            raise self._error(self.fail_start, "StartExecution")
        self.executions.append(kwargs)
        return {
            "executionArn": kwargs["stateMachineArn"].replace(
                ":stateMachine:", ":execution:"
            )
            + ":"
            + kwargs["name"]
        }


def recorded_metrics(stack: str = "idp-test") -> tuple[WorkflowMetrics, list[dict]]:
    """An enabled metrics recorder whose EMF lines are parsed into the returned list."""
    lines: list[dict] = []
    return (
        WorkflowMetrics(
            stack_name=stack,
            enabled=True,
            write=lambda line: lines.append(json.loads(line)),
        ),
        lines,
    )


def emitted(lines: list[dict]) -> list[tuple[str, dict[str, str], Any]]:
    """Each EMF line as (metric name, its dimensions besides StackName, value)."""
    out = []
    for line in lines:
        (directive,) = line["_aws"]["CloudWatchMetrics"]
        ((metric,),) = [directive["Metrics"]]
        name = metric["Name"]
        dims = {k: line[k] for k in METRICS[name][0]}
        out.append((name, dims, line[name]))
    return out
