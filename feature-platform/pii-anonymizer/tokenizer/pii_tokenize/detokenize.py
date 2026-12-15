# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Restore original values in an extraction result, and say what could not be.

Only string leaves are touched. A well-formed token (``[PII_NAME_0001]``) is replaced
by the spelling seen on the page the field was extracted from, falling back to the
first spelling seen. A token a model returned without its brackets
(``PII_NAME_0001``) is restored too, and counted separately, because the value is
still unambiguous.

Anything that still looks like part of a token afterwards — a token split across
two fields, a number that is not in the vault, a label a model rewrote — is left as
it is and reported under ``unresolved`` with its field path. Nothing falls back to
a guess, so a reader of the restored output can always tell a restored value from
one that was not.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .vault import BARE_TOKEN_RE, TOKEN_RE, TOKEN_REMNANT_RE, TokenVault

PageLookup = Callable[[List[Any]], Optional[str]]


@dataclass
class DetokenizeReport:
    restored: int = 0
    restored_from_bare: int = 0
    unresolved: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "complete" if not self.unresolved else "unresolved_tokens"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "restored": self.restored,
            "restoredFromBareTokens": self.restored_from_bare,
            "unresolved": self.unresolved,
        }


def _path_str(path: List[Any]) -> str:
    out = ""
    for part in path:
        out += (
            f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
        )
    return out


def detokenize_value(
    text: str,
    vault: TokenVault,
    page: Optional[str],
    path: List[Any],
    report: DetokenizeReport,
) -> str:
    def _full(match: Any) -> str:
        record = vault.record(match.group(0))
        if record is None:
            report.unresolved.append(
                {
                    "path": _path_str(path),
                    "token": match.group(0),
                    "reason": "not_in_vault",
                }
            )
            return match.group(0)
        report.restored += 1
        return record.spelling_for_page(page)

    def _bare(match: Any) -> str:
        token = f"[{match.group(0)}]"
        record = vault.record(token)
        if record is None:
            return match.group(0)
        report.restored_from_bare += 1
        return record.spelling_for_page(page)

    restored = TOKEN_RE.sub(_full, text)
    restored = BARE_TOKEN_RE.sub(_bare, restored)
    leftover = TOKEN_RE.sub(" ", restored)
    if TOKEN_REMNANT_RE.search(leftover):
        report.unresolved.append({"path": _path_str(path), "reason": "malformed_token"})
    return restored


def detokenize_tree(
    node: Any,
    vault: TokenVault,
    report: DetokenizeReport,
    page_lookup: Optional[PageLookup] = None,
    path: Optional[List[Any]] = None,
) -> Any:
    path = path or []
    if isinstance(node, str):
        page = page_lookup(path) if page_lookup else None
        return detokenize_value(node, vault, page, path, report)
    if isinstance(node, list):
        return [
            detokenize_tree(v, vault, report, page_lookup, [*path, i])
            for i, v in enumerate(node)
        ]
    if isinstance(node, dict):
        return {
            k: detokenize_tree(v, vault, report, page_lookup, [*path, k])
            for k, v in node.items()
        }
    return node


def explainability_page_lookup(explainability: Any) -> PageLookup:
    """Page of a field from the result's ``explainability_info``, when it says.

    ``explainability_info`` mirrors ``inference_result``; a leaf carries
    ``geometry: [{"page": <n>, ...}]``. The first geometry's page is used.
    """
    root = (
        explainability[0]
        if isinstance(explainability, list) and explainability
        else explainability
    )

    def lookup(path: List[Any]) -> Optional[str]:
        node = root
        for part in path:
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and isinstance(part, int) and part < len(node):
                node = node[part]
            else:
                return None
        if isinstance(node, dict):
            geometry = node.get("geometry")
            if (
                isinstance(geometry, list)
                and geometry
                and isinstance(geometry[0], dict)
            ):
                page = geometry[0].get("page")
                if page is not None:
                    return str(page)
        return None

    return lookup


def detokenize_extraction_result(
    result: Dict[str, Any], vault: TokenVault
) -> Dict[str, Any]:
    """A copy of a section ``result.json`` with values restored in ``inference_result``.

    The copy carries a top-level ``detokenization`` block (see
    :class:`DetokenizeReport`). ``explainability_info`` and ``metadata`` are kept
    as they are: they hold tokens, confidence and geometry, not restored values.
    """
    restored = copy.deepcopy(result)
    report = DetokenizeReport()
    lookup = explainability_page_lookup(result.get("explainability_info"))
    if "inference_result" in restored:
        restored["inference_result"] = detokenize_tree(
            restored["inference_result"], vault, report, lookup
        )
    restored["detokenization"] = report.to_dict()
    return restored
