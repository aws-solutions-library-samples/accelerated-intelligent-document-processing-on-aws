#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Delete what one run left in a pool account, selected by the run's name prefix.

Run it with the pool account's credentials (``--profile idp-pool-<n>``), or let
``lease.py release`` run it. It selects, in each ``--region``, only resources whose
name carries ``--prefix`` followed by the end of the name or a separator
(``-``, ``_``, ``.``, ``/``), so ``idp-1222-1015`` never selects
``idp-1222-101500``:

* CloudFormation root stacks (each stack's Glue crawlers are stopped first and its
  retained roles and Lambda ENIs swept after, by ``scripts/sdlc/teardown_sweeps.py``,
  the module the integration harness uses), the ``<prefix>...-iam`` pre-stacks last;
* S3 buckets, emptied of every object version and delete marker first;
* IAM roles and customer-managed policies;
* CloudWatch log groups whose name, after a leading service path such as
  ``/aws/lambda/`` (LOG_GROUP_LEADS), carries the prefix;
* customer-managed KMS keys, scheduled for deletion with the 7-day minimum window,
  selected only when every alias on the key carries the prefix, or by the
  description the IDP template gives a retained key when no alias names anything
  else;
* DynamoDB tables (the workflow tables are ``RetainExceptOnCreate``), unless
  deletion protection is on;
* CloudFront response-headers policies;
* BDA projects and blueprints, Textract Insights projects and blueprints;
* ECR repositories, with their images;
* SSM parameters under ``/idp/<prefix>``.

VPC resources (the VPC stack tests' NAT gateways, subnets and Elastic IPs) belong
to their own stacks and go with them; nothing outside a stack is swept for them.

It refuses a prefix shorter than eight characters, a bare ``idp``/``idp-``, and any
prefix that would select the pool's own baseline resources, and it never selects
those resources whatever the prefix. ``--dry-run`` lists what would be deleted and
deletes nothing. Either way a JSON report is written (``--report``, default under
``~/.idp-test-pool/reports/``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "sdlc"))

import pool_common as pc  # noqa: E402
import teardown_sweeps  # noqa: E402

MIN_PREFIX_LENGTH = 8
SEPARATORS = "-_./"
#: Names the sweep never selects, whatever the prefix: the pool baseline.
RESERVED_NAMES = frozenset(
    n.lower()
    for n in (
        pc.BASELINE_STACK_NAME,
        pc.SHARED_BOUNDARY_POLICY_NAME,
        pc.DEFAULT_CI_ROLE_NAME,
        pc.DEFAULT_LEASE_TABLE,
        "OrganizationAccountAccessRole",
    )
)
#: Leading path parts log group names carry before the stack name.
LOG_GROUP_LEADS = (
    "/aws/lambda/",
    "/aws/codebuild/",
    "/aws/vendedlogs/states/",
    "/aws/vendedlogs/",
    "/aws/apigateway/",
    "/aws/states/",
    "/",
    "",
)
#: The same text as STACK_KMS_KEY_DESCRIPTION_RE in scripts/sdlc/codebuild_deployment.py,
#: which is the Description template.yaml gives CustomerManagedEncryptionKey; keep the
#: three in step. test_test_pool.py asserts this copy matches the harness's.
KMS_DESCRIPTION_RE = re.compile(
    r"Encrypts the data of IDP stack (\S+); kept when the stack is deleted"
)
KMS_DELETABLE_STATES = ("Enabled", "Disabled")
KINDS = (
    "stack",
    "bucket",
    "role",
    "policy",
    "log_group",
    "kms_key",
    "dynamodb_table",
    "cloudfront_headers_policy",
    "bda_project",
    "bda_blueprint",
    "textract_project",
    "textract_blueprint",
    "ecr_repository",
    "ssm_parameter",
)


class PrefixRefused(ValueError):
    pass


def validate_prefix(prefix: str) -> str:
    p = (prefix or "").strip()
    if len(p) < MIN_PREFIX_LENGTH or p.lower() in ("idp", "idp-"):
        raise PrefixRefused(
            f"prefix {prefix!r} is too broad: give the run's own prefix, at least "
            f"{MIN_PREFIX_LENGTH} characters (e.g. idp-1222-101500)"
        )
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", p):
        raise PrefixRefused(
            f"prefix {prefix!r} may hold only letters, digits, '.', '_' and '-'"
        )
    hits = [r for r in RESERVED_NAMES if r.startswith(p.lower())]
    if hits:
        raise PrefixRefused(
            f"prefix {prefix!r} would select the pool's own {sorted(hits)}"
        )
    return p


def name_matches(name: str, prefix: str) -> bool:
    """``name`` is ``prefix`` or starts with it followed by a separator."""
    if not name or name.lower() in RESERVED_NAMES:
        return False
    if name == prefix:
        return True
    return name.startswith(prefix) and name[len(prefix)] in SEPARATORS


def log_group_matches(name: str, prefix: str) -> bool:
    return any(
        name.startswith(lead) and name_matches(name[len(lead) :], prefix)
        for lead in LOG_GROUP_LEADS
    )


def ssm_matches(name: str, prefix: str) -> bool:
    return name.startswith("/idp/") and name_matches(name[len("/idp/") :], prefix)


@dataclass
class Item:
    kind: str
    region: str
    name: str
    ident: str = ""


@dataclass
class SweepResult:
    prefix: str
    dry_run: bool
    regions: List[str]
    selected: List[Item] = field(default_factory=list)
    deleted: List[Item] = field(default_factory=list)
    failed: List[Dict[str, str]] = field(default_factory=list)
    unlisted: List[Dict[str, str]] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.failed and not self.unlisted

    def to_json(self) -> Dict[str, Any]:
        return {
            "prefix": self.prefix,
            "dry_run": self.dry_run,
            "regions": self.regions,
            "clean": self.clean,
            "selected": [asdict(i) for i in self.selected],
            "deleted": [asdict(i) for i in self.deleted],
            "failed": self.failed,
            "unlisted": self.unlisted,
        }


def _pages(client: Any, op: str, key: str, **kwargs: Any) -> Iterable[Dict[str, Any]]:
    if client.can_paginate(op):
        for page in client.get_paginator(op).paginate(**kwargs):
            yield from page.get(key) or []
    else:
        yield from getattr(client, op)(**kwargs).get(key) or []


# -- selection ------------------------------------------------------------------


def select(
    session: Any, prefix: str, regions: List[str], result: SweepResult
) -> List[Item]:
    """Every resource carrying ``prefix``; a listing that fails is recorded as unlisted."""
    items: List[Item] = []

    def listing(kind: str, region: str, fn: Callable[[], List[Item]]) -> None:
        try:
            items.extend(fn())
        except Exception as e:  # noqa: BLE001 - one listing failing is one finding
            result.unlisted.append({"kind": kind, "region": region, "error": str(e)})

    global_region = regions[0]
    iam = session.client("iam", region_name=global_region)
    s3 = session.client("s3", region_name=global_region)
    listing(
        "role",
        "global",
        lambda: [
            Item("role", "global", r["RoleName"], r["Arn"])
            for r in _pages(iam, "list_roles", "Roles")
            if name_matches(r["RoleName"], prefix)
        ],
    )
    listing(
        "policy",
        "global",
        lambda: [
            Item("policy", "global", p["PolicyName"], p["Arn"])
            for p in _pages(iam, "list_policies", "Policies", Scope="Local")
            if name_matches(p["PolicyName"], prefix)
        ],
    )

    def buckets() -> List[Item]:
        out = []
        for b in s3.list_buckets().get("Buckets") or []:
            if not name_matches(b["Name"], prefix):
                continue
            loc = (
                s3.get_bucket_location(Bucket=b["Name"]).get("LocationConstraint")
                or "us-east-1"
            )
            # The legacy constraint "EU" means eu-west-1.
            out.append(Item("bucket", "eu-west-1" if loc == "EU" else loc, b["Name"]))
        return out

    listing("bucket", "global", buckets)
    cloudfront = session.client("cloudfront", region_name="us-east-1")

    def headers_policies() -> List[Item]:
        out = []
        kwargs: Dict[str, Any] = {"Type": "custom"}
        while True:
            page = cloudfront.list_response_headers_policies(**kwargs).get(
                "ResponseHeadersPolicyList", {}
            )
            for p in page.get("Items") or []:
                policy = p["ResponseHeadersPolicy"]
                name = policy["ResponseHeadersPolicyConfig"]["Name"]
                if name_matches(name, prefix):
                    out.append(
                        Item("cloudfront_headers_policy", "global", name, policy["Id"])
                    )
            if not page.get("NextMarker"):
                return out
            kwargs["Marker"] = page["NextMarker"]

    listing("cloudfront_headers_policy", "global", headers_policies)

    for region in regions:
        cfn = session.client("cloudformation", region_name=region)
        listing(
            "stack",
            region,
            lambda: [
                Item("stack", region, s["StackName"], s["StackId"])
                for s in _pages(cfn, "list_stacks", "StackSummaries")
                if s.get("StackStatus") != "DELETE_COMPLETE"
                and not s.get("ParentId")
                and name_matches(s["StackName"], prefix)
            ],
        )
        logs = session.client("logs", region_name=region)
        listing(
            "log_group",
            region,
            lambda: [
                Item("log_group", region, g["logGroupName"])
                for g in _pages(logs, "describe_log_groups", "logGroups")
                if log_group_matches(g["logGroupName"], prefix)
            ],
        )
        listing(
            "kms_key",
            region,
            lambda: _select_kms(
                session.client("kms", region_name=region), region, prefix
            ),
        )
        bda = session.client("bedrock-data-automation", region_name=region)
        listing(
            "bda_project",
            region,
            lambda: [
                Item("bda_project", region, p["projectName"], p["projectArn"])
                for p in _pages(bda, "list_data_automation_projects", "projects")
                if name_matches(p.get("projectName", ""), prefix)
            ],
        )
        listing(
            "bda_blueprint",
            region,
            lambda: [
                Item("bda_blueprint", region, b["blueprintName"], b["blueprintArn"])
                for b in _pages(
                    bda, "list_blueprints", "blueprints", blueprintStageFilter="ALL"
                )
                if "aws:blueprint" not in b.get("blueprintArn", "")
                and name_matches(b.get("blueprintName", ""), prefix)
            ],
        )
        textract = session.client("textract", region_name=region)
        if hasattr(textract, "list_projects"):
            listing(
                "textract_project",
                region,
                lambda: [
                    Item("textract_project", region, p["ProjectName"], p["ProjectArn"])
                    for p in _pages(textract, "list_projects", "Projects")
                    if name_matches(p.get("ProjectName", ""), prefix)
                ],
            )
            listing(
                "textract_blueprint",
                region,
                lambda: [
                    Item(
                        "textract_blueprint",
                        region,
                        b["BlueprintName"],
                        b["BlueprintArn"],
                    )
                    for b in _pages(textract, "list_blueprints", "Blueprints")
                    if name_matches(b.get("BlueprintName", ""), prefix)
                ],
            )
        ecr = session.client("ecr", region_name=region)
        listing(
            "ecr_repository",
            region,
            lambda: [
                Item("ecr_repository", region, r["repositoryName"], r["repositoryArn"])
                for r in _pages(ecr, "describe_repositories", "repositories")
                if name_matches(r["repositoryName"], prefix)
            ],
        )
        ddb = session.client("dynamodb", region_name=region)
        listing(
            "dynamodb_table",
            region,
            lambda: [
                Item("dynamodb_table", region, t)
                for t in _pages(ddb, "list_tables", "TableNames")
                if name_matches(t, prefix)
            ],
        )
        ssm = session.client("ssm", region_name=region)
        listing(
            "ssm_parameter",
            region,
            lambda: [
                Item("ssm_parameter", region, p["Name"])
                for p in _pages(
                    ssm,
                    "describe_parameters",
                    "Parameters",
                    ParameterFilters=[
                        {
                            "Key": "Name",
                            "Option": "BeginsWith",
                            "Values": [f"/idp/{prefix}"],
                        }
                    ],
                )
                if ssm_matches(p["Name"], prefix)
            ],
        )
    return items


def _alias_matches(alias: str, prefix: str) -> bool:
    return alias.startswith("alias/") and name_matches(alias[len("alias/") :], prefix)


def _select_kms(kms: Any, region: str, prefix: str) -> List[Item]:
    """Customer keys this run owns, and no key anything else also names.

    A key is deleted by id, so an alias alone is not enough: another alias on the
    same key may belong to something else. A key qualifies when it has at least
    one alias and every alias on it carries the prefix, or when its description is
    the one the IDP template gives a retained key, naming a stack with the prefix,
    and no alias on it names anything else.
    """
    aliases: Dict[str, List[str]] = {}
    for alias in _pages(kms, "list_aliases", "Aliases"):
        if alias.get("TargetKeyId"):
            aliases.setdefault(alias["TargetKeyId"], []).append(alias["AliasName"])
    out = []
    for key in _pages(kms, "list_keys", "Keys"):
        key_id = key["KeyId"]
        names = aliases.get(key_id, [])
        if any(not _alias_matches(a, prefix) for a in names):
            continue
        meta = kms.describe_key(KeyId=key_id)["KeyMetadata"]
        m = KMS_DESCRIPTION_RE.fullmatch(meta.get("Description") or "")
        owned = bool(names) or bool(m and name_matches(m.group(1), prefix))
        if (
            owned
            and meta.get("KeyManager") == "CUSTOMER"
            and meta.get("KeyState") in KMS_DELETABLE_STATES
        ):
            label = names[0] if names else meta.get("Description", "")
            out.append(Item("kms_key", region, label, key_id))
    return out


def _delete_kms_key(kms: Any, item: Item, prefix: str) -> None:
    """Re-read the key's aliases, refuse if any now names something else, then
    delete them and schedule the key with the 7-day minimum window."""
    names = [
        a["AliasName"] for a in _pages(kms, "list_aliases", "Aliases", KeyId=item.ident)
    ]
    foreign = [a for a in names if not _alias_matches(a, prefix)]
    if foreign:
        raise RuntimeError(f"key {item.ident} now also has {foreign}; not deleted")
    for alias in names:
        kms.delete_alias(AliasName=alias)
    kms.schedule_key_deletion(KeyId=item.ident, PendingWindowInDays=7)


# -- deletion -------------------------------------------------------------------


def _empty_bucket(s3: Any, bucket: str) -> None:
    batch: List[Dict[str, str]] = []
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
        for v in (page.get("Versions") or []) + (page.get("DeleteMarkers") or []):
            batch.append({"Key": v["Key"], "VersionId": v["VersionId"]})
            if len(batch) == 1000:
                s3.delete_objects(
                    Bucket=bucket, Delete={"Objects": batch, "Quiet": True}
                )
                batch = []
    if batch:
        s3.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})


def _delete_policy(iam: Any, arn: str) -> None:
    entities: Dict[str, List[Dict[str, Any]]] = {}
    kwargs: Dict[str, Any] = {"PolicyArn": arn}
    while True:  # paginated: one page holds at most 100 attachments
        page = iam.list_entities_for_policy(**kwargs)
        for kind in ("PolicyRoles", "PolicyUsers", "PolicyGroups"):
            entities.setdefault(kind, []).extend(page.get(kind) or [])
        if not page.get("IsTruncated"):
            break
        kwargs["Marker"] = page["Marker"]
    for kind, key, detach in (
        ("PolicyRoles", "RoleName", iam.detach_role_policy),
        ("PolicyUsers", "UserName", iam.detach_user_policy),
        ("PolicyGroups", "GroupName", iam.detach_group_policy),
    ):
        for entity in entities.get(kind, []):
            detach(**{key: entity[key], "PolicyArn": arn})
    for version in iam.list_policy_versions(PolicyArn=arn).get("Versions") or []:
        if not version.get("IsDefaultVersion"):
            iam.delete_policy_version(PolicyArn=arn, VersionId=version["VersionId"])
    iam.delete_policy(PolicyArn=arn)


def _delete_stack(
    session: Any, item: Item, log: Callable[[str], None], wait_seconds: int
) -> None:
    cfn = session.client("cloudformation", region_name=item.region)
    record = teardown_sweeps.record_stack(cfn, item.name)
    if record.absent:
        return
    teardown_sweeps.stop_crawlers(
        session.client("glue", region_name=item.region),
        record.crawlers,
        item.name,
        log=log,
    )
    cfn.delete_stack(StackName=item.ident or item.name)
    outcome = teardown_sweeps.wait_for_stack_delete(
        cfn, item.ident or item.name, wait_seconds=wait_seconds
    )
    findings = teardown_sweeps.sweep_after_delete(
        record,
        cfn,
        session.client("iam"),
        session.client("ec2", region_name=item.region),
        log=log,
    )
    if outcome.status != "DELETE_COMPLETE":
        raise RuntimeError(
            f"stack ended {outcome.status}: {getattr(outcome, 'reason', '')}"
        )
    if findings:
        raise RuntimeError("; ".join(findings))


def delete(
    session: Any,
    item: Item,
    log: Callable[[str], None],
    wait_seconds: int,
    prefix: str,
) -> None:
    region = item.region if item.region != "global" else None
    if item.kind == "stack":
        _delete_stack(session, item, log, wait_seconds)
    elif item.kind == "bucket":
        s3 = session.client("s3", region_name=region)
        _empty_bucket(s3, item.name)
        s3.delete_bucket(Bucket=item.name)
    elif item.kind == "role":
        teardown_sweeps.delete_role(session.client("iam"), item.name)
    elif item.kind == "policy":
        _delete_policy(session.client("iam"), item.ident)
    elif item.kind == "log_group":
        session.client("logs", region_name=region).delete_log_group(
            logGroupName=item.name
        )
    elif item.kind == "kms_key":
        _delete_kms_key(session.client("kms", region_name=region), item, prefix)
    elif item.kind == "dynamodb_table":
        ddb = session.client("dynamodb", region_name=region)
        table = ddb.describe_table(TableName=item.name)["Table"]
        if table.get("DeletionProtectionEnabled"):
            # Turning a protection off is the operator's decision, not a sweep's.
            raise RuntimeError("deletion protection is on; left for you to decide")
        ddb.delete_table(TableName=item.name)
    elif item.kind == "cloudfront_headers_policy":
        cloudfront = session.client("cloudfront", region_name="us-east-1")
        etag = cloudfront.get_response_headers_policy(Id=item.ident)["ETag"]
        cloudfront.delete_response_headers_policy(Id=item.ident, IfMatch=etag)
    elif item.kind == "bda_project":
        session.client(
            "bedrock-data-automation", region_name=region
        ).delete_data_automation_project(projectArn=item.ident)
    elif item.kind == "bda_blueprint":
        session.client("bedrock-data-automation", region_name=region).delete_blueprint(
            blueprintArn=item.ident
        )
    elif item.kind == "textract_project":
        session.client("textract", region_name=region).delete_project(
            ProjectArn=item.ident
        )
    elif item.kind == "textract_blueprint":
        session.client("textract", region_name=region).delete_blueprint(
            BlueprintArn=item.ident
        )
    elif item.kind == "ecr_repository":
        session.client("ecr", region_name=region).delete_repository(
            repositoryName=item.name, force=True
        )
    elif item.kind == "ssm_parameter":
        session.client("ssm", region_name=region).delete_parameter(Name=item.name)
    else:  # pragma: no cover - KINDS is closed
        raise ValueError(f"unknown kind {item.kind}")


def _order(items: List[Item]) -> List[Item]:
    """Stacks first (``-iam`` pre-stacks last among them), then the rest by KINDS."""

    def key(i: Item) -> tuple:
        return (
            KINDS.index(i.kind),
            i.kind == "stack" and i.name.endswith("-iam"),
            i.name,
        )

    return sorted(items, key=key)


def run_sweep(
    session: Any,
    prefix: str,
    regions: List[str],
    dry_run: bool = True,
    report_path: Optional[Path] = None,
    log: Callable[[str], None] = print,
    stack_wait_seconds: int = teardown_sweeps.DEFAULT_STACK_DELETE_WAIT_SECONDS,
) -> SweepResult:
    prefix = validate_prefix(prefix)
    if not regions:
        raise ValueError("give at least one region")
    result = SweepResult(prefix=prefix, dry_run=dry_run, regions=list(regions))
    result.selected = _order(select(session, prefix, list(regions), result))
    for item in result.selected:
        label = f"{item.kind} {item.name} ({item.region})"
        if dry_run:
            log(f"would delete {label}")
            continue
        try:
            delete(session, item, log, stack_wait_seconds, prefix)
            result.deleted.append(item)
            log(f"deleted {label}")
        except Exception as e:  # noqa: BLE001 - reported per item
            result.failed.append({**asdict(item), "error": str(e)})
            log(f"NOT deleted {label}: {e}")
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(result.to_json(), indent=2) + "\n", encoding="utf-8"
        )
    return result


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument(
        "--prefix",
        required=True,
        help="The run's resource-name prefix, e.g. idp-1222-101500",
    )
    p.add_argument("--region", action="append", required=True, help="Repeatable")
    p.add_argument("--profile", help="Pool account profile, e.g. idp-pool-1")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--report", type=Path)
    args = p.parse_args(argv)
    try:
        validate_prefix(args.prefix)
    except PrefixRefused as e:
        print(str(e), file=sys.stderr)
        return 2
    import boto3

    session = boto3.Session(profile_name=args.profile or None)
    report = (
        args.report
        or pc.STATE_DIR / "reports" / f"sweep-{args.prefix}-{int(time.time())}.json"
    )
    result = run_sweep(session, args.prefix, args.region, args.dry_run, report)
    print(
        f"{'Would delete' if args.dry_run else 'Deleted'} "
        f"{len(result.selected if args.dry_run else result.deleted)}; failed {len(result.failed)}; "
        f"listings that failed {len(result.unlisted)}. Report: {report}"
    )
    return 0 if result.clean else 1


if __name__ == "__main__":
    sys.exit(main())
