#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live end-to-end check of the workflow runtime against a deployed stack.

It stores a hand-written workflow (a decision on the engine's test model ``payable.dmn``,
embedded as a workflow model; a switch; two verdicts), approves it, starts a case, polls
``getCase`` until the case closes, and prints the verdict and the event summaries. It
exits 0 only when the case closed with the expected verdict (approve, 486) and non-zero
on anything else.

It calls the host REST API (``POST {base-url}/op/{operation}``) as a signed-in person,
with a Cognito ID token of a user in the Admin group (approval is Admin-only). The token
is read from ``--token-file`` or from stdin and is never printed. Run it only against a
stack you own: it creates a workflow revision, a state machine and a case there.

    python3 nested/workflows/scripts/e2e_live.py --stack-name <stack> \\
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
from decimal import Decimal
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
EXPECTED = ("approve", "486")


def _same_amount(actual: object, expected: str) -> bool:
    try:
        return Decimal(str(actual)) == Decimal(expected)
    except (ArithmeticError, ValueError):
        return False


def definition(workflow_id: str) -> dict:
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Live check: payable amount",
        "description": "Created by nested/workflows/scripts/e2e_live.py",
        "models": {"payable": PAYABLE.read_text(encoding="utf-8")},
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
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "pay",
                        "when": "{% $context.payable != '0' %}",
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack-name", required=True, help="The main stack's name")
    parser.add_argument("--base-url", required=True, help="The host REST API base URL")
    parser.add_argument(
        "--token-file", help="File holding a Cognito ID token (else stdin)"
    )
    parser.add_argument("--workflow-id", default="e2e-payable")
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

    try:
        draft = call(
            args.base_url,
            token,
            "putWorkflowDraft",
            {"definition": definition(args.workflow_id)},
        )
        if draft.get("problems"):
            print(f"the draft has problems: {draft['problems']}", file=sys.stderr)
            return 1
        revision = draft["revision"]
        approved = call(
            args.base_url,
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
            args.base_url,
            token,
            "startCase",
            {"workflowId": args.workflow_id, "revision": revision, "inputs": INPUTS},
        )
        case_id = case["caseId"]
        print(f"started case {case_id}: {case['status']}")
        deadline = time.monotonic() + args.timeout
        while case["status"] == "running" and time.monotonic() < deadline:
            time.sleep(5)
            case = call(args.base_url, token, "getCase", {"caseId": case_id})
        case = call(args.base_url, token, "getCase", {"caseId": case_id})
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
        print(
            "the case did not close in time"
            if case["status"] == "running"
            else "the case did not close",
            file=sys.stderr,
        )
        return 1
    # Compared as decimals: the deployed engine returns the amount at its own scale
    # (486.00), and 486 and 486.00 are the same amount.
    if verdict.get("verdict") != EXPECTED[0] or not _same_amount(amount, EXPECTED[1]):
        print(f"expected verdict {EXPECTED[0]} {EXPECTED[1]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
