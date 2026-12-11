# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Content parts: what an item shows beside its questionnaire (CR-3, CR-4).

A part is ``{"type": <part type>, "data": <its value>}``, and an item shows its parts
in their order. They are fixed when the item is created and kept with its cycle, at
most ``MAX_CONTENT_BYTES``. The types, and the fields of ``data`` Review Studio
shows, are in the README ("Content parts"). A person may edit the text of a ``draft``
part whose ``editable`` is true; the edits are saved with the answers and recorded in
the result as ``drafts``, by the part's ``name``.

Content is caller data: nothing here logs it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, get_args

from .exceptions import ReviewValidationError

PartType = Literal[
    "reason",
    "facts",
    "line_items",
    "citation",
    "checks",
    "prior_results",
    "totals",
    "draft",
    "document",
]
#: Other names accepted for three of the types, kept under the type they name.
PartAlias = Literal["policy_clause", "prior_cases", "accumulators"]
PART_TYPES: tuple[str, ...] = get_args(PartType)
PART_ALIASES: dict[str, str] = {
    "policy_clause": "citation",
    "prior_cases": "prior_results",
    "accumulators": "totals",
}
#: The largest content an item keeps, as compact UTF-8 JSON. Its result holds the
#: content too, and stays within its row (``results.MAX_RESULT_BYTES``).
MAX_CONTENT_BYTES = 200 * 1024
#: The largest edited drafts an item takes, together, as compact UTF-8 JSON.
MAX_DRAFTS_BYTES = 64 * 1024


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def content_json(parts: Sequence[Mapping[str, Any]]) -> str:
    """``parts`` as an item keeps them: compact JSON. Refused unless each is
    ``{type, data}`` of a type in ``PART_TYPES`` (``BAD_ARGUMENT``), and over
    ``MAX_CONTENT_BYTES`` (``CONTENT_TOO_LARGE``)."""
    for index, part in enumerate(parts):
        if (
            not isinstance(part, Mapping)
            or set(part) != {"type", "data"}
            or part["type"] not in PART_TYPES
        ):
            raise ReviewValidationError(
                "BAD_ARGUMENT",
                f"content part {index} isn't {{type, data}} of a part type",
            )
    text = _json(list(parts))
    size = len(text.encode())
    if size > MAX_CONTENT_BYTES:
        raise ReviewValidationError(
            "CONTENT_TOO_LARGE",
            f"the content is {size} bytes; at most {MAX_CONTENT_BYTES} are kept",
        )
    return text


def content_parts(
    value: Any, declared: Iterable[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """The parts of ``value`` whose types ``declared`` names, and the names ``value``
    gave the others.

    ``value`` is a list of parts, each an object with a ``type`` (``{type, data}``, or
    the part's fields beside its ``type``), which keeps its order; or an object keyed
    by part type, read in the order of ``declared``. An alias names its type, in
    either. Each part is ``{type, data}``. Refused as :func:`content_json` refuses,
    and when ``value`` is neither a list nor an object.
    """
    if value is None:
        return [], []
    order = list(dict.fromkeys(PART_ALIASES.get(n, n) for n in declared))
    if isinstance(value, Mapping):

        def rank(entry: Mapping[str, Any]) -> int:
            name = PART_ALIASES.get(entry["type"], entry["type"])
            return order.index(name) if name in order else len(order)

        value = sorted(({"type": k, "data": v} for k, v in value.items()), key=rank)
    if not isinstance(value, list):
        raise ReviewValidationError(
            "BAD_ARGUMENT", "the content is neither a list nor an object"
        )
    parts: list[dict[str, Any]] = []
    dropped: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, Mapping) or not isinstance(item.get("type"), str):
            raise ReviewValidationError(
                "BAD_ARGUMENT", f"content part {index} is not an object with a type"
            )
        name = PART_ALIASES.get(item["type"], item["type"])
        if name not in order:
            dropped.add(item["type"])
            continue
        if set(item) == {"type", "data"}:
            data = item["data"]
        else:
            data = {k: v for k, v in item.items() if k != "type"}
        parts.append({"type": name, "data": data})
    content_json(parts)
    return parts, sorted(dropped)


def editable_drafts(parts: Iterable[Mapping[str, Any]]) -> set[str]:
    """Names of the ``draft`` parts a person may edit."""
    out = set()
    for part in parts:
        data = part.get("data")
        if part.get("type") == "draft" and isinstance(data, Mapping):
            if data.get("editable") and isinstance(data.get("name"), str):
                out.add(data["name"])
    return out


def check_drafts(parts: Iterable[Mapping[str, Any]], drafts: Any) -> dict[str, str]:
    """``drafts`` as an item showing ``parts`` takes them: the edited text of its
    editable drafts, by name. Refused unless each names one and is text
    (``BAD_ARGUMENT``), and over ``MAX_DRAFTS_BYTES`` (``DRAFTS_TOO_LARGE``)."""
    if not isinstance(drafts, Mapping) or not all(
        isinstance(v, str) for v in drafts.values()
    ):
        raise ReviewValidationError("BAD_ARGUMENT", "drafts map draft names to text")
    unknown = sorted(set(drafts) - editable_drafts(parts))
    if unknown:
        raise ReviewValidationError(
            "BAD_ARGUMENT", "no editable draft is named " + ", ".join(unknown)
        )
    if len(_json(dict(drafts)).encode()) > MAX_DRAFTS_BYTES:
        raise ReviewValidationError(
            "DRAFTS_TOO_LARGE",
            f"the drafts are larger than {MAX_DRAFTS_BYTES // 1024} KB; shorten them",
        )
    return dict(drafts)
