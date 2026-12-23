#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live end-to-end check of a run_profile step against a deployed stack.

It uploads a local PDF to the stack's InputBucket under a staging prefix, stores and
approves a three-step workflow, starts a case on it, and polls ``getCase`` until the
case closes:

1. ``read``, a ``run_profile`` step, submits the staged PDF under ``--profile`` and
   waits for the host to process it, exporting the document's facts as ``bill``;
2. ``check``, a decision on a small DMN model embedded in the workflow, which requires
   the fact named by ``--fact``: the case ends in ``info_not_found`` when the document
   did not yield it;
3. ``accept``, the verdict.

It prints each event's summary, the facts the document yielded and the inputs the
decision read, and exits 0 only when the case closed with a verdict (with
``--expect-verdict``, only with that one). Anything else, including a case still
waiting at ``--timeout``, exits non-zero.

It calls the host REST API (``POST {base-url}/op/{operation}``) as a signed-in person,
with a Cognito ID token of a user in the Admin group (approval is Admin-only), read
from ``--token-file`` or stdin and never printed. The upload uses the AWS credentials of
the environment (boto3's default chain), which need ``s3:PutObject`` on the bucket.
Run it only against a stack you own: it creates a workflow revision, a state machine, a
case and two processed documents there.

**The staged upload is processed too.** Every object created in the InputBucket is a
document to the host, so the staged copy is processed once under the stack's active
profile (or a prefix mapping), and the step's copy under ``workflows/`` is processed
again under ``--profile``. Pass ``--stage-bucket <OutputBucket>`` to stage in the
OutputBucket instead, which the host does not process; a run_profile step reads sources
from either bucket.

With the bundled sample, which is a lending packet, a field of its first section works:

    python3 nested/workflows/scripts/e2e_document.py \\
        --base-url https://<api-id>.execute-api.<region>.amazonaws.com/prod \\
        --token-file ~/.idp-id-token --input-bucket <InputBucket> \\
        --profile <profile> --fact <field of the first section's class> \\
        samples/lending_package.pdf

For the pet-claim scenario, pass the invoice PDF and a profile whose classes extract
it, for example ``--fact total_amount``. Nothing here runs in CI.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

#: A decision that needs one input, ``Fact``, and is true when it is present. A missing
#: or null fact is a missing input, so the decision step ends the case in
#: ``info_not_found`` rather than deciding on nothing.
FACT_MODEL = """<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/"
             id="fact_check" name="fact-check" namespace="urn:idp:workflows:e2e:fact-check">
  <inputData id="fact" name="Fact"><variable id="fact_v" name="Fact"/></inputData>
  <decision id="present" name="Fact present">
    <variable id="present_v" name="Fact present" typeRef="boolean"/>
    <informationRequirement id="r1"><requiredInput href="#fact"/></informationRequirement>
    <literalExpression id="e1"><text>Fact != null</text></literalExpression>
  </decision>
</definitions>
"""


def _name(fact: str) -> str:
    """A JSONata field reference to ``fact``, backtick-quoted."""
    if "`" in fact:
        raise ValueError("a fact name cannot contain a backtick")
    return f"`{fact}`"


def definition(
    workflow_id: str, profile: str, fact: str, timeout_seconds: int = 900
) -> dict:
    return {
        "schema": "idp-workflow/1",
        "id": workflow_id,
        "name": "Live check: a document's facts reach a decision",
        "description": "Created by nested/workflows/scripts/e2e_document.py",
        "models": {"fact-check": FACT_MODEL},
        "steps": [
            {
                "id": "read",
                "type": "run_profile",
                "title": "Read the document",
                "profile": profile,
                "document": "{% $input.document %}",
                "timeoutSeconds": max(60, int(timeout_seconds)),
                "export": {
                    "as": "{% $merge([$context, {'bill': $output.facts, "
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
                "inputs": "{% {'Fact': $context.bill." + _name(fact) + "} %}",
            },
            {
                "id": "accept",
                "type": "verdict",
                "verdict": "accept",
                "label": "The document carried the fact",
                "reasons": "{% [{'text': 'the document yielded the required fact'}] %}",
            },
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


def upload(path: Path, bucket: str, prefix: str, region: str | None) -> str:
    import boto3

    key = f"{prefix.strip('/')}/{uuid.uuid4().hex}/{path.name}"
    boto3.client("s3", region_name=region).upload_file(
        str(path), bucket, key, ExtraArgs={"ContentType": "application/pdf"}
    )
    return f"s3://{bucket}/{key}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("pdf", help="Path of the local PDF to process")
    parser.add_argument("--base-url", required=True, help="The host REST API base URL")
    parser.add_argument(
        "--token-file", help="File holding a Cognito ID token (else stdin)"
    )
    parser.add_argument("--input-bucket", required=True, help="The stack's InputBucket")
    parser.add_argument(
        "--stage-bucket",
        help="Where to stage the PDF (default: the InputBucket; see the module help)",
    )
    parser.add_argument("--stage-prefix", default="e2e-staging")
    parser.add_argument(
        "--profile", required=True, help="A configuration profile of the stack"
    )
    parser.add_argument(
        "--fact", required=True, help="The extracted field the decision requires"
    )
    parser.add_argument("--workflow-id", default="e2e-document")
    parser.add_argument("--claim-number", default="")
    parser.add_argument("--expect-verdict", default="")
    parser.add_argument("--region", default=None)
    parser.add_argument(
        "--timeout", type=int, default=900, help="Seconds to wait (default 15 min)"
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

    try:
        source = upload(
            pdf, args.stage_bucket or args.input_bucket, args.stage_prefix, args.region
        )
        print(f"staged {pdf.name} at {source}")
        draft = call(
            args.base_url,
            token,
            "putWorkflowDraft",
            {
                "definition": definition(
                    args.workflow_id, args.profile, args.fact, args.timeout
                )
            },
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
        claim = args.claim_number or f"E2E-{int(time.time())}"
        case = call(
            args.base_url,
            token,
            "startCase",
            {
                "workflowId": args.workflow_id,
                "revision": revision,
                "inputs": {"document": source},
                "identifiers": {"claim_number": claim},
            },
        )
        case_id = case["caseId"]
        print(f"started case {case_id}: {case['status']}")
        deadline = time.monotonic() + args.timeout
        while case["status"] in ("running", "waiting") and time.monotonic() < deadline:
            time.sleep(15)
            case = call(args.base_url, token, "getCase", {"caseId": case_id})
        state = call(args.base_url, token, "getCaseState", {"caseId": case_id})
        case = call(args.base_url, token, "getCase", {"caseId": case_id})
    except (ApiError, KeyError, ValueError, OSError) as error:
        print(f"failed: {error}", file=sys.stderr)
        return 1

    events = state.get("events") or []
    for event in events:
        print(f"  {event['seq']:>3} {event['type']:<20} {event.get('summary', '')}")
    facts = (state.get("context") or {}).get("facts", {}).get("read")
    print("facts the document yielded:")
    print(json.dumps(facts, indent=2, ensure_ascii=False) if facts else "  (none)")
    decided = next(
        (e for e in events if e["type"] == "decision_evaluated"),
        None,
    )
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
    if args.expect_verdict and verdict.get("verdict") != args.expect_verdict:
        print(f"expected verdict {args.expect_verdict}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
