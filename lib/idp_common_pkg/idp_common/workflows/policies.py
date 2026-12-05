# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Policies and accumulators: the ``accelerator`` provider (SPEC sections 6.4 and 6.5).

``PoliciesTable`` holds:

* ``POLICY#<policyNumber>`` / ``META``: one policy record, as an owner confirmed it;
* ``ACC#<policyNumber>#<insuredId>#<periodStart>`` / ``<name>``: one running total.

A running total is a decimal string with a ``version``, and ``entries`` mapping each
**visit** of an accumulate step that changed it to its delta. An entry's key is
``<caseId>#<stepId>#<enteredTime>`` (``entry_key``): ``enteredTime`` is when the state
machine entered the step's state, which a retried invoke of that state shares and a
later visit of the same step does not, so one case can apply at several accumulate
steps, or at one step reached again, and a retried invoke still applies once. An entry
whose key is the bare case id was written either by a state machine compiled before
visits were keyed, which sends no ``enteredTime``, or by the code that keyed entries per
case; it counts as the case's, exactly like the others.

``apply`` writes every delta of one visit in one transaction, conditional on each total's
version and on the visit not having applied already, so two cases racing on the same
total cannot both read the old value, and a retried invoke cannot apply twice.
``reverse`` removes every entry of a case (all its visits, legacy ones included) the same
way.

Periods are policy years: the period containing a date starts on the anniversary of the
policy start date on or before it. A policy that starts on 29 February has its
anniversary on 28 February in years that have none.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from .cases import now_iso

POLICY_STATUSES = ("active", "lapsed", "cancelled", "pending")
MAX_TRANSACTION_ITEMS = 100


class PolicyError(ValueError):
    pass


class PolicyNotFound(LookupError):
    pass


class AccumulatorConflict(RuntimeError):
    """A total changed between the read and the write; recompute and retry once."""


def _decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, float) or isinstance(value, bool):
        raise PolicyError(f"{name} must be decimal text, not {value!r}")
    try:
        out = Decimal(str(value))
    except InvalidOperation as error:
        raise PolicyError(f"{name} is not a decimal: {value!r}") from error
    if not out.is_finite():
        raise PolicyError(f"{name} is not a finite decimal")
    return out


def _date(value: Any, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError as error:
        raise PolicyError(
            f"{name} must be a date (YYYY-MM-DD), got {value!r}"
        ) from error


def period_start(policy_start: str, on: str) -> str:
    """The start of the policy year containing ``on``."""
    start, day = _date(policy_start, "startDate"), _date(on, "date")
    if day < start:
        raise PolicyError("the date is before the policy started")
    year = day.year
    while True:
        try:
            anniversary = start.replace(year=year)
        except ValueError:  # 29 February in a year without one
            anniversary = dt.date(year, 2, 28)
        if anniversary <= day:
            return anniversary.isoformat()
        year -= 1


def validate_policy(record: Mapping[str, Any]) -> dict[str, Any]:
    """A policy record as stored, or PolicyError naming what is wrong."""
    if not isinstance(record, Mapping):
        raise PolicyError("the policy must be an object")
    number = record.get("policyNumber")
    if (
        not isinstance(number, str)
        or not number.strip()
        or "#" in number
        or len(number) > 64
    ):
        raise PolicyError("policyNumber must be 1 to 64 characters with no '#'")
    insured = record.get("insured") or {}
    if not isinstance(insured, Mapping) or not str(insured.get("id") or "").strip():
        raise PolicyError("insured.id is required")
    if "#" in str(insured["id"]):
        raise PolicyError("insured.id must not contain '#'")
    start, end = (
        _date(record.get("startDate"), "startDate"),
        _date(record.get("endDate"), "endDate"),
    )
    if end < start:
        raise PolicyError("endDate is before startDate")
    status = record.get("status", "active")
    if status not in POLICY_STATUSES:
        raise PolicyError(f"status must be one of {', '.join(POLICY_STATUSES)}")
    form = record.get("policyFormId")
    if not isinstance(form, str) or not form.strip():
        raise PolicyError("policyFormId is required")
    declarations = record.get("declarations") or {}
    if not isinstance(declarations, Mapping):
        raise PolicyError("declarations must be an object")
    for key, value in declarations.items():
        if isinstance(value, float):
            raise PolicyError(f"declaration {key!r} must be decimal text, not a float")
    details = insured.get("details") or {}
    if not isinstance(details, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in details.items()
    ):
        raise PolicyError("insured.details must map names to text")
    if len(json.dumps(details)) > 1024:
        raise PolicyError("insured.details must be at most 1 KB")
    holder = record.get("holder") or {}
    if not isinstance(holder, Mapping) or not isinstance(holder.get("name", ""), str):
        raise PolicyError("holder must be {name}")
    rule_set = record.get("ruleSet")
    if rule_set is not None and (
        not isinstance(rule_set, Mapping) or not isinstance(rule_set.get("id"), str)
    ):
        raise PolicyError("ruleSet must be {id, revision?}")
    return {
        "policyNumber": number.strip(),
        "insured": {
            "id": str(insured["id"]).strip(),
            "name": str(insured.get("name") or ""),
            "details": dict(details),
        },
        "holder": {"name": str(holder.get("name") or "")},
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "status": status,
        "policyFormId": form.strip(),
        "declarations": dict(declarations),
        "ruleSet": dict(rule_set) if rule_set else None,
        "source": str(record.get("source") or ""),
    }


def entry_key(case_id: str, visit: str = "") -> str:
    """The ``entries`` key of one visit of a case: ``<caseId>#<visit>``, or the bare case
    id when there is no visit (a state machine compiled before visits were keyed)."""
    if not case_id or "#" in case_id:
        raise PolicyError(f"case id {case_id!r} is not usable")
    return f"{case_id}#{visit}" if visit else case_id


def case_entries(entries: Optional[Mapping[str, Any]], case_id: str) -> dict[str, str]:
    """The entries of one case, legacy ones (keyed by the bare case id) included."""
    prefix = f"{case_id}#"
    return {
        str(key): str(delta)
        for key, delta in (entries or {}).items()
        if key == case_id or str(key).startswith(prefix)
    }


def _low_level(entry: Mapping[str, Any], table_name: str) -> dict[str, Any]:
    """A transaction entry for the table's own client.

    A resource's ``meta.client`` serialises Python values itself, so values stay Python
    values here; only the table name is added.
    """
    ((op, body),) = entry.items()
    return {op: {**body, "TableName": table_name}}


class PolicyStore:
    def __init__(self, table: Any) -> None:
        self.table = table

    # --- hooks a calibration sandbox overrides (``calibration.SandboxPolicyStore``) ---

    def _initial_value(self, name: str) -> Decimal:
        """The used total of an accumulator nothing has written yet."""
        del name
        return Decimal(0)

    def _item_fields(self) -> dict[str, Any]:
        """Attributes added to a running total when it is first written."""
        return {}

    # --- policies -------------------------------------------------------------

    def put_policy(
        self, record: Mapping[str, Any], *, by: Mapping[str, str]
    ) -> dict[str, Any]:
        policy = validate_policy(record)
        item = {
            "PK": f"POLICY#{policy['policyNumber']}",
            "SK": "META",
            **policy,
            "updatedAt": now_iso(),
            "updatedBy": dict(by),
        }
        self.table.put_item(Item=item)
        return self._policy_out(item)

    def get_policy(
        self, policy_number: str, as_of: Optional[str] = None
    ) -> dict[str, Any]:
        """The policy. ``as_of`` is accepted and ignored: one version per policy (A-8)."""
        del as_of
        item = self.table.get_item(
            Key={"PK": f"POLICY#{policy_number}", "SK": "META"}
        ).get("Item")
        if not item:
            raise PolicyNotFound(policy_number)
        return self._policy_out(item)

    def list_policies(self, *, limit: int = 100, start_key: Optional[dict] = None):
        from boto3.dynamodb.conditions import Attr

        kwargs: dict[str, Any] = {
            "FilterExpression": Attr("SK").eq("META")
            & Attr("PK").begins_with("POLICY#"),
            "Limit": max(1, min(limit, 500)),
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        page = self.table.scan(**kwargs)
        return [self._policy_out(i) for i in page.get("Items", [])], page.get(
            "LastEvaluatedKey"
        )

    @staticmethod
    def _policy_out(item: Mapping[str, Any]) -> dict[str, Any]:
        keys = (
            "policyNumber",
            "insured",
            "holder",
            "startDate",
            "endDate",
            "status",
            "policyFormId",
            "declarations",
            "ruleSet",
            "source",
            "updatedAt",
        )
        return {k: item.get(k) for k in keys}

    # --- accumulators ---------------------------------------------------------

    @staticmethod
    def _acc_key(policy: Mapping[str, Any], period: str, name: str) -> dict[str, str]:
        if not name or "#" in name:
            raise PolicyError(f"accumulator name {name!r} is not usable")
        return {
            "PK": f"ACC#{policy['policyNumber']}#{policy['insured']['id']}#{period}",
            "SK": name,
        }

    def read(
        self, policy_number: str, on: str, names: list[str], *, case_id: str = ""
    ) -> dict[str, Any]:
        """The totals named, for the policy year containing ``on``. A total never written
        is ``"0"`` with version 0. With ``case_id``, ``entries`` gives that case's entries in
        each total (``{entry key: delta}``, empty where it has none), so a caller can tell
        its own writes apart."""
        policy = self.get_policy(policy_number)
        period = period_start(policy["startDate"], on)
        out: dict[str, Any] = {"periodStart": period, "values": {}, "versions": {}}
        if case_id:
            out["entries"] = {}
        for name in names:
            item = self.table.get_item(
                Key=self._acc_key(policy, period, name), ConsistentRead=True
            ).get("Item")
            out["values"][name] = (
                str(item["value"]) if item else format(self._initial_value(name), "f")
            )
            out["versions"][name] = int(item["version"]) if item else 0
            if case_id:
                out["entries"][name] = case_entries(
                    (item or {}).get("entries"), case_id
                )
        return out

    def apply(
        self,
        policy_number: str,
        on: str,
        case_id: str,
        deltas: Mapping[str, Any],
        *,
        expected_versions: Mapping[str, int],
        visit: str = "",
    ) -> dict[str, Any]:
        """Add one visit's deltas, all or none. Idempotent per visit (``entry_key``): a
        visit that applied already returns the totals without changing them. Without
        ``visit`` the key is the bare case id, so the case applies once in all."""
        from botocore.exceptions import ClientError

        key_of_entry = entry_key(case_id, visit)
        policy = self.get_policy(policy_number)
        period = period_start(policy["startDate"], on)
        if not deltas:
            return {"periodStart": period, "after": {}, "applied": False}
        if len(deltas) > MAX_TRANSACTION_ITEMS:
            raise PolicyError(f"at most {MAX_TRANSACTION_ITEMS} accumulators per case")
        current = {}
        for name in deltas:
            item = self.table.get_item(
                Key=self._acc_key(policy, period, name), ConsistentRead=True
            ).get("Item")
            if item and key_of_entry in (item.get("entries") or {}):
                return {
                    "periodStart": period,
                    "after": self.read(policy_number, on, list(deltas))["values"],
                    "applied": False,
                }
            current[name] = item
        transact = []
        after: dict[str, str] = {}
        for name, delta in deltas.items():
            amount = _decimal(delta, f"delta {name}")
            item = current[name]
            version = int(item["version"]) if item else 0
            if version != int(expected_versions.get(name, 0)):
                raise AccumulatorConflict(f"{name} changed since it was read")
            value = (
                _decimal(item["value"], name) if item else self._initial_value(name)
            ) + amount
            after[name] = format(value, "f")
            key = self._acc_key(policy, period, name)
            if item:
                transact.append(
                    {
                        "Update": {
                            "Key": key,
                            "UpdateExpression": "SET #v = :value, version = :next, entries.#c = :delta",
                            "ConditionExpression": "version = :version AND attribute_not_exists(entries.#c)",
                            "ExpressionAttributeNames": {
                                "#v": "value",
                                "#c": key_of_entry,
                            },
                            "ExpressionAttributeValues": {
                                ":value": after[name],
                                ":next": version + 1,
                                ":version": version,
                                ":delta": format(amount, "f"),
                            },
                        }
                    }
                )
            else:
                transact.append(
                    {
                        "Put": {
                            "Item": {
                                **key,
                                "value": after[name],
                                "version": 1,
                                "entries": {key_of_entry: format(amount, "f")},
                                **self._item_fields(),
                            },
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    }
                )
        client = self.table.meta.client
        try:
            client.transact_write_items(
                TransactItems=[_low_level(entry, self.table.name) for entry in transact]
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "TransactionCanceledException"
            ):
                raise AccumulatorConflict(
                    "an accumulator changed concurrently"
                ) from error
            raise
        return {"periodStart": period, "after": after, "applied": True}

    def reverse(
        self, policy_number: str, on: str, case_id: str, names: list[str]
    ) -> dict[str, Any]:
        """Remove every entry of a case (all its visits, and a legacy entry keyed by the
        bare case id) from the named totals, in one transaction. Idempotent: a total
        holding none of the case's entries is left alone. ``reversed`` says whether anything
        changed, and ``totals`` names each total changed, with the amount taken off and the
        entry keys removed."""
        from botocore.exceptions import ClientError

        policy = self.get_policy(policy_number)
        period = period_start(policy["startDate"], on)
        if len(names) > MAX_TRANSACTION_ITEMS:
            raise PolicyError(f"at most {MAX_TRANSACTION_ITEMS} accumulators per case")
        transact = []
        changed: dict[str, dict[str, Any]] = {}
        for name in names:
            key = self._acc_key(policy, period, name)
            item = self.table.get_item(Key=key, ConsistentRead=True).get("Item")
            own = case_entries((item or {}).get("entries"), case_id)
            if not item or not own:
                continue
            version = int(item["version"])
            taken = sum(
                (_decimal(delta, name) for delta in own.values()), start=Decimal(0)
            )
            value = _decimal(item["value"], name) - taken
            keys = sorted(own)
            names_of = {f"#c{i}": k for i, k in enumerate(keys)}
            transact.append(
                {
                    "Update": {
                        "Key": key,
                        "UpdateExpression": "SET #v = :value, version = :next REMOVE "
                        + ", ".join(f"entries.{n}" for n in names_of),
                        "ConditionExpression": "version = :version AND "
                        + " AND ".join(
                            f"attribute_exists(entries.{n})" for n in names_of
                        ),
                        "ExpressionAttributeNames": {"#v": "value", **names_of},
                        "ExpressionAttributeValues": {
                            ":value": format(value, "f"),
                            ":next": version + 1,
                            ":version": version,
                        },
                    }
                }
            )
            changed[name] = {"amount": format(taken, "f"), "entries": keys}
        if transact:
            try:
                self.table.meta.client.transact_write_items(
                    TransactItems=[
                        _low_level(entry, self.table.name) for entry in transact
                    ]
                )
            except ClientError as error:
                if (
                    error.response.get("Error", {}).get("Code")
                    == "TransactionCanceledException"
                ):
                    raise AccumulatorConflict(
                        "an accumulator changed concurrently"
                    ) from error
                raise
        return {"periodStart": period, "reversed": bool(changed), "totals": changed}
