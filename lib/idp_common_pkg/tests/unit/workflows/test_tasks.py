# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Case-level human tasks: task types in a definition, the compiled wait, the step that
puts a task's review item in its queue, the item's result that resumes the step, and the
task operations on tasks kept in the case table, against moto tables (the review table
among them) and a stub Step Functions callback client."""

import copy
import json
from types import SimpleNamespace
from typing import Any, Optional

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from pydantic import ValidationError

from idp_common.review_queues.api_models import UpdateQueueArgs
from idp_common.review_queues.exceptions import ReviewConflict
from idp_common.review_queues.parts import content_parts
from idp_common.review_queues.questionnaire import Questionnaire
from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.compiler import REFER, compile, structural_problems
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.models import (
    WorkflowDefinition,
    parse_definition,
    unshipped_steps,
    validate_definition,
)
from idp_common.workflows.steps import SYSTEM, StepRunner, TaskRefused
from idp_common.workflows.tasks import (
    TaskNotFound,
    TaskStore,
    parse_task_id,
    task_id,
    waiting_on_task,
)

from .workflow_fixtures import ReviewDesk, emitted, recorded_metrics

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}), email="a@example.com")
REVIEWER = wf.Principal(
    "user", "sub-rev", frozenset({"Reviewer"}), email="r@example.com"
)
REVIEWER_2 = wf.Principal(
    "user", "sub-rev2", frozenset({"Reviewer"}), email="r2@example.com"
)
AUTHOR = wf.Principal(
    "user", "sub-author", frozenset({"Author"}), email="w@example.com"
)
VIEWER = wf.Principal(
    "user", "sub-viewer", frozenset({"Viewer"}), email="v@example.com"
)
NO_EMAIL = wf.Principal("user", "sub-fed", frozenset({"Admin"}))
SERVICE = wf.Principal("service", "aws:1:starter", roles=frozenset({"case-starter"}))
WHO = {"kind": "user", "id": "sub-admin"}

CONTEXT = (
    "{% [{'type': 'reason', 'text': 'Check the line items'},"
    " {'type': 'line_items', 'items': $input.items},"
    " {'type': 'draft', 'name': 'letter', 'label': 'Letter', 'text': 'Dear clinic',"
    " 'editable': true},"
    " {'type': 'prior_cases', 'items': []}] %}"
)


def task_definition() -> dict[str, Any]:
    return {
        "schema": "idp-workflow/1",
        "id": "review",
        "name": "Review",
        "taskTypes": {
            "approval": {
                "title": "Approve the claim",
                "queue": "adjusters",
                "content": ["reason", "line_items", "draft"],
                "sla_seconds": 3600,
                "questionnaire": {
                    "questions": [
                        {
                            "key": "approve",
                            "label": "Approve?",
                            "type": "yes_no",
                            "required": True,
                        },
                        {
                            "key": "why",
                            "label": "Why not?",
                            "type": "text",
                            "required": True,
                            "show_when": {
                                "question": "approve",
                                "operator": "is",
                                "values": [False],
                            },
                        },
                        {"label": "A note", "type": "text"},
                    ]
                },
            }
        },
        "steps": [
            {
                "id": "ask",
                "type": "human_task",
                "title": "Adjuster review",
                "taskType": "approval",
                "context": CONTEXT,
                "timeoutSeconds": 86400,
                "onTimeout": "late",
                "export": {"as": "{% $merge([$context, {'review': $output}]) %}"},
            },
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "yes",
                        "when": "{% $context.answers.ask.approve %}",
                        "then": "approve",
                    }
                ],
                "default": "decline",
            },
            {"id": "approve", "type": "verdict", "verdict": "approve"},
            {"id": "decline", "type": "verdict", "verdict": "decline"},
            {"id": "late", "type": "verdict", "verdict": "refer"},
        ],
    }


# --- the definition ------------------------------------------------------------------


def test_a_task_type_definition_validates_and_runs():
    parsed = parse_definition(task_definition())
    assert unshipped_steps(parsed) == {}
    questions = parsed.task_types["approval"].questionnaire.questions
    # The host validator generates a key from a label it was not given.
    assert [q.key for q in questions] == ["approve", "why", "a_note"]


def test_a_dangling_task_type_is_a_problem():
    data = task_definition()
    data["steps"][0]["taskType"] = "nope"
    problems = validate_definition(WorkflowDefinition.model_validate(data))
    assert any("taskType 'nope'" in p for p in problems)


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (
            lambda t: t["questionnaire"]["questions"].append(
                {"key": "x", "label": "X", "type": "choice"}
            ),
            "choice",
        ),
        (
            lambda t: t["questionnaire"]["questions"][1]["show_when"].update(
                question="a_note"
            ),
            "Show when",
        ),
        (lambda t: t.update(content=["reason", "video"]), "content"),
        (lambda t: t.update(queue="Adjusters"), "queue"),
    ],
)
def test_a_malformed_task_type_is_refused(mutate, needle):
    data = task_definition()
    mutate(data["taskTypes"]["approval"])
    with pytest.raises(ValidationError, match=needle):
        WorkflowDefinition.model_validate(data)


def test_task_type_problems_a_schema_cannot_see():
    data = task_definition()
    data["taskTypes"]["approval"]["questionnaire"] = {"questions": []}
    data["taskTypes"]["approval"]["sla_seconds"] = 90000
    data["steps"][0]["queue"] = "Not A Queue"
    problems = validate_definition(WorkflowDefinition.model_validate(data))
    assert any("no questions" in p for p in problems)
    assert any("later than the step's timeoutSeconds" in p for p in problems)
    assert any("not a review queue id" in p for p in problems)


def test_a_human_task_inside_a_fork_does_not_run_yet():
    data = task_definition()
    ask = data["steps"].pop(0)
    ask.pop("onTimeout")
    ask.pop("export")
    data["steps"].insert(
        0,
        {
            "id": "both",
            "type": "fork",
            "next": "route",
            "branches": [
                {"name": "a", "steps": [ask]},
                {
                    "name": "b",
                    "steps": [
                        {
                            "id": "b-switch",
                            "type": "switch",
                            "cases": [
                                {"name": "x", "when": "{% true %}", "then": "b-switch"}
                            ],
                        }
                    ],
                },
            ],
        },
    )
    parsed = WorkflowDefinition.model_validate(data)
    assert "fork 'both'" in unshipped_steps(parsed)["ask"]


# --- the compiled wait -----------------------------------------------------------------


def _states(definition=None):
    asl = compile(
        parse_definition(definition or task_definition()),
        step_function_arn="arn:aws-us-gov:lambda:us-gov-west-1:1:function:steps",
        state_machine_name="x",
    )
    assert structural_problems(asl) == []
    return asl["States"]


def test_a_human_task_waits_for_its_token():
    states = _states()
    ask = states["ask"]
    assert ask["Resource"] == ("arn:aws-us-gov:states:::lambda:invoke.waitForTaskToken")
    assert ask["TimeoutSeconds"] == 86400
    assert ask["Arguments"]["FunctionName"].endswith(":function:steps")
    payload = ask["Arguments"]["Payload"]
    assert payload["kind"] == "human_task"
    assert payload["taskToken"] == "{% $states.context.Task.Token %}"
    assert "$context.inputs.items" in payload["args"]
    assert "context" not in payload["step"]  # expressions travel in args only
    # Timeout first, then everything else to the error recorder.
    assert ask["Catch"][0] == {
        "ErrorEquals": ["States.Timeout"],
        "Next": "ask.timeout",
        "Output": "{% {'error': $states.errorOutput} %}",
    }
    assert ask["Catch"][1]["Next"] == "ask.error"
    # The answer lands in answers.<stepId>, as the case store's fold puts it.
    assign = ask["Assign"]["context"]
    assert (
        "{'answers': $merge([$context.answers, {'ask': $states.result.output.answers}])}"
        in assign
    )
    assert "'review': $states.result.output" in assign
    assert states["ask.timeout"]["Arguments"]["kind"] == "task_timeout"
    assert states["ask.timeout"]["Next"] == "late"
    assert states["ask.route"]["Default"] == REFER


def test_a_timeout_with_no_on_timeout_refers():
    data = task_definition()
    data["steps"][0].pop("onTimeout")
    data["steps"].pop()  # "late" is then unreachable
    assert _states(data)["ask.timeout"]["Next"] == REFER


def test_a_task_id_is_opaque_and_checked():
    value = task_id("c-1", "ask", 7)
    assert parse_task_id(value) == ("c-1", "ask", 7)
    for bad in ("", "tk-!!", "tk-" + "e30", "c-1", 5):
        with pytest.raises(TaskNotFound):
            parse_task_id(bad)


# --- the world ----------------------------------------------------------------------


def _cases_table(resource):
    attrs = [
        (name, "S")
        for name in (
            "PK",
            "SK",
            "wfIndexPk",
            "wfIndexSk",
            "allIndexPk",
            "taskIndexPk",
            "taskIndexSk",
        )
    ]

    def index(name, pk, sk, projection="KEYS_ONLY"):
        return {
            "IndexName": name,
            "KeySchema": [
                {"AttributeName": pk, "KeyType": "HASH"},
                {"AttributeName": sk, "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": projection},
        }

    return resource.create_table(
        TableName="cases",
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": n, "AttributeType": t} for n, t in attrs
        ],
        BillingMode="PAY_PER_REQUEST",
        GlobalSecondaryIndexes=[
            index("WorkflowCases", "wfIndexPk", "wfIndexSk"),
            index("AllCases", "allIndexPk", "wfIndexSk"),
            index("Tasks", "taskIndexPk", "taskIndexSk", "ALL"),
        ],
    )


def _plain_table(resource, name):
    return resource.create_table(
        TableName=name,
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


class StubCallbacks:
    """``SendTaskSuccess``, in memory."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail_with: Optional[str] = None

    def send_task_success(self, *, taskToken: str, output: str) -> dict:
        if self.fail_with:
            raise ClientError(
                {"Error": {"Code": self.fail_with, "Message": "x"}}, "SendTaskSuccess"
            )
        self.sent.append({"taskToken": taskToken, "output": json.loads(output)})
        return {}


#: The approval task type's questions, which its queue must ask.
QUESTIONS = task_definition()["taskTypes"]["approval"]["questionnaire"]


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        cases = CaseStore(_cases_table(resource))
        definitions = DefinitionStore(_plain_table(resource, "workflows"))
        draft = definitions.put_draft("workflow", task_definition(), author=WHO)
        assert draft["problems"] == []
        definitions.approve(
            "workflow",
            "review",
            1,
            approver=WHO,
            expected_updated_at=draft["updatedAt"],
        )
        callbacks = StubCallbacks()
        desk = ReviewDesk(monkeypatch, cases, callbacks, {"adjusters": QUESTIONS})
        yield SimpleNamespace(
            runner=StepRunner(cases, definitions, review_items=desk.items),
            api=wf.Api(
                cases=cases,
                definitions=definitions,
                tasks=TaskStore(cases.table),
                task_callbacks=callbacks,
            ),
            callbacks=callbacks,
            desk=desk,
        )


ITEMS = [{"description": "Dental", "amount": "640.00", "status": "unmapped"}]
PARTS = [
    {"type": "reason", "text": "Check the line items"},
    {"type": "line_items", "items": ITEMS},
    {
        "type": "draft",
        "name": "letter",
        "label": "Letter",
        "text": "Dear clinic",
        "editable": True,
    },
    {"type": "prior_cases", "items": []},
]


def _start(runner, test=False, identifiers=None):
    case, _ = runner.cases.start_case(
        workflow={"id": "review", "revision": 1},
        rule_set=None,
        inputs={"items": ITEMS},
        identifiers=identifiers or {},
        started_by=WHO,
        test=test,
    )
    return case["caseId"]


def _create(runner, case_id, token="tok-1", args=None):
    return runner.run(
        {
            "caseId": case_id,
            "stepId": "ask",
            "kind": "human_task",
            "step": {"type": "human_task", "taskType": "approval"},
            "args": args if args is not None else copy.deepcopy(PARTS),
            "context": fold(runner.cases.events(case_id)),
            "taskToken": token,
        }
    )


def _types(runner, case_id):
    return [e["type"] for e in runner.cases.events(case_id)]


def _waiting(world, test=False):
    """A case whose step ``ask`` waits on its review item: (case id, task id)."""
    case_id = _start(world.runner, test=test)
    return case_id, _create(world.runner, case_id)["output"]["taskId"]


def _seq(task):
    return parse_task_id(task)[2]


# --- the step that puts a review item in its queue ------------------------------------


def test_the_step_puts_a_review_item_in_its_queue_and_the_case_waits(world):
    case_id, tid = _waiting(world)
    item = world.desk.item(case_id, "ask")
    assert (item.state, item.queue, item.questionnaire_version) == (
        "OPEN",
        "adjusters",
        1,
    )
    subject = item.case
    assert (subject.workflow_id, subject.workflow_revision, subject.step_id) == (
        "review",
        1,
        "ask",
    )
    assert subject.correlation_id == tid == task_id(case_id, "ask", subject.seq)
    # The workflow's name, the step's title (else the type's), and the case's title:
    # a case with no identifiers is named by the end of its id.
    assert (subject.workflow_name, subject.step_title) == ("Review", "Adjuster review")
    assert subject.title == f"Case {case_id[-8:]}"
    assert subject.reason == "Check the line items"  # the reason part's text
    assert subject.due_at < subject.timeout_at and subject.test is False
    # The parts the task type declares, which Review Studio shows beside the questions.
    assert world.desk.content(case_id, "ask") == [
        {"type": "reason", "data": {"text": "Check the line items"}},
        {"type": "line_items", "data": {"items": ITEMS}},
        {
            "type": "draft",
            "data": {
                "name": "letter",
                "label": "Letter",
                "text": "Dear clinic",
                "editable": True,
            },
        },
    ]
    assert _types(world.runner, case_id)[-2:] == ["step_started", "task_created"]
    created = world.runner.cases.events(case_id)[-1]
    assert created["seq"] == subject.seq
    assert created["output"] == {
        "taskType": "approval",
        "queue": "adjusters",
        # The queue's questionnaire, which asks the task type's questions.
        "questionnaire": {"id": "adjusters", "version": 1},
        "contentTypes": ["reason", "line_items", "draft"],
        "droppedParts": ["prior_cases"],
        "itemKey": item.doc_key,
        "dueAt": subject.due_at,
        "expiresAt": subject.timeout_at,
    }
    case = world.runner.cases.get_case(case_id)
    waiting = case["waitingOn"]
    assert (case["status"], waiting["kind"], waiting["stepId"]) == (
        "waiting",
        "human_task",
        "ask",
    )
    assert waiting["expiresAt"] == subject.timeout_at
    # The review item is the task: no task is written to the case table.
    assert world.api.tasks.case_tasks(case_id) == []
    assert world.api.tasks.token(case_id, "ask", subject.seq) == "tok-1"
    pending = world.api.call(ADMIN, "getCase", {"caseId": case_id})["pendingSteps"]
    assert pending == [
        {
            "stepId": "ask",
            "kind": "human_task",
            "since": created["at"],
            "expiresAt": subject.timeout_at,
            "dueAt": subject.due_at,
            "taskId": tid,
            "reviewItem": {"key": item.doc_key, "queue": "adjusters"},
        }
    ]


def test_a_test_case_s_item_says_so(world):
    case_id, _ = _waiting(world, test=True)
    assert world.desk.item(case_id, "ask").case.test is True


@pytest.mark.parametrize(
    ("identifiers", "title"),
    [
        ({"region": "west", "order_number": "1042"}, "Order number 1042 · Region west"),
        # Cut to what an item holds: an identifier's value can be longer.
        ({"reference": "x" * 256}, ("Reference " + "x" * 256)[:200]),
    ],
)
def test_an_item_names_its_case_by_the_case_s_identifiers(world, identifiers, title):
    case_id = _start(world.runner, identifiers=identifiers)
    _create(world.runner, case_id)
    subject = world.desk.item(case_id, "ask").case
    assert subject.title == title
    # What the step asks is the step's title, as the case's timeline records it.
    created = world.runner.cases.events(case_id)[-1]
    assert subject.step_title == created["title"] == "Adjuster review"


def test_a_retried_invoke_takes_over_the_token_and_creates_nothing(world):
    case_id = _start(world.runner)
    first = _create(world.runner, case_id, token="tok-1")
    again = _create(world.runner, case_id, token="tok-2")
    assert again["output"]["taskId"] == first["output"]["taskId"]
    assert _types(world.runner, case_id).count("task_created") == 1
    assert world.desk.item(case_id, "ask").version == 1
    seq = _seq(first["output"]["taskId"])
    assert world.api.tasks.token(case_id, "ask", seq) == "tok-2"


@pytest.mark.parametrize(
    ("token", "args", "needle"),
    [
        ("", None, "task token"),
        ("t", [{"type": "reason", "text": "x" * (210 * 1024)}], "bytes"),
        ("t", "not parts", "neither a list nor an object"),
    ],
)
def test_a_task_that_cannot_be_created_fails_the_invoke(world, token, args, needle):
    case_id = _start(world.runner)
    with pytest.raises(TaskRefused, match=needle):
        _create(world.runner, case_id, token=token, args=args)


def _drop(desk):
    desk.items.store.queue_defs.delete("adjusters")


def _switch_off(desk):
    desk.service.update_queue(
        desk.admin, UpdateQueueArgs(id="adjusters", enabled=False)
    )


def _ask_another_question(desk):
    other = {"questions": [*QUESTIONS["questions"], {"label": "B", "type": "text"}]}
    desk.service.update_queue(
        desk.admin, UpdateQueueArgs(id="adjusters", questionnaire=other)
    )


@pytest.mark.parametrize("change", [_drop, _switch_off, _ask_another_question])
def test_a_queue_that_does_not_ask_the_task_types_questions_refuses_it(world, change):
    change(world.desk)
    case_id = _start(world.runner)
    with pytest.raises(TaskRefused, match="review queue adjusters is missing, off, or"):
        _create(world.runner, case_id)
    assert "task_created" not in _types(world.runner, case_id)
    assert world.desk.item(case_id, "ask") is None


def test_a_stack_without_review_queues_refuses_a_task(world):
    runner = StepRunner(world.runner.cases, world.runner.definitions)
    with pytest.raises(TaskRefused, match="no review queues"):
        _create(runner, _start(runner))


def _timeout(world, case_id, kind="task_timeout", error="States.Timeout"):
    return world.runner.run(
        {
            "caseId": case_id,
            "stepId": "ask",
            "kind": kind,
            "step": {"type": "human_task"},
            "args": {"error": {"Error": error, "Cause": "{}"}},
            "context": fold(world.runner.cases.events(case_id)),
        }
    )


def test_the_timeout_expires_the_item_and_refers(world):
    case_id, tid = _waiting(world)
    result = _timeout(world, case_id)
    assert result["status"] == "refer" and "within its time" in result["reason"]
    expired = world.runner.cases.events(case_id)[-1]
    assert (expired["type"], expired["title"], expired["output"]) == (
        "task_expired",
        "Adjuster review",
        {"taskId": tid, "reason": "the step's timeoutSeconds passed"},
    )
    item = world.desk.item(case_id, "ask")
    assert (item.state, item.withdrawn_reason) == ("WITHDRAWN", "expired")
    assert world.runner.cases.get_case(case_id)["status"] == "running"
    with pytest.raises(ReviewConflict):
        world.desk.answer(case_id, "ask", {"approve": True})


def test_a_failed_task_state_expires_the_item(world):
    case_id, _ = _waiting(world)
    _timeout(world, case_id, kind="error", error="Lambda.Unknown")
    assert world.desk.item(case_id, "ask").state == "WITHDRAWN"
    assert world.runner.cases.events(case_id)[-1]["output"]["reason"] == (
        "the step failed (Lambda.Unknown)"
    )


def test_an_ended_execution_expires_its_item(world):
    case_id, _ = _waiting(world)
    assert world.runner.execution_ended({"name": case_id, "status": "ABORTED"}) == (
        case_id
    )
    assert world.desk.item(case_id, "ask").state == "WITHDRAWN"


def _submitted(world, case_id):
    """The step's item, submitted; its result's event has not arrived yet."""
    item = world.desk.item(case_id, "ask")
    world.desk.service.claim(ReviewDesk.PERSON, item.doc_key, item.cycle_id)
    world.desk.service.complete(
        ReviewDesk.PERSON, item.doc_key, item.cycle_id, answers={"approve": True}
    )
    return item


def test_a_timeout_before_the_result_arrives_ends_the_task_once(world):
    case_id, _ = _waiting(world)
    item = _submitted(world, case_id)
    _timeout(world, case_id)
    assert world.desk.item(case_id, "ask").state == "COMPLETE"
    assert _types(world.runner, case_id)[-1] == "task_expired"
    # The timeout took the token: the late result resumes nothing.
    assert world.desk.deliver(item) == "already-resolved"
    assert world.callbacks.sent == []
    assert _types(world.runner, case_id).count("task_expired") == 1


def test_a_timeout_leaves_the_task_to_a_result_that_took_the_token(world):
    case_id, tid = _waiting(world)
    _submitted(world, case_id)
    # The result's signal took the token and is resuming the step.
    assert world.api.tasks.take_token(case_id, "ask", _seq(tid)) == "tok-1"
    _timeout(world, case_id)
    assert "task_expired" not in _types(world.runner, case_id)


def test_a_timeout_withdraws_an_item_whose_token_was_never_kept(world):
    case_id, tid = _waiting(world)
    world.api.tasks.take_token(case_id, "ask", _seq(tid))
    _timeout(world, case_id)
    assert world.desk.item(case_id, "ask").state == "WITHDRAWN"
    assert _types(world.runner, case_id)[-1] == "task_expired"


# --- answering in Review Studio ----------------------------------------------------------


def test_a_submitted_item_resumes_the_step(world):
    case_id, tid = _waiting(world)
    answers = {"approve": True, "a_note": "fine"}
    assert world.desk.answer(case_id, "ask", answers) == "answered"
    item = world.desk.item(case_id, "ask")
    assert item.state == "COMPLETE"
    result = world.desk.items.store.get_result(item.doc_key, item.cycle_id)
    (sent,) = world.callbacks.sent
    assert sent["taskToken"] == "tok-1"
    assert sent["output"] == {
        "status": "ok",
        "output": {
            "answers": {"approve": True, "why": None, "a_note": "fine"},
            "answeredBy": {
                "kind": "user",
                "id": "r@example.com",
                "email": "r@example.com",
            },
            "answeredAt": result["submitted_at"],
            "questionnaireVersion": 1,
            "drafts": {},
        },
    }
    events = world.runner.cases.events(case_id)
    answered = events[-1]
    assert (answered["type"], answered["title"], answered["output"]["taskId"]) == (
        "task_answered",
        "Adjuster review",
        tid,
    )
    # Replay holds the answer where the execution's Assign puts it.
    assert fold(events)["answers"]["ask"] == sent["output"]["output"]["answers"]
    case = world.api.call(ADMIN, "getCase", {"caseId": case_id})
    assert case["status"] == "running" and "pendingSteps" not in case
    # The result's object is written again when its first write's ending failed.
    assert world.desk.deliver(item) == "already-resolved"
    assert len(world.callbacks.sent) == 1


def test_the_person_s_edit_of_a_draft_resumes_the_step(world):
    case_id, _ = _waiting(world)
    edit = {"letter": "Dear clinic, please send the vet notes."}
    assert world.desk.answer(case_id, "ask", {"approve": True}, drafts=edit) == (
        "answered"
    )
    assert world.callbacks.sent[0]["output"]["output"]["drafts"] == edit
    assert world.runner.cases.events(case_id)[-1]["output"]["drafts"] == edit


def test_a_rejected_item_resumes_the_step_with_its_outcome(world):
    case_id, _ = _waiting(world)
    assert world.desk.answer(case_id, "ask", {"approve": False}, reject=True) == (
        "answered"
    )
    assert world.desk.item(case_id, "ask").state == "REJECTED"
    output = world.callbacks.sent[0]["output"]["output"]
    # A Reject does not enforce required answers.
    assert (output["outcome"], output["answers"]) == (
        "rejected",
        {"approve": False, "why": None, "a_note": None},
    )
    assert world.runner.cases.events(case_id)[-1]["output"]["outcome"] == "rejected"


def test_an_answer_the_step_no_longer_waits_for_records_its_expiry(world):
    case_id, tid = _waiting(world)
    world.callbacks.fail_with = "TaskTimedOut"
    assert world.desk.answer(case_id, "ask", {"approve": True}) == "expired"
    expired = world.runner.cases.events(case_id)[-1]
    assert (expired["type"], expired["output"]["taskId"]) == ("task_expired", tid)
    assert "task_answered" not in _types(world.runner, case_id)
    assert "ask" not in fold(world.runner.cases.events(case_id))["answers"]


def test_a_transient_callback_failure_leaves_the_step_to_the_retried_event(world):
    case_id, tid = _waiting(world)
    world.callbacks.fail_with = "ThrottlingException"
    with pytest.raises(ClientError):
        world.desk.answer(case_id, "ask", {"approve": True})
    assert world.runner.cases.get_case(case_id)["status"] == "waiting"
    assert world.api.tasks.token(case_id, "ask", _seq(tid)) == "tok-1"
    world.callbacks.fail_with = None
    assert world.desk.deliver(world.desk.item(case_id, "ask")) == "answered"
    assert world.runner.cases.get_case(case_id)["status"] == "running"


# --- the task operations -------------------------------------------------------------
#
# Tasks that a human task step wrote to the case table before review items carried
# them; the operations still work them.


def _task(world, test=False):
    """A task as a human task step wrote one: (case id, task id)."""
    runner = world.runner
    case_id = _start(runner, test=test)
    created = runner.cases.append_event(
        case_id,
        "task_created",
        actor=SYSTEM,
        step_id="ask",
        title="Adjuster review",
        output={"taskType": "approval", "queue": "adjusters"},
    )
    approval = parse_definition(task_definition()).task_types["approval"]
    task = world.api.tasks.create(
        case_id=case_id,
        step_id="ask",
        seq=int(created["seq"]),
        workflow={"id": "review", "revision": 1},
        task_type="approval",
        title="Adjuster review",
        queue="adjusters",
        content=content_parts(copy.deepcopy(PARTS), list(approval.content))[0],
        questionnaire=Questionnaire(
            id="review.approval",
            version=1,
            questions=list(approval.questionnaire.questions),
        ).model_dump(mode="json"),
        timeout_seconds=86400,
        sla_seconds=approval.sla_seconds,
        token="tok-1",
        test=test,
    )
    runner.cases.set_status(case_id, "waiting", waitingOn=waiting_on_task(task))
    return case_id, task["taskId"]


def test_claim_answer_and_resume(world):
    runner, api, callbacks = world.runner, world.api, world.callbacks
    case_id, tid = _task(world)
    listed = api.call(REVIEWER, "listTasks", {})["items"]
    assert [t["taskId"] for t in listed] == [tid]
    claimed = api.call(REVIEWER, "claimTask", {"taskId": tid})
    assert (claimed["status"], claimed["claimedBy"]) == ("claimed", "r@example.com")
    assert api.call(REVIEWER, "claimTask", {"taskId": tid})["status"] == "claimed"
    mine = api.call(REVIEWER, "listTasks", {"mine": True})["items"]
    assert [t["taskId"] for t in mine] == [tid]
    assert api.call(REVIEWER_2, "listTasks", {"mine": True})["items"] == []
    answered = api.call(
        REVIEWER,
        "answerTask",
        {
            "taskId": tid,
            "answers": {"approve": True, "a_note": "fine"},
            "drafts": {"letter": "Dear clinic, thanks"},
            "channel": "web_ui",
        },
    )
    assert answered["status"] == "answered"
    result = answered["result"]
    assert result["questionnaire"] == {"id": "review.approval", "version": 1}
    assert result["submitted_by"] == {
        "user": "r@example.com",
        "kind": "person",
        "via": "web_ui",
    }
    assert result["answers"] == {"approve": True, "why": None, "a_note": "fine"}
    (sent,) = callbacks.sent
    assert sent["taskToken"] == "tok-1"
    output = sent["output"]["output"]
    assert sent["output"]["status"] == "ok"
    assert output["answers"] == result["answers"]
    assert output["answeredBy"] == {
        "kind": "user",
        "id": "sub-rev",
        "email": "r@example.com",
    }
    assert output["questionnaireVersion"] == 1
    assert output["drafts"] == {"letter": "Dear clinic, thanks"}
    # Replay holds the answer where the execution's Assign puts it.
    assert fold(runner.cases.events(case_id))["answers"]["ask"] == output["answers"]
    assert _types(runner, case_id)[-1] == "task_answered"
    assert runner.cases.get_case(case_id)["status"] == "running"
    assert api.call(REVIEWER, "listTasks", {})["items"] == []
    done = api.call(REVIEWER, "listTasks", {"status": "answered"})["items"]
    assert [t["taskId"] for t in done] == [tid]
    with pytest.raises(wf.Conflict, match="answered"):
        api.call(REVIEWER, "answerTask", {"taskId": tid, "answers": {"approve": True}})
    for item in api.tasks.case_tasks(case_id):
        assert "tok-1" not in json.dumps(item)


@pytest.mark.parametrize(
    ("answers", "needle"),
    [
        ({}, "approve \\(required\\)"),
        ({"approve": False}, "why \\(required\\)"),
        ({"approve": True, "why": "no"}, "hidden"),
        ({"approve": "yes"}, "not yes or no"),
        ({"approve": True, "extra": 1}, "not a question"),
    ],
)
def test_answers_are_checked_by_the_host_validator(world, answers, needle):
    api, callbacks = world.api, world.callbacks
    _, tid = _task(world)
    api.call(REVIEWER, "claimTask", {"taskId": tid})
    with pytest.raises(wf.BadRequest, match=needle):
        api.call(REVIEWER, "answerTask", {"taskId": tid, "answers": answers})
    assert callbacks.sent == []
    assert api.call(REVIEWER, "getTask", {"taskId": tid})["status"] == "claimed"


def test_who_may_work_a_task(world):
    api = world.api
    _, tid = _task(world)
    answer = {"taskId": tid, "answers": {"approve": True}}
    # A Reviewer claims before answering; an Admin need not.
    with pytest.raises(wf.Conflict, match="claim the task"):
        api.call(REVIEWER, "answerTask", answer)
    # Authors read tasks but do not work them; Viewers and services do neither.
    assert api.call(AUTHOR, "getTask", {"taskId": tid})["taskId"] == tid
    for who, op in ((AUTHOR, "claimTask"), (VIEWER, "getTask"), (SERVICE, "listTasks")):
        with pytest.raises(wf.Unauthorized):
            api.call(who, op, {"taskId": tid})
    with pytest.raises(wf.Unauthorized, match="PERSON_REQUIRED"):
        api.call(NO_EMAIL, "answerTask", answer)
    api.call(REVIEWER, "claimTask", {"taskId": tid})
    with pytest.raises(wf.Conflict, match="another person"):
        api.call(REVIEWER_2, "claimTask", {"taskId": tid})
    with pytest.raises(wf.Unauthorized, match="holding"):
        api.call(REVIEWER_2, "releaseTask", {"taskId": tid})
    with pytest.raises(wf.Conflict, match="another person holds"):
        api.call(ADMIN, "answerTask", answer)
    # An Admin takes it over, then answers.
    assert api.call(ADMIN, "claimTask", {"taskId": tid})["claimedBy"] == "a@example.com"
    assert api.call(ADMIN, "answerTask", answer)["status"] == "answered"


def test_an_admin_answers_an_open_task_and_a_holder_releases(world):
    api = world.api
    _, tid = _task(world)
    api.call(REVIEWER, "claimTask", {"taskId": tid})
    assert api.call(REVIEWER, "releaseTask", {"taskId": tid})["status"] == "open"
    with pytest.raises(wf.Conflict, match="not claimed"):
        api.call(REVIEWER, "releaseTask", {"taskId": tid})
    answer = {"taskId": tid, "answers": {"approve": False, "why": "no cover"}}
    assert api.call(ADMIN, "answerTask", answer)["status"] == "answered"


def test_an_unknown_or_malformed_task_is_not_found(world):
    case_id, tid = _task(world)
    for value in ("tk-nope", task_id(case_id, "ask", 999), task_id("c-x", "ask", 1)):
        with pytest.raises(wf.NotFound):
            world.api.call(ADMIN, "getTask", {"taskId": value})


def test_drafts_name_editable_draft_parts_only(world):
    _, tid = _task(world)
    for drafts, needle in (
        ({"nope": "x"}, "no editable draft"),
        ({"letter": 3}, "text"),
    ):
        with pytest.raises(wf.BadRequest, match=needle):
            world.api.call(
                ADMIN,
                "answerTask",
                {"taskId": tid, "answers": {"approve": True}, "drafts": drafts},
            )


def test_an_answer_the_execution_no_longer_waits_for_expires_the_task(world):
    runner, api = world.runner, world.api
    case_id, tid = _task(world)
    world.callbacks.fail_with = "TaskTimedOut"
    with pytest.raises(wf.Conflict, match="expired"):
        api.call(ADMIN, "answerTask", {"taskId": tid, "answers": {"approve": True}})
    task = api.call(ADMIN, "getTask", {"taskId": tid})
    assert task["status"] == "expired" and "result" not in task
    assert "task_answered" not in _types(runner, case_id)
    assert "ask" not in fold(runner.cases.events(case_id))["answers"]


def test_a_transient_callback_failure_leaves_the_task_answerable(world):
    runner, api = world.runner, world.api
    case_id, tid = _task(world)
    api.call(REVIEWER, "claimTask", {"taskId": tid})
    world.callbacks.fail_with = "ThrottlingException"
    with pytest.raises(ClientError):
        api.call(REVIEWER, "answerTask", {"taskId": tid, "answers": {"approve": True}})
    assert api.call(REVIEWER, "getTask", {"taskId": tid})["status"] == "claimed"
    assert runner.cases.get_case(case_id)["status"] == "waiting"
    world.callbacks.fail_with = None
    answer = {"taskId": tid, "answers": {"approve": True}}
    assert api.call(REVIEWER, "answerTask", answer)["status"] == "answered"


def test_a_task_past_its_time_reads_as_expired(world):
    api = world.api
    _, tid = _task(world)
    case_id, step_id, _ = parse_task_id(tid)
    api.tasks.table.update_item(
        Key={"PK": f"CASE#{case_id}", "SK": f"TASK#{step_id}"},
        UpdateExpression="SET timeoutAt = :t",
        ExpressionAttributeValues={":t": "2000-01-01T00:00:00.000Z"},
    )
    assert api.call(REVIEWER, "listTasks", {})["items"][0]["status"] == "expired"
    assert api.call(REVIEWER, "getTask", {"taskId": tid})["status"] == "expired"
    with pytest.raises(wf.Conflict, match="expired"):
        api.call(REVIEWER, "claimTask", {"taskId": tid})


def test_list_filters_and_pages(world):
    api = world.api
    ids = [_task(world)[1] for _ in range(4)]
    first = api.call(REVIEWER, "listTasks", {"limit": 2})
    assert len(first["items"]) == 2 and first["nextToken"]
    rest = api.call(
        REVIEWER, "listTasks", {"limit": 2, "nextToken": first["nextToken"]}
    )
    seen = [t["taskId"] for t in first["items"] + rest["items"]]
    assert sorted(seen) == sorted(ids)
    with pytest.raises(wf.BadRequest, match="another caller"):
        api.call(REVIEWER_2, "listTasks", {"nextToken": first["nextToken"]})
    assert api.call(REVIEWER, "listTasks", {"queue": "elsewhere"})["items"] == []
    assert len(api.call(REVIEWER, "listTasks", {"queue": "adjusters"})["items"]) == 4
    with pytest.raises(wf.BadRequest, match="status"):
        api.call(REVIEWER, "listTasks", {"status": "done"})
    with pytest.raises(wf.BadRequest, match="mine"):
        api.call(REVIEWER, "listTasks", {"mine": "yes"})


def test_a_stack_without_tasks_says_so(world):
    bare = wf.Api(cases=world.api.cases, definitions=world.api.definitions)
    with pytest.raises(wf.UnknownOperation):
        bare.call(REVIEWER, "listTasks", {})


# --- metrics ---------------------------------------------------------------------------

APPROVAL = {"WorkflowId": "review", "TaskType": "approval"}


def _metered(world):
    metrics, lines = recorded_metrics()
    world.runner.metrics = metrics
    world.api.metrics = metrics
    world.desk.signal.metrics = metrics
    return lines


def test_a_created_task_is_counted_once_and_its_answer_counts_the_wait(world):
    lines = _metered(world)
    case_id = _start(world.runner)
    tid = _create(world.runner, case_id)["output"]["taskId"]
    _create(world.runner, case_id, token="tok-2")  # a retried invoke creates nothing
    world.desk.answer(case_id, "ask", {"approve": True})
    found = emitted(lines)
    assert [(n, d) for n, d, _ in found] == [
        ("TasksCreated", APPROVAL),
        ("TaskWaitSeconds", APPROVAL),
    ]
    assert 0 <= found[1][2] < 60
    for secret in (case_id, tid, "Dental", "640.00", "r@example.com"):
        assert secret not in json.dumps(lines)


def test_a_timeout_counts_the_expiry_and_refers_by_default_only_without_on_timeout(
    world,
):
    lines = _metered(world)
    _timeout(world, _waiting(world)[0])
    # The step names onTimeout ("late"): not a default refer.
    assert emitted(lines)[1:] == [
        ("TasksExpired", APPROVAL, 1),
        ("StepTimeouts", {"WorkflowId": "review", "StepKind": "human_task"}, 1),
    ]


def test_a_failed_task_state_counts_an_error_an_expiry_and_a_default_refer(world):
    lines = _metered(world)
    _timeout(world, _waiting(world)[0], kind="error", error="Lambda.Unknown")
    assert emitted(lines)[1:] == [
        (
            "StepErrors",
            {
                "WorkflowId": "review",
                "StepKind": "human_task",
                "ErrorCode": "Lambda.Unknown",
            },
            1,
        ),
        # "ask" names no onError.
        ("DefaultRefer", {"WorkflowId": "review"}, 1),
        ("TasksExpired", APPROVAL, 1),
    ]


def test_an_ended_execution_counts_its_error_its_expired_tasks_and_its_cost(world):
    lines = _metered(world)
    case_id, _ = _waiting(world)
    world.runner.execution_ended({"name": case_id, "status": "TIMED_OUT"})
    assert emitted(lines)[1:] == [
        ("TasksExpired", APPROVAL, 1),
        (
            "StepErrors",
            {
                "WorkflowId": "review",
                "StepKind": "execution",
                "ErrorCode": "ExecutionTimedOut",
            },
            1,
        ),
        ("CaseCostUsd", {"WorkflowId": "review"}, 0.0),
    ]


def test_an_answer_the_step_no_longer_waits_for_counts_an_expiry(world):
    lines = _metered(world)
    case_id, _ = _waiting(world)
    world.callbacks.fail_with = "TaskTimedOut"
    world.desk.answer(case_id, "ask", {"approve": True})
    assert emitted(lines)[1:] == [("TasksExpired", APPROVAL, 1)]


def test_a_test_case_on_a_draft_is_not_counted_as_started(world):
    lines = _metered(world)
    api = world.api
    draft = api.call(
        ADMIN,
        "putWorkflowDraft",
        {"definition": dict(task_definition(), name="Review again")},
    )
    api.call(
        ADMIN,
        "startCase",
        {
            "workflowId": "review",
            "revision": draft["revision"],
            "inputs": {"items": ITEMS},
            "test": True,
        },
    )
    assert lines == []


# --- the task store's own edges --------------------------------------------------------
#
# What the operations above reach only through a race or an AWS error: a second
# writer between a read and a write, a step that already has a live task, a token
# that was replaced, and errors that are not a failed condition, which the store
# must raise rather than read as a conflict.


class FailingTable:
    """A case table whose writes fail with an error that is not a failed condition."""

    def __init__(self, code: str = "ValidationException") -> None:
        self.code = code

    def _fail(self, operation: str, **_: Any) -> dict:
        raise ClientError({"Error": {"Code": self.code, "Message": "x"}}, operation)

    def put_item(self, **kwargs: Any) -> dict:
        return self._fail("PutItem", **kwargs)

    def delete_item(self, **kwargs: Any) -> dict:
        return self._fail("DeleteItem", **kwargs)

    def update_item(self, **kwargs: Any) -> dict:
        return self._fail("UpdateItem", **kwargs)


def _stored(world, case_id):
    """The task item of step ``ask`` as the store reads it, at its current version."""
    store = world.api.tasks
    return store._out(store._item(case_id, "ask"))


def _create_again(store, case_id, seq):
    return store.create(
        case_id=case_id,
        step_id="ask",
        seq=seq,
        workflow={"id": "review", "revision": 1},
        task_type="approval",
        title="Adjuster review",
        queue="adjusters",
        content=[],
        questionnaire={"id": "review.approval", "version": 1, "questions": []},
        timeout_seconds=60,
        sla_seconds=None,
        token="tok-2",
    )


@pytest.mark.parametrize(
    "payload",
    [["c-1", "ask", True], ["c-1", "ask", "7"], [1, "ask", 7], ["c-1", None, 7]],
)
def test_a_task_id_with_the_wrong_member_types_is_not_found(payload):
    import base64

    raw = json.dumps(payload).encode()
    value = "tk-" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
    with pytest.raises(TaskNotFound):
        parse_task_id(value)


def test_floats_are_stored_as_decimals_and_non_finite_ones_as_text():
    from decimal import Decimal

    from idp_common.workflows.tasks import _storable

    assert _storable({"a": [1.5, (2.25,)], "n": float("nan")}) == {
        "a": [Decimal("1.5"), [Decimal("2.25")]],
        "n": "nan",
    }
    assert _storable(float("inf")) == "inf"
    assert _storable(float("-inf")) == "-inf"


def test_a_step_with_a_live_task_refuses_a_second_and_an_ended_one_allows_it(world):
    from idp_common.workflows.tasks import TaskConflict

    store = world.api.tasks
    case_id, tid = _task(world)
    with pytest.raises(TaskConflict, match="already has a live task"):
        _create_again(store, case_id, _seq(tid) + 1)
    # The refused write left both the task and its token as they were.
    assert store.token(case_id, "ask", _seq(tid)) == "tok-1"
    assert _stored(world, case_id)["taskId"] == tid
    store.answer(
        _stored(world, case_id), {"answers": {}}, {"answeredAt": "2030-01-01T00:00Z"}
    )
    replaced = _create_again(store, case_id, _seq(tid) + 1)
    assert replaced["status"] == "open" and replaced["version"] == 1


def test_a_replaced_or_missing_token_is_none(world):
    store = world.api.tasks
    case_id, tid = _task(world)
    assert store.token(case_id, "ask", _seq(tid)) == "tok-1"
    assert store.token(case_id, "ask", _seq(tid) + 1) is None
    assert store.token(case_id, "elsewhere", _seq(tid)) is None


def test_a_stale_version_is_a_conflict(world):
    from idp_common.workflows.tasks import TaskConflict

    store = world.api.tasks
    case_id, _ = _task(world)
    stale = _stored(world, case_id)
    store.claim(stale, {"id": "sub-rev", "email": "r@example.com"})
    with pytest.raises(TaskConflict, match="changed while"):
        store.release(stale)
    assert _stored(world, case_id)["status"] == "claimed"


def test_a_lazy_expiry_that_loses_a_race_returns_what_the_winner_wrote(world):
    store = world.api.tasks
    case_id, _ = _task(world)
    stale = _stored(world, case_id)
    store.claim(stale, {"id": "sub-rev", "email": "r@example.com"})
    later = "9999-01-01T00:00:00.000Z"

    fresh = store._lazily_expired(dict(stale), now=later)

    assert (fresh["status"], fresh["version"]) == ("claimed", 2)
    # With the item gone as well, the caller gets back the task it read.
    store.table.delete_item(Key={"PK": f"CASE#{case_id}", "SK": "TASK#ask"})
    assert store._lazily_expired(dict(stale), now=later) == stale


def test_an_item_that_is_not_a_task_is_refused():
    from idp_common.workflows.cases import CaseError

    with pytest.raises(CaseError, match="not a task item"):
        TaskStore._out({"kind": "taskToken", "seq": 1})


@pytest.mark.parametrize("operation", ["create", "take_token", "transition"])
def test_an_error_that_is_not_a_failed_condition_is_raised(operation):
    store = TaskStore(FailingTable())
    task = {"caseId": "c-1", "stepId": "ask", "seq": 1, "version": 1}
    with pytest.raises(ClientError) as raised:
        if operation == "create":
            _create_again(store, "c-1", 1)
        elif operation == "take_token":
            store.take_token("c-1", "ask", 1)
        else:
            store.release({**task, "status": "claimed"})
    assert raised.value.response["Error"]["Code"] == "ValidationException"


def test_an_answered_or_expired_step_no_longer_waits():
    from idp_common.workflows.tasks import live_tasks

    events = [
        {"type": "task_created", "stepId": "a", "seq": 1},
        {"type": "task_created", "stepId": "b", "seq": 2},
        {"type": "task_created", "stepId": "c", "seq": 3},
        {"type": "task_answered", "stepId": "a", "seq": 4},
        {"type": "task_expired", "stepId": "b", "seq": 5},
        {"type": "task_expired", "stepId": "never-created", "seq": 6},
    ]
    assert [e["stepId"] for e in live_tasks(events)] == ["c"]
