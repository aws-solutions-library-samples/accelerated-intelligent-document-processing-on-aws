#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Prepare a new pool account for live tests: quotas, model access, opt-ins.

A new AWS account starts with default quotas and no Bedrock model access, and the
live tests hit both. Run this once per account, with administrative credentials
for it (``--profile idp-pool-<n>`` while you hold a lease on it). It is
idempotent: each item is checked first and changed only when it is not yet in the
wanted state, and a re-run reports what is still pending. Every item ends in one
of these states:

* ``ok``        - already as wanted;
* ``requested`` - this run filed the request (a quota increase, a model agreement);
* ``pending``   - a request filed earlier is still open, or a step is waiting on AWS;
* ``manual``    - no API does it; the report says what to do in the console.

Items:

* Service Quotas increases: IAM roles (4000), CloudFront response-headers policies,
  Lambda concurrency, Elastic IPs and VPCs per Region, and BDA blueprints. Quota
  codes are found by name at run time rather than hardcoded, and a quota whose
  name matches nothing is reported ``manual``.
* Bedrock: the model-access use case (required once per account for Anthropic
  models; ``--use-case-file`` submits it), and an agreement for every model the
  shipped defaults call, derived from
  ``lib/idp_common_pkg/idp_common/config/system_defaults/`` (``--all-priced`` adds
  every Bedrock model in ``config_library/pricing.yaml``).
* BDA and Textract Insights: probed with a read call, since neither has an opt-in
  API this tool knows of; a refusal is reported ``manual`` with the console step.
* S3 Block Public Access on the account: confirmed, and set with
  ``--enable-s3-bpa``.
* Notes on Cognito's default email limit, which no quota request changes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pool_common as pc  # noqa: E402

SYSTEM_DEFAULTS = pc.REPO_ROOT / "lib/idp_common_pkg/idp_common/config/system_defaults"
PRICING = pc.REPO_ROOT / "config_library/pricing.yaml"


@dataclass(frozen=True)
class QuotaWant:
    service: str
    name_re: str
    value: float
    #: True for a global quota, which Service Quotas serves from us-east-1 only.
    global_quota: bool
    why: str


QUOTAS = (
    QuotaWant(
        "iam",
        r"^Roles per account$",
        4000,
        True,
        "every IDP stack creates dozens of roles; parallel runs exhaust the default",
    ),
    QuotaWant(
        "cloudfront",
        r"^Response headers policies per AWS account$",
        100,
        True,
        "each stack with CloudFront hosting creates one policy; the default is 20",
    ),
    QuotaWant(
        "lambda",
        r"^Concurrent executions$",
        1000,
        False,
        "new accounts can start far below the documented default",
    ),
    QuotaWant(
        "ec2",
        r"^EC2-VPC Elastic IPs$",
        20,
        False,
        "the VPC stack tests create NAT gateways",
    ),
    QuotaWant(
        "vpc",
        r"^VPCs per Region$",
        20,
        False,
        "the VPC stack tests create their own VPCs",
    ),
    QuotaWant(
        "bedrock",
        r"(?i)blueprints? per (account|region)",
        1000,
        False,
        "every document class of a Blueprint-mode stack is a BDA blueprint",
    ),
)

COGNITO_NOTE = (
    "Cognito sends invitation email through its built-in sender, limited to a few "
    "dozen messages a day per account, and a stack whose admin user cannot be "
    "emailed rolls back. Automated deploys should pass AdminEmail="
    "citest@suppress.welcome.email, which creates the admin user without an "
    "invitation (template.yaml, SuppressAdminInvite). For real email volume, "
    "configure the user pool to send through Amazon SES and request SES "
    "production access in the console (SES > Account dashboard > Request "
    "production access)."
)

_MODEL_RE = re.compile(
    r"\b(?:(?:us|eu|apac|jp|au|ca|global)\.)?((?:anthropic|amazon|cohere|meta|mistral|deepseek|qwen|openai|writer)\.[A-Za-z0-9._:-]+)"
)


def base_model_id(model: str) -> str:
    """``us.anthropic.claude-sonnet-5:1m`` -> ``anthropic.claude-sonnet-5``."""
    m = _MODEL_RE.search(model)
    if not m:
        raise ValueError(f"{model!r} is not a Bedrock model id")
    base = m.group(1).rstrip(".,:\"'")
    return re.sub(r":1m$", "", base)


def models_from_defaults(root: Path = SYSTEM_DEFAULTS) -> List[str]:
    found = set()
    for path in sorted(root.glob("*.yaml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\s*#", line) or "model" not in line.lower():
                continue
            for m in _MODEL_RE.finditer(line):
                found.add(base_model_id(m.group(0)))
    return sorted(found)


def models_from_pricing(path: Path = PRICING) -> List[str]:
    found = set()
    for m in re.finditer(
        r"^\s*- name: bedrock/(\S+)\s*$", path.read_text(encoding="utf-8"), re.M
    ):
        try:
            found.add(base_model_id(m.group(1)))
        except ValueError:
            continue
    return sorted(found)


@dataclass
class Step:
    item: str
    region: str
    status: str
    detail: str = ""


# -- quotas ---------------------------------------------------------------------


def _find_quota(sq: Any, want: QuotaWant) -> Optional[Dict[str, Any]]:
    pattern = re.compile(want.name_re)
    for op in ("list_service_quotas", "list_aws_default_service_quotas"):
        paginator = sq.get_paginator(op)
        for page in paginator.paginate(ServiceCode=want.service):
            for q in page.get("Quotas") or []:
                if pattern.search(q.get("QuotaName", "")):
                    return q
    return None


def ensure_quota(sq: Any, want: QuotaWant, region: str) -> Step:
    label = f"quota {want.service}: {want.name_re.strip('^$')}"
    q = _find_quota(sq, want)
    if q is None:
        return Step(
            label,
            region,
            "manual",
            f"no quota matches; check Service Quotas > {want.service} in the console ({want.why})",
        )
    code, current = q["QuotaCode"], float(q.get("Value") or 0)
    if current >= want.value:
        return Step(label, region, "ok", f"{q['QuotaName']} = {current:g} ({code})")
    history = sq.list_requested_service_quota_change_history_by_quota(
        ServiceCode=want.service, QuotaCode=code
    )
    for r in history.get("RequestedQuotas") or []:
        if (
            r.get("Status") in ("PENDING", "CASE_OPENED")
            and float(r.get("DesiredValue") or 0) >= want.value
        ):
            return Step(
                label,
                region,
                "pending",
                f"request {r.get('Id')} is {r['Status']} ({code})",
            )
    if not q.get("Adjustable", True):
        return Step(
            label,
            region,
            "manual",
            f"{code} is not adjustable through Service Quotas; open a support case",
        )
    sq.request_service_quota_increase(
        ServiceCode=want.service, QuotaCode=code, DesiredValue=want.value
    )
    return Step(
        label,
        region,
        "requested",
        f"{current:g} -> {want.value:g} ({code}): {want.why}",
    )


# -- Bedrock --------------------------------------------------------------------


def ensure_use_case(bedrock: Any, region: str, use_case_file: Optional[Path]) -> Step:
    try:
        if bedrock.get_use_case_for_model_access().get("formData"):
            return Step("bedrock use case", region, "ok", "submitted")
    except Exception as e:  # noqa: BLE001 - absent reads as an error
        if (
            "ResourceNotFound" not in type(e).__name__
            and "not found" not in str(e).lower()
        ):
            return Step("bedrock use case", region, "manual", f"could not read it: {e}")
    if use_case_file is None:
        return Step(
            "bedrock use case",
            region,
            "manual",
            "submit it once: Bedrock console > Model catalog > any Anthropic model > "
            "submit use case details, or rerun with --use-case-file <json>",
        )
    bedrock.put_use_case_for_model_access(formData=use_case_file.read_bytes())
    return Step("bedrock use case", region, "requested", f"submitted {use_case_file}")


def ensure_model(bedrock: Any, model_id: str, region: str) -> Step:
    label = f"model {model_id}"
    try:
        avail = bedrock.get_foundation_model_availability(modelId=model_id)
    except Exception as e:  # noqa: BLE001
        return Step(
            label,
            region,
            "manual",
            f"availability not readable ({e}); check Bedrock > Model access",
        )
    if avail.get("regionAvailability") == "NOT_AVAILABLE":
        return Step(
            label,
            region,
            "ok",
            "not offered in this Region; reached through a cross-Region profile",
        )
    agreement = (avail.get("agreementAvailability") or {}).get("status")
    authorized = avail.get("authorizationStatus") == "AUTHORIZED"
    entitled = avail.get("entitlementAvailability") == "AVAILABLE"
    if agreement == "AVAILABLE" and authorized and entitled:
        return Step(label, region, "ok", "available")
    if agreement == "PENDING":
        return Step(label, region, "pending", "agreement is being processed")
    if agreement in ("NOT_AVAILABLE", "ERROR", None):
        offers = (
            bedrock.list_foundation_model_agreement_offers(
                modelId=model_id, offerType="PUBLIC"
            ).get("offers")
            or []
        )
        if not offers:
            return Step(
                label,
                region,
                "manual",
                "no public offer; enable it in Bedrock > Model access",
            )
        bedrock.create_foundation_model_agreement(
            modelId=model_id, offerToken=offers[0]["offerToken"]
        )
        return Step(label, region, "requested", "agreement created")
    detail = f"agreement={agreement} authorization={avail.get('authorizationStatus')} entitlement={avail.get('entitlementAvailability')}"
    if not authorized:
        detail += "; submit the use case (see above)"
    return Step(label, region, "pending", detail)


# -- BDA, Textract Insights, S3 BPA -----------------------------------------------


def probe(
    client: Any, op: str, label: str, region: str, console: str, **kwargs: Any
) -> Step:
    if not hasattr(client, op):
        return Step(
            label, region, "manual", f"this boto3 has no {op}; upgrade botocore"
        )
    try:
        getattr(client, op)(**kwargs)
    except Exception as e:  # noqa: BLE001
        return Step(label, region, "manual", f"{op} refused ({e}); {console}")
    return Step(label, region, "ok", f"{op} answered")


def ensure_s3_bpa(s3control: Any, account_id: str, enable: bool) -> Step:
    wanted = {
        k: True
        for k in (
            "BlockPublicAcls",
            "IgnorePublicAcls",
            "BlockPublicPolicy",
            "RestrictPublicBuckets",
        )
    }
    try:
        current = s3control.get_public_access_block(AccountId=account_id)[
            "PublicAccessBlockConfiguration"
        ]
    except Exception as e:  # noqa: BLE001 - absent configuration reads as an error
        if "NoSuchPublicAccessBlockConfiguration" not in str(e):
            return Step(
                "s3 block public access", "global", "manual", f"not readable: {e}"
            )
        current = {}
    if all(current.get(k) for k in wanted):
        return Step("s3 block public access", "global", "ok", "all four settings on")
    if not enable:
        return Step(
            "s3 block public access",
            "global",
            "manual",
            "not fully on; rerun with --enable-s3-bpa",
        )
    s3control.put_public_access_block(
        AccountId=account_id, PublicAccessBlockConfiguration=wanted
    )
    return Step(
        "s3 block public access", "global", "requested", "set all four settings"
    )


def run(
    session: Any,
    regions: List[str],
    models: List[str],
    use_case_file: Optional[Path] = None,
    enable_s3_bpa: bool = False,
) -> Tuple[str, List[Step]]:
    account_id = session.client("sts").get_caller_identity()["Account"]
    steps: List[Step] = []

    def guarded(item: str, region: str, fn: Callable[[], Step]) -> None:
        # One refused call is one `manual` line: it must not discard every step
        # already computed, or the report a re-run relies on is never written.
        try:
            steps.append(fn())
        except Exception as e:  # noqa: BLE001 - reported per step
            steps.append(Step(item, region, "manual", f"{type(e).__name__}: {e}"))

    sq_global = session.client("service-quotas", region_name="us-east-1")
    for want in QUOTAS:
        for region in ["us-east-1"] if want.global_quota else regions:
            sq = (
                sq_global
                if want.global_quota
                else session.client("service-quotas", region_name=region)
            )
            guarded(
                f"quota {want.service}",
                region,
                lambda sq=sq, want=want, region=region: ensure_quota(sq, want, region),
            )
    for region in regions:
        bedrock = session.client("bedrock", region_name=region)
        guarded(
            "bedrock use case",
            region,
            lambda region=region: ensure_use_case(bedrock, region, use_case_file),
        )
        for model in models:
            guarded(
                f"model {model}",
                region,
                lambda model=model, region=region: ensure_model(bedrock, model, region),
            )
        # The client is built inside the guard too: an older botocore raises
        # UnknownServiceError from session.client() itself.
        guarded(
            "bda",
            region,
            lambda region=region: probe(
                session.client("bedrock-data-automation", region_name=region),
                "list_blueprints",
                "bda",
                region,
                "open Bedrock > Data Automation in the console once",
                blueprintStageFilter="ALL",
            ),
        )
        guarded(
            "textract insights",
            region,
            lambda region=region: probe(
                session.client("textract", region_name=region),
                "list_projects",
                "textract insights",
                region,
                "check that Textract Insights is offered in this Region",
            ),
        )
    guarded(
        "s3 block public access",
        "global",
        lambda: ensure_s3_bpa(
            session.client("s3control", region_name=regions[0]),
            account_id,
            enable_s3_bpa,
        ),
    )
    steps.append(Step("cognito email", "all", "manual", COGNITO_NOTE))
    return account_id, steps


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument(
        "--profile",
        help="Profile with administrative access to the account, e.g. idp-pool-1",
    )
    p.add_argument("--region", action="append", help="Repeatable; default us-east-1")
    p.add_argument(
        "--use-case-file",
        type=Path,
        help="JSON form data for the Bedrock model-access use case",
    )
    p.add_argument(
        "--all-priced",
        action="store_true",
        help="Also every Bedrock model in pricing.yaml",
    )
    p.add_argument("--enable-s3-bpa", action="store_true")
    p.add_argument(
        "--list-models", action="store_true", help="Print the model list and exit"
    )
    args = p.parse_args(argv)
    models = models_from_defaults()
    if args.all_priced:
        models = sorted(set(models) | set(models_from_pricing()))
    if args.list_models:
        print("\n".join(models))
        return 0
    import boto3

    session = boto3.Session(profile_name=args.profile or None)
    regions = args.region or ["us-east-1"]
    account_id, steps = run(
        session, regions, models, args.use_case_file, args.enable_s3_bpa
    )
    width = max(len(s.item) for s in steps)
    for s in steps:
        print(f"{s.status:<10} {s.item:<{width}}  {s.region:<12} {s.detail}")
    waiting = [s for s in steps if s.status in ("requested", "pending")]
    manual = [s for s in steps if s.status == "manual"]
    report = pc.STATE_DIR / "reports" / f"bootstrap-{account_id}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps([asdict(s) for s in steps], indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"\n{len(waiting)} waiting on AWS, {len(manual)} need a console step. Rerun to re-check. Report: {report}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
