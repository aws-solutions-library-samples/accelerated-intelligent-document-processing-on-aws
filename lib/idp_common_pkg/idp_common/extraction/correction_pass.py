# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The opt-in correction pass after a sharded Advanced extraction (#2876).

Sharding gives each agent only its own pages, so a value that depends on more than
one part of a section (a total governed by a rule stated on another page, a field
stated once and needed elsewhere) can be missing or wrong in the merged result, and
no shard agent could have done better. The correction pass gives one more agent the
whole section's text, the merged result, the paths the result leaves empty and the
conflicts the merge recorded, lets it open a few page images, and asks it for
corrections only: values inside the existing rows, or the rows of a list the merge
left empty, with no row of a non-empty list added, removed or rewritten.

What it returns is never trusted as a whole:

- a correction whose path does not resolve in the merged result is rejected;
- a correction that would replace a non-empty object or list is rejected, which is
  what keeps rows from being rewritten; an empty list or object may be filled, as
  the measured prototype allowed (about 1.5% of its applied corrections did);
- a correction to the multi-instance detection probe is rejected, and the probe is
  left out of the prompt;
- a correction that would empty a populated value is rejected, so the pass can fill
  and change values but never remove one;
- the corrected result is then validated against the section's transport model, and
  if it does not validate, every correction is discarded.

Off by default (``extraction.agentic.correction_pass.enabled``). Measured on the
ExtractBench Pro stratified sample with Claude Sonnet 5.5 as a prototype run outside
the stack; the figures are in ``docs/extraction-and-confidence.md``.

This module holds the parts that need no model: path resolution, applying and
checking corrections, and the prompt. :class:`ExtractionService` runs the agent.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

#: Most empty paths listed in the prompt. A merged result with thousands of empty
#: cells would otherwise put a list longer than the result into the prompt.
MAX_EMPTY_PATHS = 400

#: Most page images the correction agent may open, as in the measured prototype.
MAX_PAGE_IMAGES = 6

#: Most applied corrections recorded in the section's metadata.
MAX_RECORDED_CORRECTIONS = 200

#: The least time left in the invocation for the pass to start, on top of
#: :data:`RESERVE_SECONDS`. The prototype's correction took a median of 72 to 77 s
#: per document (longest 244 s); a pass started with less is likely to be stopped
#: before it submits, which costs its input tokens for nothing.
MIN_SECONDS = 90.0

#: Time kept for what follows the pass in the same invocation (validation, OCR
#: grounding with its own reserve, writing the result). The agent is stopped this
#: long before the invocation's deadline. A judgement: it is the grounding reserve
#: (60 s) plus room for a validation turn and the writes.
RESERVE_SECONDS = 150.0


class Correction(BaseModel):
    """One corrected value."""

    path: str = Field(
        description="Where the value is, exactly as written in empty-fields or "
        "merge-conflicts, for example `history[2].amount` or "
        "`items[sku=A1].price`."
    )
    value: Any = Field(
        default=None, description="The corrected value, of the type the schema gives."
    )
    reason: str = Field(
        default="",
        description="What in the document gives this value: the page and the text, "
        "or the rule that determines it.",
    )


class CorrectionPassResult(BaseModel):
    """The corrections to the merged extraction. Empty when nothing needs correcting."""

    corrections: list[Correction] = Field(default_factory=list)


SYSTEM_PROMPT = (
    "You review a structured extraction of one document. The extraction was made by "
    "several agents, each reading only a few consecutive pages, and their results "
    "were merged in code. No agent saw the whole document, so a value that depends "
    "on more than one part of it (a total governed by a rule on another page, a "
    "field stated once and needed elsewhere) may be missing or wrong. You see the "
    "whole document. Submit your corrections with extraction_tool, once, and then "
    "finish."
)

INSTRUCTIONS = """<schema>
{schema}
</schema>

<merged-extraction>
{merged}
</merged-extraction>

<empty-fields>
{empty}
</empty-fields>

<merge-conflicts>
{conflicts}
</merge-conflicts>

Check the merged extraction against the whole document, the document text above and
any page image you open with view_image (at most {max_images} pages). Return
corrections only:

- Fill an empty field when the document states its value or the schema's rules
  determine it from the document.
- For a merge conflict, give the right value when the kept one is wrong.
- Fix a value that is clearly wrong given the whole document, for example a total
  that does not follow the rule the document states.

Do not rewrite, add, remove or reorder list rows; correct individual values inside
them. Use paths exactly as written in empty-fields (for example `history[2].amount`),
or `list[key=value].field` as in merge-conflicts. Leave a field empty when the
document does not give it. Only correct what you have checked in the document. If
nothing needs correcting, submit an empty list."""


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def empty_paths(value: Any, limit: int = MAX_EMPTY_PATHS) -> list[str]:
    """Paths in ``value`` whose value is null, an empty string, list or object."""
    out: list[str] = []

    def walk(node: Any, prefix: str) -> None:
        if len(out) >= limit:
            return
        if isinstance(node, dict):
            if not node and prefix:
                out.append(prefix)
            for key, child in node.items():
                walk(child, f"{prefix}.{key}" if prefix else str(key))
        elif isinstance(node, list):
            if not node and prefix:
                out.append(prefix)
            for i, child in enumerate(node):
                walk(child, f"{prefix}[{i}]")
        elif node is None or node == "":
            if prefix:
                out.append(prefix)

    walk(value, "")
    return out


_TOKEN = re.compile(r"\.?([^.\[\]]+)|\[([^\]]+)\]")


def resolve_path(root: Any, path: str) -> list[str | int]:
    """The keys and list indexes ``path`` names in ``root``, or KeyError.

    Accepts ``a.b``, ``a[2].b`` and ``a[k=v].b``, where ``[k=v]`` (or
    ``[k1=v1,k2=v2]``, the shard merge's row-key label) selects the first row
    whose fields equal those values as text.
    """
    if not isinstance(path, str) or not path.strip():
        raise KeyError(path)
    tokens: list[str | int] = []
    node = root
    pos = 0
    for match in _TOKEN.finditer(path):
        if match.start() != pos:
            raise KeyError(path)
        pos = match.end()
        name, inner = match.group(1), match.group(2)
        if name is not None:
            if not isinstance(node, dict) or name not in node:
                raise KeyError(path)
            tokens.append(name)
            node = node[name]
            continue
        if not isinstance(node, list):
            raise KeyError(path)
        if "=" in inner:
            # Split only before a ``key=``, so a key value holding a comma
            # (``[customer=Acme, Inc.,sku=A1]``, which the merge's own labels
            # produce) stays whole.
            parts = [part.split("=", 1) for part in re.split(r",(?=[^,=]+=)", inner)]
            if any(len(part) != 2 for part in parts):
                raise KeyError(path)
            wanted = {k.strip(): v.strip() for k, v in parts}
            index = next(
                (
                    i
                    for i, row in enumerate(node)
                    if isinstance(row, dict)
                    and all(
                        row.get(k) is not None and str(row.get(k)).strip() == v
                        for k, v in wanted.items()
                    )
                ),
                None,
            )
            if index is None:
                raise KeyError(path)
        else:
            try:
                index = int(inner)
            except ValueError:
                raise KeyError(path) from None
            if not 0 <= index < len(node):
                raise KeyError(path)
        tokens.append(index)
        node = node[index]
    if pos != len(path) or not tokens:
        raise KeyError(path)
    return tokens


def _container(root: Any, tokens: list[str | int]) -> Any:
    node = root
    for token in tokens[:-1]:
        node = node[token]
    return node


@dataclass
class CorrectionOutcome:
    """What the pass did to one section, recorded in its metadata."""

    status: str  # applied | no_corrections | rejected | discarded | skipped | failed
    # rejected: every proposed correction broke a rule; discarded: the result
    # failed schema validation; skipped: the pass did not
    # finish (too little time, too large a prompt, or stopped by the time limit)
    reason: str = ""
    applied: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0
    model: str | None = None
    #: Resolved locations of the applied corrections, for invalidating the
    #: confidence of the values they changed. Not recorded.
    locations: list[list[str | int]] = field(default_factory=list)

    def to_metadata(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "status": self.status,
            "corrections_applied": len(self.applied),
            "corrections_rejected": len(self.rejected),
            "seconds": round(self.seconds, 1),
        }
        if self.model:
            record["model"] = self.model
        if self.reason:
            record["reason"] = self.reason
        if self.applied:
            record["applied"] = [
                _summarised(c) for c in self.applied[:MAX_RECORDED_CORRECTIONS]
            ]
        if self.rejected:
            record["rejected"] = [
                _summarised(c) for c in self.rejected[:MAX_RECORDED_CORRECTIONS]
            ]
        return record


def _summarised(record: dict[str, Any]) -> dict[str, Any]:
    """A correction record for the metadata, with object and list values counted.

    A filled list is already in the result; storing it again under the metadata
    would double the section's stored size for a diagnostic field.
    """
    out = dict(record)
    for key in ("value", "old"):
        value = out.get(key)
        if isinstance(value, list):
            out[key] = {"type": "list", "items": len(value)}
        elif isinstance(value, dict):
            out[key] = {"type": "object", "keys": len(value)}
    return out


def apply_corrections(
    merged: dict[str, Any],
    corrections: list[Correction],
    data_model: type[BaseModel] | None,
) -> tuple[dict[str, Any], CorrectionOutcome]:
    """Apply what passes the checks to a copy of ``merged``; see the module docstring.

    Returns the corrected copy (``merged`` itself when nothing was applied or the
    result was discarded) and the outcome.
    """
    corrected = copy.deepcopy(merged)
    outcome = CorrectionOutcome(status="no_corrections")
    for correction in corrections:
        record = {
            "path": correction.path,
            "value": correction.value,
            "reason": correction.reason,
        }
        try:
            tokens = resolve_path(corrected, correction.path)
            if tokens[0] == _probe_field():
                raise KeyError(correction.path)
        except KeyError:
            outcome.rejected.append({**record, "error": "path not in the result"})
            continue
        container = _container(corrected, tokens)
        old = container[tokens[-1]]
        if isinstance(old, (dict, list)) and old:
            outcome.rejected.append(
                {**record, "error": "would replace a non-empty object or list"}
            )
            continue
        if _is_empty(correction.value) and not _is_empty(old):
            outcome.rejected.append({**record, "error": "would remove a value"})
            continue
        if correction.value == old:
            continue
        container[tokens[-1]] = copy.deepcopy(correction.value)
        outcome.applied.append({**record, "old": old})
        outcome.locations.append(tokens)
    if not outcome.applied:
        if outcome.rejected:
            # The agent proposed corrections and every one was refused: not the
            # same signal as finding nothing to correct.
            outcome.status = "rejected"
        return merged, outcome
    if data_model is not None:
        try:
            validated = data_model(**corrected)
        except Exception as e:  # noqa: BLE001 - any validation failure discards
            outcome.status = "discarded"
            outcome.reason = (
                f"the corrected result does not validate against the schema: "
                f"{str(e)[:300]}"
            )
            outcome.rejected = outcome.applied + outcome.rejected
            outcome.applied = []
            outcome.locations = []
            return merged, outcome
        corrected = validated.model_dump(mode="json")
        # A sharded section's model carries the optional multi-instance probe
        # (#772), which the caller removed before the pass. Re-dumping through the
        # model writes it back as null; keep it out unless the merged result itself
        # held the field (a class that declares a property of that name).
        if _probe_field() not in merged:
            corrected.pop(_probe_field(), None)
    outcome.status = "applied"
    return corrected, outcome


def _probe_field() -> str:
    from idp_common.extraction.instance_probe import INSTANCE_PROBE_FIELD

    return INSTANCE_PROBE_FIELD


def build_prompt(
    *,
    document_text: str,
    class_schema: dict[str, Any],
    merged: dict[str, Any],
    conflicts: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """The user message for the correction agent."""
    merged = {k: v for k, v in merged.items() if k != _probe_field()}
    empties = empty_paths(merged)
    return {
        "role": "user",
        "content": [
            {"text": f"<document>\n{document_text}\n</document>"},
            {
                "text": INSTRUCTIONS.format(
                    schema=json.dumps(class_schema, indent=1, default=str),
                    merged=json.dumps(merged, indent=1, default=str),
                    empty="\n".join(empties) or "(none)",
                    conflicts=json.dumps(conflicts or [], indent=1, default=str)
                    if conflicts
                    else "(none)",
                    max_images=MAX_PAGE_IMAGES,
                )
            },
        ],
    }


def correction_targets(
    merged: dict[str, Any], conflicts: list[dict[str, Any]] | None
) -> int:
    """How many values the prompt asks the agent to look at: the empty paths it
    lists and the conflicts, which is what the expected answer is sized by."""
    merged = {k: v for k, v in merged.items() if k != _probe_field()}
    return len(empty_paths(merged)) + len(conflicts or [])


def prompt_tokens(prompt: dict[str, Any]) -> int:
    """The prompt's estimated size, at the ~4 characters a token the planner uses."""
    from idp_common.extraction.sharding import estimate_tokens

    return estimate_tokens(
        "".join(block.get("text", "") for block in prompt["content"])
    )
