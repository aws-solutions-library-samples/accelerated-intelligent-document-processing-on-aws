# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which Configuration Profile a document processes under, decided by an attribute.

An admin may declare **attribute mappings** beside config prefix mappings
(:mod:`idp_common.config.prefix_mappings`): a caller-supplied document attribute
(:mod:`idp_common.document_attributes`) and value → a Configuration Profile.
``document_type = bordereau`` → ``bordereaux``. A mapping follows the profile's
published revision and does not pin one: no API operation sets ``configRevision``,
which the store keeps only so its entries share the prefix mappings' shape.

How an attribute mapping is weighed, which is the whole contract
-----------------------------------------------------------------

Attributes carry the **producer's** authority, exactly as the ``config-version``
upload metadata does: whoever writes the document sets both. So an attribute
mapping does not outrank anything the producer could not already override. It
turns the document's attributes into a **profile claim of the same kind as
upload metadata**, and from there the existing rules decide:

1. An internal producer (``submission-source``) is exempt from every mapping,
   attribute mappings included.
2. Upload metadata that names a profile is the claim; attribute mappings are not
   consulted. Naming a profile outright is more specific than a rule that derives
   one, and both come from the same producer.
3. Otherwise, the enabled attribute mappings that match the document's attributes
   make the claim. A list-valued attribute matches on any element. Matches that
   name different profiles are refused rather than guessed between;
   a match naming a profile that does not exist is refused, as for a prefix
   mapping.
4. A matching **prefix mapping** then adjudicates that claim exactly as it
   adjudicates upload metadata, through its ``metadataPrecedence``: ``mapping``
   (the default) keeps the prefix mapping's profile, ``metadata`` honours the claim,
   ``reject`` refuses a disagreeing document. With no prefix mapping, the claim is
   used.

So an attribute cannot move a document out from under a prefix mapping that does
not defer to its producer, and the scope checks applied to a caller's upload,
reprocess, MCP submission and dry run cover an attribute-mapped profile as they
cover a named one (``resolve_config_assignment``'s scope block). The ingest tenant
boundary applies to the resolved profile whatever decided it, so a mapping cannot
carry a document across a tenant boundary either: the document is refused.

Storage
-------

One item in the Configuration table, ``ConfigAttrMap#__index``, with a change log
of its own (``ConfigAttrMapHistory#``), written by :class:`AttributeMappingStore`,
which is :class:`~idp_common.config.prefix_mappings.PrefixMappingStore` with a
different entry type: the same optimistic concurrency, the same history in the
same transaction, the same write-time bound. A release without this module never
reads the item, and no key here begins with ``Config#``, so no profile listing does.

An entry's identity is its attribute key and **normalised** value
(``idp_common.attribute_lookup.normalise_value``): typed, so ``1`` and ``"1"`` are
different mappings, and NFC-normalised. The value is stored as given (a string,
number or boolean).
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Sequence

from idp_common.attribute_lookup import (
    LookupValueError,
    document_matches,
    lookup_key,
    normalise_value,
)
from idp_common.config.prefix_mappings import (
    _MAX_ACTOR_LEN,
    _MAX_DESCRIPTION_LEN,
    _MAX_PROFILE_LEN,
    DEFAULT_PRECEDENCE,
    PrefixMappingStore,
    _now,
    _truncate_bytes,
    description_rejection_reason,
)
from idp_common.ddb_numbers import coerce_int
from idp_common.document_attributes import key_problem

logger = logging.getLogger(__name__)

ATTRIBUTE_MAP_INDEX_KEY = "ConfigAttrMap#__index"
ATTRIBUTE_MAP_HISTORY_PREFIX = "ConfigAttrMapHistory#"
ATTRIBUTE_MAP_HISTORY_HEAD = f"{ATTRIBUTE_MAP_HISTORY_PREFIX}__head"
#: Same ceiling and item-size arithmetic as prefix mappings: a value is at most
#: 512 bytes normalised, inside the 512-byte prefix bound that arithmetic assumed.
MAX_ATTRIBUTE_MAPPINGS = 200


def _native(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def mapping_rejection_reason(attribute_key: Any, attribute_value: Any) -> Optional[str]:
    """Why an attribute key and value cannot be a mapping, or None."""
    problem = key_problem(attribute_key)
    if problem:
        return f"attributeKey: {problem}"
    try:
        normalise_value(_native(attribute_value))
    except LookupValueError as e:
        return f"attributeValue: {e}"
    return None


def mapping_identity(entry: Mapping[str, Any]) -> str:
    """``attr#<key>#<normalised value>``: an entry's identity in the store."""
    return lookup_key(entry["attributeKey"], _native(entry["attributeValue"]))


def normalize_entry(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """One stored attribute mapping, every field at its declared type."""
    revision = entry.get("configRevision")
    return {
        "attributeKey": str(entry.get("attributeKey") or ""),
        "attributeValue": _native(entry.get("attributeValue")),
        "configProfile": str(entry.get("configProfile") or ""),
        "configRevision": coerce_int(revision) if revision is not None else None,
        "enabled": bool(entry.get("enabled", True)),
        "description": _truncate_bytes(
            str(entry.get("description") or ""), _MAX_DESCRIPTION_LEN
        )
        or None,
        "createdAt": entry.get("createdAt"),
        "createdBy": (str(entry.get("createdBy") or "") or None)
        and _truncate_bytes(str(entry["createdBy"]), _MAX_ACTOR_LEN),
        "updatedAt": entry.get("updatedAt"),
        "updatedBy": (str(entry.get("updatedBy") or "") or None)
        and _truncate_bytes(str(entry["updatedBy"]), _MAX_ACTOR_LEN),
    }


def _valid(entry: Mapping[str, Any]) -> bool:
    return (
        mapping_rejection_reason(entry.get("attributeKey"), entry.get("attributeValue"))
        is None
    )


def sort_entries(entries: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Normalised, by key and then value; an unreadable entry is left out."""
    normalised = [normalize_entry(e) for e in entries]
    return sorted((e for e in normalised if _valid(e)), key=mapping_identity)


def find_matches(
    attributes: Optional[Mapping[str, Any]], entries: Sequence[Mapping[str, Any]]
) -> List[Dict[str, Any]]:
    """Every enabled attribute mapping the document's attributes satisfy."""
    if not attributes:
        return []
    found = []
    for entry in sort_entries(entries):
        if not entry["enabled"] or not entry["configProfile"]:
            continue
        if document_matches(attributes, entry["attributeKey"], entry["attributeValue"]):
            found.append(entry)
    return found


class AttributeMappingStore(PrefixMappingStore):
    """Reads and writes the attribute mappings, with their change log."""

    INDEX_KEY = ATTRIBUTE_MAP_INDEX_KEY
    ENTRIES_ATTRIBUTE = "Mappings"
    HISTORY_HEAD = ATTRIBUTE_MAP_HISTORY_HEAD
    HISTORY_PREFIX = ATTRIBUTE_MAP_HISTORY_PREFIX
    MAX_ENTRIES = MAX_ATTRIBUTE_MAPPINGS
    KIND = "configuration attribute mappings"

    @staticmethod
    def _normalize(entry: Mapping[str, Any]) -> Dict[str, Any]:
        return normalize_entry(entry)

    @staticmethod
    def _sort(entries: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        return sort_entries(entries)

    @staticmethod
    def _identity(entry: Mapping[str, Any]) -> str:
        return mapping_identity(entry)

    def get(
        self, attribute_key: str, attribute_value: Any = None
    ) -> Optional[Dict[str, Any]]:  # type: ignore[override]
        wanted = lookup_key(attribute_key, _native(attribute_value))
        for entry in self.list():
            if mapping_identity(entry) == wanted:
                return entry
        return None

    def put(  # type: ignore[override]
        self,
        attribute_key: str,
        attribute_value: Any,
        config_profile: str,
        *,
        config_revision: Optional[int] = None,
        enabled: bool = True,
        description: Optional[str] = None,
        actor: Optional[str] = None,
        metadata_precedence: str = DEFAULT_PRECEDENCE,
    ) -> Dict[str, Any]:
        """Create or replace the mapping for one attribute value."""
        rejection = mapping_rejection_reason(
            attribute_key, attribute_value
        ) or description_rejection_reason(description)
        if rejection:
            raise ValueError(rejection)
        if not config_profile:
            raise ValueError("A Configuration Profile is required.")
        if len(config_profile.encode("utf-8")) > _MAX_PROFILE_LEN:
            raise ValueError(
                f"A Configuration Profile name may be at most {_MAX_PROFILE_LEN} bytes."
            )
        identity = lookup_key(attribute_key, _native(attribute_value))
        stored: Dict[str, Any] = {}

        def mutate(entries: List[Dict[str, Any]]):
            previous = next(
                (e for e in entries if mapping_identity(e) == identity), None
            )
            entry = normalize_entry(
                {
                    "attributeKey": attribute_key,
                    "attributeValue": attribute_value,
                    "configProfile": config_profile,
                    "configRevision": config_revision,
                    "enabled": enabled,
                    "description": description,
                    "createdAt": (previous or {}).get("createdAt") or _now(),
                    "createdBy": (previous or {}).get("createdBy") or actor or "system",
                    "updatedAt": _now(),
                    "updatedBy": actor or "system",
                }
            )
            stored.update(entry)
            remaining = [e for e in entries if mapping_identity(e) != identity]
            return sort_entries([*remaining, entry])

        self._rewrite(mutate, actor=actor)
        # The key and the profile only: the value is caller-supplied data.
        logger.info(
            f"Configuration attribute mapping on {attribute_key!r} -> "
            f"{config_profile!r} by {actor or 'system'}"
        )
        return stored

    def delete(  # type: ignore[override]
        self,
        attribute_key: str,
        attribute_value: Any = None,
        *,
        actor: Optional[str] = None,
    ) -> bool:
        """Remove the mapping for one attribute value. Returns whether one was there."""
        identity = lookup_key(attribute_key, _native(attribute_value))
        found = {"value": False}

        def mutate(entries: List[Dict[str, Any]]):
            remaining = [e for e in entries if mapping_identity(e) != identity]
            if len(remaining) == len(entries):
                found["value"] = False
                return None
            found["value"] = True
            return remaining

        self._rewrite(mutate, actor=actor)
        return found["value"]

    def history(self, attribute_key: Optional[str] = None, **kwargs) -> Dict[str, Any]:  # type: ignore[override]
        """The change log, newest first; ``attribute_key`` narrows it to one key.

        Each change's ``prefix`` field carries the mapping's identity,
        ``attr#<key>#<normalised value>``.
        """
        page = super().history(None, **kwargs)
        if attribute_key is not None:
            marker = lookup_key(attribute_key, "x").rsplit("#", 1)[0] + "#"
            page["entries"] = [
                e
                for e in page["entries"]
                if str(e.get("prefix", "")).startswith(marker)
            ]
        return page
