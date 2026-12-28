#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live end-to-end check of case-level human tasks against a deployed stack.

It stores a hand-written workflow (a decision on the engine's test model
``payable.dmn``; a ``human_task`` whose task type asks two questions, ``approve``
(yes/no) and ``note`` (text); a switch on the answer; two verdicts), approves it, and
starts a case. As the same signed-in Admin it then waits for the task in
``listTasks``, claims it, answers ``approve: true``, polls ``getCase`` until the case
closes, and prints the task, the verdict and the event summaries. It exits 0 only when
the case closed with the verdict ``approve``, and non-zero on anything else.

It calls the host REST API (``POST {base-url}/op/{operation}``) with a Cognito ID token
of a user in the Admin group (approval is Admin-only, and only a signed-in person
answers a task). The token is read from ``--token-file`` or from stdin and is never
printed. Run it only against a stack you own: it creates a workflow revision, a state
machine, a case and a task there.

    python3 nested/workflows/scripts/e2e_task.py --stack-name <stack> \\
        --base-url https://<api-id>.execute-api.<region>.amazonaws.com/prod \\
        --token-file ~/.idp-id-token

Nothing here runs in CI.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PAYABLE = (
    Path(__file__).resolve().parents[1]
    / "src/dmn_engine/src/test/resources/payable.dmn"
)
INPUTS = {
    "billed": "640",
    "deductible_remaining": "100",
    "rate": "90",
    "limit_remaining": "15000",
}
ANSWERS = {"approve": True, "note": "Checked by the live task script"}
EXPECTED = "approve"


def definition(workflow_id: str) -> dict:
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Live check: human task",
        "description": "Created by nested/workflows/scripts/e2e_task.py",
        "models": {"payable": PAYABLE.read_text(encoding="utf-8")},
        "taskTypes": {
            "approval": {
                "title": "Approve the payable amount",
                "content": ["reason", "facts"],
                "sla_seconds": 3600,
                "questionnaire": {
                    "questions": [
                        {
                            "key": "approve",
                            "label": "Approve the payable amount?",
                            "type": "yes_no",
                            "required": True,
                        },
                        {"key": "note", "label": "A note", "type": "text"},
                    ]
                },
            }
        },
        "steps": [
            {
                "id": "assess",
                "type": "decision",
                "model": "payable",
                "decisions": ["Payable amount"],
                "required": ["Payable amount"],
                "inputs": (
                    "{% {'Billed amount': $input.billed, "
                    "'Deductible remaining': $input.deductible_remaining, "
                    "'Reimbursement rate': $input.rate, "
                    "'Limit remaining': $input.limit_remaining} %}"
                ),
                "export": {
                    "as": "{% $merge([$context, {'payable': $output.'Payable amount'}]) %}"
                },
            },
            {
                "id": "ask",
                "type": "human_task",
                "title": "Adjuster approves the amount",
                "taskType": "approval",
                "context": (
                    "{% [{'type': 'reason', 'text': 'Confirm the payable amount'}, "
                    "{'type': 'facts', 'items': [{'name': 'payable', "
                    "'label': 'Payable amount', 'value': $context.payable}]}] %}"
                ),
                "timeoutSeconds": 3600,
                "export": {"as": "{% $merge([$context, {'review': $output}]) %}"},
            },
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "approved",
                        "when": "{% $context.answers.ask.approve = true %}",
                        "then": "approve",
                    }
                ],
                "default": "decline",
            },
            {
                "id": "approve",
                "type": "verdict",
                "verdict": "approve",
                "label": "Approve",
                "amount": "{% $context.payable %}",
            },
            {"id": "decline", "type": "verdict", "verdict": "decline"},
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
    """The case's open task, from listTasks, once the execution has created it."""
    while time.monotonic() < deadline:
        for task in call(base_url, token, "listTasks", {"status": "open"})["items"]:
            if task["caseId"] == case_id:
                return task
        time.sleep(5)
    raise ApiError(f"no open task for case {case_id} appeared in time")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack-name", required=True, help="The main stack's name")
    parser.add_argument("--base-url", required=True, help="The host REST API base URL")
    parser.add_argument(
        "--token-file", help="File holding a Cognito ID token (else stdin)"
    )
    parser.add_argument("--workflow-id", default="e2e-task")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds to wait")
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

    base = args.base_url
    try:
        draft = call(
            base,
            token,
            "putWorkflowDraft",
            {"definition": definition(args.workflow_id)},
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
        machine = approved.get("stateMachineArn") or ""
        print(f"approved {args.workflow_id} revision {revision}: {machine}")
        if f":stateMachine:{args.stack_name}-wf-" not in machine:
            print("the state machine is not this stack's", file=sys.stderr)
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
        print(
            f"task {task['taskId']} in queue {task['queue']}: {task['title']} "
            f"({', '.join(p['type'] for p in task['content'])}; questionnaire "
            f"{task['questionnaire']['id']} v{task['questionnaire']['version']})"
        )
        claimed = call(base, token, "claimTask", {"taskId": task["taskId"]})
        print(f"claimed: {claimed['status']}")
        answered = call(
            base,
            token,
            "answerTask",
            {"taskId": task["taskId"], "answers": ANSWERS, "channel": "api"},
        )
        print(f"answered: {answered['status']}")
        case = call(base, token, "getCase", {"caseId": case_id})
        while case["status"] in ("running", "waiting") and time.monotonic() < deadline:
            time.sleep(5)
            case = call(base, token, "getCase", {"caseId": case_id})
    except (ApiError, KeyError, ValueError, OSError) as error:
        print(f"failed: {error}", file=sys.stderr)
        return 1

    for event in case.get("events") or []:
        print(f"  {event['seq']:>3} {event['type']:<20} {event.get('summary', '')}")
    verdict = case.get("verdict") or {}
    amount = (verdict.get("amount") or {}).get("value")
    print(
        f"status {case['status']}, verdict {verdict.get('verdict')} {amount or ''}".rstrip()
    )
    if case["status"] != "closed":
        print("the case did not close in time", file=sys.stderr)
        return 1
    if verdict.get("verdict") != EXPECTED:
        print(f"expected verdict {EXPECTED}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
