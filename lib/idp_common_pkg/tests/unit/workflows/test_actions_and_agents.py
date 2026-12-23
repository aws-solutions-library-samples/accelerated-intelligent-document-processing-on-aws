# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``action`` and ``agent`` steps: bindings and their allowlist, the message an action
sends (moto SQS), the model call an agent makes (a stub Bedrock client), the provenance
an agent output leaves, and the request-for-information chain agent -> human task with a
draft -> action, run by ``asl_sim`` with the replay check at every step and the task
answered in the host's review queues."""

from __future__ import annotations

import copy
import json
import logging
from typing import Any, Optional

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.actions import (
    MAX_RECORDED_PAYLOAD_BYTES,
    ActionDeliveryFailed,
    ActionSender,
    approved_bindings,
    binding_problems,
)
from idp_common.workflows.agent_steps import (
    SYSTEM_PROMPT,
    AgentCaller,
    agent_sources,
    agent_values_read,
    render,
)
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.compiler import compile, structural_problems
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.models import (
    EXECUTABLE_STEP_TYPES,
    WorkflowDefinition,
    parse_definition,
    unshipped_steps,
    validate_definition,
)
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner, _comparable
from idp_common.workflows.tasks import TaskStore

from .asl_sim import Machine
from .workflow_fixtures import STEP_FUNCTION_ARN, ReviewDesk, StubStepFunctions

pytestmark = pytest.mark.unit

ACCOUNT = "123456789012"  # moto's account
REGION = "us-east-1"
ARN_PREFIX = f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:"
ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}), email="a@example.com")
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
WHO = {"kind": "user", "id": "sub-admin"}
MODEL = "us.anthropic.claude-sonnet-5"
SECRET = "Bluebell-7731"  # a read value; it must never reach a log
LETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "minLength": 1},
        "subject": {"type": "string"},
    },
    "required": ["text"],
    "additionalProperties": False,
}


def queue_arn(name: str) -> str:
    return f"arn:aws:sqs:{REGION}:{ACCOUNT}:{name}"


def rfi_definition(queue: str = "rfi-out") -> dict[str, Any]:
    """The D-21 chain: a model drafts a letter, a person approves (and may edit) it in a
    task, and an action sends the approved text."""
    return {
        "schema": "idp-workflow/1",
        "id": "rfi",
        "name": "Request for information",
        "bindings": {"letters": {"kind": "sqs", "queueArn": queue_arn(queue)}},
        "taskTypes": {
            "approve_letter": {
                "title": "Approve the letter",
                "content": ["reason", "draft"],
                "questionnaire": {
                    "questions": [
                        {
                            "key": "send",
                            "label": "Send the letter?",
                            "type": "yes_no",
                            "required": True,
                        }
                    ]
                },
            }
        },
        "steps": [
            {
                "id": "draft",
                "type": "agent",
                "title": "Draft the letter",
                "prompt": (
                    "Write a two-sentence letter to the clinic {{ inputs.clinic }} "
                    "asking for the missing records."
                ),
                "reads": ["inputs.clinic", "inputs.missing"],
                "output": {"schema": LETTER_SCHEMA},
                "export": {"as": "{% $merge([$context, {'rfi': $output}]) %}"},
            },
            {
                "id": "review",
                "type": "human_task",
                "taskType": "approve_letter",
                "context": (
                    "{% [{'type': 'reason', 'text': 'Approve the request letter'}, "
                    "{'type': 'draft', 'name': 'letter', 'label': 'Letter', "
                    "'text': $context.rfi.text, 'editable': true}] %}"
                ),
                "export": {"as": "{% $merge([$context, {'approval': $output}]) %}"},
            },
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "send",
                        "when": "{% $context.answers.review.send = true %}",
                        "then": "send",
                    }
                ],
                "default": "held",
            },
            {
                "id": "send",
                "type": "action",
                "title": "Send the letter",
                "target": "letters",
                "payload": (
                    "{% {'claim': $input.claim_number, 'letter': "
                    "$exists($context.approval.drafts.letter) ? "
                    "$context.approval.drafts.letter : $context.rfi.text} %}"
                ),
                "payloadSchema": {
                    "schema": {
                        "type": "object",
                        "required": ["claim", "letter"],
                        "properties": {
                            "claim": {"type": "string"},
                            "letter": {"type": "string"},
                        },
                    }
                },
                "next": "sent",
            },
            {"id": "sent", "type": "verdict", "verdict": "info_requested"},
            {"id": "held", "type": "verdict", "verdict": "refer"},
        ],
    }


INPUTS = {
    "claim_number": "CLM-1001",
    "clinic": SECRET,
    "missing": ["discharge notes"],
    "not_read": "the model must not see this",
}


class StubBedrock:
    """``BedrockClient.invoke_model`` and ``extract_tool_use_from_response``, in
    memory. ``answers`` are the tool inputs to return, one per call (None for a prose
    answer)."""

    def __init__(self, answers: list[Optional[dict]]) -> None:
        from idp_common.bedrock.client import BedrockClient

        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self._extract = BedrockClient(metrics_enabled=False)

    def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(copy.deepcopy(kwargs))
        answer = self.answers.pop(0)
        content = (
            [{"text": "Here is the letter."}]
            if answer is None
            else [
                {"reasoningContent": {"reasoningText": {"text": "thinking"}}},
                {
                    "toolUse": {
                        "toolUseId": "t1",
                        "name": "respond",
                        "input": answer,
                    }
                },
            ]
        )
        return {
            "response": {
                "output": {"message": {"role": "assistant", "content": content}},
                "usage": {"inputTokens": 100, "outputTokens": 20},
            },
            "metering": {
                f"Workflows/bedrock/{kwargs['model_id']}": {
                    "inputTokens": 100,
                    "outputTokens": 20,
                    "requests": 1,
                }
            },
        }

    def extract_tool_use_from_response(self, response, tool_name=None):
        return self._extract.extract_tool_use_from_response(response, tool_name)


class StubCallbacks:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_task_success(self, *, taskToken: str, output: str) -> dict:
        self.sent.append({"taskToken": taskToken, "output": json.loads(output)})
        return {}


def _cases_table(resource):
    attrs = ["PK", "SK", "wfIndexPk", "wfIndexSk", "allIndexPk"]
    attrs += ["taskIndexPk", "taskIndexSk"]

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
            {"AttributeName": n, "AttributeType": "S"} for n in attrs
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


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        sqs = boto3.client("sqs")
        cases = CaseStore(_cases_table(resource))
        definitions = DefinitionStore(_plain_table(resource, "workflows"))
        sfn = StubStepFunctions()
        callbacks = StubCallbacks()
        api = wf.Api(
            cases=cases,
            definitions=definitions,
            state_machines=StateMachines(
                client=sfn,
                stack_name="idp",
                arn_prefix=ARN_PREFIX,
                role_arn=f"arn:aws:iam::{ACCOUNT}:role/wf",
                step_function_arn=STEP_FUNCTION_ARN,
            ),
            tasks=TaskStore(cases.table),
            task_callbacks=callbacks,
            agent_model_id=MODEL,
        )
        bedrock = StubBedrock([])
        # The approval task's queue is the workflow's own, which asks its questions.
        questions = rfi_definition()["taskTypes"]["approve_letter"]["questionnaire"]
        desk = ReviewDesk(monkeypatch, cases, callbacks, {"wf-rfi": questions})
        runner = StepRunner(
            cases,
            definitions,
            actions=ActionSender(sqs),
            agents=AgentCaller(bedrock, MODEL),
            review_items=desk.items,
        )
        yield {
            "api": api,
            "sfn": sfn,
            "runner": runner,
            "bedrock": bedrock,
            "sqs": sqs,
            "callbacks": callbacks,
            "desk": desk,
        }


def _queue(world, name="rfi-out", **attributes) -> str:
    return world["sqs"].create_queue(
        QueueName=name, Attributes=attributes, tags={"idp:workflow-target": "true"}
    )["QueueUrl"]


def _approve(world, definition=None) -> dict:
    api = world["api"]
    draft = api.call(
        AUTHOR, "putWorkflowDraft", {"definition": definition or rfi_definition()}
    )
    assert draft["problems"] == []
    return api.call(
        ADMIN,
        "approveRevision",
        {"workflowId": draft["id"], "revision": draft["revision"]},
    )


def _messages(world, url) -> list[dict]:
    got = world["sqs"].receive_message(QueueUrl=url, MaxNumberOfMessages=10)
    return [json.loads(m["Body"]) for m in got.get("Messages", [])]


def _start(world, test=False, revision=1, workflow_id="rfi"):
    case, _ = world["runner"].cases.start_case(
        workflow={"id": workflow_id, "revision": revision},
        rule_set=None,
        inputs=dict(INPUTS),
        identifiers={},
        started_by=WHO,
        test=test,
    )
    return case["caseId"]


def _action_event(case_id, payload, entered="t1", step_id="send"):
    return {
        "caseId": case_id,
        "stepId": step_id,
        "kind": "action",
        "step": {"type": "action", "target": "letters", "title": "Send the letter"},
        "args": {"payload": {"claim": "CLM-1001", **payload}, "enteredTime": entered},
        "context": {},
    }


def _our_logs(caplog) -> str:
    """What this solution's loggers wrote (botocore's DEBUG wire logs are not ours)."""
    return "\n".join(
        r.getMessage()
        for r in caplog.records
        if r.name.startswith(("idp_common", "root"))
    )


def _types(world, case_id):
    return [e["type"] for e in world["runner"].cases.events(case_id)]


# --- the definition --------------------------------------------------------------------


def test_action_and_agent_steps_run_in_this_release():
    assert {"action", "agent"} <= EXECUTABLE_STEP_TYPES
    definition = parse_definition(rfi_definition())
    assert unshipped_steps(definition) == {}


def test_an_action_naming_no_binding_is_a_problem():
    data = rfi_definition()
    data["steps"][3]["target"] = "elsewhere"
    problems = validate_definition(WorkflowDefinition.model_validate(data))
    assert any("names target 'elsewhere'" in p for p in problems)


@pytest.mark.parametrize(
    "binding",
    [
        {"kind": "sqs", "queueArn": "arn:aws:sns:us-east-1:123456789012:topic"},
        {"kind": "sqs", "queueArn": "https://sqs.us-east-1.amazonaws.com/1/q"},
        {"kind": "sqs", "queueArn": queue_arn("q"), "extra": 1},
        {"kind": "lambda", "functionArn": "arn:aws:lambda:x"},
        {"kind": "https", "apiDestinationArn": "arn:aws:events:x"},
    ],
)
def test_a_malformed_binding_is_refused(binding):
    from pydantic import ValidationError

    data = rfi_definition()
    data["bindings"]["letters"] = binding
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(data)


def test_an_https_binding_validates_and_does_not_run():
    data = rfi_definition()
    data["bindings"]["letters"] = {
        "kind": "https",
        "apiDestinationArn": (
            f"arn:aws:events:{REGION}:{ACCOUNT}:api-destination/clinic/0f1e2d3c-1234"
        ),
    }
    definition = parse_definition(data)
    assert unshipped_steps(definition) == {
        "send": "step 'send' sends to https target 'letters'"
    }
    asl = compile(
        definition, step_function_arn=STEP_FUNCTION_ARN, state_machine_name="x"
    )
    assert asl["States"]["send"]["Type"] == "Pass"


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (
            lambda s: s.update(prompt="Write to {{ inputs.vet }}"),
            "places {{ inputs.vet }}",
        ),
        (lambda s: s.update(reads=["inputs.clinic", "inputs.clinic"]), "twice"),
        (
            lambda s: s.update(output={"schema": {"type": "string"}}),
            "must be an object schema",
        ),
        (
            lambda s: s.update(
                output={"schema": {"type": "object", "properties": {"a b": {}}}}
            ),
            "not accepted by Bedrock tool use",
        ),
        (
            lambda s: s.update(
                output={"schema": {"type": "object", "minProperties": -1}}
            ),
            "not a valid JSON Schema",
        ),
        (
            lambda s: s.update(
                export={"as": "{% $merge([$context, {'agentOutputs': []}]) %}"}
            ),
            "exports agentOutputs",
        ),
    ],
)
def test_agent_step_problems_a_schema_cannot_see(mutate, needle):
    data = rfi_definition()
    mutate(data["steps"][0])
    problems = validate_definition(WorkflowDefinition.model_validate(data))
    assert any(needle in p for p in problems), problems


@pytest.mark.parametrize(
    "field",
    [
        {"reads": ["inputs.$x"]},
        {"reads": []},
        {"model": "anthropic.claude-sonnet-5"},
        {"model": "us.anthropic.claude-sonnet-5:1m"},
        {"model": "xx.us.anthropic.claude-sonnet-5"},
    ],
)
def test_malformed_agent_fields_are_refused(field):
    from pydantic import ValidationError

    data = rfi_definition()
    data["steps"][0].update(field)
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(data)


def test_an_agent_step_inside_a_fork_does_not_run_yet():
    data = rfi_definition()
    agent = data["steps"].pop(0)
    agent["export"] = {"as": "{% $merge([$context, {'rfi': $output}]) %}"}
    data["steps"].insert(
        0,
        {
            "id": "both",
            "type": "fork",
            "branches": [
                {"name": "a", "steps": [agent]},
                {
                    "name": "b",
                    "steps": [
                        {
                            "id": "noop",
                            "type": "lookup",
                            "service": "policy",
                            "args": "{% {'policyNumber': 'P'} %}",
                        }
                    ],
                },
            ],
        },
    )
    definition = parse_definition(data)
    assert "draft" in unshipped_steps(definition)


def test_the_compiled_agent_and_action_states():
    definition = parse_definition(rfi_definition())
    asl = compile(
        definition, step_function_arn=STEP_FUNCTION_ARN, state_machine_name="x"
    )
    assert structural_problems(asl) == []
    agent = asl["States"]["draft"]
    assert agent["Arguments"]["kind"] == "agent"
    # Exactly the declared paths are evaluated for the model, each name quoted.
    assert agent["Arguments"]["args"] == (
        "{% {'reads': {'inputs.clinic': ($exists($context.`inputs`.`clinic`) ? "
        "$context.`inputs`.`clinic` : null), 'inputs.missing': "
        "($exists($context.`inputs`.`missing`) ? $context.`inputs`.`missing` : null)}} %}"
    )
    assert "prompt" in agent["Arguments"]["step"]
    assert "'agentOutputs': $append(" in agent["Assign"]["context"]
    action = asl["States"]["send"]
    assert action["Arguments"]["kind"] == "action"
    assert action["Arguments"]["args"]["enteredTime"] == (
        "{% $states.context.State.EnteredTime %}"
    )
    assert "$context.inputs.claim_number" in action["Arguments"]["args"]["payload"]
    assert action["Catch"][0]["Next"] == "send.error"


# --- approval ----------------------------------------------------------------------------


def test_approval_writes_the_binding_allowlist(world):
    approved = _approve(world)
    assert approved["status"] == "approved"
    assert approved["approvedBindings"] == {
        "letters": {"kind": "sqs", "arn": queue_arn("rfi-out")}
    }
    draft = world["api"].call(
        AUTHOR, "putWorkflowDraft", {"definition": rfi_definition("other")}
    )
    assert draft["approvedBindings"] == {}


@pytest.mark.parametrize(
    ("arn", "needle"),
    [
        (f"arn:aws:sqs:eu-west-1:{ACCOUNT}:q", "region 'eu-west-1'"),
        ("arn:aws:sqs:us-east-1:999988887777:q", "account '999988887777'"),
        (f"arn:aws-us-gov:sqs:us-east-1:{ACCOUNT}:q", "partition 'aws-us-gov'"),
    ],
)
def test_approval_refuses_a_queue_outside_the_stack(world, arn, needle):
    data = rfi_definition()
    data["bindings"]["letters"]["queueArn"] = arn
    with pytest.raises(wf.Conflict, match=needle):
        _approve(world, data)


def test_approval_refuses_an_https_target_and_another_model(world):
    data = rfi_definition()
    data["bindings"]["letters"] = {
        "kind": "https",
        "apiDestinationArn": f"arn:aws:events:{REGION}:{ACCOUNT}:api-destination/x",
    }
    with pytest.raises(wf.Conflict, match="https target"):
        _approve(world, data)
    data = rfi_definition()
    data["steps"][0]["model"] = "us.anthropic.claude-haiku-4-5"
    with pytest.raises(wf.Conflict, match="WorkflowsAgentModelId"):
        _approve(world, data)
    data["steps"][0]["model"] = MODEL
    assert _approve(world, data)["status"] == "approved"


def test_a_compile_names_a_target_or_model_outside_the_stack(world):
    api = world["api"]
    data = rfi_definition()
    data["bindings"]["letters"]["queueArn"] = "arn:aws:sqs:us-east-1:999988887777:q"
    data["steps"][0]["model"] = "us.anthropic.claude-haiku-4-5"
    api.call(AUTHOR, "putWorkflowDraft", {"definition": data})
    compiled = api.call(
        AUTHOR, "compileRevision", {"workflowId": "rfi", "revision": 1}
    )["compiled"]
    assert [(e["code"], e.get("stepId")) for e in compiled["errors"]] == [
        ("binding.outside_stack", None),
        ("agent.model", data["steps"][0]["id"]),
    ]


def test_binding_helpers():
    definition = parse_definition(rfi_definition())
    assert approved_bindings(definition) == {
        "letters": {"kind": "sqs", "arn": queue_arn("rfi-out")}
    }
    assert binding_problems(definition, arn_prefix=ARN_PREFIX) == []
    assert binding_problems(definition) == []


# --- the action step ---------------------------------------------------------------------


def test_an_action_sends_its_envelope_and_records_it(world):
    url = _queue(world)
    _approve(world)
    case_id = _start(world)
    result = world["runner"].run(_action_event(case_id, {"letter": "Dear clinic"}))
    assert result["status"] == "ok", result
    assert result["output"]["idempotencyKey"] == f"{case_id}:send:1"
    assert result["output"]["messageId"]
    assert "payload" not in result["output"]
    (message,) = _messages(world, url)
    assert message == {
        "caseId": case_id,
        "stepId": "send",
        "workflow": {"id": "rfi", "revision": 1},
        "idempotencyKey": f"{case_id}:send:1",
        "payload": {"claim": "CLM-1001", "letter": "Dear clinic"},
    }
    event = world["runner"].cases.events(case_id)[-1]
    assert event["type"] == "action_sent"
    data = event["output"]
    assert data["target"] == "letters" and data["kind"] == "sqs"
    assert data["messageId"] == result["output"]["messageId"]
    sent = {"claim": "CLM-1001", "letter": "Dear clinic"}
    assert data["payload"] == sent
    assert data["payloadBytes"] == len(json.dumps(sent, separators=(",", ":")))
    assert len(data["payloadSha256"]) == 64 and data["captured"] is False


def test_a_retried_invoke_sends_nothing_again_and_a_second_visit_gets_a_new_key(world):
    url = _queue(world)
    _approve(world)
    case_id = _start(world)
    runner = world["runner"]
    first = runner.run(_action_event(case_id, {"letter": "x"}, entered="t1"))
    again = runner.run(_action_event(case_id, {"letter": "x"}, entered="t1"))
    assert again["output"] == first["output"]
    assert len(_messages(world, url)) == 1
    second = runner.run(_action_event(case_id, {"letter": "x"}, entered="t2"))
    assert second["output"]["idempotencyKey"] == f"{case_id}:send:2"
    assert _types(world, case_id).count("action_sent") == 2


def test_a_fifo_queue_gets_a_group_and_a_deduplication_id(world):
    url = _queue(world, "rfi-out.fifo", FifoQueue="true")
    _approve(world, rfi_definition("rfi-out.fifo"))
    case_id = _start(world)
    world["runner"].run(_action_event(case_id, {"letter": "x"}))
    got = world["sqs"].receive_message(
        QueueUrl=url,
        AttributeNames=["MessageGroupId", "MessageDeduplicationId"],
    )["Messages"]
    assert got[0]["Attributes"]["MessageGroupId"] == case_id
    assert len(got[0]["Attributes"]["MessageDeduplicationId"]) == 64


def test_a_payload_that_fails_its_schema_refers_and_sends_nothing(world):
    url = _queue(world)
    _approve(world)
    case_id = _start(world)
    result = world["runner"].run(_action_event(case_id, {"letter": 5}))
    assert result["status"] == "refer"
    assert "does not match its payloadSchema" in result["reason"]
    assert "5" not in result["reason"].split("(")[1]
    assert _messages(world, url) == []
    assert "action_sent" not in _types(world, case_id)


def test_a_draft_revision_sends_nowhere(world):
    url = _queue(world)
    definitions = world["runner"].definitions
    definitions.put_draft("workflow", rfi_definition(), author=WHO)
    case_id = _start(world, test=False)
    result = world["runner"].run(_action_event(case_id, {"letter": "x"}))
    assert result["status"] == "refer" and "a draft sends nowhere" in result["reason"]
    assert _messages(world, url) == []


def test_a_target_missing_from_the_stored_allowlist_is_refused(world):
    url = _queue(world)
    definitions = world["runner"].definitions
    draft = definitions.put_draft("workflow", rfi_definition(), author=WHO)
    # Approved without the allowlist, as no approval through the API does.
    definitions.approve(
        "workflow", "rfi", 1, approver=WHO, expected_updated_at=draft["updatedAt"]
    )
    case_id = _start(world)
    result = world["runner"].run(_action_event(case_id, {"letter": "x"}))
    assert result["status"] == "refer"
    assert "not in the revision's approved bindings" in result["reason"]
    assert _messages(world, url) == []


def test_a_test_case_captures_its_message_and_sends_nothing(world):
    url = _queue(world)
    _approve(world)
    case_id = _start(world, test=True)
    result = world["runner"].run(_action_event(case_id, {"letter": "x"}))
    assert result["status"] == "ok" and result["output"]["captured"] is True
    assert result["output"]["messageId"] is None
    assert _messages(world, url) == []
    event = world["runner"].cases.events(case_id)[-1]
    assert event["output"]["captured"] is True
    assert (
        "Captured"
        in world["api"].call(ADMIN, "getCase", {"caseId": case_id})["events"][-1][
            "summary"
        ]
    )


def test_a_large_payload_is_recorded_by_hash_and_size(world):
    _queue(world)
    _approve(world)
    case_id = _start(world)
    big = {"letter": "x" * (MAX_RECORDED_PAYLOAD_BYTES + 10)}
    world["runner"].run(_action_event(case_id, big))
    data = world["runner"].cases.events(case_id)[-1]["output"]
    assert "payload" not in data
    assert data["payloadBytes"] > MAX_RECORDED_PAYLOAD_BYTES


def test_a_refused_delivery_raises_for_the_error_task(world):
    _approve(world)  # the queue does not exist
    case_id = _start(world)
    with pytest.raises(ActionDeliveryFailed, match="refused the message"):
        world["runner"].run(_action_event(case_id, {"letter": "x"}))


def test_throttling_is_left_for_the_task_retry():
    class Throttled:
        meta = type("M", (), {"endpoint_url": "https://sqs.us-east-1.amazonaws.com"})

        def send_message(self, **_):
            raise ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "slow"}},
                "SendMessage",
            )

    with pytest.raises(ClientError):
        ActionSender(Throttled()).send_sqs(queue_arn("q"), "{}", "k", "g")


def test_a_payload_is_never_logged(world, caplog):
    _queue(world)
    _approve(world)
    case_id = _start(world)
    with caplog.at_level(logging.DEBUG):
        world["runner"].run(_action_event(case_id, {"letter": SECRET}))
    assert SECRET not in _our_logs(caplog)


# --- the agent step ----------------------------------------------------------------------


def _agent_event(case_id, reads=None):
    return {
        "caseId": case_id,
        "stepId": "draft",
        "kind": "agent",
        "step": {"type": "agent", "title": "Draft the letter"},
        "args": {
            "reads": reads
            if reads is not None
            else {
                "inputs.clinic": SECRET,
                "inputs.missing": ["discharge notes"],
                "inputs.not_read": "smuggled",
            }
        },
        "context": {},
    }


def test_an_agent_sends_only_its_declared_reads_and_records_its_output(world, caplog):
    _approve(world)
    case_id = _start(world)
    world["bedrock"].answers = [{"text": "Dear clinic, please send the notes."}]
    with caplog.at_level(logging.DEBUG):
        result = world["runner"].run(_agent_event(case_id))
    assert result == {
        "status": "ok",
        "output": {"text": "Dear clinic, please send the notes."},
    }
    (call,) = world["bedrock"].calls
    assert call["model_id"] == MODEL
    assert call["system_prompt"] == SYSTEM_PROMPT
    sent = json.dumps(call["content"])
    assert SECRET in call["content"][0]["text"]  # placed by {{ inputs.clinic }}
    assert "discharge notes" in call["content"][1]["text"]  # the unplaced read
    assert "smuggled" not in sent  # not declared, never sent
    # No forced tool choice, no sampling parameters from this module.
    assert "tool_choice" not in call and "temperature" not in call
    (tool,) = call["tool_config"]["tools"]
    assert tool["toolSpec"]["name"] == "respond"
    assert tool["toolSpec"]["inputSchema"]["json"] == LETTER_SCHEMA
    event = world["runner"].cases.events(case_id)[-1]
    assert event["type"] == "agent_output"
    assert event["output"]["model"] == MODEL
    assert event["output"]["readsUsed"] == ["inputs.clinic", "inputs.missing"]
    assert (event["output"]["inputTokens"], event["output"]["outputTokens"]) == (
        100,
        20,
    )
    assert event["output"]["metering"] == {
        f"Workflows/bedrock/{MODEL}": {
            "inputTokens": 100,
            "outputTokens": 20,
            "requests": 1,
        }
    }
    assert fold(world["runner"].cases.events(case_id))["agentOutputs"] == ["draft"]
    logged = _our_logs(caplog)
    assert SECRET not in logged and "Dear clinic" not in logged


class FakeConverse:
    """The bedrock-runtime client under the host's ``BedrockClient``."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    def converse(self, **request):
        self.requests.append(request)
        return {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "toolUse": {
                                "toolUseId": "t",
                                "name": "respond",
                                "input": {"text": "Dear clinic."},
                            }
                        }
                    ],
                }
            },
            "stopReason": "tool_use",
            "usage": {"inputTokens": 7, "outputTokens": 3, "totalTokens": 10},
        }


def test_the_host_client_sends_no_tool_choice_or_temperature_and_logs_no_prompt(
    world, caplog
):
    from idp_common.bedrock.client import BedrockClient

    client = BedrockClient(region=REGION, metrics_enabled=False)
    fake = FakeConverse()
    client._client = fake
    world["runner"].agents = AgentCaller(client, MODEL)
    _approve(world)
    case_id = _start(world)
    client_logger = logging.getLogger("idp_common.bedrock.client")
    level_before = client_logger.level
    with caplog.at_level(logging.INFO):
        result = world["runner"].run(_agent_event(case_id))
    assert result["output"] == {"text": "Dear clinic."}
    (request,) = fake.requests
    assert request["modelId"] == MODEL
    assert "toolChoice" not in request["toolConfig"]
    assert "temperature" not in request["inferenceConfig"]
    assert "topP" not in request["inferenceConfig"]
    event = world["runner"].cases.events(case_id)[-1]
    assert event["output"]["metering"] == {
        f"Workflows/bedrock/{MODEL}": {
            "inputTokens": 7,
            "outputTokens": 3,
            "totalTokens": 10,
            "requests": 1,
        }
    }
    logged = _our_logs(caplog)
    assert SECRET not in logged and "Dear clinic" not in logged
    assert "carry out one step" not in logged
    # The client's logger is back at the level it had before the step, whatever an
    # earlier test in the same process left it at.
    assert client_logger.level == level_before


def test_an_invalid_answer_is_retried_once_with_its_problems(world):
    _approve(world)
    case_id = _start(world)
    world["bedrock"].answers = [{"subject": "Records"}, {"text": "Dear clinic."}]
    result = world["runner"].run(_agent_event(case_id))
    assert result["status"] == "ok"
    first, second = world["bedrock"].calls
    assert len(first["content"]) == 2
    assert (
        "did not match the tool's input schema: $: required"
        in (second["content"][-1]["text"])
    )
    event = world["runner"].cases.events(case_id)[-1]
    assert event["output"]["attempts"] == 2
    assert event["output"]["inputTokens"] == 200


def test_two_invalid_answers_refer_and_record_an_error(world):
    _approve(world)
    case_id = _start(world)
    world["bedrock"].answers = [None, {"text": 3}]
    result = world["runner"].run(_agent_event(case_id))
    assert result["status"] == "refer"
    assert "did not match its schema after a retry" in result["reason"]
    events = world["runner"].cases.events(case_id)
    assert events[-1]["type"] == "error"
    assert events[-1]["output"]["code"] == "AgentOutputInvalid"
    assert "$.text: type" in events[-1]["output"]["message"]
    assert "agent_output" not in [e["type"] for e in events]
    assert "agentOutputs" not in fold(events)


def test_a_model_the_stack_does_not_grant_is_refused_before_bedrock(world):
    data = rfi_definition()
    data["steps"][0]["model"] = "us.anthropic.claude-haiku-4-5"
    world["runner"].definitions.put_draft("workflow", data, author=WHO)
    draft = world["runner"].definitions.get_revision("workflow", "rfi", 1)
    world["runner"].definitions.approve(
        "workflow", "rfi", 1, approver=WHO, expected_updated_at=draft["updatedAt"]
    )
    case_id = _start(world)
    result = world["runner"].run(_agent_event(case_id))
    assert result["status"] == "refer" and "WorkflowsAgentModelId" in result["reason"]
    assert world["bedrock"].calls == []


def test_a_stack_without_a_model_refers():
    runner = StepRunner(cases=None, definitions=None)  # type: ignore[arg-type]
    from idp_common.workflows.actions import OutboundRefused
    from idp_common.workflows.agent_steps import run_agent_step

    with pytest.raises(OutboundRefused, match="cannot run agent steps"):
        run_agent_step(runner, {"caseId": "c"}, "draft", {}, {})


@pytest.fixture
def hook_only_profile(monkeypatch):
    """Whether the active profile reads as hook-only, and which table was read."""
    from idp_common.config import hook_only

    hook_only.reset_cache()
    # "on" is True, False, or a state constant such as POLICY_UNCONFIRMED.
    state: dict[str, Any] = {"on": True, "tables": []}

    def reading(config_table_name=None, region=None):
        state["tables"].append(config_table_name)
        if isinstance(state["on"], str):
            return state["on"]
        return hook_only.HOOK_ONLY_ON if state["on"] else hook_only.HOOK_ONLY_OFF

    monkeypatch.setattr(hook_only, "active_profile_hook_only_state", reading)
    yield state
    hook_only.reset_cache()


def test_a_hook_only_profile_refers_the_case_before_bedrock(world, hook_only_profile):
    # #2611: the step's model call cannot go through a LambdaHook.
    from idp_common.config.hook_only import refusal_message

    world["runner"].agents.config_table_name = "config-table"
    _approve(world)
    case_id = _start(world)
    world["bedrock"].answers = [{"text": "Dear clinic."}]
    result = world["runner"].run(_agent_event(case_id))
    assert result["status"] == "refer"
    assert result["reason"] == refusal_message("workflow_agent_steps")
    assert world["bedrock"].calls == []
    assert hook_only_profile["tables"] == ["config-table"]
    assert "agent_output" not in [
        e["type"] for e in world["runner"].cases.events(case_id)
    ]


def test_an_unconfirmed_policy_is_retried_before_the_case_refers(
    world, hook_only_profile
):
    """#2765: the profile could not be read and nothing is known of it. The step
    makes no model call and does not refer the case at once: it raises, and the
    step function's ``raise_if_transient`` turns that into ``TransientError``,
    which the compiled task's Retry lists (its Catch refers the case only when
    the retries run out)."""
    from idp_common.config import hook_only
    from idp_common.utils.transient_errors import TransientError, raise_if_transient
    from idp_common.workflows.compiler import TRANSIENT_ERRORS

    hook_only_profile["on"] = hook_only.POLICY_UNCONFIRMED
    world["runner"].agents.config_table_name = "config-table"
    _approve(world)
    case_id = _start(world)
    world["bedrock"].answers = [{"text": "Dear clinic."}]
    with pytest.raises(hook_only.HookOnlyPolicyUnconfirmed) as raised:
        world["runner"].run(_agent_event(case_id))
    assert world["bedrock"].calls == []
    with pytest.raises(TransientError):
        raise_if_transient(raised.value, where="workflow step")
    assert TransientError.__name__ in TRANSIENT_ERRORS


def test_with_the_setting_off_the_agent_step_reaches_bedrock(world, hook_only_profile):
    hook_only_profile["on"] = False
    _approve(world)
    case_id = _start(world)
    world["bedrock"].answers = [{"text": "Dear clinic."}]
    result = world["runner"].run(_agent_event(case_id))
    assert result == {"status": "ok", "output": {"text": "Dear clinic."}}
    assert len(world["bedrock"].calls) == 1


def test_render_places_values_and_keeps_the_rest():
    text, rest = render(
        "To {{ a.b }}, about {{a.c}}: {{ unknown }}", {"a.b": "X", "a.c": [1], "d": 2}
    )
    assert text == "To X, about [1]: {{ unknown }}"
    assert rest == {"d": 2}


# --- provenance --------------------------------------------------------------------------


def test_a_decision_reading_an_agent_export_records_it():
    data = rfi_definition()
    data["models"] = {}
    decision = WorkflowDefinition.model_validate(
        {
            **data,
            "steps": data["steps"][:1]
            + [
                {
                    "id": "assess",
                    "type": "decision",
                    "model": "ruleset:x",
                    "inputs": "{% {'letter': $context.rfi.text} %}",
                },
                {
                    "id": "other",
                    "type": "decision",
                    "model": "ruleset:x",
                    "inputs": "{% {'claim': $context.inputs.claim_number} %}",
                },
                {"id": "end", "type": "verdict", "verdict": "x"},
            ],
        }
    )
    steps = {s.id: s for s in decision.steps}
    assert agent_sources(decision, steps["assess"]) == ["draft"]
    assert agent_sources(decision, steps["other"]) == []
    asl = compile(decision, step_function_arn=STEP_FUNCTION_ARN, state_machine_name="x")
    assert asl["States"]["assess"]["Arguments"]["step"]["agentSources"] == ["draft"]
    assert "agentSources" not in asl["States"]["other"]["Arguments"]["step"]
    assert agent_values_read({"agentSources": ["draft"]}, ["draft"]) == {
        "agentValuesRead": ["draft"]
    }
    assert agent_values_read({"agentSources": ["draft"]}, []) == {}
    assert agent_values_read({}, ["draft"]) == {}


# --- the request-for-information chain ----------------------------------------------------


def _run_chain(world, drafts: dict[str, str]):
    api, sfn, runner = world["api"], world["sfn"], world["runner"]
    api.call(AUTHOR, "startCase", {"workflowId": "rfi", "inputs": dict(INPUTS)})
    execution = sfn.executions[-1]
    asl = json.loads(sfn.machines[execution["stateMachineArn"]]["definition"])
    checks: list[str] = []

    def run_and_check(arguments):
        case_id = arguments["caseId"]
        before = len(runner.cases.events(case_id))
        result = runner.run(arguments)
        events = runner.cases.events(case_id)
        new = events[before:]
        own = next((e for e in new if e["type"] != "context_exported"), None)
        at = own["seq"] - 1 if own else events[-1]["seq"]
        replayed = fold(events, at_seq=at)
        context = arguments["context"]
        for name in sorted(set(context) | set(replayed)):
            assert _comparable(replayed.get(name)) == _comparable(context.get(name)), (
                f"{arguments['kind']} {arguments['stepId']}: replay differs on {name}"
            )
        checks.append(f"{arguments['kind']}:{arguments['stepId']}")
        return result

    def invoke(resource, arguments):
        if not resource.endswith(":lambda:invoke.waitForTaskToken"):
            assert resource == STEP_FUNCTION_ARN
            return run_and_check(arguments)
        payload = arguments["Payload"]
        run_and_check(payload)
        case_id, step_id = payload["caseId"], payload["stepId"]
        desk = world["desk"]
        (draft,) = [p for p in desk.content(case_id, step_id) if p["type"] == "draft"]
        assert draft["data"]["text"] == "Dear clinic, please send the notes."
        answered = desk.answer(case_id, step_id, {"send": True}, drafts=drafts)
        assert answered == "answered"
        return world["callbacks"].sent[-1]["output"]

    output = Machine(asl, invoke).run(json.loads(execution["input"]))
    return execution["name"], output, checks


@pytest.mark.parametrize(
    ("drafts", "letter"),
    [
        (
            {"letter": "Dear clinic, edited by a person."},
            "Dear clinic, edited by a person.",
        ),
        ({}, "Dear clinic, please send the notes."),
    ],
)
def test_the_request_for_information_chain(world, drafts, letter):
    url = _queue(world)
    _approve(world)
    world["bedrock"].answers = [{"text": "Dear clinic, please send the notes."}]
    case_id, _, checks = _run_chain(world, drafts)
    assert checks == [
        "agent:draft",
        "human_task:review",
        "action:send",
        "verdict:sent",
    ]
    (message,) = _messages(world, url)
    assert message["payload"] == {"claim": "CLM-1001", "letter": letter}
    assert message["idempotencyKey"] == f"{case_id}:send:1"
    case = world["api"].call(ADMIN, "getCase", {"caseId": case_id})
    assert case["status"] == "closed"
    assert case["verdict"]["verdict"] == "info_requested"
    types = [e["type"] for e in case["events"]]
    assert types.index("agent_output") < types.index("task_created")
    assert types.index("task_answered") < types.index("action_sent")
    assert fold(world["runner"].cases.events(case_id))["agentOutputs"] == ["draft"]


def test_an_output_schema_file_with_document_metadata_reaches_bedrock_stripped():
    """A customer schema file carries $schema and $id, which Bedrock refuses in a
    tool's input schema; the wire form drops them and the answer still validates."""
    from idp_common.workflows.agent_steps import AgentCaller, wire_schema

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:example:rfi-draft",
        "type": "object",
        "required": ["body"],
        "properties": {"body": {"type": "string", "$comment": "the letter"}},
    }
    wire, _ = wire_schema(schema)
    assert "$schema" not in wire and "$id" not in wire
    assert "$comment" not in wire["properties"]["body"]
    assert schema["$id"] == "urn:example:rfi-draft"  # the authored schema is untouched

    seen = {}

    class Client:
        def invoke_model(self, **kwargs):
            seen.update(kwargs)
            return {"response": {}}

    AgentCaller(client=Client(), model_id="m").call(
        "m", schema, [{"text": "x"}], "draft"
    )
    sent = seen["tool_config"]["tools"][0]["toolSpec"]["inputSchema"]["json"]
    assert "$schema" not in sent and "$id" not in sent
