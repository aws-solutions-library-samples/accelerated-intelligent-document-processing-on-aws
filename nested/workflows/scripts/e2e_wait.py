#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live end-to-end check of a wait_document step against a deployed stack.

It stores and approves a three-step workflow, starts a case on it with a unique
``claim_number`` identifier, waits until the case is waiting for its document, then
uploads a local PDF to the root of the stack's InputBucket as an ordinary host upload
(not under ``workflows/``) carrying the claim number as the document attribute
``idp-attr-claim-number``, and polls ``getCase`` until the case closes:

1. ``wait``, a ``wait_document`` step correlating by ``claim_number`` with a 15-minute
   timeout, which exports the awaited document's facts as ``notes``;
2. ``check``, a decision on a small DMN model embedded in the workflow, which requires
   the fact named by ``--fact``: the case ends in ``info_not_found`` when the document
   did not yield it;
3. ``accept``, the verdict.

It prints each event's summary, how the document was matched, the facts it yielded and
the inputs the decision read, and exits 0 only when the document was matched and the
case closed with a verdict. Anything else exits non-zero, including a case still
waiting at ``--timeout`` and one the step's own timeout referred (a verdict reached
without the document).

It calls the host REST API (``POST {base-url}/op/{operation}``, the workflows stack's
``WorkflowsApiUrl`` export) as a signed-in person, with a Cognito ID token of a user in
the Admin group (approval is Admin-only), read from ``--token-file`` or stdin and never
printed. The upload uses the AWS credentials of the environment (boto3's default
chain), which need ``s3:PutObject`` on the bucket. The attribute is encoded with
``idp_common.document_attributes``, so run it with this checkout's
``lib/idp_common_pkg`` on ``PYTHONPATH``. Run it only against a stack you own: it
creates a workflow revision, a state machine, a case and a processed document there.

The upload is processed under the stack's active profile (or a prefix mapping that
governs the bucket root), so ``--fact`` must name a field that profile extracts:

    PYTHONPATH=lib/idp_common_pkg python3 nested/workflows/scripts/e2e_wait.py \\
        --base-url https://<api-id>.execute-api.<region>.amazonaws.com/api \\
        --token-file ~/.idp-id-token --input-bucket <InputBucket> \\
        --pdf samples/lending_package.pdf --fact <field of the first section's class>

Nothing here runs in CI.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any


def _sibling() -> Any:
    """``e2e_document``, beside this file: its DMN model and API client."""
    path = Path(__file__).resolve().parent / "e2e_document.py"
    spec = importlib.util.spec_from_file_location("workflows_e2e_document", path)
    if spec is None or spec.loader is None:  # pragma: no cover - the file is tracked
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_DOC = _sibling()
FACT_MODEL = _DOC.FACT_MODEL
ApiError = _DOC.ApiError
call = _DOC.call
TIMEOUT_SECONDS = 900


def definition(workflow_id: str, fact: str, timeout_seconds: int = TIMEOUT_SECONDS):
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Live check: a correlated document's facts reach a decision",
        "description": "Created by nested/workflows/scripts/e2e_wait.py",
        "identifiers": ["claim_number"],
        "models": {"fact-check": FACT_MODEL},
        "steps": [
            {
                "id": "wait",
                "type": "wait_document",
                "title": "Wait for the claim's document",
                "correlateBy": "claim_number",
                "timeoutSeconds": max(60, int(timeout_seconds)),
                "export": {
                    "as": "{% $merge([$context, {'notes': $output.facts, "
                    "'documentClass': $output.class}]) %}"
                },
            },
            {
                "id": "check",
                "type": "decision",
                "title": "Check the fact",
                "model": "fact-check",
                "decisions": ["Fact present"],
                "required": ["Fact present"],
                "inputs": "{% {'Fact': $context.notes." + _DOC._name(fact) + "} %}",
            },
            {
                "id": "accept",
                "type": "verdict",
                "verdict": "accept",
                "label": "The awaited document carried the fact",
                "reasons": "{% [{'text': 'the awaited document yielded the fact'}] %}",
            },
        ],
    }


def upload(path: Path, bucket: str, claim: str, region: str | None) -> str:
    """Upload ``path`` to the bucket root with the claim number as an attribute, the
    way any client of the host sends one. Returns the key."""
    import boto3

    from idp_common.document_attributes import encode_for_upload, validate_attributes

    metadata, sidecar = encode_for_upload(validate_attributes({"claim_number": claim}))
    if sidecar is not None:
        raise ValueError("the claim number cannot be inline metadata; use plain ASCII")
    key = f"e2e-wait-{uuid.uuid4().hex[:12]}-{path.name}"
    boto3.client("s3", region_name=region).upload_file(
        str(path),
        bucket,
        key,
        ExtraArgs={"ContentType": "application/pdf", "Metadata": metadata},
    )
    return key


def _poll(base_url: str, token: str, case_id: str, until, deadline: float) -> dict:
    case = call(base_url, token, "getCase", {"caseId": case_id})
    while not until(case) and time.monotonic() < deadline:
        time.sleep(10)
        case = call(base_url, token, "getCase", {"caseId": case_id})
    return case


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", required=True, help="The host REST API base URL")
    parser.add_argument(
        "--token-file", help="File holding a Cognito ID token (else stdin)"
    )
    parser.add_argument("--input-bucket", required=True, help="The stack's InputBucket")
    parser.add_argument("--pdf", required=True, help="Path of the local PDF to upload")
    parser.add_argument(
        "--fact", required=True, help="The extracted field the decision requires"
    )
    parser.add_argument("--workflow-id", default="e2e-wait")
    parser.add_argument("--region", default=None)
    parser.add_argument(
        "--timeout",
        type=int,
        default=TIMEOUT_SECONDS + 300,
        help="Seconds to poll in all (default: the step's 15 minutes plus 5)",
    )
    args = parser.parse_args(argv)
    if not args.base_url.startswith("https://"):
        print("--base-url must be an https URL", file=sys.stderr)
        return 2
    pdf = Path(args.pdf).expanduser()
    if not pdf.is_file():
        print(f"no such file: {pdf}", file=sys.stderr)
        return 2
    token = (
        Path(args.token_file).expanduser().read_text(encoding="utf-8")
        if args.token_file
        else sys.stdin.read()
    ).strip()
    if not token:
        print("no ID token given", file=sys.stderr)
        return 2

    deadline = time.monotonic() + args.timeout
    try:
        draft = call(
            args.base_url,
            token,
            "putWorkflowDraft",
            {"definition": definition(args.workflow_id, args.fact)},
        )
        if draft.get("problems"):
            print(f"the draft has problems: {draft['problems']}", file=sys.stderr)
            return 1
        revision = draft["revision"]
        call(
            args.base_url,
            token,
            "approveRevision",
            {"workflowId": args.workflow_id, "revision": revision},
        )
        print(f"approved {args.workflow_id} revision {revision}")
        claim = f"E2E-WAIT-{uuid.uuid4().hex[:10].upper()}"
        case = call(
            args.base_url,
            token,
            "startCase",
            {
                "workflowId": args.workflow_id,
                "revision": revision,
                "inputs": {},
                "identifiers": {"claim_number": claim},
            },
        )
        case_id = case["caseId"]
        print(f"started case {case_id}: {case['status']}")
        # Upload only once the waiter exists: a document processed before it is
        # registered is not seen again.
        case = _poll(
            args.base_url,
            token,
            case_id,
            lambda c: (
                c["status"] not in ("running",)
                or (c.get("waitingOn") or {}).get("kind") == "document"
            ),
            deadline,
        )
        waiting = case.get("waitingOn") or {}
        if case["status"] != "waiting" or waiting.get("stepId") != "wait":
            print(f"the case is {case['status']}, not waiting for its document")
        else:
            print(
                f"waiting for {waiting.get('waitingFor')} until {waiting.get('expiresAt')}"
            )
            key = upload(pdf, args.input_bucket, claim, args.region)
            print(f"uploaded {pdf.name} to the InputBucket root as {key}")
            case = _poll(
                args.base_url,
                token,
                case_id,
                lambda c: c["status"] not in ("running", "waiting"),
                deadline,
            )
        state = call(args.base_url, token, "getCaseState", {"caseId": case_id})
        case = call(args.base_url, token, "getCase", {"caseId": case_id})
    except (ApiError, KeyError, ValueError, OSError) as error:
        print(f"failed: {error}", file=sys.stderr)
        return 1

    events = state.get("events") or []
    for event in events:
        print(f"  {event['seq']:>3} {event['type']:<20} {event.get('summary', '')}")
    resolved = next((e for e in events if e["type"] == "wait_resolved"), None)
    print(
        "matched by: "
        + str(((resolved or {}).get("output") or {}).get("method") or "(not matched)")
    )
    facts = (state.get("context") or {}).get("facts", {}).get("wait")
    print("facts the document yielded:")
    print(json.dumps(facts, indent=2, ensure_ascii=False) if facts else "  (none)")
    decided = next((e for e in events if e["type"] == "decision_evaluated"), None)
    print("inputs the decision read:")
    print(json.dumps((decided or {}).get("inputsUsed") or {}, ensure_ascii=False))
    verdict = case.get("verdict") or {}
    print(f"status {case['status']}, verdict {verdict.get('verdict')}")
    if case["status"] != "closed" or not verdict.get("verdict"):
        print(
            "the case did not close in time"
            if case["status"] in ("running", "waiting")
            else "the case did not close with a verdict",
            file=sys.stderr,
        )
        return 1
    if resolved is None:
        print("the case closed without the awaited document", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
