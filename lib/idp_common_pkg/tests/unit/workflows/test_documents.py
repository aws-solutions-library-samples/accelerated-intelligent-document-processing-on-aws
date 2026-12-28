# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""run_profile: submitting a document, resolving its step, and the compiled wait.

The submitter and the signal run against moto (S3, the case table and a tracking table
read through the host's own document service). The replay tests run compiled
definitions in ``asl_sim.Machine``, whose run_profile task invokes the real step runner
and then plays the host: it writes the document's tracking row and section result, and
hands the manifest's Object Created event to the real signal, whose token result is the
task's result.
"""

import json
import logging
from decimal import Decimal

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.compiler import (
    DOCUMENT_TIMED_OUT,
    compile,
    structural_problems,
)
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.documents import (
    DOCWAIT_PREFIX,
    DocumentSignal,
    DocumentSubmitter,
    TaskTokens,
    document_key_of,
    docwait_key,
    s3_json_reader,
    token_key,
    workflow_key,
)
from idp_common.workflows.models import parse_definition, unshipped_steps
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner, _comparable
from idp_common.workflows.tasks import TaskStore, task_id

from .asl_sim import Machine
from .workflow_fixtures import (
    ARN_PREFIX,
    GoldenEngine,
    StubStepFunctions,
    emitted,
    make_table,
    recorded_metrics,
)

pytestmark = pytest.mark.unit

INPUT, OUTPUT = "idp-input", "idp-output"
TEST_SET = "idp-test-set"
ARN = "arn:aws-test:lambda:us-east-1:111122223333:function:idp-workflow-steps"
TOKEN = "AQB-secret-task-token-value"
ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))


class FakeStepFunctions:
    """send_task_success / send_task_failure, recorded; a spent token answers as Step
    Functions does."""

    def __init__(self):
        self.sent: dict[str, dict] = {}
        self.spent: set[str] = set()

    def _check(self, token, operation):
        if token in self.spent or token in self.sent:
            raise ClientError(
                {"Error": {"Code": "TaskTimedOut", "Message": "gone"}}, operation
            )

    def send_task_success(self, *, taskToken, output):
        self._check(taskToken, "SendTaskSuccess")
        self.sent[taskToken] = {"ok": json.loads(output)}

    def send_task_failure(self, *, taskToken, error, cause):
        self._check(taskToken, "SendTaskFailure")
        self.sent[taskToken] = {"error": error, "cause": cause}


class Host:
    """Plays the host pipeline for a submitted key: a tracking row and section results.
    A section is ``(class, result)``, on the page of its position, or ``(class, result,
    page ids)``."""

    def __init__(self, s3, tracking_table):
        self.s3 = s3
        self.table = tracking_table

    def process(
        self,
        key,
        *,
        status="COMPLETED",
        hitl=None,
        sections=None,
        event_time="2999-01-01T00:00:00Z",
    ):
        stored = []
        for index, (cls, result, *pages) in enumerate(sections or [], start=1):
            uri = f"s3://{OUTPUT}/{key}/sections/{index}/result.json"
            self.s3.put_object(
                Bucket=OUTPUT,
                Key=f"{key}/sections/{index}/result.json",
                Body=(
                    result if isinstance(result, str) else json.dumps(result)
                ).encode(),
            )
            stored.append(
                {
                    "Id": str(index),
                    "Class": cls,
                    "PageIds": pages[0] if pages else [str(index)],
                    "OutputJSONUri": uri,
                }
            )
        item = {
            "PK": f"doc#{key}",
            "SK": "none",
            "ObjectKey": key,
            "ObjectStatus": status,
            "InitialEventTime": event_time,
            "Sections": stored,
        }
        if hitl:
            item["HITLStatus"] = hitl
        self.table.put_item(Item=item)


# As text, so the numbers are exactly as the host wrote them (486.10, not 486.1).
INVOICE = """{
  "document_class": {"type": "Invoice"},
  "inference_result": {
    "invoice_number": "INV-7",
    "total_amount": 486.10,
    "line_items": [{"amount": 400.0, "description": "Exam"}],
    "paid": false
  },
  "explainability_info": [{
    "invoice_number": {"confidence": 0.98, "geometry": [{"page": 1, "boundingBox": {}}]},
    "total_amount": {"confidence": 0.9, "geometry": [{"page": 2}]}
  }]
}"""


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_REGION", raising=False)
    with mock_aws():
        s3 = boto3.client("s3")
        for bucket in (INPUT, OUTPUT, TEST_SET, "someone-else"):
            s3.create_bucket(Bucket=bucket)
        resource = boto3.resource("dynamodb")
        cases = CaseStore(make_table(resource, "cases", gsi=True))
        tracking = make_table(resource, "tracking")
        config = resource.create_table(
            TableName="configuration",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        config.put_item(Item={"Configuration": "Config#claims"})
        sfn = FakeStepFunctions()

        def profile_exists(name):
            return bool(
                config.get_item(Key={"Configuration": f"Config#{name}"}).get("Item")
            )

        submitter = DocumentSubmitter(
            cases=cases,
            s3=s3,
            tokens=TaskTokens(sfn),
            input_bucket=INPUT,
            source_buckets=frozenset({INPUT, OUTPUT}),
            profile_exists=profile_exists,
            test_set_bucket=TEST_SET,
        )
        service = DocumentDynamoDBService(table_name="tracking")
        signal = DocumentSignal(
            cases=cases,
            tokens=TaskTokens(sfn),
            tracking=lambda key: service.get_document(key, consistent_read=True),
            read_json=s3_json_reader(s3),
            output_bucket=OUTPUT,
        )
        yield {
            "s3": s3,
            "cases": cases,
            "sfn": sfn,
            "submitter": submitter,
            "signal": signal,
            "host": Host(s3, tracking),
            "resource": resource,
        }


def _case(cases, identifiers=None):
    case, _ = cases.start_case(
        workflow={"id": "wf", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers=identifiers or {"claim_number": "CLM-1", "policy_number": "HPM-1"},
        started_by={"kind": "user", "id": "u"},
    )
    return case


STEP = {"id": "read", "type": "run_profile", "profile": "claims", "title": "Invoice"}


def _submit(world, case, document=f"s3://{INPUT}/staging/claim A.pdf", **kwargs):
    world["s3"].put_object(
        Bucket=INPUT,
        Key="staging/claim A.pdf",
        Body=b"%PDF-1.7 fake",
        ContentType="application/pdf",
    )
    args = {"document": document, "taskToken": TOKEN, "enteredTime": "t1"}
    args.update(kwargs.pop("args", {}))
    return world["submitter"].submit(case, "read", {**STEP, **kwargs}, args)


# --- keys ----------------------------------------------------------------------------


def test_the_workflow_key_keeps_the_name_and_its_extension():
    assert workflow_key("c-1", "read", "staging/claim A (1).pdf") == (
        "workflows/c-1/read/claim_A__1_.pdf"
    )


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (
            "workflows/c-1/read/a.pdf/runs/r-9/manifest.json",
            ("workflows/c-1/read/a.pdf", "manifest"),
        ),
        (
            "workflows/c-1/read/a.pdf/review/status.json",
            ("workflows/c-1/read/a.pdf", "review"),
        ),
        ("workflows/c-1/read/a.pdf/sections/1/result.json", (None, "")),
        ("other/c-1/read/a.pdf/runs/r/manifest.json", (None, "")),
        ("workflows/c-1/a.pdf/runs/r/manifest.json", (None, "")),
    ],
)
def test_an_output_key_maps_back_to_its_document(key, expected):
    assert document_key_of(key) == expected


# --- submission ----------------------------------------------------------------------


def test_a_document_is_copied_with_its_profile_and_attributes(aws):
    case = _case(aws["cases"])
    result = _submit(aws, case, revision=3, timeoutSeconds=600)
    assert result["status"] == "submitted"
    target = f"workflows/{case['caseId']}/read/claim_A.pdf"
    head = aws["s3"].head_object(Bucket=INPUT, Key=target)
    assert head["ContentType"] == "application/pdf"
    assert head["Metadata"] == {
        "config-version": "claims",
        "config-revision": "3",
        "idp-attr-case-id": case["caseId"],
        "idp-attr-step-id": "read",
        "idp-attr-claim-number": "CLM-1",
        "idp-attr-policy-number": "HPM-1",
    }
    assert "submission-source" not in head["Metadata"]
    table = aws["cases"].table
    waiting = table.get_item(Key=docwait_key(target))["Item"]
    assert waiting["caseId"] == case["caseId"] and waiting["token"] == TOKEN
    assert int(waiting["expiresAt"]) - 600 > 0
    stored = table.get_item(Key=token_key(case["caseId"], "read"))["Item"]
    assert stored["submitted"] is True and stored["key"] == target
    events = aws["cases"].events(case["caseId"])
    assert events[-1]["type"] == "document_submitted"
    assert events[-1]["output"]["key"] == target
    assert fold(events)["documents"][0]["status"] == "submitted"
    summary = aws["cases"].get_case(case["caseId"])
    assert summary["status"] == "waiting"
    assert summary["waitingOn"]["kind"] == "document"
    assert aws["sfn"].sent == {}


def test_a_key_in_the_input_bucket_is_still_copied_under_the_workflow_prefix(aws):
    case = _case(aws["cases"])
    _submit(aws, case, document="staging/claim A.pdf")
    keys = [o["Key"] for o in aws["s3"].list_objects_v2(Bucket=INPUT)["Contents"]]
    assert f"workflows/{case['caseId']}/read/claim_A.pdf" in keys


def test_identifiers_that_cannot_be_inline_metadata_go_in_a_sidecar(aws):
    case = _case(aws["cases"], {"claim_number": "CLM-é"})
    _submit(aws, case)
    target = f"workflows/{case['caseId']}/read/claim_A.pdf"
    head = aws["s3"].head_object(Bucket=INPUT, Key=target)
    assert head["Metadata"]["idp-attributes-uri"] == (
        f"s3://{INPUT}/{target}.idp-attributes.json"
    )
    sidecar = json.loads(
        aws["s3"]
        .get_object(Bucket=INPUT, Key=target + ".idp-attributes.json")["Body"]
        .read()
    )
    assert sidecar == {
        "case_id": case["caseId"],
        "step_id": "read",
        "claim_number": "CLM-é",
    }


@pytest.mark.parametrize(
    ("document", "profile", "status", "needle"),
    [
        ("s3://someone-else/claim.pdf", "claims", "refer", "bucket this case"),
        ("https://example.com/claim.pdf", "claims", "refer", "not an s3:// URI"),
        (f"s3://{INPUT}/staging/claim A.pdf", "nope", "refer", "not a configuration"),
        (f"s3://{INPUT}/missing.pdf", "claims", "info_not_found", "does not exist"),
        (None, "claims", "info_not_found", "is missing"),
    ],
)
def test_a_document_that_cannot_be_submitted_refers_at_once(
    aws, document, profile, status, needle
):
    case = _case(aws["cases"])
    result = _submit(aws, case, document=document, profile=profile)
    assert result["status"] == status and needle in result["reason"]
    assert aws["sfn"].sent[TOKEN] == {"ok": result}
    error = aws["cases"].events(case["caseId"])[-1]
    assert error["type"] == "error" and error["output"]["code"] == "DocumentRefused"
    assert "Contents" not in aws["s3"].list_objects_v2(
        Bucket=INPUT, Prefix="workflows/"
    )


def test_an_object_over_the_host_limit_refers(aws, monkeypatch):
    case = _case(aws["cases"])
    real = aws["s3"].head_object
    monkeypatch.setattr(
        aws["s3"],
        "head_object",
        lambda **kw: {**real(**kw), "ContentLength": 6 * 1024**3},
    )
    result = _submit(aws, case)
    assert result["status"] == "refer" and "at most" in result["reason"]


def test_a_retried_invoke_renews_the_token_and_copies_nothing_again(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    target = f"workflows/{case['caseId']}/read/claim_A.pdf"
    first = aws["s3"].head_object(Bucket=INPUT, Key=target)["ETag"]
    events = len(aws["cases"].events(case["caseId"]))
    _submit(aws, case, args={"taskToken": "second-token"})
    assert len(aws["cases"].events(case["caseId"])) == events
    table = aws["cases"].table
    assert table.get_item(Key=docwait_key(target))["Item"]["token"] == "second-token"
    assert aws["s3"].head_object(Bucket=INPUT, Key=target)["ETag"] == first
    # A second visit to the step (a new entry time) submits again.
    _submit(aws, case, args={"taskToken": "third-token", "enteredTime": "t2"})
    assert len(aws["cases"].events(case["caseId"])) == events + 1


def test_an_invoke_without_a_token_raises_for_the_catch(aws):
    with pytest.raises(ValueError, match="task token"):
        aws["submitter"].submit(_case(aws["cases"]), "read", STEP, {"document": "x"})


# --- the signal ----------------------------------------------------------------------


def _manifest(key):
    return f"{key}/runs/r-1/manifest.json"


def test_a_completed_document_resolves_its_step_with_exact_facts(aws, caplog):
    caplog.set_level(logging.DEBUG, logger="idp_common.workflows")
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, sections=[("Invoice", INVOICE)])
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "completed"
    sent = aws["sfn"].sent[TOKEN]["ok"]
    assert sent["status"] == "ok"
    output = sent["output"]
    assert output["status"] == "COMPLETED" and output["class"] == "Invoice"
    assert output["documentKey"] == key
    assert output["facts"] == {
        "invoice_number": "INV-7",
        "total_amount": "486.10",
        "line_items": [{"amount": "400.0", "description": "Exam"}],
        "paid": False,
    }
    result = aws["cases"].events(case["caseId"])[-1]
    assert result["type"] == "document_result"
    (section,) = result["output"]["sections"]
    assert section["confidence"] == {"invoice_number": "0.98", "total_amount": "0.9"}
    assert section["fieldPages"] == {"invoice_number": [1], "total_amount": [2]}
    context = fold(aws["cases"].events(case["caseId"]))
    assert context["facts"]["read"]["total_amount"] == "486.10"
    assert context["documents"][0]["status"] == "COMPLETED"
    table = aws["cases"].table
    assert "Item" not in table.get_item(Key=docwait_key(key))
    assert "Item" not in table.get_item(Key=token_key(case["caseId"], "read"))
    summary = aws["cases"].get_case(case["caseId"])
    assert summary["status"] == "running" and summary["waitingOn"] is None
    # Resolving again is harmless: nothing waits on the key any more.
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "not-waiting"
    logged = caplog.text
    for secret in (TOKEN, "INV-7", "486.10", "CLM-1", key):
        assert secret not in logged


# The rest of a packet whose first section is INVOICE: a second invoice and a receipt.
SECOND_INVOICE = (
    '{"inference_result": {"invoice_number": "INV-8", "total_amount": 92.00, '
    '"paid": true}}'
)
RECEIPT = '{"inference_result": {"invoice_number": "INV-7", "paid_on": "2026-03-04"}}'
FIRST_FACTS = {
    "invoice_number": "INV-7",
    "total_amount": "486.10",
    "line_items": [{"amount": "400.0", "description": "Exam"}],
    "paid": False,
}


def test_a_packet_keeps_each_sections_facts_in_page_order(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    # The host's row lists the second invoice first; the result is in page order.
    aws["host"].process(
        key,
        sections=[
            ("Invoice", SECOND_INVOICE, ["3"]),
            ("Invoice", INVOICE, ["1", "2"]),
            ("Receipt", RECEIPT, ["4"]),
        ],
    )
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "completed"
    output = aws["sfn"].sent[TOKEN]["ok"]["output"]
    assert output["sections"] == [
        {"class": "Invoice", "pages": [1, 2], "facts": FIRST_FACTS},
        {
            "class": "Invoice",
            "pages": [3],
            "facts": {"invoice_number": "INV-8", "total_amount": "92.00", "paid": True},
        },
        {
            "class": "Receipt",
            "pages": [4],
            "facts": {"invoice_number": "INV-7", "paid_on": "2026-03-04"},
        },
    ]
    # The flat facts are as before: a field two sections extract keeps the first one's.
    assert output["facts"] == {**FIRST_FACTS, "paid_on": "2026-03-04"}
    assert output["class"] == "Invoice"
    # The case records each section's facts beside what it recorded of it before.
    result = aws["cases"].events(case["caseId"])[-1]
    assert result["type"] == "document_result"
    recorded = result["output"]["sections"]
    assert [s["facts"] for s in recorded] == [s["facts"] for s in output["sections"]]
    assert [s["fields"] for s in recorded] == [
        list(FIRST_FACTS),
        ["invoice_number", "total_amount", "paid"],
        ["invoice_number", "paid_on"],
    ]


def test_a_section_whose_result_is_outside_the_documents_prefix_has_no_facts(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(
        key, sections=[("Invoice", INVOICE), ("Invoice", SECOND_INVOICE)]
    )
    # The second section's result is another document's.
    elsewhere = "workflows/c-2/read/b.pdf/sections/1/result.json"
    aws["s3"].put_object(Bucket=OUTPUT, Key=elsewhere, Body=SECOND_INVOICE.encode())
    row = {"PK": f"doc#{key}", "SK": "none"}
    item = aws["host"].table.get_item(Key=row)["Item"]
    item["Sections"][1]["OutputJSONUri"] = f"s3://{OUTPUT}/{elsewhere}"
    aws["host"].table.put_item(Item=item)
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "completed"
    output = aws["sfn"].sent[TOKEN]["ok"]["output"]
    assert output["sections"] == [
        {"class": "Invoice", "pages": [1], "facts": FIRST_FACTS},
        {"class": "Invoice", "pages": [2], "facts": {}},
    ]
    assert output["facts"] == FIRST_FACTS
    unread = aws["cases"].events(case["caseId"])[-1]["output"]["sections"][1]
    assert unread["unread"] == "the result is outside the document's output prefix"


def test_the_size_limit_counts_the_sections(aws, monkeypatch):
    """Two sections of one class: the flat facts hold one section's values and fit the
    limit, and the sections, holding both, take the result over it."""
    monkeypatch.setattr("idp_common.workflows.documents.MAX_OUTPUT_BYTES", 2500)
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    notes = [json.dumps({"inference_result": {"notes": c * 1000}}) for c in "ab"]
    aws["host"].process(key, sections=[("Notes", notes[0]), ("Notes", notes[1])])
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "referred"
    sent = aws["sfn"].sent[TOKEN]["ok"]
    assert sent["status"] == "refer"
    assert sent["reason"] == (
        "the facts of read are larger than a step result can hold (2500 bytes)"
    )
    # The case records no values: no facts, and no section's facts.
    (result,) = [
        e["output"]
        for e in aws["cases"].events(case["caseId"])
        if e["type"] == "document_result"
    ]
    assert result["facts"] == {}
    assert [s["facts"] for s in result["sections"]] == [{}, {}]
    assert [s["fields"] for s in result["sections"]] == [["notes"], ["notes"]]


@pytest.mark.parametrize(
    "status", ["FAILED", "ABORTED", "REJECTED", "QUARANTINED", "MALWARE_SCAN_FAILED"]
)
def test_a_document_that_fails_fails_its_step(aws, status):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, status=status)
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "failed"
    assert aws["sfn"].sent[TOKEN] == {"error": "DocumentFailed", "cause": status}
    result = aws["cases"].events(case["caseId"])[-1]
    assert result["type"] == "document_result" and result["output"]["status"] == status


def test_a_document_held_for_review_waits_until_the_review_completes(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, status="HITL_IN_PROGRESS", hitl="in_review")
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "held"
    assert aws["sfn"].sent == {}
    events = len(aws["cases"].events(case["caseId"]))
    reviewed = json.loads(INVOICE)
    reviewed["inference_result"]["total_amount"] = "500.00"
    aws["host"].process(key, hitl="complete", sections=[("Invoice", reviewed)])
    aws["s3"].put_object(
        Bucket=OUTPUT,
        Key=f"{key}/review/status.json",
        Body=json.dumps({"status": "complete", "sequence": 3}).encode(),
    )
    assert aws["signal"].on_object(OUTPUT, f"{key}/review/status.json") == "completed"
    assert aws["sfn"].sent[TOKEN]["ok"]["output"]["facts"]["total_amount"] == "500.00"
    assert len(aws["cases"].events(case["caseId"])) == events + 1


def test_a_calibration_document_is_a_test_studio_submission(aws):
    case = _case(aws["cases"])
    world = aws
    world["s3"].put_object(Bucket=INPUT, Key="staging/claim A.pdf", Body=b"%PDF")
    world["submitter"].submit(
        case,
        "read",
        STEP,
        {"document": f"s3://{INPUT}/staging/claim A.pdf", "taskToken": TOKEN},
        calibration="cr-1",
    )
    target = f"workflows/{case['caseId']}/read/claim_A.pdf"
    head = aws["s3"].head_object(Bucket=INPUT, Key=target)
    # The host's Test Studio producer: never held in a review queue, never re-routed.
    assert head["Metadata"]["submission-source"] == "test-studio"
    assert head["Metadata"]["config-version"] == "claims"
    waiting = aws["cases"].table.get_item(Key=docwait_key(target))["Item"]
    assert waiting["calibration"] == "cr-1"


def test_only_a_calibration_case_reads_the_test_set_bucket(aws):
    aws["s3"].put_object(Bucket=TEST_SET, Key="cases/x.pdf", Body=b"%PDF")
    document = f"s3://{TEST_SET}/cases/x.pdf"
    args = {"document": document, "taskToken": TOKEN, "enteredTime": "t1"}

    # A production or test case naming the TestSetBucket is refused like any
    # bucket outside its sources, and nothing is copied.
    case = _case(aws["cases"])
    result = aws["submitter"].submit(case, "read", STEP, args)
    assert result["status"] == "refer"
    assert "bucket this case may not read" in result["reason"]
    assert aws["sfn"].sent[TOKEN] == {"ok": result}
    error = aws["cases"].events(case["caseId"])[-1]
    assert error["type"] == "error" and error["output"]["code"] == "DocumentRefused"
    assert "Contents" not in aws["s3"].list_objects_v2(
        Bucket=INPUT, Prefix="workflows/"
    )

    # A calibration case reads the same object.
    calibrated = _case(aws["cases"])
    result = aws["submitter"].submit(
        calibrated,
        "read",
        STEP,
        {**args, "taskToken": "calibration-token"},
        calibration="run-1",
    )
    assert result["status"] == "submitted"
    target = f"workflows/{calibrated['caseId']}/read/x.pdf"
    head = aws["s3"].head_object(Bucket=INPUT, Key=target)
    assert head["Metadata"]["submission-source"] == "test-studio"


@pytest.mark.parametrize(
    ("calibration", "hitl", "status", "outcome"),
    [
        # Legacy review mode marks a Test Studio document with a low-confidence
        # section PendingReview: a calibration run does not wait for that mark.
        ("cr-1", "PendingReview", "COMPLETED", "completed"),
        ("", "PendingReview", "COMPLETED", "held"),
        # A review-queue hold still holds, calibration or not.
        ("cr-1", "in_review", "HITL_IN_PROGRESS", "held"),
    ],
)
def test_a_calibration_document_does_not_wait_for_a_legacy_review_mark(
    aws, calibration, hitl, status, outcome
):
    case = _case(aws["cases"])
    aws["s3"].put_object(Bucket=INPUT, Key="staging/claim A.pdf", Body=b"%PDF")
    aws["submitter"].submit(
        case,
        "read",
        STEP,
        {"document": f"s3://{INPUT}/staging/claim A.pdf", "taskToken": TOKEN},
        calibration=calibration,
    )
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, status=status, hitl=hitl, sections=[("Invoice", INVOICE)])
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == outcome


def test_a_rejected_review_fails_the_step(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, hitl="rejected")
    aws["s3"].put_object(
        Bucket=OUTPUT,
        Key=f"{key}/review/status.json",
        Body=json.dumps({"status": "rejected"}).encode(),
    )
    assert aws["signal"].on_object(OUTPUT, f"{key}/review/status.json") == "failed"
    assert aws["sfn"].sent[TOKEN]["cause"] == "REJECTED"


def test_facts_that_break_the_output_schema_refer(aws):
    case = _case(aws["cases"])
    schema = {"type": "object", "required": ["policy_number"]}
    world = aws
    world["s3"].put_object(Bucket=INPUT, Key="staging/claim A.pdf", Body=b"x")
    world["submitter"].submit(
        case,
        "read",
        STEP,
        {"document": "staging/claim A.pdf", "taskToken": TOKEN, "enteredTime": "t"},
        output_schema=schema,
    )
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, sections=[("Invoice", INVOICE)])
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "referred"
    sent = aws["sfn"].sent[TOKEN]["ok"]
    assert sent["status"] == "refer" and "output schema" in sent["reason"]
    assert "INV-7" not in sent["reason"]


def test_a_tracking_row_of_an_earlier_document_at_the_key_is_not_this_one(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, event_time="2020-01-01T00:00:00Z")
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "waiting"
    assert aws["sfn"].sent == {}


def test_a_spent_token_is_swallowed_and_logged_without_its_value(aws, caplog):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["sfn"].spent.add(TOKEN)
    aws["host"].process(key, status="FAILED")
    with caplog.at_level(logging.WARNING):
        assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "failed"
    assert "already spent" in caplog.text and TOKEN not in caplog.text
    assert "Item" not in aws["cases"].table.get_item(Key=docwait_key(key))


def test_a_claimed_item_is_resolved_once(aws):
    case = _case(aws["cases"])
    _submit(aws, case)
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, sections=[("Invoice", INVOICE)])
    item = aws["cases"].table.get_item(Key=docwait_key(key))["Item"]
    assert aws["signal"].resolve(item) == "completed"
    # A second signal that read the item before the first deleted it.
    assert aws["signal"].resolve(item) == "already-resolved"
    results = [
        e for e in aws["cases"].events(case["caseId"]) if e["type"] == "document_result"
    ]
    assert len(results) == 1


def test_the_sweeper_resolves_what_no_event_announced_and_pages(aws, monkeypatch):
    cases = aws["cases"]
    done, failed, late, untracked, pending = (_case(cases) for _ in range(5))
    for case in (done, failed, late, untracked, pending):
        _submit(aws, case, args={"taskToken": f"tok-{case['caseId']}"})
    key = lambda c: f"workflows/{c['caseId']}/read/claim_A.pdf"  # noqa: E731
    aws["host"].process(key(done), sections=[("Invoice", INVOICE)])
    aws["host"].process(key(failed), status="FAILED")  # refused at ingest
    aws["host"].process(key(pending), status="EXTRACTING")
    table = cases.table
    table.update_item(
        Key=docwait_key(key(late)),
        UpdateExpression="SET expiresAt = :e",
        ExpressionAttributeValues={":e": 1},
    )
    table.update_item(
        Key=docwait_key(key(untracked)),
        UpdateExpression="SET submittedAt = :s",
        ExpressionAttributeValues={":s": "2020-01-01T00:00:00.000Z"},
    )
    # One item per page, so the sweep must follow LastEvaluatedKey.
    real = table.scan
    monkeypatch.setattr(table, "scan", lambda **kw: real(**kw, Limit=1))
    counts = aws["signal"].sweep()
    assert counts.get("completed") == 1 and counts.get("failed") == 2
    assert counts.get("timed-out") == 1 and counts.get("waiting") == 1
    sent = aws["sfn"].sent
    assert sent[f"tok-{late['caseId']}"]["error"] == DOCUMENT_TIMED_OUT
    assert sent[f"tok-{untracked['caseId']}"]["cause"] == "NOT_TRACKED"
    remaining = [i["PK"] for i in real()["Items"] if i["PK"].startswith(DOCWAIT_PREFIX)]
    assert remaining == [DOCWAIT_PREFIX + key(pending)]


def test_an_event_of_another_bucket_or_key_is_ignored(aws):
    assert aws["signal"].on_object("other", "workflows/c/s/a/runs/r/manifest.json") == (
        "ignored"
    )
    assert aws["signal"].on_object(OUTPUT, "reports/x.json") == "ignored"


# --- a review item's result ------------------------------------------------------------

CYCLE = "1765180800000a3f9c2e1"


def _waiting_task(aws):
    """A case whose human task step ``ask`` waits, as the step function leaves it."""
    case_id = _case(aws["cases"])["caseId"]
    created = aws["cases"].append_event(
        case_id,
        "task_created",
        actor={"kind": "system", "id": "workflow-runtime"},
        step_id="ask",
        title="Adjuster review",
        output={"taskType": "approval", "queue": "adjusters"},
    )
    TaskStore(aws["cases"].table).put_token(case_id, "ask", created["seq"], TOKEN)
    aws["cases"].set_status(case_id, "waiting", waitingOn={"kind": "human_task"})
    return case_id, created["seq"]


def _publish(aws, case_id, seq, *, key=None, **changes):
    """The result the review queues write when the step's item ends; returns its key."""
    body = {
        "correlation_id": task_id(case_id, "ask", seq),
        "case": {
            "case_id": case_id,
            "workflow_id": "wf",
            "workflow_revision": 1,
            "step_id": "ask",
            "seq": seq,
        },
        "item": {"key": f"CASE#{case_id}#ask", "cycle_id": CYCLE},
        "outcome": "complete",
        "reason": None,
        "queue": "adjusters",
        "questionnaire": {"id": "adjusters", "version": 2},
        "submitted_by": {"user": "r@example.com", "kind": "person", "via": "web_ui"},
        "submitted_at": "2026-12-08T10:00:00.000Z",
        "answers": {"approve": True, "amount": 12.5, "lines": 3},
        "labels": {},
    }
    for path, value in changes.items():
        *parents, name = path.split("__")
        target = body
        for parent in parents:
            target = target[parent]
        target[name] = value
    key = key or f"cases/{case_id}/ask/review/result-{CYCLE}.json"
    aws["s3"].put_object(Bucket=OUTPUT, Key=key, Body=json.dumps(body).encode())
    return key


def _types(aws, case_id):
    return [e["type"] for e in aws["cases"].events(case_id)]


def test_a_review_result_resumes_its_step_once(aws):
    case_id, seq = _waiting_task(aws)
    key = _publish(aws, case_id, seq)

    assert aws["signal"].on_object(OUTPUT, key) == "answered"

    assert aws["sfn"].sent[TOKEN]["ok"] == {
        "status": "ok",
        "output": {
            # Numbers as the person gave them, as answerTask passed them.
            "answers": {"approve": True, "amount": 12.5, "lines": 3},
            "answeredBy": {
                "kind": "user",
                "id": "r@example.com",
                "email": "r@example.com",
            },
            "answeredAt": "2026-12-08T10:00:00.000Z",
            "questionnaireVersion": 2,
            "drafts": {},
        },
    }
    answered = aws["cases"].events(case_id)[-1]
    assert (answered["type"], answered["title"], answered["actor"]) == (
        "task_answered",
        "Adjuster review",
        {"kind": "user", "id": "r@example.com"},
    )
    assert answered["output"]["questionnaire"] == {"id": "adjusters", "version": 2}
    assert fold(aws["cases"].events(case_id))["answers"]["ask"]["amount"] == (
        Decimal("12.5")
    )
    assert aws["cases"].get_case(case_id)["status"] == "running"
    # The object is written again when its first write's ending failed.
    assert aws["signal"].on_object(OUTPUT, key) == "already-resolved"
    assert _types(aws, case_id).count("task_answered") == 1


def test_a_rejected_review_result_says_so(aws):
    case_id, seq = _waiting_task(aws)
    key = _publish(aws, case_id, seq, outcome="rejected", answers={"approve": None})

    assert aws["signal"].on_object(OUTPUT, key) == "answered"

    output = aws["sfn"].sent[TOKEN]["ok"]["output"]
    assert (output["outcome"], output["answers"]) == ("rejected", {"approve": None})
    assert aws["cases"].events(case_id)[-1]["output"]["outcome"] == "rejected"


@pytest.mark.parametrize(
    "changes",
    [
        {"case__case_id": "c-another"},
        {"case__step_id": "other"},
        {"item__cycle_id": "1765180800000ffffffff"},
        {"case__seq": None},
        {"correlation_id": "tk-another"},
    ],
)
def test_a_review_result_that_does_not_match_its_key_is_ignored(aws, changes):
    case_id, seq = _waiting_task(aws)
    key = _publish(aws, case_id, seq, **changes)

    assert aws["signal"].on_object(OUTPUT, key) == "ignored"

    assert aws["sfn"].sent == {}
    assert TaskStore(aws["cases"].table).token(case_id, "ask", seq) == TOKEN


def test_only_a_review_result_key_reaches_a_step(aws):
    case_id, seq = _waiting_task(aws)
    # The rule's wildcard also matches these; neither names one step's result.
    for key in (
        f"cases/{case_id}/ask/more/review/result-{CYCLE}.json",
        f"cases/{case_id}/ask/review/result-{CYCLE}.json.bak/review/result-{CYCLE}.json",
    ):
        _publish(aws, case_id, seq, key=key)
        assert aws["signal"].on_object(OUTPUT, key) == "ignored"
    assert aws["sfn"].sent == {}


def test_a_review_result_resumes_nothing_once_the_case_or_the_visit_has_moved_on(aws):
    case_id, seq = _waiting_task(aws)
    # The step ran again (a definition looped back to it): its token is the new visit's.
    TaskStore(aws["cases"].table).put_token(case_id, "ask", seq + 5, "tok-again")
    assert aws["signal"].on_object(OUTPUT, _publish(aws, case_id, seq)) == (
        "already-resolved"
    )
    aws["cases"].set_status(case_id, "closed")
    later = _publish(aws, case_id, seq + 5)
    assert aws["signal"].on_object(OUTPUT, later) == "not-waiting"
    assert aws["sfn"].sent == {}
    assert "task_answered" not in _types(aws, case_id)


# --- compilation ---------------------------------------------------------------------


def document_definition(fork: bool = False):
    read = {
        "id": "read",
        "type": "run_profile",
        "title": "Invoice",
        "profile": "claims",
        "document": "{% $input.invoice %}",
        "timeoutSeconds": 900,
        "export": {"as": "{% $merge([$context, {'bill': $output.facts}]) %}"},
    }
    steps = [
        read,
        {
            "id": "approve",
            "type": "verdict",
            "verdict": "approve",
            "amount": "{% $context.bill.total_amount %}",
        },
    ]
    if fork:
        record = dict(read, id="record", title="Record", document="{% $input.record %}")
        record["export"] = {"as": "{% $merge([$context, {'record': $output.facts}]) %}"}
        steps[0] = {
            "id": "gather",
            "type": "fork",
            "branches": [
                {"name": "invoice", "steps": [read]},
                {"name": "record", "steps": [record]},
            ],
        }
    return {
        "schema": "idp-workflow/1",
        "id": "doc",
        "identifiers": ["claim_number"],
        "steps": steps,
    }


def test_run_profile_runs_in_this_release():
    assert unshipped_steps(parse_definition(document_definition())) == {}


def test_run_profile_compiles_to_a_task_that_waits_for_its_token():
    asl = compile(
        parse_definition(document_definition()),
        step_function_arn=ARN,
        state_machine_name="idp-wf-doc-r1",
    )
    assert structural_problems(asl) == []
    states = asl["States"]
    task = states["read"]
    assert task["Resource"] == "arn:aws-test:states:::lambda:invoke.waitForTaskToken"
    assert task["TimeoutSeconds"] == 900
    payload = task["Arguments"]["Payload"]
    assert task["Arguments"]["FunctionName"] == ARN
    assert payload["kind"] == "run_profile" and payload["stepId"] == "read"
    assert payload["args"]["taskToken"] == "{% $states.context.Task.Token %}"
    assert "$context.inputs.invoice" in payload["args"]["document"]
    assert "document" not in payload["step"] and payload["step"]["profile"] == "claims"
    assert [c["ErrorEquals"] for c in task["Catch"]] == [
        ["States.Timeout", DOCUMENT_TIMED_OUT],
        ["States.ALL"],
    ]
    assert [c["Next"] for c in task["Catch"]] == ["read.timeout", "read.error"]
    assert states["read.timeout"]["Next"] == "Refer"
    assert states["read.error"]["Arguments"]["kind"] == "error"
    assert [c["Next"] for c in states["read.route"]["Choices"]] == [
        "approve",
        "InfoNotFound",
    ]
    assert "'facts': $merge([$context.facts, {'read'" in task["Assign"]["context"]


def test_a_timeout_goes_to_on_timeout_when_the_step_names_one():
    definition = document_definition()
    definition["steps"][0]["onTimeout"] = "late"
    definition["steps"].append({"id": "late", "type": "verdict", "verdict": "late"})
    states = compile(
        parse_definition(definition), step_function_arn=ARN, state_machine_name="x"
    )["States"]
    assert states["read.timeout"]["Next"] == "late"


# --- replay --------------------------------------------------------------------------


@pytest.fixture
def world(aws):
    resource = aws["resource"]
    definitions = DefinitionStore(make_table(resource, "workflows"))
    policies = PolicyStore(make_table(resource, "policies"))
    sfn = StubStepFunctions()
    api = wf.Api(
        cases=aws["cases"],
        definitions=definitions,
        policies=policies,
        state_machines=StateMachines(
            client=sfn,
            stack_name="idp",
            arn_prefix=ARN_PREFIX,
            role_arn="arn:aws-test:iam::111122223333:role/wf",
            step_function_arn=ARN,
        ),
    )
    runner = StepRunner(
        aws["cases"],
        definitions,
        policies,
        GoldenEngine().engine(),
        documents=aws["submitter"],
    )
    return {**aws, "api": api, "sfn_stub": sfn, "runner": runner}


def _run_case(world, definition, inputs, process):
    api = world["api"]
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    approved = api.call(ADMIN, "approveRevision", {"workflowId": "doc", "revision": 1})
    assert approved["status"] == "approved"
    started = api.call(
        AUTHOR,
        "startCase",
        {"workflowId": "doc", "inputs": inputs, "identifiers": {"claim_number": "C-1"}},
    )
    execution = world["sfn_stub"].executions[-1]
    asl = json.loads(
        world["sfn_stub"].machines[execution["stateMachineArn"]]["definition"]
    )
    checks = []

    def run_and_check(arguments):
        """Run the step, then compare the fold at the step's first own event (after
        the exports it recorded) with the context the state machine passed."""
        case_id = arguments["caseId"]
        before = len(api.cases.events(case_id))
        result = world["runner"].run(arguments)
        events = api.cases.events(case_id)
        new = events[before:]
        own = next(
            (e for e in new if e["type"] != "context_exported"),
            new[-1] if new else None,
        )
        replayed = fold(events, at_seq=own["seq"] - 1 if own else events[-1]["seq"])
        context = arguments["context"]
        keys = arguments.get("exportKeys")
        names = (
            [k for k in keys if k in context]
            if keys is not None
            else sorted(set(context) | set(replayed))
        )
        for name in names:
            assert _comparable(replayed.get(name)) == _comparable(context.get(name)), (
                f"{arguments['kind']} {arguments['stepId']}: replay differs on {name}"
            )
        checks.append(f"{arguments['kind']}:{arguments['stepId']}")
        return result

    def invoke(resource, arguments):
        if not resource.endswith(":lambda:invoke.waitForTaskToken"):
            return run_and_check(arguments)
        payload = arguments["Payload"]
        run_and_check(payload)
        token = payload["args"]["taskToken"]
        if token not in world["sfn"].sent:
            waiting = world["cases"].table.get_item(
                Key=token_key(payload["caseId"], payload["stepId"])
            )["Item"]
            process(waiting["key"])
            world["signal"].on_object(OUTPUT, _manifest(waiting["key"]))
        sent = world["sfn"].sent[token]
        if "error" in sent:
            raise type(sent["error"], (Exception,), {})(sent["cause"])
        return sent["ok"]

    machine = Machine(asl, invoke)
    output = machine.run(json.loads(execution["input"]))
    return started, output, machine, checks


def _upload(world, *names):
    for name in names:
        world["s3"].put_object(Bucket=INPUT, Key=f"staging/{name}", Body=b"%PDF")


def test_a_documents_facts_reach_the_verdict_and_replay_matches(world):
    _upload(world, "invoice.pdf")
    started, output, machine, checks = _run_case(
        world,
        document_definition(),
        {"invoice": f"s3://{INPUT}/staging/invoice.pdf"},
        lambda key: world["host"].process(key, sections=[("Invoice", INVOICE)]),
    )
    assert checks == ["run_profile:read", "verdict:approve"]
    assert output["output"]["amount"] == {"value": "486.10", "currency": "USD"}
    state = world["api"].call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    assert state["context"]["bill"]["invoice_number"] == "INV-7"
    types = [e["type"] for e in state["events"]]
    assert types.index("document_submitted") < types.index("document_result")
    assert world["api"].cases.get_case(started["caseId"])["status"] == "closed"


def test_documents_in_fork_branches_join_and_replay_matches(world):
    _upload(world, "invoice.pdf", "record.pdf")
    started, output, machine, checks = _run_case(
        world,
        document_definition(fork=True),
        {
            "invoice": f"s3://{INPUT}/staging/invoice.pdf",
            "record": f"s3://{INPUT}/staging/record.pdf",
        },
        lambda key: world["host"].process(key, sections=[("Invoice", INVOICE)]),
    )
    assert checks == ["run_profile:read", "run_profile:record", "verdict:approve"]
    assert output["output"]["verdict"] == "approve"
    context = world["api"].call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})[
        "context"
    ]
    assert sorted(context["facts"]) == ["read", "record"]
    assert [d["stepId"] for d in context["documents"]] == ["read", "record"]


def test_a_failed_document_is_recorded_and_refers(world):
    _upload(world, "invoice.pdf")
    started, output, machine, _ = _run_case(
        world,
        document_definition(),
        {"invoice": f"s3://{INPUT}/staging/invoice.pdf"},
        lambda key: world["host"].process(key, status="FAILED"),
    )
    assert "read.error" in machine.visited
    assert output["output"]["verdict"] == "refer"
    events = world["api"].cases.events(started["caseId"])
    error = next(e for e in events if e["type"] == "error")
    assert error["output"]["code"] == "DocumentFailed"
    assert error["output"]["message"] == "FAILED"


def test_a_refused_document_refers_without_waiting(world):
    started, output, machine, _ = _run_case(
        world,
        document_definition(),
        {"invoice": "s3://someone-else/invoice.pdf"},
        lambda key: pytest.fail("nothing is submitted"),
    )
    assert "read.route" in machine.visited and "read.error" not in machine.visited
    assert output["output"]["verdict"] == "refer"
    reason = output["output"]["reasons"][0]["text"]
    assert "bucket this case may not read" in reason


# --- metrics ---------------------------------------------------------------------------


def test_a_document_result_counts_its_wait_once_and_a_timeout_counts_none(
    aws, monkeypatch
):
    metrics, lines = recorded_metrics()
    aws["signal"].metrics = metrics
    done, late = _case(aws["cases"]), _case(aws["cases"])
    _submit(aws, done)
    _submit(aws, late, args={"taskToken": "tok-late"})
    key = f"workflows/{done['caseId']}/read/claim_A.pdf"
    aws["host"].process(key, sections=[("Invoice", INVOICE)])
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "completed"
    late_key = f"workflows/{late['caseId']}/read/claim_A.pdf"
    aws["cases"].table.update_item(
        Key=docwait_key(late_key),
        UpdateExpression="SET expiresAt = :e",
        ExpressionAttributeValues={":e": 1},
    )
    assert aws["signal"].sweep() == {"timed-out": 1}
    ((name, dims, waited),) = emitted(lines)
    assert (name, dims) == ("DocumentWaitSeconds", {"WorkflowId": "wf"})
    assert 0 <= waited < 60
    for secret in (key, late_key, done["caseId"], "INV-7", "CLM-1", TOKEN):
        assert secret not in json.dumps(lines)


@pytest.mark.parametrize("default", [True, False])
def test_facts_that_refer_count_a_default_refer_only_when_the_step_routes_none(
    aws, default
):
    metrics, lines = recorded_metrics()
    aws["signal"].metrics = metrics
    case = _case(aws["cases"])
    aws["s3"].put_object(Bucket=INPUT, Key="staging/claim A.pdf", Body=b"x")
    aws["submitter"].submit(
        case,
        "read",
        {**STEP, "referDefault": default},
        {"document": "staging/claim A.pdf", "taskToken": TOKEN, "enteredTime": "t"},
        output_schema={"type": "object", "required": ["policy_number"]},
    )
    key = f"workflows/{case['caseId']}/read/claim_A.pdf"
    waiting = aws["cases"].table.get_item(Key=docwait_key(key))["Item"]
    assert waiting["referDefault"] is default
    aws["host"].process(key, sections=[("Invoice", INVOICE)])
    assert aws["signal"].on_object(OUTPUT, _manifest(key)) == "referred"
    names = [name for name, _, _ in emitted(lines)]
    assert names == ["DocumentWaitSeconds", "StepErrors"] + (
        ["DefaultRefer"] if default else []
    )
    # A schema refusal is in the case history: the path and the rule, never a value.
    error = aws["cases"].events(case["caseId"])[-1]
    assert error["type"] == "error"
    assert error["output"] == {
        "code": "StepRefused",
        "message": "the facts of read do not match its output schema: "
        "at (the facts): fails required",
        "stepType": "run_profile",
    }


def _metered(world):
    metrics, lines = recorded_metrics()
    for part in ("runner", "signal", "api"):
        world[part].metrics = metrics
    return lines


def test_a_run_profile_step_tells_its_waiting_document_whether_it_routes_a_refer(
    world,
):
    lines = _metered(world)
    _upload(world, "invoice.pdf")
    seen = []

    def process(key):
        seen.append(world["cases"].table.get_item(Key=docwait_key(key))["Item"])
        world["host"].process(key, sections=[("Invoice", INVOICE)])

    started, output, _, _ = _run_case(
        world,
        document_definition(),
        {"invoice": f"s3://{INPUT}/staging/invoice.pdf"},
        process,
    )
    assert output["output"]["verdict"] == "approve"
    # The step names no onRefer or onError.
    assert [item["referDefault"] for item in seen] == [True]
    names = [name for name, _, _ in emitted(lines)]
    assert names == [
        "CasesStarted",
        "DocumentWaitSeconds",
        "CasesClosed",
        "StraightThrough",
        "CaseCostUsd",
    ]
    for secret in (started["caseId"], "C-1", "INV-7", "486.10"):
        assert secret not in json.dumps(lines)


def test_a_failed_document_counts_a_step_error_and_a_default_refer(world):
    lines = _metered(world)
    _upload(world, "invoice.pdf")
    _run_case(
        world,
        document_definition(),
        {"invoice": f"s3://{INPUT}/staging/invoice.pdf"},
        lambda key: world["host"].process(key, status="FAILED"),
    )
    found = emitted(lines)
    assert ("DocumentWaitSeconds", {"WorkflowId": "doc"}) in [
        (n, d) for n, d, _ in found
    ]
    assert (
        "StepErrors",
        {"WorkflowId": "doc", "StepKind": "run_profile", "ErrorCode": "DocumentFailed"},
        1,
    ) in found
    assert ("DefaultRefer", {"WorkflowId": "doc"}, 1) in found
    assert ("CasesClosed", {"WorkflowId": "doc", "Verdict": "refer"}, 1) in found


def test_a_refused_document_counts_its_refusal_and_a_default_refer(world):
    lines = _metered(world)
    _run_case(
        world,
        document_definition(),
        {"invoice": "s3://someone-else/invoice.pdf"},
        lambda key: pytest.fail("nothing is submitted"),
    )
    found = emitted(lines)
    assert (
        "StepErrors",
        {
            "WorkflowId": "doc",
            "StepKind": "run_profile",
            "ErrorCode": "DocumentRefused",
        },
        1,
    ) in found
    assert [n for n, _, _ in found].count("DefaultRefer") == 1
    assert "DocumentWaitSeconds" not in [n for n, _, _ in found]


def test_a_document_that_did_not_arrive_in_time_counts_a_timeout(world):
    lines = _metered(world)
    runner = world["runner"]
    case = _case(world["cases"])
    world["api"].call(AUTHOR, "putWorkflowDraft", {"definition": document_definition()})
    world["api"].call(ADMIN, "approveRevision", {"workflowId": "doc", "revision": 1})
    case = dict(case, workflow={"id": "doc", "revision": 1})
    world["cases"].table.update_item(
        Key={"PK": f"CASE#{case['caseId']}", "SK": "META"},
        UpdateExpression="SET workflow = :w",
        ExpressionAttributeValues={":w": {"id": "doc", "revision": 1}},
    )
    result = runner.run(
        {
            "caseId": case["caseId"],
            "stepId": "read",
            "kind": "error",
            "step": {"type": "run_profile"},
            "args": {"error": {"Error": DOCUMENT_TIMED_OUT, "Cause": "TIMED_OUT"}},
            "context": fold(world["cases"].events(case["caseId"])),
        }
    )
    assert result["status"] == "refer"
    assert emitted(lines) == [
        ("StepTimeouts", {"WorkflowId": "doc", "StepKind": "run_profile"}, 1),
        # The step names no onTimeout.
        ("DefaultRefer", {"WorkflowId": "doc"}, 1),
    ]


def test_a_refer_verdict_the_refusal_routes_to_names_its_reason(world):
    """A definition's own refer verdict, its default refer step, states the reason
    the step referred with after the reasons it declares, so a schema mistake is not
    hidden behind the definition's generic refer text."""
    definition = document_definition()
    read, approve = definition["steps"]
    read["output"] = {"schema": {"type": "object", "required": ["policy_number"]}}
    definition["refer"] = "manual"  # the workflow's default refer step
    definition["steps"] = [
        read,
        approve,
        {
            "id": "manual",
            "type": "verdict",
            "verdict": "refer",
            "reasons": "{% ['Referred to an adjuster'] %}",
        },
    ]
    _upload(world, "invoice.pdf")
    started, output, machine, _ = _run_case(
        world,
        definition,
        {"invoice": f"s3://{INPUT}/staging/invoice.pdf"},
        lambda key: world["host"].process(key, sections=[("Invoice", INVOICE)]),
    )
    assert "manual" in machine.visited
    assert output["output"]["verdict"] == "refer"
    events = world["api"].cases.events(started["caseId"])
    (verdict,) = [e for e in events if e["type"] == "verdict"]
    assert verdict["output"]["reasons"] == [
        {"text": "Referred to an adjuster"},
        {
            "rule": "workflow/routed",
            "text": "the facts of read do not match its output schema: "
            "at (the facts): fails required",
        },
    ]
    (error,) = [e for e in events if e["type"] == "error"]
    assert error["output"]["code"] == "StepRefused"


def test_a_refer_verdict_reached_without_a_refusal_adds_no_reason(world):
    definition = document_definition()
    definition["steps"][1] = {
        "id": "approve",
        "type": "verdict",
        "verdict": "refer",
        "reasons": "{% ['Always referred'] %}",
    }
    _upload(world, "invoice.pdf")
    started, output, _, _ = _run_case(
        world,
        definition,
        {"invoice": f"s3://{INPUT}/staging/invoice.pdf"},
        lambda key: world["host"].process(key, sections=[("Invoice", INVOICE)]),
    )
    (verdict,) = [
        e
        for e in world["api"].cases.events(started["caseId"])
        if e["type"] == "verdict"
    ]
    assert verdict["output"]["reasons"] == [{"text": "Always referred"}]
