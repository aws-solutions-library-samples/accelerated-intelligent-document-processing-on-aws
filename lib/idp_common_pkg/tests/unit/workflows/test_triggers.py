# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Triggers: the definition syntax, prefix matching, input mapping, the S3 and SQS
paths of the trigger function, idempotency, and the wiring approval and retirement do.

The stores run against moto (DynamoDB, S3, SQS). Lambda's event source mapping calls are
a stub (``StubLambda``), because what matters is which mappings the Workflow API asks
for and when; Step Functions is the shared stub. The end-to-end test runs the compiled
state machine in ``asl_sim.Machine``, with the real step runner and document signal.
"""

import datetime as dt
import json
from decimal import Decimal

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionConflict, DefinitionStore
from idp_common.workflows.documents import (
    DocumentSignal,
    DocumentSubmitter,
    TaskTokens,
    s3_json_reader,
    token_key,
)
from idp_common.workflows.models import (
    TRIGGER_BODY_MAX_BYTES,
    TRIGGER_INTAKE_ROOT,
    S3Trigger,
    WorkflowDefinition,
    validate_definition,
)
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner
from idp_common.workflows.triggers import (
    INTAKE_ROOT,
    TriggerRunner,
    TriggerStore,
    TriggerWiring,
    ancestor_prefixes,
    body_inputs,
    build_inputs,
    s3_claim_key,
    sqs_claim_key,
)

from .asl_sim import Machine
from .workflow_fixtures import (
    GoldenEngine,
    StubStepFunctions,
    emitted,
    make_table,
    recorded_metrics,
)

pytestmark = pytest.mark.unit

ACCOUNT = "123456789012"  # moto's
INPUT, OUTPUT = "idp-input", "idp-output"
ARN_PREFIX = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:"
STEP_ARN = f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:idp-workflow-steps"
TRIGGER_ARN = f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:idp-workflow-triggers"
ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))

# The two examples docs/workflows-design.md shows, verbatim.
S3_EXAMPLE = """
triggers:
  - id: vet-claims
    kind: s3
    prefix: workflow-intake/pet-claims/
    inputs:
      claim_packet: {from: object_uri}
      claim_number: {from: attribute, name: claim_number}
      channel: {from: key_segment, index: 1}
"""
SQS_EXAMPLE = """
bindings:
  claim-intake:
    kind: sqs
    queueArn: arn:aws:sqs:us-east-1:123456789012:claim-intake
triggers:
  - id: claim-messages
    kind: sqs
    queue: claim-intake
"""
BODY_EXAMPLE = """
triggers:
  - id: claim-files
    kind: s3
    prefix: workflow-intake/claim-files/
    body:
      documents: [claim_packet]
    inputs:
      channel: {from: key_segment, index: 1}
"""


def definition(workflow_id="claim", triggers=None, bindings=None, **extra):
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Claim",
        "identifiers": ["claim_number"],
        "input": {
            "schema": {
                "type": "object",
                "required": ["claim_packet", "claim_number"],
                "properties": {
                    "claim_packet": {"type": "string"},
                    "claim_number": {"type": "string"},
                    "channel": {"type": "string"},
                },
            }
        },
        "bindings": bindings or {},
        "triggers": triggers or [],
        "steps": [{"id": "ok", "type": "verdict", "verdict": "ok"}],
        **extra,
    }


def s3_trigger(trigger_id="vet-claims", prefix="workflow-intake/pet-claims/"):
    return {
        "id": trigger_id,
        "kind": "s3",
        "prefix": prefix,
        "inputs": {
            "claim_packet": {"from": "object_uri"},
            "claim_number": {"from": "attribute", "name": "claim_number"},
        },
    }


def body_definition():
    """The documented JSON file trigger, with a list of documents and a nested input."""
    document = definition(**yaml.safe_load(BODY_EXAMPLE))
    document["triggers"][0]["body"]["documents"].append("attachments")
    document["input"]["schema"]["properties"].update(
        {
            "attachments": {"type": "array", "items": {"type": "string"}},
            "pet": {
                "type": "object",
                "required": ["name"],
                "properties": {"name": {"type": "string"}, "age": {"type": "number"}},
            },
            "attestation": {"type": "string"},
        }
    )
    return document


class StubLambda:
    """create_event_source_mapping / delete_event_source_mapping, recorded."""

    def __init__(self):
        self.mappings: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail_create_for: set[str] = set()
        self.fail_delete: set[str] = set()
        self._n = 0

    def create_event_source_mapping(self, **kwargs):
        queue = kwargs["EventSourceArn"]
        self.calls.append(("create", queue))
        if queue in self.fail_create_for:
            raise ClientError(
                {"Error": {"Code": "InvalidParameterValueException", "Message": "no"}},
                "CreateEventSourceMapping",
            )
        if any(m["EventSourceArn"] == queue for m in self.mappings.values()):
            raise ClientError(
                {"Error": {"Code": "ResourceConflictException", "Message": "exists"}},
                "CreateEventSourceMapping",
            )
        self._n += 1
        uuid = f"uuid-{self._n}"
        self.mappings[uuid] = dict(kwargs)
        return {"UUID": uuid}

    def delete_event_source_mapping(self, *, UUID):
        self.calls.append(("delete", UUID))
        if UUID in self.fail_delete:
            raise ClientError(
                {"Error": {"Code": "ServiceException", "Message": "down"}},
                "DeleteEventSourceMapping",
            )
        if UUID not in self.mappings:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
                "DeleteEventSourceMapping",
            )
        del self.mappings[UUID]


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_REGION", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        s3 = boto3.client("s3")
        for bucket in (INPUT, OUTPUT):
            s3.create_bucket(Bucket=bucket)
        sqs = boto3.client("sqs")
        sfn = StubStepFunctions()
        lam = StubLambda()
        metrics, lines = recorded_metrics()
        workflows = make_table(resource, "workflows")
        api = wf.Api(
            cases=CaseStore(make_table(resource, "cases", gsi=True)),
            definitions=DefinitionStore(workflows),
            policies=PolicyStore(make_table(resource, "policies")),
            state_machines=StateMachines(
                client=sfn,
                stack_name="idp",
                arn_prefix=ARN_PREFIX,
                role_arn=f"arn:aws:iam::{ACCOUNT}:role/wf",
                step_function_arn=STEP_ARN,
            ),
            metrics=metrics,
            triggers=TriggerWiring(
                lambda_client=lam, sqs_client=sqs, function_arn=TRIGGER_ARN
            ),
        )
        runner = TriggerRunner(
            api=api, store=TriggerStore(workflows), s3=s3, input_bucket=INPUT
        )
        yield {
            "api": api,
            "s3": s3,
            "sqs": sqs,
            "sfn": sfn,
            "lambda": lam,
            "runner": runner,
            "lines": lines,
            "workflows": workflows,
            "resource": resource,
        }


def approve(api, document):
    draft = api.call(AUTHOR, "putWorkflowDraft", {"definition": document})
    assert draft["problems"] == []
    return api.call(
        ADMIN,
        "approveRevision",
        {"workflowId": document["id"], "revision": draft["revision"]},
    )


def queue(world, name, *, redrive=True, visibility=120):
    attributes = {"VisibilityTimeout": str(visibility)}
    if redrive:
        dlq = world["sqs"].create_queue(QueueName=f"{name}-dlq")["QueueUrl"]
        dlq_arn = world["sqs"].get_queue_attributes(
            QueueUrl=dlq, AttributeNames=["QueueArn"]
        )["Attributes"]["QueueArn"]
        attributes["RedrivePolicy"] = json.dumps(
            {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"}
        )
    world["sqs"].create_queue(
        QueueName=name,
        Attributes=attributes,
        tags={"idp:workflow-source": "true"},
    )
    return f"arn:aws:sqs:us-east-1:{ACCOUNT}:{name}"


def sqs_definition(world, workflow_id="claim", names=("intake",), **queue_kwargs):
    bindings = {
        n: {"kind": "sqs", "queueArn": queue(world, n, **queue_kwargs)} for n in names
    }
    return definition(
        workflow_id,
        bindings=bindings,
        triggers=[{"id": f"from-{n}", "kind": "sqs", "queue": n} for n in names],
    )


def put_object(world, key, metadata=None, body=b"%PDF-1.7 claim"):
    world["s3"].put_object(Bucket=INPUT, Key=key, Body=body, Metadata=metadata or {})


def object_event(key, sequencer="0055AED6DCD90281E5"):
    return {
        "bucket": {"name": INPUT},
        "object": {"key": key, "etag": "e", "sequencer": sequencer, "size": 14},
    }


def sqs_record(queue_arn, body, message_id="m-1"):
    return {
        "messageId": message_id,
        "eventSource": "aws:sqs",
        "eventSourceARN": queue_arn,
        "body": body if isinstance(body, str) else json.dumps(body),
    }


def claim(world, key):
    return world["workflows"].get_item(Key=key).get("Item")


def cases_of(world, workflow_id="claim"):
    return world["api"].call(AUTHOR, "listCases", {"workflowId": workflow_id})["items"]


# --- the syntax --------------------------------------------------------------------


def test_the_documented_examples_parse_with_no_problems():
    for text in (S3_EXAMPLE, SQS_EXAMPLE, BODY_EXAMPLE):
        data = definition(**yaml.safe_load(text))
        assert validate_definition(WorkflowDefinition.model_validate(data)) == []
    parsed = WorkflowDefinition.model_validate(definition(**yaml.safe_load(S3_EXAMPLE)))
    (trigger,) = parsed.triggers
    assert isinstance(trigger, S3Trigger)
    assert {name: s.source for name, s in trigger.inputs.items()} == {
        "claim_packet": "object_uri",
        "claim_number": "attribute",
        "channel": "key_segment",
    }


@pytest.mark.parametrize(
    "prefix, problem",
    [
        (TRIGGER_INTAKE_ROOT, "must be a folder under"),
        ("workflows/claims/", "must be a folder under"),
        ("workflow-intake-claims/", "must be a folder under"),
        ("workflow-intake/claims", "must end with '/'"),
        ("workflow-intake//claims/", "'//'"),
        ("workflow-intake/./claims/", "'.' or '..'"),
        ("workflow-intake/" + "a/" * 100, "more than 100 folders"),
    ],
)
def test_a_prefix_outside_the_root_or_not_a_folder_is_a_problem(prefix, problem):
    data = definition(triggers=[s3_trigger(prefix=prefix)])
    (found,) = validate_definition(WorkflowDefinition.model_validate(data))
    assert problem in found


def test_prefixes_of_one_definition_may_not_nest_but_siblings_may():
    nested = definition(
        triggers=[
            s3_trigger("a", "workflow-intake/claims/"),
            s3_trigger("b", "workflow-intake/claims/vet/"),
        ]
    )
    (found,) = validate_definition(WorkflowDefinition.model_validate(nested))
    assert "overlaps" in found
    siblings = definition(
        triggers=[
            s3_trigger("a", "workflow-intake/claims/"),
            s3_trigger("b", "workflow-intake/claims-vet/"),
        ]
    )
    assert validate_definition(WorkflowDefinition.model_validate(siblings)) == []


def test_an_attribute_name_that_is_not_an_attribute_key_is_a_schema_error():
    bad = s3_trigger()
    bad["inputs"]["claim_number"] = {"from": "attribute", "name": "Claim Number"}
    with pytest.raises(Exception, match="pattern"):
        WorkflowDefinition.model_validate(definition(triggers=[bad]))


def test_an_open_input_schema_accepts_any_mapped_input():
    data = definition(triggers=[s3_trigger()])
    data["triggers"][0]["inputs"]["extra"] = {"from": "key"}
    closed = validate_definition(WorkflowDefinition.model_validate(data))
    assert closed == [
        "trigger 'vet-claims' maps input 'extra', which the workflow's input schema "
        "does not declare"
    ]
    data["input"]["schema"]["additionalProperties"] = True
    assert validate_definition(WorkflowDefinition.model_validate(data)) == []


def test_a_document_input_must_be_declared_and_not_mapped_from_the_upload():
    data = body_definition()
    data["triggers"][0]["body"]["documents"].append("ghost")
    data["triggers"][0]["inputs"]["attachments"] = {"from": "key"}
    assert validate_definition(WorkflowDefinition.model_validate(data)) == [
        "trigger 'claim-files' names input 'attachments' as a document and maps it "
        "from the upload, which would replace the document",
        "trigger 'claim-files' names document input 'ghost', which the workflow's "
        "input schema does not declare",
    ]
    # An open schema declares any name; the mapping still replaces the document.
    data["input"]["schema"]["additionalProperties"] = True
    (found,) = validate_definition(WorkflowDefinition.model_validate(data))
    assert "'attachments' as a document" in found


# --- matching and mapping ----------------------------------------------------------


def test_ancestor_prefixes_are_the_keys_folders_under_the_root_longest_first():
    assert ancestor_prefixes("workflow-intake/a/b/c.pdf") == [
        "workflow-intake/a/b/",
        "workflow-intake/a/",
    ]
    assert ancestor_prefixes("workflow-intake/c.pdf") == []
    assert ancestor_prefixes("inbox/a/c.pdf") == []
    assert INTAKE_ROOT == TRIGGER_INTAKE_ROOT


def test_the_longest_claimed_prefix_wins(world):
    store = TriggerStore(world["workflows"])
    for prefix, workflow_id in (
        ("workflow-intake/claims/", "claim"),
        ("workflow-intake/claims/vet/", "vet"),
    ):
        world["workflows"].put_item(
            Item={
                **s3_claim_key(prefix),
                "workflowId": workflow_id,
                "revision": 1,
                "triggerId": "t",
            }
        )
    assert store.match("workflow-intake/claims/vet/x/a.pdf")["workflowId"] == "vet"
    assert store.match("workflow-intake/claims/vet/a.pdf")["prefix"] == (
        "workflow-intake/claims/vet/"
    )
    assert store.match("workflow-intake/claims/a.pdf")["workflowId"] == "claim"
    assert store.match("workflow-intake/claims-vet/a.pdf") is None
    assert store.match("workflow-intake/other/a.pdf") is None


def test_inputs_are_built_from_the_declared_sources():
    trigger = S3Trigger.model_validate(
        {
            "id": "t",
            "kind": "s3",
            "prefix": "workflow-intake/claims/",
            "inputs": {
                "uri": {"from": "object_uri"},
                "key": {"from": "key"},
                "folder": {"from": "key_segment", "index": 1},
                "name": {"from": "key_segment", "index": -1},
                "far": {"from": "key_segment", "index": 9},
                "claim_number": {"from": "attribute", "name": "claim_number"},
                "amount": {"from": "attribute", "name": "amount"},
                "absent": {"from": "attribute", "name": "nope"},
            },
        }
    )
    key = "workflow-intake/claims/a b.pdf"
    inputs = build_inputs(
        trigger, INPUT, key, {"claim_number": "CLM-7", "amount": 12.5}
    )
    assert inputs == {
        "uri": f"s3://{INPUT}/{key}",
        "key": key,
        "folder": "claims",
        "name": "a b.pdf",
        "claim_number": "CLM-7",
        "amount": Decimal("12.5"),
    }


def test_the_upload_time_is_in_utc_as_a_date_time_or_a_date():
    trigger = S3Trigger.model_validate(
        {
            "id": "t",
            "kind": "s3",
            "prefix": "workflow-intake/claims/",
            "inputs": {
                "received_at": {"from": "upload_time"},
                "received_date": {"from": "upload_time", "format": "date"},
            },
        }
    )
    key = "workflow-intake/claims/a.pdf"
    evening = dt.datetime(
        2026, 12, 8, 21, 30, 5, 250000, tzinfo=dt.timezone(dt.timedelta(hours=-5))
    )
    assert build_inputs(trigger, INPUT, key, {}, evening) == {
        "received_at": "2026-12-09T02:30:05Z",
        "received_date": "2026-12-09",
    }
    # No upload time leaves the inputs unset, as a missing attribute does.
    assert build_inputs(trigger, INPUT, key, {}) == {}


def test_a_body_at_the_limit_is_read_and_one_byte_more_is_not():
    trigger = S3Trigger.model_validate(yaml.safe_load(BODY_EXAMPLE)["triggers"][0])
    key = "workflow-intake/claim-files/r.json"
    filler = "x" * (TRIGGER_BODY_MAX_BYTES - len(b'{"a": ""}'))
    at_limit = json.dumps({"a": filler}).encode()
    assert len(at_limit) == TRIGGER_BODY_MAX_BYTES
    assert body_inputs(trigger, INPUT, key, at_limit) == ({"a": filler}, "")
    assert body_inputs(trigger, INPUT, key, at_limit + b" ") == (
        None,
        f"its body is over {TRIGGER_BODY_MAX_BYTES} bytes",
    )


def test_a_document_input_that_is_absent_or_null_is_left_to_the_schema():
    trigger = S3Trigger.model_validate(yaml.safe_load(BODY_EXAMPLE)["triggers"][0])
    key = "workflow-intake/claim-files/r.json"
    assert body_inputs(trigger, INPUT, key, b"{}") == ({}, "")
    assert body_inputs(trigger, INPUT, key, b'{"claim_packet": null}') == (
        {"claim_packet": None},
        "",
    )


# --- the S3 path -------------------------------------------------------------------


def test_an_object_under_a_trigger_prefix_starts_a_case_at_arrival(world):
    approved = approve(world["api"], definition(triggers=[s3_trigger()]))
    key = "workflow-intake/pet-claims/2026/claim.pdf"
    put_object(world, key, {"idp-attr-claim-number": "CLM-2026-0001"})
    assert world["runner"].on_object(object_event(key)) == "started"
    (summary,) = cases_of(world)
    case = world["api"].cases.get_case(summary["caseId"])
    assert case["workflow"] == {"id": "claim", "revision": approved["revision"]}
    assert case["identifiers"] == {"claim_number": "CLM-2026-0001"}
    assert case["startedBy"] == {"kind": "system", "id": "trigger:claim/vet-claims"}
    started = world["api"].cases.events(summary["caseId"])[0]
    assert started["type"] == "case_started"
    assert started["output"]["inputs"] == {
        "claim_packet": f"s3://{INPUT}/{key}",
        "claim_number": "CLM-2026-0001",
    }
    # The same code path as startCase: the revision's execution started.
    (execution,) = world["sfn"].executions
    assert execution["name"] == summary["caseId"]
    assert ("CasesStarted", {"WorkflowId": "claim"}, 1) in emitted(world["lines"])


def test_an_attribute_from_the_sidecar_is_read_as_the_host_reads_it(world):
    approve(world["api"], definition(triggers=[s3_trigger()]))
    key = "workflow-intake/pet-claims/claim.pdf"
    sidecar = key + ".idp-attributes.json"
    world["s3"].put_object(
        Bucket=INPUT, Key=sidecar, Body=json.dumps({"claim_number": "CLM-9"}).encode()
    )
    put_object(world, key, {"idp-attributes-uri": f"s3://{INPUT}/{sidecar}"})
    # The sidecar's own event starts nothing.
    assert world["runner"].on_object(object_event(sidecar)) == "not-a-document"
    assert world["runner"].on_object(object_event(key)) == "started"
    (summary,) = cases_of(world)
    assert summary["identifiers"] == {"claim_number": "CLM-9"}


def test_a_redelivered_event_starts_one_case_and_a_new_upload_another(world):
    approve(world["api"], definition(triggers=[s3_trigger()]))
    key = "workflow-intake/pet-claims/claim.pdf"
    put_object(world, key, {"idp-attr-claim-number": "CLM-1"})
    runner = world["runner"]
    assert runner.on_object(object_event(key, "AAA")) == "started"
    assert runner.on_object(object_event(key, "AAA")) == "duplicate"
    assert len(cases_of(world)) == 1
    assert len(world["sfn"].executions) == 1
    assert runner.on_object(object_event(key, "BBB")) == "started"
    assert len(cases_of(world)) == 2


def test_an_object_whose_inputs_fail_the_schema_is_refused_and_counted(world, caplog):
    approve(world["api"], definition(triggers=[s3_trigger()]))
    key = "workflow-intake/pet-claims/claim.pdf"
    put_object(world, key)  # no claim_number attribute: a required input is missing
    assert world["runner"].on_object(object_event(key)) == "refused"
    assert cases_of(world) == []
    assert ("TriggerRefused", {"WorkflowId": "claim"}, 1) in emitted(world["lines"])
    assert key not in caplog.text and "claim_number" not in caplog.text


@pytest.mark.parametrize(
    "key, outcome",
    [
        ("inbox/claim.pdf", "outside-root"),
        ("workflow-intake/pet-claims/", "not-a-document"),
        (
            "workflow-intake/pet-claims/malware-protection-resource-validation-object",
            "not-a-document",
        ),
        ("workflow-intake/nobody/claim.pdf", "unmatched"),
    ],
)
def test_what_is_not_a_claimed_document_starts_nothing(world, key, outcome):
    approve(world["api"], definition(triggers=[s3_trigger()]))
    assert world["runner"].on_object(object_event(key)) == outcome
    assert cases_of(world) == []
    assert world["s3"].list_objects_v2(Bucket=INPUT).get("KeyCount", 0) == 0


def test_an_object_of_another_bucket_starts_nothing(world):
    approve(world["api"], definition(triggers=[s3_trigger()]))
    event = object_event("workflow-intake/pet-claims/a.pdf")
    event["bucket"]["name"] = OUTPUT
    assert world["runner"].on_object(event) == "other-bucket"


def test_an_unmatched_object_is_counted(world):
    assert world["runner"].on_object(object_event("workflow-intake/x/a.pdf")) == (
        "unmatched"
    )
    assert ("TriggerUnmatched", {}, 1) in emitted(world["lines"])


def test_an_object_deleted_before_its_case_starts_starts_nothing(world):
    approve(world["api"], definition(triggers=[s3_trigger()]))
    assert (
        world["runner"].on_object(object_event("workflow-intake/pet-claims/gone.pdf"))
        == "gone"
    )
    assert cases_of(world) == []


# --- JSON files --------------------------------------------------------------------


def test_the_documented_json_file_starts_the_case_the_docs_describe(world):
    approve(world["api"], definition(**yaml.safe_load(BODY_EXAMPLE)))
    folder = "workflow-intake/claim-files/CLM-2026-0001/"
    put_object(world, folder + "claim.pdf")
    # The document the JSON file names starts nothing, and is not unmatched.
    assert world["runner"].on_object(object_event(folder + "claim.pdf")) == "not-json"
    assert [m for m in emitted(world["lines"]) if m[0].startswith("Trigger")] == []
    body = {"claim_number": "CLM-2026-0001", "claim_packet": "claim.pdf"}
    put_object(world, folder + "claim.json", body=json.dumps(body).encode())
    assert world["runner"].on_object(object_event(folder + "claim.json")) == "started"
    (summary,) = cases_of(world)
    assert summary["identifiers"] == {"claim_number": "CLM-2026-0001"}
    started = world["api"].cases.events(summary["caseId"])[0]
    assert started["output"]["inputs"] == {
        "claim_number": "CLM-2026-0001",
        "claim_packet": f"s3://{INPUT}/{folder}claim.pdf",
        "channel": "claim-files",
    }


def test_a_json_files_members_are_the_inputs_and_the_triggers_own_win(world):
    approve(world["api"], body_definition())
    folder = "workflow-intake/claim-files/CLM-7/"
    body = {
        "claim_number": "CLM-7",
        "claim_packet": "claim.pdf",
        "attachments": ["notes.pdf", "x-ray 1.png"],
        "pet": {"name": "Rex", "age": 4.5},
        "attestation": "I confirm that the information I am sending is true.",
        "channel": "set by the sender",
    }
    # The extension's case does not matter.
    put_object(world, folder + "request.JSON", body=json.dumps(body).encode())
    assert world["runner"].on_object(object_event(folder + "request.JSON")) == (
        "started"
    )
    (summary,) = cases_of(world)
    started = world["api"].cases.events(summary["caseId"])[0]
    assert started["output"]["inputs"] == {
        **body,
        "claim_packet": f"s3://{INPUT}/{folder}claim.pdf",
        "attachments": [
            f"s3://{INPUT}/{folder}notes.pdf",
            f"s3://{INPUT}/{folder}x-ray 1.png",
        ],
        "pet": {"name": "Rex", "age": Decimal("4.5")},
        # The trigger's mapping replaces the body's member of the same name.
        "channel": "claim-files",
    }


def test_the_upload_time_comes_from_s3_and_replaces_the_senders(world):
    document = body_definition()
    document["triggers"][0]["inputs"]["received_at"] = {"from": "upload_time"}
    document["input"]["schema"]["properties"].update(
        {
            "received_at": {"type": "string", "format": "date-time"},
            "received_date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
        }
    )
    approve(world["api"], document)
    key = "workflow-intake/claim-files/CLM-8/claim.json"
    body = {
        "claim_number": "CLM-8",
        "claim_packet": "claim.pdf",
        "received_at": "2020-01-01T00:00:00Z",
        "received_date": "2026-08-18",
    }
    put_object(world, key, body=json.dumps(body).encode())
    uploaded = world["s3"].head_object(Bucket=INPUT, Key=key)["LastModified"]
    assert world["runner"].on_object(object_event(key)) == "started"
    (summary,) = cases_of(world)
    inputs = world["api"].cases.events(summary["caseId"])[0]["output"]["inputs"]
    assert inputs["received_at"] == (
        uploaded.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    # A date the sender states, and the trigger does not map, is the sender's.
    assert inputs["received_date"] == "2026-08-18"


NOT_AN_OBJECT = "its body is not a JSON object"
NOT_A_FILE_NAME = "its document input 'claim_packet' is not a file name"


@pytest.mark.parametrize(
    "raw, why",
    [
        (b"{not json", NOT_AN_OBJECT),
        (b'["a", "list"]', NOT_AN_OBJECT),
        (b'{"claim_number": "C-1", "pet": {"name": "R", "age": NaN}}', NOT_AN_OBJECT),
        (b"[" * 5000 + b"]" * 5000, NOT_AN_OBJECT),
        (
            json.dumps({"claim_number": "C-1", "claim_packet": "x" * 70000}).encode(),
            f"its body is over {TRIGGER_BODY_MAX_BYTES} bytes",
        ),
        (
            json.dumps(
                {"claim_number": "C-1", "claim_packet": "../C-2/a.pdf"}
            ).encode(),
            NOT_A_FILE_NAME,
        ),
        (
            json.dumps({"claim_number": "C-1", "claim_packet": "sub/a.pdf"}).encode(),
            NOT_A_FILE_NAME,
        ),
        (
            json.dumps(
                {"claim_number": "C-1", "claim_packet": "s3://b/a.pdf"}
            ).encode(),
            NOT_A_FILE_NAME,
        ),
        (
            json.dumps({"claim_number": "C-1", "claim_packet": ".."}).encode(),
            NOT_A_FILE_NAME,
        ),
        (
            json.dumps({"claim_number": "C-1", "claim_packet": 7}).encode(),
            NOT_A_FILE_NAME,
        ),
        (
            json.dumps(
                {"claim_number": "C-1", "claim_packet": "a.pdf", "attachments": [{}]}
            ).encode(),
            "its document input 'attachments' is not a file name",
        ),
        # Read and resolved, then refused by the input schema as startCase refuses it.
        (json.dumps({"claim_number": "C-1"}).encode(), "BadRequest"),
    ],
    ids=[
        "not-json",
        "not-an-object",
        "nan",
        "too-deep",
        "too-large",
        "parent-folder",
        "sub-folder",
        "uri",
        "dot-dot",
        "number",
        "list-item",
        "schema",
    ],
)
def test_a_json_file_that_cannot_start_a_case_is_refused_and_counted(
    world, caplog, raw, why
):
    approve(world["api"], body_definition())
    key = "workflow-intake/claim-files/C-1/request.json"
    put_object(world, key, body=raw)
    assert world["runner"].on_object(object_event(key)) == "refused"
    assert cases_of(world) == []
    assert ("TriggerRefused", {"WorkflowId": "claim"}, 1) in emitted(world["lines"])
    assert why in caplog.text
    assert "C-1" not in caplog.text


# --- the SQS path ------------------------------------------------------------------


def test_a_message_body_is_the_cases_inputs(world):
    document = sqs_definition(world)
    approve(world["api"], document)
    arn = document["bindings"]["intake"]["queueArn"]
    body = {"claim_packet": f"s3://{INPUT}/a.pdf", "claim_number": "CLM-5"}
    out = world["runner"].on_messages([sqs_record(arn, body)])
    assert out == {"batchItemFailures": []}
    (summary,) = cases_of(world)
    assert summary["identifiers"] == {"claim_number": "CLM-5"}
    case = world["api"].cases.get_case(summary["caseId"])
    assert case["startedBy"] == {"kind": "system", "id": "trigger:claim/from-intake"}


def test_refused_messages_are_batch_item_failures_and_the_rest_start(world):
    document = sqs_definition(world)
    approve(world["api"], document)
    arn = document["bindings"]["intake"]["queueArn"]
    good = {"claim_packet": "s3://b/a.pdf", "claim_number": "CLM-1"}
    out = world["runner"].on_messages(
        [
            sqs_record(arn, good, "ok-1"),
            sqs_record(arn, "{not json", "bad-json"),
            sqs_record(arn, ["a", "list"], "not-object"),
            sqs_record(arn, {"claim_packet": "s3://b/a.pdf"}, "schema"),
            sqs_record(arn, {**good, "claim_number": "CLM-2"}, "ok-2"),
        ]
    )
    assert out == {
        "batchItemFailures": [
            {"itemIdentifier": "bad-json"},
            {"itemIdentifier": "not-object"},
            {"itemIdentifier": "schema"},
        ]
    }
    assert len(cases_of(world)) == 2
    refused = [m for m in emitted(world["lines"]) if m[0] == "TriggerRefused"]
    assert len(refused) == 3


def test_a_redelivered_message_starts_one_case(world):
    document = sqs_definition(world)
    approve(world["api"], document)
    arn = document["bindings"]["intake"]["queueArn"]
    body = {"claim_packet": "s3://b/a.pdf", "claim_number": "CLM-1"}
    runner = world["runner"]
    assert runner.on_messages([sqs_record(arn, body, "m-1")])["batchItemFailures"] == []
    assert runner.on_messages([sqs_record(arn, body, "m-1")])["batchItemFailures"] == []
    assert len(cases_of(world)) == 1
    runner.on_messages([sqs_record(arn, body, "m-2")])
    assert len(cases_of(world)) == 2


def test_a_message_from_a_queue_no_live_trigger_reads_is_a_failure(world):
    arn = queue(world, "stray")
    out = world["runner"].on_messages([sqs_record(arn, {"a": 1}, "m-1")])
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert ("TriggerUnmatched", {}, 1) in emitted(world["lines"])


def test_a_fault_on_one_message_fails_only_that_message(world, monkeypatch):
    document = sqs_definition(world)
    approve(world["api"], document)
    arn = document["bindings"]["intake"]["queueArn"]
    real = world["api"].start_case
    calls = []

    def flaky(principal, args):
        calls.append(args["idempotencyKey"])
        if len(calls) == 1:
            raise RuntimeError("throttled")
        return real(principal, args)

    monkeypatch.setattr(world["api"], "start_case", flaky)
    body = {"claim_packet": "s3://b/a.pdf", "claim_number": "CLM-1"}
    out = world["runner"].on_messages(
        [sqs_record(arn, body, "m-1"), sqs_record(arn, body, "m-2")]
    )
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


# --- approval wires, retirement unwires --------------------------------------------


def test_approval_claims_the_prefixes_and_records_them(world):
    approved = approve(world["api"], definition(triggers=[s3_trigger()]))
    item = claim(world, s3_claim_key("workflow-intake/pet-claims/"))
    assert (item["workflowId"], int(item["revision"]), item["triggerId"]) == (
        "claim",
        approved["revision"],
        "vet-claims",
    )
    record = world["api"].definitions.triggers_of("claim")
    assert record["s3"] == {"workflow-intake/pet-claims/": "vet-claims"}
    assert world["lambda"].calls == []  # an s3 trigger needs no mapping


def test_a_prefix_another_workflow_claims_is_refused_and_a_nested_one_is_not(world):
    api = world["api"]
    approve(api, definition("claim", triggers=[s3_trigger()]))
    with pytest.raises(wf.Conflict, match="claimed by workflow 'claim'"):
        approve(api, definition("other", triggers=[s3_trigger()]))
    assert api.definitions.get("workflow", "other")["liveRevision"] is None
    approve(
        api,
        definition(
            "vet", triggers=[s3_trigger(prefix="workflow-intake/pet-claims/vet/")]
        ),
    )
    store = TriggerStore(world["workflows"])
    assert store.match("workflow-intake/pet-claims/vet/a.pdf")["workflowId"] == "vet"
    assert store.match("workflow-intake/pet-claims/a.pdf")["workflowId"] == "claim"


def test_a_queue_is_mapped_at_approval(world):
    document = sqs_definition(world)
    approve(world["api"], document)
    arn = document["bindings"]["intake"]["queueArn"]
    ((uuid, mapping),) = world["lambda"].mappings.items()
    assert mapping == {
        "EventSourceArn": arn,
        "FunctionName": TRIGGER_ARN,
        "BatchSize": 10,
        "FunctionResponseTypes": ["ReportBatchItemFailures"],
        "Enabled": True,
    }
    assert claim(world, sqs_claim_key(arn))["mappingUuid"] == uuid


@pytest.mark.parametrize(
    "kwargs, problem",
    [
        ({"redrive": False}, "has no redrive policy"),
        ({"visibility": 30}, "visibility timeout of 30 seconds"),
    ],
)
def test_a_queue_without_a_dead_letter_queue_or_time_is_refused(world, kwargs, problem):
    with pytest.raises(wf.Conflict, match=problem):
        approve(world["api"], sqs_definition(world, **kwargs))
    assert world["lambda"].calls == []
    assert world["api"].definitions.get("workflow", "claim")["liveRevision"] is None


def test_a_queue_the_stack_cannot_read_is_refused(world):
    document = definition(
        bindings={
            "intake": {
                "kind": "sqs",
                "queueArn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:missing",
            }
        },
        triggers=[{"id": "q", "kind": "sqs", "queue": "intake"}],
    )
    with pytest.raises(wf.Conflict, match="idp:workflow-source = true"):
        approve(world["api"], document)


def test_an_sqs_trigger_needs_the_trigger_function(world):
    world["api"].triggers = None
    with pytest.raises(wf.Conflict, match="needs the trigger function"):
        approve(world["api"], sqs_definition(world))


def test_a_failed_mapping_deletes_the_ones_created_before_it(world):
    document = sqs_definition(world, names=("alpha", "beta"))
    world["lambda"].fail_create_for = {document["bindings"]["beta"]["queueArn"]}
    with pytest.raises(wf.Conflict, match="Lambda refused"):
        approve(world["api"], document)
    assert world["lambda"].mappings == {}
    assert [c[0] for c in world["lambda"].calls] == ["create", "create", "delete"]
    assert world["api"].definitions.get("workflow", "claim")["liveRevision"] is None


def test_a_failed_approval_unwires_and_the_previous_revision_stays_live(
    world, monkeypatch
):
    api = world["api"]
    first = sqs_definition(world, names=("alpha",))
    approve(api, first)
    before = dict(world["lambda"].mappings)
    second = sqs_definition(world, names=("beta",))

    def lost_the_race(*args, **kwargs):
        raise DefinitionConflict("revision 2 of 'claim' is no longer the draft")

    monkeypatch.setattr(api.definitions, "approve", lost_the_race)
    with pytest.raises(wf.Conflict, match="no longer the draft"):
        approve(api, second)
    # beta was mapped for the approval and unmapped when it failed; alpha untouched.
    assert world["lambda"].mappings == before
    assert api.definitions.get("workflow", "claim")["liveRevision"] == 1
    alpha = first["bindings"]["alpha"]["queueArn"]
    beta = second["bindings"]["beta"]["queueArn"]
    assert claim(world, sqs_claim_key(alpha))["revision"] == 1
    assert claim(world, sqs_claim_key(beta)) is None


def test_a_concurrent_claim_fails_the_transaction_and_unwires(world):
    """Another workflow claims the prefix between the check and the transaction: the
    claim's condition refuses the approval as a whole."""
    api = world["api"]
    draft = api.call(
        AUTHOR, "putWorkflowDraft", {"definition": sqs_definition(world, names=("q",))}
    )
    document = draft["definition"]
    document["triggers"].append(s3_trigger())
    draft = api.call(AUTHOR, "putWorkflowDraft", {"definition": document})
    real = api._wire_triggers

    def then_someone_else_claims(*args):
        plan = real(*args)
        world["workflows"].put_item(
            Item={
                **s3_claim_key("workflow-intake/pet-claims/"),
                "workflowId": "rival",
                "revision": 1,
                "triggerId": "t",
            }
        )
        return plan

    api._wire_triggers = then_someone_else_claims  # type: ignore[method-assign]
    with pytest.raises(wf.Conflict, match="claimed one of its trigger prefixes"):
        api.call(ADMIN, "approveRevision", {"workflowId": "claim", "revision": 1})
    assert world["lambda"].mappings == {}
    assert api.definitions.get("workflow", "claim")["liveRevision"] is None
    assert claim(world, s3_claim_key("workflow-intake/pet-claims/"))["workflowId"] == (
        "rival"
    )


def test_a_later_revision_replaces_the_wiring(world):
    api = world["api"]
    first = sqs_definition(world, names=("kept", "dropped"))
    first["triggers"].append(s3_trigger(prefix="workflow-intake/old/"))
    approve(api, first)
    (kept_uuid,) = [
        u
        for u, m in world["lambda"].mappings.items()
        if m["EventSourceArn"].endswith(":kept")
    ]
    second = sqs_definition(world, names=("kept", "added"))
    second["triggers"].append(s3_trigger(prefix="workflow-intake/new/"))
    world["lambda"].calls.clear()
    approve(api, second)
    queues = {
        m["EventSourceArn"].rsplit(":", 1)[1] for m in world["lambda"].mappings.values()
    }
    assert queues == {"kept", "added"}
    assert [c[0] for c in world["lambda"].calls] == ["create", "delete"]
    kept = claim(world, sqs_claim_key(second["bindings"]["kept"]["queueArn"]))
    assert (int(kept["revision"]), kept["mappingUuid"]) == (2, kept_uuid)
    assert claim(world, sqs_claim_key(first["bindings"]["dropped"]["queueArn"])) is None
    assert claim(world, s3_claim_key("workflow-intake/old/")) is None
    assert int(claim(world, s3_claim_key("workflow-intake/new/"))["revision"]) == 2
    assert world["api"].definitions.triggers_of("claim")["revision"] == 2


def test_a_revision_without_triggers_unwires_its_predecessors(world):
    api = world["api"]
    approve(api, sqs_definition(world))
    approve(api, definition())
    assert world["lambda"].mappings == {}
    assert world["api"].definitions.triggers_of("claim")["sqs"] == {}


def test_retiring_the_live_revision_unwires_it(world):
    api = world["api"]
    document = sqs_definition(world)
    document["triggers"].append(s3_trigger())
    approve(api, document)
    retired = api.call(ADMIN, "retireRevision", {"workflowId": "claim", "revision": 1})
    assert retired["status"] == "retired"
    assert world["lambda"].mappings == {}
    assert claim(world, s3_claim_key("workflow-intake/pet-claims/")) is None
    arn = document["bindings"]["intake"]["queueArn"]
    assert claim(world, sqs_claim_key(arn)) is None
    assert api.definitions.triggers_of("claim") == {}
    # Nothing starts it any more.
    key = "workflow-intake/pet-claims/a.pdf"
    put_object(world, key, {"idp-attr-claim-number": "C"})
    assert world["runner"].on_object(object_event(key)) == "unmatched"


def test_retiring_an_earlier_revision_leaves_the_live_wiring(world):
    api = world["api"]
    approve(api, definition(triggers=[s3_trigger()]))
    approve(api, definition(triggers=[s3_trigger()]))
    api.call(ADMIN, "retireRevision", {"workflowId": "claim", "revision": 1})
    item = claim(world, s3_claim_key("workflow-intake/pet-claims/"))
    assert int(item["revision"]) == 2


def test_a_mapping_that_cannot_be_deleted_is_reported_and_starts_nothing(world):
    api = world["api"]
    document = sqs_definition(world)
    approve(api, document)
    (uuid,) = world["lambda"].mappings
    world["lambda"].fail_delete = {uuid}
    retired = api.call(ADMIN, "retireRevision", {"workflowId": "claim", "revision": 1})
    assert retired["triggerMappingsLeft"] == [uuid]
    arn = document["bindings"]["intake"]["queueArn"]
    body = {"claim_packet": "s3://b/a.pdf", "claim_number": "C"}
    out = world["runner"].on_messages([sqs_record(arn, body, "m-1")])
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


# --- end to end: an upload starts a case that processes the upload once -----------


@pytest.mark.parametrize("sent_with", ["attributes", "json-file"])
def test_an_upload_under_a_trigger_prefix_runs_a_case_that_processes_it_once(
    world, sent_with
):
    """The Object Created event starts the case; the compiled state machine's
    run_profile step submits the arrival under workflows/, the one copy the host
    processes; its facts reach the verdict. Sent with a JSON file, the file's event
    starts the case and the document it names is the arrival."""
    from .test_documents import INVOICE, FakeStepFunctions, Host

    resource, s3 = world["resource"], world["s3"]
    tracking = make_table(resource, "tracking")
    callbacks = FakeStepFunctions()
    cases = world["api"].cases
    submitter = DocumentSubmitter(
        cases=cases,
        s3=s3,
        tokens=TaskTokens(callbacks),
        input_bucket=INPUT,
        source_buckets=frozenset({INPUT, OUTPUT}),
        profile_exists=lambda name: name == "claims",
    )
    from idp_common.dynamodb.service import DocumentDynamoDBService

    service = DocumentDynamoDBService(table_name="tracking")
    signal = DocumentSignal(
        cases=cases,
        tokens=TaskTokens(callbacks),
        tracking=lambda key: service.get_document(key, consistent_read=True),
        read_json=s3_json_reader(s3),
        output_bucket=OUTPUT,
    )
    host = Host(s3, tracking)
    runner = StepRunner(
        cases,
        world["api"].definitions,
        world["api"].policies,
        GoldenEngine().engine(),
        documents=submitter,
    )
    trigger = s3_trigger()
    if sent_with == "json-file":
        trigger = {**trigger, "inputs": {}, "body": {"documents": ["claim_packet"]}}
    document = definition(
        triggers=[trigger],
        steps=[
            {
                "id": "read",
                "type": "run_profile",
                "profile": "claims",
                "document": "{% $input.claim_packet %}",
                "export": {"as": "{% $merge([$context, {'bill': $output.facts}]) %}"},
            },
            {
                "id": "approve",
                "type": "verdict",
                "verdict": "approve",
                "amount": "{% $context.bill.total_amount %}",
            },
        ],
    )
    approve(world["api"], document)
    key = "workflow-intake/pet-claims/claim A.pdf"
    if sent_with == "attributes":
        put_object(world, key, {"idp-attr-claim-number": "CLM-2026-0001"})
    else:
        put_object(world, key)
        assert world["runner"].on_object(object_event(key)) == "not-json"
        key = "workflow-intake/pet-claims/claim A.json"
        body = {"claim_number": "CLM-2026-0001", "claim_packet": "claim A.pdf"}
        put_object(world, key, body=json.dumps(body).encode())
    assert world["runner"].on_object(object_event(key)) == "started"

    (execution,) = world["sfn"].executions
    asl = json.loads(world["sfn"].machines[execution["stateMachineArn"]]["definition"])
    processed = []

    def invoke(resource_arn, arguments):
        if not resource_arn.endswith(":lambda:invoke.waitForTaskToken"):
            return runner.run(arguments)
        payload = arguments["Payload"]
        runner.run(payload)
        waiting = cases.table.get_item(
            Key=token_key(payload["caseId"], payload["stepId"])
        )["Item"]
        processed.append(waiting["key"])
        host.process(waiting["key"], sections=[("Invoice", INVOICE)])
        signal.on_object(OUTPUT, f"{waiting['key']}/runs/r-1/manifest.json")
        return callbacks.sent[payload["args"]["taskToken"]]["ok"]

    output = Machine(asl, invoke).run(json.loads(execution["input"]))
    case_id = execution["name"]
    assert output["output"]["amount"] == {"value": "486.10", "currency": "USD"}
    assert processed == [f"workflows/{case_id}/read/claim_A.pdf"]
    copied = s3.head_object(Bucket=INPUT, Key=processed[0])
    # The copy carries the case's identifiers as document attributes.
    assert copied["Metadata"]["idp-attr-claim-number"] == "CLM-2026-0001"
    case = cases.get_case(case_id)
    assert case["status"] == "closed"
    assert case["identifiers"] == {"claim_number": "CLM-2026-0001"}
