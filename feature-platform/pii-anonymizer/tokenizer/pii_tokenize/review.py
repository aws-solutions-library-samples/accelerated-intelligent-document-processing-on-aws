# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The review-time actions: reveal real values, and protect a reviewer's edits.

The host's value-protection resolver invokes these after checking the caller's
review role, the ``PiiRevealer`` group and the document's scope, so this module
does not repeat those checks. It owns what only it can do: reading the vault,
signing URLs for the original page images it keeps, and recording each call.

The audit record names the document, the caller's Cognito ``sub``, the action and
counts. It never holds a value, a token's value or a page's content.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .detokenize import DetokenizeReport, detokenize_extraction_result, detokenize_tree
from .normalize import normalize_value
from .vault import TOKEN_RE, DynamoVaultStore, TokenVault

#: Seconds an original page image URL stays valid.
PAGE_URL_SECONDS = 300
#: Days an audit record is kept.
AUDIT_RETENTION_DAYS = 365


def _has_tokens(node: Any) -> bool:
    if isinstance(node, str):
        return bool(TOKEN_RE.search(node))
    if isinstance(node, list):
        return any(_has_tokens(v) for v in node)
    if isinstance(node, dict):
        return any(_has_tokens(v) for v in node.values())
    return False


def _token_set(node: Any, found: Optional[set] = None) -> set:
    """The distinct tokens in a request, so the audit shows how much was asked for."""
    found = set() if found is None else found
    if isinstance(node, str):
        found.update(m.group(0) for m in TOKEN_RE.finditer(node))
    elif isinstance(node, list):
        for v in node:
            _token_set(v, found)
    elif isinstance(node, dict):
        for v in node.values():
            _token_set(v, found)
    return found


_PAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _vault_state(vault: TokenVault, meta_expires_at: Optional[int], now: float) -> str:
    """``expired`` when the recorded retention has passed (TTL deletion lags),
    ``unavailable`` when the vault holds nothing, otherwise ``ok``.

    An empty vault is not reported as expired: once TTL has removed every item,
    META included, it cannot be told apart from one that was never written, so it
    gets its own status rather than the retention message.
    """
    if meta_expires_at is not None and meta_expires_at < now:
        return "expired"
    if not vault.by_token:
        return "unavailable"
    return "ok"


def _meta_expiry(table: Any, document_id: str) -> Optional[int]:
    item = (
        table.get_item(Key={"documentId": document_id, "sk": "META"}).get("Item") or {}
    )
    value = item.get("expiresAt")
    return int(value) if value is not None else None


def _audit(
    table: Any, document_id: str, caller: Dict[str, Any], action: str, **counts: int
) -> None:
    now = datetime.now(timezone.utc)
    table.put_item(
        Item={
            "documentId": document_id,
            "at": f"{now.isoformat()}#{uuid.uuid4().hex[:8]}",
            "action": action,
            "callerSub": str(caller.get("sub") or ""),
            "callerUsername": str(caller.get("username") or ""),
            **{k: int(v) for k, v in counts.items()},
            "expiresAt": int(time.time()) + AUDIT_RETENTION_DAYS * 86400,
        }
    )


def reveal(
    event: Dict[str, Any],
    *,
    s3: Any,
    vault_table: Any,
    audit_table: Any,
    restricted_bucket: str,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """The review content with tokens replaced, and the original page images."""
    document_id = str(event.get("documentId") or "")
    content = event.get("content")
    # A page id becomes part of an S3 key in the restricted bucket, so anything
    # but a plain identifier is dropped: it could not name this document's page.
    page_ids = [str(p) for p in event.get("pageIds") or [] if _PAGE_ID_RE.match(str(p))]
    caller = event.get("caller") or {}
    now = now if now is not None else time.time()

    vault = DynamoVaultStore(vault_table).load(document_id)
    state = _vault_state(vault, _meta_expiry(vault_table, document_id), now)
    _audit(
        audit_table,
        document_id,
        caller,
        "reveal",
        pages=len(page_ids),
        # The content is the caller's: a request naming far more tokens than one
        # section holds stands out here rather than reading as one section opened.
        tokens=len(_token_set(content)),
        expired=int(state == "expired"),
        unavailable=int(state == "unavailable"),
    )
    if state != "ok":
        # The values are gone or past retention: show the warning, never a guess.
        return {
            "status": state if _has_tokens(content) else "ok",
            "content": content,
            "pageImages": {},
        }

    if isinstance(content, dict) and "inference_result" in content:
        restored = detokenize_extraction_result(content, vault)
        report = restored.pop("detokenization")
    else:
        detail = DetokenizeReport()
        restored = detokenize_tree(content, vault, detail)
        report = detail.to_dict()

    images: Dict[str, str] = {}
    for page_id in page_ids:
        key = f"originals/{document_id}/pages/{page_id}/image.jpg"
        try:
            s3.head_object(Bucket=restricted_bucket, Key=key)
        except Exception:  # noqa: BLE001 - absent: text-only page or expired
            continue
        images[page_id] = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": restricted_bucket, "Key": key},
            ExpiresIn=PAGE_URL_SECONDS,
        )
    return {
        "status": "ok",
        "content": restored,
        "pageImages": images,
        "detokenization": report,
    }


def protect_edits(
    event: Dict[str, Any],
    *,
    vault_table: Any,
    audit_table: Any,
    retention_days: int,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """One token per edit: the vault's token for a known value, a new one otherwise.

    A new token takes its entity type from the token the field held before
    (``previous``), so a corrected name stays a NAME token.
    """
    document_id = str(event.get("documentId") or "")
    edits: List[Dict[str, Any]] = list(event.get("edits") or [])
    caller = event.get("caller") or {}
    now = now if now is not None else time.time()
    store = DynamoVaultStore(vault_table)
    vault = store.load(document_id)
    state = _vault_state(vault, _meta_expiry(vault_table, document_id), now)
    if state != "ok":
        # A token minted now would carry the passed expiry and be deleted, or sit
        # in a vault nothing else holds, leaving the document with a token nothing
        # can restore. Say so instead.
        _audit(
            audit_table,
            document_id,
            caller,
            "tokenize",
            edits=len(edits),
            expired=int(state == "expired"),
            unavailable=int(state == "unavailable"),
        )
        return {"status": state}
    tokens: List[str] = []
    minted = 0
    respelled = 0
    for edit in edits:
        value = str(edit.get("value") or "")
        if not normalize_value(value):
            # Blank, or punctuation only such as "-": nothing a token could
            # stand for, and no PII, so it is written as typed.
            tokens.append(value)
            continue
        existing = vault.lookup(value)
        if existing:
            # Same value, perhaps spelt differently (case, spacing, separators):
            # keep the token and record the reviewer's spelling, which restoration
            # then uses, so the correction is not lost.
            record = vault.record(existing)
            known = {str(s.get("text")) for s in record.spellings} if record else set()
            if record and value not in known | {record.first_spelling}:
                if record.reviewed_spelling != value:
                    record.reviewed_spelling = value
                    vault.dirty.add(existing)
                    respelled += 1
            tokens.append(existing)
            continue
        previous = vault.record(str(edit.get("previous") or ""))
        entity_type = previous.entity_type if previous else "PII"
        tokens.append(vault.token_for(value, entity_type, None))
        minted += 1
    if minted or respelled:
        # Keep the document's retention: an edit must not extend how long the
        # vault's existing values are kept. A vault with no recorded expiry (none
        # tokenized yet) gets the retention from now.
        existing = _meta_expiry(vault_table, document_id)
        store.save(
            vault,
            existing if existing is not None else int(now + retention_days * 86400),
        )
    _audit(
        audit_table,
        document_id,
        caller,
        "tokenize",
        edits=len(edits),
        minted=minted,
        respelled=respelled,
    )
    return {"status": "ok", "tokens": tokens}
