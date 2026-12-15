# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Token minting and the per-document vault.

A token is ``[PII_<TYPE>_<NNNN>]``: the entity type of the first detection and a
per-document, per-type counter. One normalized value maps to one token for the
whole upload, whatever type later detections give it, so token equality is value
equality within a document (a rule can confirm that the name on a proof matches
the name in a letter without seeing either).

The vault records, per token, every spelling seen with the page it was seen on,
so restoring a value can bring back the spelling from the page a field was
extracted from, falling back to the first spelling seen.

:class:`TokenVault` is in-memory; :class:`DynamoVaultStore` persists it. Items, all
under partition key ``documentId``:

* ``TOKEN#<token>`` — ``entityType``, ``firstSpelling``, ``spellings`` (list of
  ``{page, text}``), ``keyHash``.
* ``KEY#<sha256 of the normalized value>`` — ``token``, the reverse lookup that lets
  an edit made in review be converted back to an existing token.
* ``META`` — ``counters`` per entity type.

Every item carries ``expiresAt`` (epoch seconds) for the table's TTL.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from .normalize import normalize_value

#: Bounded on purpose: an entity type is at most 40 characters and a number at most
#: nine digits, and unbounded repetition here makes matching polynomial on crafted
#: input (many ``PII_A`` starts; CodeQL py/polynomial-redos). The text these run over
#: is model-returned extraction output derived from an untrusted document. Pinned by
#: tests/test_engine.py::test_token_patterns_stay_fast_on_crafted_input.
TOKEN_RE = re.compile(r"\[PII_([A-Z][A-Z0-9_]{0,39}?)_(\d{4,9})\]")
#: A token with its brackets dropped, which a model sometimes returns.
BARE_TOKEN_RE = re.compile(
    r"(?<![\w\[])PII_([A-Z][A-Z0-9_]{0,39}?)_(\d{4,9})(?![\w\]])"
)
#: Anything that still looks like part of a token once valid tokens are removed.
# A token a model altered (case, separators, a lost bracket): the PII prefix, a type
# and a number, or an opening bracket. Requiring the number keeps prose that merely
# mentions PII ("PII handling policy") from reading as a broken token.
TOKEN_REMNANT_RE = re.compile(
    r"PII[_ \-]?[A-Z]{2,}[A-Z0-9_ \-]{0,40}?[_ \-]\d{3,}|\[PII", re.IGNORECASE
)

MAX_SPELLINGS_PER_TOKEN = 50


def key_hash(document_id: str, normalized: str) -> str:
    return hashlib.sha256(f"{document_id}\x00{normalized}".encode("utf-8")).hexdigest()


def token_label(entity_type: str) -> str:
    """The label a token carries: ``TOKEN_RE``'s shape, whatever the detector said.

    A label starts with a letter and is at most 40 characters, so every minted token
    can be matched again when values are restored; an LLM detector's free-text type
    (``1099_FORM_ID``, or a long phrase) would otherwise mint a token nothing finds.
    """
    label = re.sub(r"[^A-Z0-9_]", "_", str(entity_type).upper()).strip("_")
    if not label or not label[0].isalpha():
        label = f"PII_{label}" if label else "PII"
    return label[:40].rstrip("_") or "PII"


def format_token(entity_type: str, number: int) -> str:
    return f"[PII_{token_label(entity_type)}_{number:04d}]"


@dataclass
class TokenRecord:
    token: str
    entity_type: str
    first_spelling: str
    key_hash: str
    spellings: List[Dict[str, Any]] = field(default_factory=list)
    #: A spelling a reviewer typed for this value (a case or spacing correction).
    #: It wins over the OCR spellings on every page when the value is restored.
    reviewed_spelling: Optional[str] = None

    def add_spelling(self, text: str, page: Optional[str]) -> bool:
        entry = {"page": page, "text": text}
        if entry in self.spellings or len(self.spellings) >= MAX_SPELLINGS_PER_TOKEN:
            return False
        self.spellings.append(entry)
        return True

    def spelling_for_page(self, page: Optional[str]) -> str:
        if self.reviewed_spelling:
            return self.reviewed_spelling
        if page is not None:
            for entry in self.spellings:
                if entry.get("page") == page:
                    return str(entry["text"])
        return self.first_spelling


class TokenVault:
    """The tokens of one document."""

    def __init__(self, document_id: str) -> None:
        self.document_id = document_id
        self.by_token: Dict[str, TokenRecord] = {}
        self.by_key: Dict[str, str] = {}
        self.counters: Dict[str, int] = {}
        self.dirty: set = set()

    def token_for(self, value: str, entity_type: str, page: Optional[str]) -> str:
        """The token for ``value``, minting one the first time it is seen."""
        normalized = normalize_value(value)
        if not normalized:
            raise ValueError("cannot tokenize a value with no letters or digits")
        digest = key_hash(self.document_id, normalized)
        token = self.by_key.get(digest)
        if token is not None and token not in self.by_token:
            # TTL deletes a KEY#/TOKEN# pair one item at a time, so a vault loaded
            # near its expiry can hold a key whose token is gone: mint afresh.
            del self.by_key[digest]
            token = None
        if token is None:
            number = self.counters.get(entity_type, 0) + 1
            self.counters[entity_type] = number
            token = format_token(entity_type, number)
            while token in self.by_token:  # a type label collision after sanitising
                number += 1
                self.counters[entity_type] = number
                token = format_token(entity_type, number)
            self.by_token[token] = TokenRecord(token, entity_type, value, digest)
            self.by_key[digest] = token
            self.dirty.add(token)
        if self.by_token[token].add_spelling(value, page):
            self.dirty.add(token)
        return token

    def lookup(self, value: str) -> Optional[str]:
        """The existing token for ``value``, without minting one."""
        normalized = normalize_value(value)
        if not normalized:
            return None
        return self.by_key.get(key_hash(self.document_id, normalized))

    def record(self, token: str) -> Optional[TokenRecord]:
        return self.by_token.get(token)


class DynamoVaultStore:
    """Load and save a :class:`TokenVault` in a DynamoDB table (``documentId``, ``sk``)."""

    def __init__(self, table: Any) -> None:
        self.table = table

    def load(self, document_id: str) -> TokenVault:
        vault = TokenVault(document_id)
        kwargs: Dict[str, Any] = {
            "KeyConditionExpression": "documentId = :d",
            "ExpressionAttributeValues": {":d": document_id},
            "ConsistentRead": True,
        }
        while True:
            page = self.table.query(**kwargs)
            for item in page.get("Items") or []:
                self._apply(vault, item)
            last = page.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        vault.dirty.clear()
        return vault

    @staticmethod
    def _apply(vault: TokenVault, item: Dict[str, Any]) -> None:
        sk = str(item.get("sk") or "")
        if sk.startswith("TOKEN#"):
            token = sk[len("TOKEN#") :]
            record = TokenRecord(
                token=token,
                entity_type=str(item.get("entityType") or "PII"),
                first_spelling=str(item.get("firstSpelling") or ""),
                key_hash=str(item.get("keyHash") or ""),
                spellings=list(item.get("spellings") or []),
                reviewed_spelling=item.get("reviewedSpelling") or None,
            )
            vault.by_token[token] = record
            if record.key_hash:
                vault.by_key[record.key_hash] = token
        elif sk.startswith("KEY#"):
            vault.by_key[sk[len("KEY#") :]] = str(item.get("token"))
        elif sk == "META":
            vault.counters = {
                str(k): int(v) for k, v in (item.get("counters") or {}).items()
            }

    def save(self, vault: TokenVault, expires_at: int) -> int:
        """Write the tokens changed since load, plus the counters. Returns items written."""
        items: List[Dict[str, Any]] = []
        for token in sorted(vault.dirty):
            record = vault.by_token[token]
            items.append(
                {
                    "documentId": vault.document_id,
                    "sk": f"TOKEN#{token}",
                    "entityType": record.entity_type,
                    "firstSpelling": record.first_spelling,
                    "spellings": record.spellings,
                    **(
                        {"reviewedSpelling": record.reviewed_spelling}
                        if record.reviewed_spelling
                        else {}
                    ),
                    "keyHash": record.key_hash,
                    "expiresAt": expires_at,
                }
            )
            items.append(
                {
                    "documentId": vault.document_id,
                    "sk": f"KEY#{record.key_hash}",
                    "token": token,
                    "expiresAt": expires_at,
                }
            )
        items.append(
            {
                "documentId": vault.document_id,
                "sk": "META",
                "counters": dict(vault.counters),
                "expiresAt": expires_at,
            }
        )
        with self.table.batch_writer() as batch:
            for item in items:
                batch.put_item(Item=item)
        vault.dirty.clear()
        return len(items)


def tokens_in(text: str) -> Iterable[str]:
    for match in TOKEN_RE.finditer(text):
        yield match.group(0)
