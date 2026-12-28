#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live end-to-end check of the request-for-information chain against a deployed stack.

It creates an SQS queue of its own (``idp-wf-e2e-rfi-<random>``, tagged
``idp:workflow-target=true`` so the step function's role may send to it), stores a
workflow that binds it (an ``agent`` step that drafts a two-sentence letter from a fixed
context; a ``human_task`` that shows the draft as an editable ``draft`` part and asks
whether to send it; an ``action`` that sends the approved letter to the queue; a
verdict), approves it and starts a case. As the same signed-in Admin it waits for the
task, answers ``send: true`` with an edited draft, polls ``getCase`` until the case
closes, then receives the message from the queue and prints it. It exits 0 only when
the case closed with the verdict ``info_requested`` and the message carries the edited
letter under the case's idempotency key, and non-zero otherwise.

It deletes the queue it created, and only that queue: the name it deletes is the one
it generated in this run. ``--keep-queue`` leaves it in place.

The model call is real and is billed to the account. The REST calls use a Cognito ID
token of a user in the Admin group, read from ``--token-file`` or stdin and never
printed; the SQS calls use the caller's AWS credentials (``--region``). Run it only
against a stack you own.

    python3 nested/workflows/scripts/e2e_rfi.py --stack-name <stack> \\
        --base-url https://<api-id>.execute-api.<region>.amazonaws.com/prod \\
        --region <region> --token-file ~/.idp-id-token

Nothing here runs in CI.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

INPUTS = {
    "claim_number": "E2E-RFI-1",
    "clinic": "Harbor Veterinary Clinic",
    "missing": ["the discharge notes for the visit on 3 March"],
}
EDITED = (
    "Dear Harbor Veterinary Clinic, please send us the discharge notes for the visit "
    "on 3 March. They are needed to finish claim E2E-RFI-1."
)
EXPECTED = "info_requested"
LETTER_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "minLength": 1}},
    "required": ["text"],
    "additionalProperties": False,
}


def definition(workflow_id: str, queue_arn: str) -> dict:
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Live check: request for information",
        "description": "Created by nested/workflows/scripts/e2e_rfi.py",
        "bindings": {"letters": {"kind": "sqs", "queueArn": queue_arn}},
        "taskTypes": {
            "approve_letter": {
                "title": "Approve the request letter",
                "content": ["reason", "draft"],
                "sla_seconds": 3600,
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
                "title": "Draft the request letter",
                "prompt": (
                    "Write a two-sentence letter to {{ inputs.clinic }} asking for "
                    "the records listed in the case values, for claim "
                    "{{ inputs.claim_number }}. Put the letter in text."
                ),
                "reads": ["inputs.clinic", "inputs.claim_number", "inputs.missing"],
                "output": {"schema": LETTER_SCHEMA},
                "export": {"as": "{% $merge([$context, {'rfi': $output}]) %}"},
            },
            {
                "id": "review",
                "type": "human_task",
                "title": "Approve the request letter",
                "taskType": "approve_letter",
                "context": (
                    "{% [{'type': 'reason', 'text': 'Approve the letter before it is "
                    "sent'}, {'type': 'draft', 'name': 'letter', 'label': 'Letter', "
                    "'text': $context.rfi.text, 'editable': true}] %}"
                ),
                "timeoutSeconds": 3600,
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
                "title": "Send the request letter",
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
                            "letter": {"type": "string", "minLength": 1},
                        },
                    }
                },
                "next": "requested",
            },
            {
                "id": "requested",
                "type": "verdict",
                "verdict": EXPECTED,
                "label": "Information requested",
            },
            {"id": "held", "type": "verdict", "verdict": "refer"},
        ],
    }


class ApiError(RuntimeError):
    pass


def call(base_url: str, token: str, operation: str, arguments: dict) -> dict:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/op/{operation}",
        data=json.dumps({"arguments": {"input": arguments}}).encode("utf-8"),
        headers={"Authorization": token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310  # nosec B310 - https only, checked in main
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")[:1000]
        raise ApiError(f"{operation}: HTTP {error.code}: {body}") from error


def wait_for_task(base_url: str, token: str, case_id: str, deadline: float) -> dict:
    while time.monotonic() < deadline:
        for task in call(base_url, token, "listTasks", {"status": "open"})["items"]:
            if task["caseId"] == case_id:
                return task
        case = call(base_url, token, "getCase", {"caseId": case_id})
        if case["status"] in ("closed", "failed"):
            raise ApiError(f"the case ended before its task appeared: {case['status']}")
        time.sleep(5)
    raise ApiError(f"no open task for case {case_id} appeared in time")


def run(args: argparse.Namespace, token: str, sqs, queue_url: str, arn: str) -> int:
    base = args.base_url
    draft = call(
        base,
        token,
        "putWorkflowDraft",
        {"definition": definition(args.workflow_id, arn)},
    )
    if draft.get("problems"):
        print(f"the draft has problems: {draft['problems']}", file=sys.stderr)
        return 1
    revision = draft["revision"]
    approved = call(
        base,
        token,
        "approveRevision",
        {"workflowId": args.workflow_id, "revision": revision},
    )
    print(f"approved {args.workflow_id} revision {revision}")
    if approved.get("approvedBindings", {}).get("letters", {}).get("arn") != arn:
        print("approval did not store the queue in approvedBindings", file=sys.stderr)
        return 1
    case = call(
        base,
        token,
        "startCase",
        {"workflowId": args.workflow_id, "revision": revision, "inputs": INPUTS},
    )
    case_id = case["caseId"]
    print(f"started case {case_id}: {case['status']}")
    deadline = time.monotonic() + args.timeout
    task = wait_for_task(base, token, case_id, deadline)
    drafts = [p for p in task["content"] if p["type"] == "draft"]
    if not drafts or not str(drafts[0]["data"].get("text") or "").strip():
        print("the task shows no drafted letter", file=sys.stderr)
        return 1
    print("drafted letter:")
    print(f"  {drafts[0]['data']['text']}")
    call(base, token, "claimTask", {"taskId": task["taskId"]})
    answered = call(
        base,
        token,
        "answerTask",
        {
            "taskId": task["taskId"],
            "answers": {"send": True},
            "drafts": {"letter": EDITED},
            "channel": "api",
        },
    )
    print(f"answered: {answered['status']}")
    case = call(base, token, "getCase", {"caseId": case_id})
    while case["status"] in ("running", "waiting") and time.monotonic() < deadline:
        time.sleep(5)
        case = call(base, token, "getCase", {"caseId": case_id})
    for event in case.get("events") or []:
        print(f"  {event['seq']:>3} {event['type']:<20} {event.get('summary', '')}")
    verdict = (case.get("verdict") or {}).get("verdict")
    print(f"status {case['status']}, verdict {verdict}")
    if case["status"] != "closed" or verdict != EXPECTED:
        print(f"expected a closed case with verdict {EXPECTED}", file=sys.stderr)
        return 1
    got = sqs.receive_message(
        QueueUrl=queue_url, MaxNumberOfMessages=1, WaitTimeSeconds=20
    ).get("Messages", [])
    if not got:
        print("no message arrived on the queue", file=sys.stderr)
        return 1
    message = json.loads(got[0]["Body"])
    print("message received:")
    print(json.dumps(message, indent=2))
    if message.get("caseId") != case_id or message.get("idempotencyKey") != (
        f"{case_id}:send:1"
    ):
        print("the message does not carry this case's envelope", file=sys.stderr)
        return 1
    if (message.get("payload") or {}).get("letter") != EDITED:
        print("the message does not carry the approved letter", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack-name", required=True, help="The main stack's name")
    parser.add_argument("--base-url", required=True, help="The host REST API base URL")
    parser.add_argument("--region", required=True, help="The stack's Region")
    parser.add_argument(
        "--token-file", help="File holding a Cognito ID token (else stdin)"
    )
    parser.add_argument("--workflow-id", default="e2e-rfi")
    parser.add_argument("--timeout", type=int, default=600, help="Seconds to wait")
    parser.add_argument(
        "--keep-queue", action="store_true", help="Leave the created queue in place"
    )
    args = parser.parse_args(argv)
    if not args.base_url.startswith("https://"):
        print("--base-url must be an https URL", file=sys.stderr)
        return 2
    token = (
        Path(args.token_file).expanduser().read_text(encoding="utf-8")
        if args.token_file
        else sys.stdin.read()
    ).strip()
    if not token:
        print("no ID token given", file=sys.stderr)
        return 2

    import boto3

    sqs = boto3.client("sqs", region_name=args.region)
    queue_name = f"idp-wf-e2e-rfi-{secrets.token_hex(4)}"
    queue_url = sqs.create_queue(
        QueueName=queue_name,
        Attributes={"SqsManagedSseEnabled": "true"},
        tags={"idp:workflow-target": "true"},
    )["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])[
        "Attributes"
    ]["QueueArn"]
    print(f"created queue {queue_name}")
    try:
        return run(args, token, sqs, queue_url, arn)
    except (ApiError, KeyError, ValueError, OSError) as error:
        print(f"failed: {error}", file=sys.stderr)
        return 1
    finally:
        # Only the queue this run created: its URL ends with the generated name.
        if not args.keep_queue and queue_url.rsplit("/", 1)[-1] == queue_name:
            sqs.delete_queue(QueueUrl=queue_url)
            print(f"deleted queue {queue_name}")


if __name__ == "__main__":
    sys.exit(main())
