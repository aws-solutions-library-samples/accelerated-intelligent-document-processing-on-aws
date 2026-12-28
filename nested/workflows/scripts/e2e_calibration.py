#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live end-to-end check of calibration runs against a deployed stack.

It stores a small workflow as a manual draft (a switch that refers a flagged claim, a
decision on the engine's test model ``payable.dmn``, a switch on the payable amount and
two verdicts; a designer-sourced draft can be stored only by a service role, so the draft
here is ``manual``), puts two calibration cases (one expected to approve 486, one
expected to refer), runs them against the draft revision and polls
``getCalibrationRun`` until the run completes, printing each case's result. It then
edits the first case's expected amount with ``updateCalibrationCase`` so that it no
longer matches, runs again, and requires the second run to fail with exactly that
mismatch. It exits 0 only when the first run passed and the second failed as expected.

It calls the host REST API (``POST {base-url}/op/{operation}``) as a signed-in person,
with a Cognito ID token of a user in the Admin or Author group. The token is read from
``--token-file`` or from stdin and is never printed. Run it only against a stack you own:
it creates a workflow draft, its ``-d<n>`` state machine, a calibration set and test
cases there (the cases expire after seven days; the state machine is not deleted).

    python3 nested/workflows/scripts/e2e_calibration.py --stack-name <stack> \\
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
CLAIM = {
    "billed": "640",
    "deductible_remaining": "100",
    "rate": "90",
    "limit_remaining": "15000",
    "flagged": False,
}
APPROVE = "approve 486"
REFER = "flagged claim is referred"
WRONG_AMOUNT = "480.00"


def definition(workflow_id: str) -> dict:
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Live check: calibration",
        "description": "Created by nested/workflows/scripts/e2e_calibration.py",
        "models": {"payable": PAYABLE.read_text(encoding="utf-8")},
        "steps": [
            {
                "id": "screen",
                "type": "switch",
                "cases": [
                    {
                        "name": "flagged",
                        "when": "{% $input.flagged = true %}",
                        "then": "refer",
                    }
                ],
                "default": "assess",
            },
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
            {"id": "refer", "type": "verdict", "verdict": "refer", "label": "Refer"},
        ],
    }


def cases() -> list[dict]:
    return [
        {
            "name": APPROVE,
            "inputs": dict(CLAIM),
            "expected": {"verdict": "approve", "amount": "486.00"},
        },
        {
            "name": REFER,
            "inputs": {**CLAIM, "flagged": True},
            "expected": {"verdict": "refer"},
        },
    ]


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


def run_to_completion(
    base_url: str, token: str, workflow_id: str, revision: int, timeout: int
) -> dict:
    run = call(
        base_url,
        token,
        "startCalibrationRun",
        {"workflowId": workflow_id, "revision": revision},
    )
    print(f"started run {run['runId']}: {run['status']}")
    deadline = time.monotonic() + timeout
    while run["status"] == "running" and time.monotonic() < deadline:
        time.sleep(5)
        run = call(base_url, token, "getCalibrationRun", {"runId": run["runId"]})
    for case in run.get("cases") or []:
        actual = case.get("actual") or {}
        print(
            f"  {case['status']:<7} {case['name']}: verdict {actual.get('verdict')} "
            f"{actual.get('amount') or ''}".rstrip()
        )
        for mismatch in case.get("mismatches") or []:
            print(f"          {mismatch}")
    print(f"run {run['runId']}: {run['status']}")
    return run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack-name", required=True, help="The main stack's name")
    parser.add_argument("--base-url", required=True, help="The host REST API base URL")
    parser.add_argument(
        "--token-file", help="File holding a Cognito ID token (else stdin)"
    )
    parser.add_argument("--workflow-id", default="e2e-calibration")
    parser.add_argument(
        "--timeout", type=int, default=300, help="Seconds to wait for each run"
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

    try:
        draft = call(
            args.base_url,
            token,
            "putWorkflowDraft",
            {"definition": definition(args.workflow_id), "source": "manual"},
        )
        if draft.get("problems"):
            print(f"the draft has problems: {draft['problems']}", file=sys.stderr)
            return 1
        revision = int(draft["revision"])
        print(f"stored {args.workflow_id} draft revision {revision}")
        for case in cases():
            call(
                args.base_url,
                token,
                "putCalibrationCase",
                {"workflowId": args.workflow_id, "case": case},
            )
        first = run_to_completion(
            args.base_url, token, args.workflow_id, revision, args.timeout
        )
        if first["status"] != "passed":
            print("the first run did not pass", file=sys.stderr)
            return 1
        machine = f"{args.stack_name}-wf-{args.workflow_id}-d{revision}"
        print(f"the cases ran on {machine}")
        call(
            args.base_url,
            token,
            "updateCalibrationCase",
            {
                "workflowId": args.workflow_id,
                "name": APPROVE,
                "expected": {"verdict": "approve", "amount": WRONG_AMOUNT},
            },
        )
        second = run_to_completion(
            args.base_url, token, args.workflow_id, revision, args.timeout
        )
    except (ApiError, KeyError, ValueError, OSError) as error:
        print(f"failed: {error}", file=sys.stderr)
        return 1

    if second["status"] != "failed":
        print("the second run did not fail", file=sys.stderr)
        return 1
    by_name = {case["name"]: case for case in second.get("cases") or []}
    # The actual amount is reported at the scale the decision engine returned it,
    # which is 486.00 from the deployed engine and 486 from a plain integer.
    wanted = [
        f"amount: expected {WRONG_AMOUNT}, got {got}" for got in ("486", "486.00")
    ]
    mismatches = by_name.get(APPROVE, {}).get("mismatches") or []
    if len(mismatches) != 1 or mismatches[0] not in wanted:
        print(
            f"expected the mismatch {wanted[1]!r}, got {mismatches!r}", file=sys.stderr
        )
        return 1
    if by_name.get(REFER, {}).get("status") != "passed":
        print("the refer case should still pass", file=sys.stderr)
        return 1
    if second["setVersion"] <= first["setVersion"]:
        print("the edit did not change the set's version", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
