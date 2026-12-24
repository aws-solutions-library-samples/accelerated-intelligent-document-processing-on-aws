#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Lease an account of your personal test-account pool, and give it back.

The lease table (``lease_table.yml``) lives in your main dev account. Run this
with credentials for that account (your base profile). A lease is one conditional
``PutItem``: it succeeds only if the account has no lease or its lease has expired,
so two callers can never hold one account. ``ttl`` lets DynamoDB remove an expired
lease eventually; an expired lease is free from the moment it expires, whether or
not DynamoDB has removed it yet.

``acquire`` also writes a named AWS profile, ``idp-pool-<n>``, into your AWS config
file. It holds no keys: it assumes the account's CI role (``baseline.yml``) from
your base profile (``source_profile``) or from the instance's or container's own
credentials (``credential_source``), so the SDK and CLI refresh the session for as
long as the base credentials last. Point any driver at it with::

    IDP_TEST_ACCOUNT_PROFILE=idp-pool-1 python3 scripts/sdlc/run_stacktest.py ...

``release`` sweeps the run's resources (``sweep.py``) through that profile, then
removes the profile and the lease. A sweep that leaves anything behind keeps the
lease held, so a dirty account is not handed to the next caller; ``--force``
releases anyway.

Commands: ``register``, ``deregister``, ``acquire``, ``renew``, ``release``, ``list``.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import re
import socket
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_common as pc  # noqa: E402

ACCOUNT_PK = "ACCOUNT#{}"
LEASE_PK = "LEASE#{}"
DEFAULT_TTL_SECONDS = 6 * 3600
MAX_TTL_SECONDS = 7 * 24 * 3600
PROFILE_BEGIN = "# BEGIN idp-test-pool {name}"
PROFILE_END = "# END idp-test-pool {name}"


@dataclass
class Lease:
    account_id: str
    number: int
    lease_id: str
    holder: str
    purpose: str
    leased_at: int
    expires_at: int
    ci_role_arn: str
    prefix: str = ""
    regions: List[str] = field(default_factory=list)
    dirty: bool = False

    @property
    def profile(self) -> str:
        return pc.profile_name(self.number)


def _is_conditional_failure(exc: BaseException) -> bool:
    response = getattr(exc, "response", None) or {}
    return response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def default_holder() -> str:
    return f"{getpass.getuser()}@{socket.gethostname()}"


class LeaseStore:
    """The lease table, through a low-level boto3 ``dynamodb`` client."""

    def __init__(self, ddb: Any, table: str, clock: Callable[[], float] = time.time):
        self.ddb = ddb
        self.table = table
        self.clock = clock

    # -- accounts -----------------------------------------------------------
    def register(self, account: Dict[str, Any]) -> None:
        pc.validate_role_arn(account["ci_role_arn"])
        if not re.fullmatch(r"\d{12}", str(account["account_id"])):
            raise ValueError(f"{account['account_id']!r} is not a 12-digit account id")
        item = {
            "pk": {"S": ACCOUNT_PK.format(account["account_id"])},
            "account_id": {"S": account["account_id"]},
            "number": {"N": str(int(account["number"]))},
            "ci_role_arn": {"S": account["ci_role_arn"]},
            "email": {"S": account.get("email") or ""},
            "title": {"S": account.get("title") or ""},
            "region": {"S": account.get("baseline_region") or "us-east-1"},
        }
        self.ddb.put_item(TableName=self.table, Item=item)

    def deregister(self, account_id: str) -> None:
        self.ddb.delete_item(
            TableName=self.table, Key={"pk": {"S": ACCOUNT_PK.format(account_id)}}
        )

    def _scan(self, prefix: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            "TableName": self.table,
            "FilterExpression": "begins_with(pk, :p)",
            "ExpressionAttributeValues": {":p": {"S": prefix}},
        }
        while True:
            page = self.ddb.scan(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def accounts(self) -> List[Dict[str, Any]]:
        out = [
            {
                "account_id": i["account_id"]["S"],
                "number": int(i["number"]["N"]),
                "ci_role_arn": i["ci_role_arn"]["S"],
                "email": i.get("email", {}).get("S", ""),
                "title": i.get("title", {}).get("S", ""),
                "region": i.get("region", {}).get("S", "us-east-1"),
            }
            for i in self._scan("ACCOUNT#")
        ]
        return sorted(out, key=lambda a: a["number"])

    # -- leases -------------------------------------------------------------
    @staticmethod
    def _lease_from_item(i: Dict[str, Any]) -> Lease:
        return Lease(
            account_id=i["account_id"]["S"],
            number=int(i["number"]["N"]),
            lease_id=i["lease_id"]["S"],
            holder=i["holder"]["S"],
            purpose=i["purpose"]["S"],
            leased_at=int(i["leased_at"]["N"]),
            expires_at=int(i["expires_at"]["N"]),
            ci_role_arn=i["ci_role_arn"]["S"],
            prefix=i.get("prefix", {}).get("S", ""),
            regions=[r for r in i.get("regions", {}).get("S", "").split(",") if r],
            dirty=bool(i.get("dirty", {}).get("BOOL", False)),
        )

    def leases(self, include_expired: bool = False) -> List[Lease]:
        now = int(self.clock())
        out = [self._lease_from_item(i) for i in self._scan("LEASE#")]
        # Held while expires_at >= now: the complement of acquire's `expires_at < :now`.
        return [
            lease
            for lease in out
            if include_expired or lease.dirty or lease.expires_at >= now
        ]

    def get_lease(self, account_id: str) -> Optional[Lease]:
        item = self.ddb.get_item(
            TableName=self.table,
            Key={"pk": {"S": LEASE_PK.format(account_id)}},
            ConsistentRead=True,
        ).get("Item")
        return self._lease_from_item(item) if item else None

    def acquire(
        self,
        holder: str,
        purpose: str,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        account_id: Optional[str] = None,
        prefix: str = "",
        regions: Optional[List[str]] = None,
    ) -> Optional[Lease]:
        """Lease the first free account (or ``account_id``). None if none is free."""
        if not holder or not purpose:
            raise ValueError("a lease needs a holder and a purpose")
        if not 60 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be 60..{MAX_TTL_SECONDS}")
        candidates = self.accounts()
        if account_id:
            candidates = [a for a in candidates if a["account_id"] == account_id]
            if not candidates:
                raise ValueError(f"account {account_id} is not registered in the pool")
        for acct in candidates:
            now = int(self.clock())
            lease = Lease(
                account_id=acct["account_id"],
                number=acct["number"],
                lease_id=uuid.uuid4().hex,
                holder=holder,
                purpose=purpose,
                leased_at=now,
                expires_at=now + ttl_seconds,
                ci_role_arn=acct["ci_role_arn"],
                prefix=prefix,
                regions=list(regions or [acct["region"]]),
            )
            try:
                self.ddb.put_item(
                    TableName=self.table,
                    Item=self._lease_item(lease),
                    # Free: no lease, or an expired one that no sweep marked dirty.
                    ConditionExpression=(
                        "attribute_not_exists(pk) OR "
                        "(expires_at < :now AND attribute_not_exists(dirty))"
                    ),
                    ExpressionAttributeValues={":now": {"N": str(now)}},
                )
            except Exception as e:  # noqa: BLE001 - only a lost race is expected
                if _is_conditional_failure(e):
                    continue
                raise
            return lease
        return None

    def _lease_item(self, lease: Lease) -> Dict[str, Any]:
        return {
            "pk": {"S": LEASE_PK.format(lease.account_id)},
            "account_id": {"S": lease.account_id},
            "number": {"N": str(lease.number)},
            "lease_id": {"S": lease.lease_id},
            "holder": {"S": lease.holder},
            "purpose": {"S": lease.purpose},
            "leased_at": {"N": str(lease.leased_at)},
            "expires_at": {"N": str(lease.expires_at)},
            "ttl": {"N": str(lease.expires_at)},
            "ci_role_arn": {"S": lease.ci_role_arn},
            "prefix": {"S": lease.prefix},
            "regions": {"S": ",".join(lease.regions)},
        }

    def renew(
        self,
        account_id: str,
        lease_id: str,
        ttl_seconds: int,
        prefix: Optional[str] = None,
    ) -> bool:
        """Extend a lease you still hold. False if it is not yours or has expired."""
        if not 60 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be 60..{MAX_TTL_SECONDS}")
        now = int(self.clock())
        expires = now + ttl_seconds
        names = {"#e": "expires_at", "#t": "ttl"}
        values: Dict[str, Any] = {
            ":id": {"S": lease_id},
            ":now": {"N": str(now)},
            ":e": {"N": str(expires)},
        }
        update = "SET #e = :e, #t = :e"
        if prefix is not None:
            update += ", #p = :p"
            names["#p"] = "prefix"
            values[":p"] = {"S": prefix}
        try:
            self.ddb.update_item(
                TableName=self.table,
                Key={"pk": {"S": LEASE_PK.format(account_id)}},
                UpdateExpression=update,
                ConditionExpression="lease_id = :id AND expires_at >= :now",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except Exception as e:  # noqa: BLE001
            if _is_conditional_failure(e):
                return False
            raise
        return True

    def mark_dirty(self, account_id: str, lease_id: str) -> bool:
        """Hold the account past its TTL: a sweep left resources in it.

        Removes ``ttl`` so DynamoDB never deletes the item, and sets ``dirty``,
        which :meth:`acquire` refuses whatever ``expires_at`` says. Only a release
        by the same lease id (``release --force``, or a clean sweep) frees it.
        """
        try:
            self.ddb.update_item(
                TableName=self.table,
                Key={"pk": {"S": LEASE_PK.format(account_id)}},
                UpdateExpression="SET #d = :t REMOVE #ttl",
                ConditionExpression="lease_id = :id",
                ExpressionAttributeNames={"#d": "dirty", "#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":id": {"S": lease_id},
                    ":t": {"BOOL": True},
                },
            )
        except Exception as e:  # noqa: BLE001
            if _is_conditional_failure(e):
                return False
            raise
        return True

    def release(self, account_id: str, lease_id: str) -> bool:
        """Delete the lease if ``lease_id`` still holds it. False otherwise."""
        try:
            self.ddb.delete_item(
                TableName=self.table,
                Key={"pk": {"S": LEASE_PK.format(account_id)}},
                ConditionExpression="lease_id = :id",
                ExpressionAttributeValues={":id": {"S": lease_id}},
            )
        except Exception as e:  # noqa: BLE001
            if _is_conditional_failure(e):
                return False
            raise
        return True


# -- the AWS profile a lease writes ----------------------------------------------


def aws_config_path(environ: Optional[Dict[str, str]] = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(
        env.get("AWS_CONFIG_FILE") or Path.home() / ".aws" / "config"
    ).expanduser()


def profile_block(
    lease: Lease,
    region: str,
    source_profile: Optional[str] = None,
    credential_source: Optional[str] = None,
) -> str:
    if bool(source_profile) == bool(credential_source):
        raise ValueError("give exactly one of source_profile and credential_source")
    name = lease.profile
    session = f"idp-pool-{lease.lease_id[:12]}"
    lines = [
        PROFILE_BEGIN.format(name=name)
        + f" lease={lease.lease_id} expires={lease.expires_at}",
        f"[profile {name}]",
        f"role_arn = {lease.ci_role_arn}",
        f"source_profile = {source_profile}"
        if source_profile
        else f"credential_source = {credential_source}",
        f"role_session_name = {session}",
        f"region = {region}",
        PROFILE_END.format(name=name),
    ]
    return "\n".join(lines) + "\n"


def remove_profile(text: str, name: str) -> str:
    """Remove the managed block for profile ``name``; leave everything else.

    Refuses, changing nothing, when a block has a begin marker and no end marker:
    reading to the end of the file as "the block" would delete every profile after
    it, which is the user's configuration, not ours.
    """
    begin = PROFILE_BEGIN.format(name=name)
    end = PROFILE_END.format(name=name)
    out: List[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if not inside and (stripped == begin or stripped.startswith(begin + " ")):
            inside = True
            continue
        if inside:
            if stripped == end:
                inside = False
            continue
        out.append(line)
    if inside:
        raise ValueError(
            f"the {begin!r} block in your AWS config has no {end!r} line; fix the "
            "file by hand (remove that block), then re-run. Nothing was changed."
        )
    return "".join(out)


def write_profile(text: str, block: str, name: str) -> str:
    """``text`` with the managed block for ``name`` replaced by ``block``.

    Refuses when ``[profile <name>]`` exists outside a managed block: that profile
    is yours, and a lease must not overwrite it.
    """
    rest = remove_profile(text, name)
    # botocore strips whitespace inside the brackets, so `[ profile  name ]` is
    # the same profile and must be recognised as the user's.
    header = re.compile(rf"^\s*\[\s*profile\s+{re.escape(name)}\s*\]\s*$")
    if any(header.match(line) for line in rest.splitlines()):
        raise ValueError(
            f"[profile {name}] already exists in your AWS config and was not written "
            "by this tool; rename it, since lease.py manages that name"
        )
    if rest and not rest.endswith("\n"):
        rest += "\n"
    return rest + block


def _update_config(path: Path, transform: Callable[[str], str]) -> None:
    """Read, transform and atomically replace the AWS config file, under a lock.

    The lock (an flock on a sibling file) serialises this tool's own concurrent
    acquire and release, whose read-to-replace windows would otherwise overlap and
    drop one of the two profile blocks. It cannot hold off a program that does not
    take it, such as `aws configure`. The file keeps its mode; a new one is 0600.
    """
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".idp-test-pool.lock")
    with open(lock_path, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            exists = path.exists()
            text = path.read_text(encoding="utf-8") if exists else ""
            new = transform(text)
            mode = (path.stat().st_mode & 0o777) if exists else 0o600
            tmp = path.with_name(path.name + ".idp-test-pool.tmp")
            tmp.write_text(new, encoding="utf-8")
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


# -- the driver-facing API --------------------------------------------------------


def acquire_profile(
    store: LeaseStore,
    holder: str,
    purpose: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    account_id: Optional[str] = None,
    prefix: str = "",
    regions: Optional[List[str]] = None,
    source_profile: Optional[str] = None,
    credential_source: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Optional[Lease]:
    """Lease an account and write its ``idp-pool-<n>`` profile. None if none is free."""
    lease = store.acquire(holder, purpose, ttl_seconds, account_id, prefix, regions)
    if lease is None:
        return None
    block = profile_block(lease, lease.regions[0], source_profile, credential_source)
    try:
        _update_config(
            config_path or aws_config_path(),
            lambda t: write_profile(t, block, lease.profile),
        )
    except Exception:
        store.release(lease.account_id, lease.lease_id)
        raise
    return lease


def release_profile(
    store: LeaseStore,
    lease: Lease,
    sweep_fn: Optional[Callable[[Lease], bool]] = None,
    force: bool = False,
    config_path: Optional[Path] = None,
) -> bool:
    """Sweep (if ``sweep_fn``), then end the lease, then remove the profile.

    ``sweep_fn`` returns True when the account is clean. A dirty sweep marks the
    lease dirty, so it outlives its TTL and no ``acquire`` takes the account, and
    keeps the profile, unless ``force``. The profile is removed only once the
    conditional delete has succeeded: profile names are per account, so a holder
    whose lease lapsed and was taken must not remove the new holder's profile.
    Returns True when released.
    """
    if sweep_fn is not None and not sweep_fn(lease) and not force:
        store.mark_dirty(lease.account_id, lease.lease_id)
        return False
    if not store.release(lease.account_id, lease.lease_id):
        return False
    _update_config(
        config_path or aws_config_path(), lambda t: remove_profile(t, lease.profile)
    )
    return True


@contextlib.contextmanager
def leased_account(store: LeaseStore, **kwargs: Any) -> Iterator[Lease]:
    """``with leased_account(store, holder=..., purpose=..., source_profile=...) as lease:``

    Sets nothing in the environment; pass ``IDP_TEST_ACCOUNT_PROFILE=lease.profile``
    to the driver you start. Releases without a sweep on exit; call
    :func:`release_profile` yourself to sweep.
    """
    lease = acquire_profile(store, **kwargs)
    if lease is None:
        raise RuntimeError("no pool account is free")
    try:
        yield lease
    finally:
        release_profile(store, lease, config_path=kwargs.get("config_path"))


# -- CLI --------------------------------------------------------------------------


def _store(args: argparse.Namespace) -> LeaseStore:
    import boto3

    session = boto3.Session(
        profile_name=args.table_profile or None, region_name=args.table_region
    )
    return LeaseStore(session.client("dynamodb"), args.table)


def _sweep_via_profile(
    prefix: str, report_dir: Path, regions: Optional[List[str]] = None
) -> Callable[[Lease], bool]:
    def run(lease: Lease) -> bool:
        import boto3
        import sweep

        session = boto3.Session(profile_name=lease.profile)
        report = report_dir / f"sweep-{lease.account_id}-{lease.lease_id[:12]}.json"
        result = sweep.run_sweep(
            session,
            prefix,
            regions or lease.regions or ["us-east-1"],
            dry_run=False,
            report_path=report,
        )
        print(f"Sweep report: {report}")
        return result.clean

    return run


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--table", default=pc.DEFAULT_LEASE_TABLE)
    p.add_argument("--table-region", default="us-east-1")
    p.add_argument(
        "--table-profile",
        help="Profile for the lease table's account (default: SDK chain)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("register", help="Add accounts to the pool")
    r.add_argument("--manifest", type=Path, help="create_accounts.py manifest")
    r.add_argument("--account-id")
    r.add_argument("--number", type=int)
    r.add_argument("--ci-role-arn")
    r.add_argument("--region", default="us-east-1")

    d = sub.add_parser("deregister", help="Remove an account from the pool")
    d.add_argument("--account-id", required=True)

    a = sub.add_parser("acquire", help="Lease an account and write its profile")
    a.add_argument("--holder", default=default_holder())
    a.add_argument("--purpose", required=True)
    a.add_argument("--ttl-hours", type=float, default=DEFAULT_TTL_SECONDS / 3600)
    a.add_argument("--account-id")
    a.add_argument(
        "--prefix",
        default="",
        help="Resource-name prefix the run will use (release sweeps it)",
    )
    a.add_argument(
        "--region", action="append", help="Region(s) the run uses; repeatable"
    )
    src = a.add_mutually_exclusive_group()
    src.add_argument(
        "--source-profile", help="Base profile (default: $AWS_PROFILE, else default)"
    )
    src.add_argument(
        "--credential-source", choices=["Ec2InstanceMetadata", "EcsContainer"]
    )

    n = sub.add_parser("renew", help="Extend your lease")
    n.add_argument("--account-id", required=True)
    n.add_argument("--lease-id", required=True)
    n.add_argument("--ttl-hours", type=float, default=DEFAULT_TTL_SECONDS / 3600)
    n.add_argument("--prefix")

    x = sub.add_parser("release", help="Sweep, remove the profile and end the lease")
    x.add_argument("--account-id", required=True)
    x.add_argument("--lease-id", required=True)
    x.add_argument("--prefix", help="Override the prefix recorded at acquire")
    x.add_argument(
        "--region",
        action="append",
        help="Regions to sweep (default: those recorded at acquire); repeatable",
    )
    x.add_argument("--no-sweep", action="store_true")
    x.add_argument(
        "--force", action="store_true", help="Release even if the sweep left resources"
    )

    sub.add_parser("list", help="Show the pool and its leases")
    args = p.parse_args(argv)
    store = _store(args)

    if args.cmd == "register":
        entries: List[Dict[str, Any]] = []
        if args.manifest:
            entries = [
                e for e in pc.load_manifest(args.manifest) if e.get("account_id")
            ]
        elif args.account_id and args.number:
            entries = [
                {
                    "account_id": args.account_id,
                    "number": args.number,
                    "ci_role_arn": args.ci_role_arn or pc.ci_role_arn(args.account_id),
                    "baseline_region": args.region,
                }
            ]
        else:
            p.error("register needs --manifest, or --account-id with --number")
        for e in entries:
            store.register(e)
            print(f"registered {e['account_id']} as {pc.profile_name(e['number'])}")
        return 0
    if args.cmd == "deregister":
        store.deregister(args.account_id)
        return 0
    if args.cmd == "acquire":
        source = (
            None
            if args.credential_source
            else (args.source_profile or os.environ.get("AWS_PROFILE") or "default")
        )
        lease = acquire_profile(
            store,
            args.holder,
            args.purpose,
            int(args.ttl_hours * 3600),
            args.account_id,
            args.prefix,
            args.region,
            source,
            args.credential_source,
        )
        if lease is None:
            print(
                "No pool account is free; `lease.py list` shows who holds them.",
                file=sys.stderr,
            )
            return 3
        print(json.dumps({**asdict(lease), "profile": lease.profile}, indent=2))
        print(f"\nexport IDP_TEST_ACCOUNT_PROFILE={lease.profile}", file=sys.stderr)
        return 0
    if args.cmd == "renew":
        ok = store.renew(
            args.account_id, args.lease_id, int(args.ttl_hours * 3600), args.prefix
        )
        print("renewed" if ok else "not renewed: the lease is not yours or has expired")
        return 0 if ok else 1
    if args.cmd == "release":
        lease = store.get_lease(args.account_id)
        if lease is None or lease.lease_id != args.lease_id:
            print(
                "not released: that lease id does not hold the account", file=sys.stderr
            )
            return 1
        sweep_fn = None
        prefix = args.prefix if args.prefix is not None else lease.prefix
        if not args.no_sweep:
            if not prefix:
                print(
                    "No prefix recorded for this lease: give --prefix, or --no-sweep.",
                    file=sys.stderr,
                )
                return 1
            sweep_fn = _sweep_via_profile(prefix, pc.STATE_DIR / "reports", args.region)
        if not release_profile(store, lease, sweep_fn, args.force):
            now_held = store.get_lease(lease.account_id)
            if now_held is None or now_held.lease_id != lease.lease_id:
                print(
                    "Not released: the lease is no longer yours (it expired and "
                    "another holder took the account). Your profile was left in "
                    "place; nothing in the account was changed by this release.",
                    file=sys.stderr,
                )
                return 1
            print(
                "Lease kept and marked dirty: the sweep left resources (see the "
                "report), so no acquire will take this account. Clean up, then "
                "release again; --force releases it anyway.",
                file=sys.stderr,
            )
            return 1
        print(f"released {lease.account_id}; profile {lease.profile} removed")
        return 0
    held = {lease.account_id: lease for lease in store.leases()}
    for acct in store.accounts():
        lease = held.get(acct["account_id"])
        until = (
            time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(lease.expires_at))
            if lease
            else ""
        )
        if lease is None:
            state = "free"
        elif lease.dirty:
            state = f"DIRTY after {lease.holder}'s {lease.purpose!r}: a sweep left resources"
        else:
            state = f"leased to {lease.holder} for {lease.purpose!r} until {until}"
        print(f"{pc.profile_name(acct['number'])}  {acct['account_id']}  {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
