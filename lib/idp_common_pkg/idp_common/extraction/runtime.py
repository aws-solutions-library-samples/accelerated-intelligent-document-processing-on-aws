# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Runtime-agnostic primitives + pluggable orchestration for sharded extraction.

This module is the **single source of truth** for how a section's extraction is
sharded, persisted, and merged. Two thin schedulers drive the same primitives:

- :class:`InProcessRuntime` (default) — plans shards, runs them concurrently via
  ``asyncio.gather`` + a semaphore, then merges. Identical observable behaviour
  to the historical ``concurrent_structured_output_async``. This is what a
  notebook / CLI / single Lambda uses; sharding works fully here with **no Step
  Functions dependency**.
- :class:`StepFunctionsRuntime` (production) — a thin marker selected by the
  infra/Lambda layer. The Step Functions Distributed Map calls
  :func:`extract_one_shard` once per iteration (one fresh Lambda per shard) and a
  following merge state calls :func:`merge_shard_results`. Because each shard
  persists its own result idempotently to S3, SFN's native per-iteration retry
  re-runs only the failed/incomplete shards — completed shards load from S3.

The primitives are deliberately import-light at module top (no strands / PIL /
boto3) so the planning, persistence-idempotency and runtime-selection logic is
cheap to import and unit-testable without the agentic stack. The strands-backed
agent call is reached lazily inside :func:`_default_shard_runner`.
"""

from __future__ import annotations

import abc
import asyncio
import json
import logging
import os
import time
import typing
from typing import Any, Awaitable, Callable, Iterable, Protocol, runtime_checkable

from pydantic import BaseModel

from idp_common.config.models import IDPConfig

# A leaf module with no imports of its own, deliberately: the ``read_timeout``
# defaults below are evaluated at import time, and importing them from
# ``idp_common.utils`` would pull in an SSM client built at module scope there —
# breaking this module's import-lightness and making it need an AWS region to
# import at all. See ``idp_common/timeout_budget.py``.
from idp_common.extraction import correction_pass as _correction_pass
from idp_common.timeout_budget import AGENT_READ_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Pure merge primitives (no strands / PIL / boto3) — single source of truth.
# agentic_idp re-exports these for backward compatibility.
# --------------------------------------------------------------------------- #
def _annotation_is_list(annotation: Any) -> bool:
    """True if a type annotation is ``list`` / ``list[...]`` / ``Optional[list]``."""
    if annotation is list:
        return True
    origin = typing.get_origin(annotation)
    if origin in (list, __import__("builtins").list):
        return True
    if origin is not None:
        return any(_annotation_is_list(arg) for arg in typing.get_args(annotation))
    return False


def _list_valued_fields(data_format: type[BaseModel]) -> set[str]:
    """Return the names of ``data_format`` fields that are list-typed.

    Used so the shard merge treats a field consistently as a list even when an
    individual shard returns it as ``None`` (an optional ``list | None`` left
    empty by, e.g., a cover-page shard).
    """
    fields = getattr(data_format, "model_fields", None)
    if not fields:
        return set()
    list_fields: set[str] = set()
    for name, info in fields.items():
        annotation = getattr(info, "annotation", None)
        if _annotation_is_list(annotation):
            list_fields.add(name)
    return list_fields


# Special metering keys that are NOT additive token counters and must not be
# summed across shards. ``_table_parsing_stats`` carries quality metrics (rates,
# averages) merged with their own semantics in ``_merge_table_parsing_stats``.
# ``_output_truncated`` is a bool (one shard's agent run was cut off at the
# model's output ceiling, #1363) and is merged as a logical OR: a section is
# truncated if ANY of its shards was. ``_time_limit_reached`` is the same kind of
# bool for a run the Lambda time limit cut short (#2875). They are listed here
# because the additive
# branch below does ``dict(mv)`` and then sums the inner items — which raises on
# a bool and produces nonsense on a rate.
#
# The markers in ``_SHARD_MERGE_MARKER_KEYS`` are written either by the merge or
# by the agent run that produced the result (``_unfinished_lists``), and popped by
# the service in ``_save_results``. They are lists and a dict of lists, so the
# additive branch would raise on them too; if one ever reaches an accumulation
# the value already held is kept (the trace) or the lists are joined.
_SHARD_MERGE_MARKER_KEYS = frozenset(
    {
        "_shard_scalar_conflicts",
        "_shard_dropped_rows",
        "_shard_process_trace",
        "_shard_merged_rows",
        "_shard_suspected_duplicate_rows",
        # #2874: written by a single agent, never by a shard; listed so an
        # accumulation joins the lists instead of raising on them.
        "_unfinished_lists",
    }
)
_NON_ADDITIVE_METERING_KEYS = (
    frozenset(
        {
            "_table_parsing_stats",
            "_output_truncated",
            "_time_limit_reached",
            "_time_limit_reached_earlier",
            "_completeness_follow_up_turns",
        }
    )
    | _SHARD_MERGE_MARKER_KEYS
)


def _merge_table_parsing_stats(
    acc: dict[str, Any], incoming: dict[str, Any]
) -> dict[str, Any]:
    """Merge per-shard table-parsing stats with CORRECT semantics.

    Summing these like token counts produced nonsense (5 shards each at
    ``parse_success_rate``≈1.0 → 5.0 / "500%"; ``avg_confidence``≈99 → "496%").
    Counts (``tables_parsed``, ``rows_parsed``, ``rows_mapped``,
    ``invocation_count``) are summed; ``parse_success_rate`` and
    ``avg_confidence`` are combined as **row-weighted averages** (weighted by
    each shard's ``rows_parsed``) so the merged value stays a real 0-1 rate /
    0-100 confidence. ``mapping_used`` / ``confidence_available`` OR together.
    """
    if not acc:
        out = dict(incoming)
        out["_rate_weight"] = incoming.get("rows_parsed", 0) or 0
        return out

    a_rows = acc.get("_rate_weight", acc.get("rows_parsed", 0)) or 0
    b_rows = incoming.get("rows_parsed", 0) or 0
    total_w = a_rows + b_rows

    def wavg(key: str) -> Any:
        av, bv = acc.get(key), incoming.get(key)
        if av is None and bv is None:
            return None
        if total_w == 0:  # no row weights — simple mean of present values
            present = [v for v in (av, bv) if v is not None]
            return sum(present) / len(present) if present else None
        return ((av or 0) * a_rows + (bv or 0) * b_rows) / total_w

    return {
        "tables_parsed": (acc.get("tables_parsed", 0) or 0)
        + (incoming.get("tables_parsed", 0) or 0),
        "rows_parsed": total_w,
        "rows_mapped": (acc.get("rows_mapped", 0) or 0)
        + (incoming.get("rows_mapped", 0) or 0),
        "invocation_count": (acc.get("invocation_count", 0) or 0)
        + (incoming.get("invocation_count", 0) or 0),
        "parse_success_rate": wavg("parse_success_rate"),
        "avg_confidence": wavg("avg_confidence"),
        "confidence_available": bool(acc.get("confidence_available"))
        or bool(incoming.get("confidence_available")),
        "mapping_used": bool(acc.get("mapping_used"))
        or bool(incoming.get("mapping_used")),
        "_rate_weight": total_w,
    }


def _accumulate_metering(
    merged_metering: dict[str, Any], metering: dict[str, Any]
) -> None:
    """Accumulate per-model token-metering counts into ``merged_metering``.

    Token values from Bedrock responses may be ``None``; both operands are
    coerced to ``0`` so addition never raises on a ``None`` operand (issue #337).

    The ``_table_parsing_stats`` key is NOT a token counter — summing its rates /
    averages produces impossible values (500% success rate, 496% confidence), so
    it is merged with quality-aware semantics instead.
    """
    for mk, mv in metering.items():
        if mk in _NON_ADDITIVE_METERING_KEYS:
            if mk == "_table_parsing_stats" and isinstance(mv, dict):
                merged_metering[mk] = _merge_table_parsing_stats(
                    merged_metering.get(mk) or {}, mv
                )
            elif mk in (
                "_output_truncated",
                "_time_limit_reached",
                "_time_limit_reached_earlier",
            ):
                merged_metering[mk] = bool(merged_metering.get(mk)) or bool(mv)
            elif mk == "_completeness_follow_up_turns":
                merged_metering[mk] = int(merged_metering.get(mk) or 0) + int(mv or 0)
            elif mk in _SHARD_MERGE_MARKER_KEYS:
                held = merged_metering.get(mk)
                if isinstance(held, list) and isinstance(mv, list):
                    merged_metering[mk] = held + mv
                elif held is None:
                    merged_metering[mk] = mv
            continue
        if mk not in merged_metering:
            merged_metering[mk] = dict(mv)
        else:
            for tk, tv in mv.items():
                merged_metering[mk][tk] = (merged_metering[mk].get(tk) or 0) + (tv or 0)


def _is_sparse_row(item: Any) -> bool:
    """True if ``item`` is a row object with 3+ fields and fewer than 2 values.

    Sparse is not the same as phantom. A real row can be sparse: a daily report
    row whose date was read and whose three measurements were not legible is a
    row with one value, and the date is data (#2800). Only
    :func:`_phantom_row_indices` decides that a sparse row is an artifact.
    """
    if not isinstance(item, dict) or len(item) < 3:
        return False
    non_empty = sum(1 for v in item.values() if v not in (None, "") and str(v).strip())
    return non_empty < 2


def _is_dense_row(item: Any) -> bool:
    """A row object with 3+ fields of which at least 2 hold a value."""
    return isinstance(item, dict) and len(item) >= 3 and not _is_sparse_row(item)


def _as_row_index(value: Any) -> int | None:
    """``value`` as a non-negative integer row index, or None if it is not one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _continues_row_index(row: dict, previous: Any) -> bool:
    """True if ``row`` holds nothing but the next value of a counter in ``previous``.

    A row with no value at all qualifies (it carries nothing). A row with one value
    qualifies only when that value is an integer exactly one above the same field
    of the row before it, which is the shape a model produces when it keeps
    numbering past a table's last row.
    """
    populated = [
        (k, v) for k, v in row.items() if v not in (None, "") and str(v).strip()
    ]
    if not populated:
        return True
    if len(populated) != 1 or not isinstance(previous, dict):
        return False
    key, value = populated[0]
    current, before = _as_row_index(value), _as_row_index(previous.get(key))
    return current is not None and before is not None and current == before + 1


def _phantom_row_indices(rows: Any) -> list[int]:
    """Indices of the phantom rows in ONE shard's list, judged over the whole list.

    A phantom is a made-up continuation row: when a model "continues" a table
    past its real end it appends rows that hold only the next sequential row id,
    every other column null. A row is dropped as one only when all of these hold:

    - it is sparse (:func:`_is_sparse_row`);
    - it is in the run of sparse rows at the **end** of this shard's list, which
      is where a continuation appears;
    - a dense row precedes that run in the same list, so there is a table for the
      row to continue, and a list whose rows are all sparse is left whole: that is
      the table's real shape, not a continuation of it;
    - the row's one value, if it has one, is an integer one above the same field
      of the row before it (:func:`_continues_row_index`).

    A sparse row anywhere else is kept, and so is a one-row list. Judging the list
    rather than the row is what keeps real one-value rows (#2800): the previous
    per-row rule dropped every row with fewer than two values, and a shard that
    read only the dates of a table lost all of them.

    Both the merge and :func:`_prune_phantom_rows_from_assessment` call this on
    the same shard list, which is what keeps a shard's assessment index-aligned
    with its merged data.
    """
    if not isinstance(rows, list) or not rows:
        return []
    start = len(rows)
    while start > 0 and _is_sparse_row(rows[start - 1]):
        start -= 1
    if start == len(rows) or start == 0 or not _is_dense_row(rows[start - 1]):
        return []
    phantoms: list[int] = []
    for i in range(start, len(rows)):
        if not _continues_row_index(rows[i], rows[i - 1]):
            # The run stops being a continuation here; nothing after it is
            # dropped either, so a real row is never skipped over.
            break
        phantoms.append(i)
    return phantoms


def _prune_phantom_rows_from_assessment(
    extracted_fields: dict[str, Any], assessment: dict[str, Any]
) -> None:
    """Drop assessment rows whose DATA row is a phantom, keeping index alignment.

    The merge drops phantom data rows (:func:`_phantom_row_indices`) from each
    list field, so ``merged_data[field][i]`` skips them. The per-shard assessment
    is concatenated in the same order but is NOT phantom-filtered, so without this
    the assessment would carry one row more than the merged data per phantom,
    misattributing confidence AND (now that grounding is done per-shard and reused
    via ``skip_grounded``) the bounding box of every row after it. Pruning the
    shard's assessment in lockstep here — using the SAME predicate on the SAME
    data list — means the persisted assessment lines up with the filtered merged
    data exactly. Mutates ``assessment`` in place; a no-op when the assessment
    list length doesn't match the data (defensive).
    """
    if not assessment:
        return
    for field, data_val in extracted_fields.items():
        if not isinstance(data_val, list):
            continue
        assessed = assessment.get(field)
        if not isinstance(assessed, list) or len(assessed) != len(data_val):
            # Not index-aligned (e.g. reconcile hasn't run for this field) — the
            # merge/reconcile will realign by length, so don't risk a mis-prune.
            continue
        drop = set(_phantom_row_indices(data_val))
        if drop:
            assessment[field] = [a for i, a in enumerate(assessed) if i not in drop]


def _merge_value(
    kept: Any, incoming: Any, path: str, conflicts: list[dict[str, Any]]
) -> Any:
    """Merge one shard's value for ``path`` into the value merged so far.

    The rule is the scalar rule applied at every depth, so a nested object is
    merged leaf by leaf rather than kept whole (#2803):

    - a null on either side never displaces a value: the first non-null wins;
    - two objects merge key by key, recursively;
    - two lists inside an object are concatenated in shard (page) order, the
      same rule a top-level list field gets;
    - two different non-null leaves keep the earlier shard's value and record a
      conflict naming the leaf's dotted path. The earlier shard is the one that
      covers the earlier pages, and a section's value of record (a policy
      number, a well name) is normally stated where the section starts; a later
      page that restates it differently is the exception worth reporting rather
      than the value to trust. Either way the discarded value is in the conflict
      record, so nothing is lost silently.

    ``incoming`` is never mutated and nothing it holds is shared with the result.
    """
    if incoming is None:
        return kept
    if kept is None:
        return _copy_json(incoming)
    if isinstance(kept, dict) and isinstance(incoming, dict):
        out = dict(kept)
        for key, value in incoming.items():
            out[key] = _merge_value(kept.get(key), value, f"{path}.{key}", conflicts)
        return out
    if isinstance(kept, list) and isinstance(incoming, list):
        return kept + _copy_json(incoming)
    if kept != incoming:
        conflicts.append({"field": path, "kept": kept, "discarded": incoming})
    return kept


def _copy_json(value: Any) -> Any:
    """A deep copy of a JSON-shaped value (dicts, lists and scalars)."""
    if isinstance(value, dict):
        return {k: _copy_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy_json(v) for v in value]
    return value


# --------------------------------------------------------------------------- #
# Row identity across shards (#2857)
# --------------------------------------------------------------------------- #
#: The schema extension on a top-level array property naming the field (or a
#: list of fields) that identifies one row. Mirrors
#: ``idp_common.config.schema_constants.X_AWS_IDP_ROW_KEY``; spelled here so this
#: module stays import-light.
ROW_KEY_EXTENSION = "x-aws-idp-row-key"

#: The class attribute the service sets on a shard transport model to carry the
#: class schema's row keys into the merge. The generated Pydantic model drops
#: ``x-aws-idp-*`` extensions, and both merge paths (in-process and the Step
#: Functions merge) receive the model the service built, so the model is the one
#: object both reach without a new parameter on every scheduler.
_ROW_KEYS_ATTR = "__idp_row_keys__"

#: Set on a shard transport model that carries the multi-instance detection probe
#: (#772). Same carrier as the row keys, for the same reason: both runtimes and the
#: Step Functions shard and merge steps receive the model the service built.
#: :func:`extract_one_shard` removes the probe from a shard's fields only when the
#: model carries it, so a class that declares a property of the same name (for
#: which ``augment_schema_with_probe`` adds no probe) keeps its own field.
_INSTANCE_PROBE_ATTR = "__idp_instance_probe__"

#: The response key under which a probed shard reports its own count: an ``int``,
#: or ``None`` when the shard was asked and gave no usable answer. Absent when the
#: shard was not probed, including a shard persisted before the probe reached the
#: sharded path, so "not probed" is never read as a count.
SHARD_INSTANCE_PROBE_KEY = "_shard_instance_probe"

#: The merged metering marker the service reads (and removes) after a sharded
#: merge: ``{"value", "per_shard", "shards_probed", "num_shards"}``.
MERGED_INSTANCE_PROBE_KEY = "_merged_instance_probe"

#: A normalised value held by more rows than this does not, on its own, make two
#: rows candidates for the unkeyed duplicate check (#3034). Such a value (a
#: currency, a status) says little about identity, and comparing every row that
#: holds it is what made the check quadratic. Rows that are identical in every
#: value are found by their signature regardless of this limit.
DUPLICATE_CHECK_BLOCK_LIMIT = 50

#: Seconds of the invocation the unkeyed duplicate check leaves unspent (#3034).
#: The check is advisory, and what follows the merge in the same invocation must
#: still fit: the opt-in correction pass, which does not start with less than
#: ``MIN_SECONDS + RESERVE_SECONDS`` left, and after it validation, grounding and
#: the save. So the check stops at least that long before the deadline.
DUPLICATE_CHECK_RESERVE_SECONDS = max(
    120.0, _correction_pass.MIN_SECONDS + _correction_pass.RESERVE_SECONDS
)

#: How many rows the duplicate check compares between two reads of the clock. The
#: first read is after this many rows, so a short list is always checked in full
#: (its cost is negligible) and is never reported as incomplete.
_DUPLICATE_CHECK_CLOCK_EVERY = 64

#: The most row indices one list's duplicate record lists (#3034). The record is
#: persisted in the section's metadata and in a processing issue's details, whose
#: size is bounded; ``pairs`` keeps the full count and ``rows_total`` the number
#: of rows involved.
DUPLICATE_CHECK_MAX_REPORTED_ROWS = 200


def row_keys_from_schema(schema: dict[str, Any] | None) -> dict[str, tuple[str, ...]]:
    """``{list field: key field names}`` for the top-level arrays declaring a key.

    The key is ``x-aws-idp-row-key`` on the array property: one field name, or a
    list of names for a composite key. A name the item schema does not declare
    is ignored with a warning, so a typo leaves that list unkeyed (and so under
    the duplicate check) rather than merging on a field that is never filled.
    """
    if not isinstance(schema, dict):
        return {}
    from idp_common.config.schema_utils import deref_schema

    if ROW_KEY_EXTENSION not in json.dumps(schema, default=str):
        return {}
    props = schema.get("properties") or {}
    instances = props.get("instances") if isinstance(props, dict) else None
    if (
        isinstance(instances, dict)
        and len(props) == 1
        and ROW_KEY_EXTENSION in json.dumps(instances, default=str)
    ):
        # A multi-instance class wrapped into instances[] (#715): its lists are
        # inside each instance, where the merge does not read a row key. The
        # configuration refuses this combination; say so if one gets here.
        logger.warning(
            "%s is ignored on a multi-instance class: its lists are nested in "
            "'instances', and the shard merge reads a row key only on a top-level "
            "list",
            ROW_KEY_EXTENSION,
        )
        return {}

    keys: dict[str, tuple[str, ...]] = {}
    for name, spec in (schema.get("properties") or {}).items():
        if not isinstance(spec, dict):
            continue
        declared = spec.get(ROW_KEY_EXTENSION)
        if declared is None:
            resolved = deref_schema(spec, schema)
            declared = resolved.get(ROW_KEY_EXTENSION)
        if declared is None:
            continue
        fields = (declared,) if isinstance(declared, str) else tuple(declared or ())
        fields = tuple(f for f in fields if isinstance(f, str) and f)
        resolved = deref_schema(spec, schema)
        items = deref_schema(resolved.get("items") or {}, schema)
        item_props = items.get("properties") if isinstance(items, dict) else None
        if not fields or not isinstance(item_props, dict):
            continue
        unknown = [f for f in fields if f not in item_props]
        if unknown:
            logger.warning(
                "%s on '%s' names %s, which its rows do not declare; the list is "
                "merged without a row key",
                ROW_KEY_EXTENSION,
                name,
                unknown,
            )
            continue
        keys[name] = fields
    return keys


def attach_row_keys(
    data_format: type[BaseModel], keys: dict[str, tuple[str, ...]]
) -> None:
    """Record ``keys`` on ``data_format`` for :func:`_merge_shard_results`."""
    setattr(data_format, _ROW_KEYS_ATTR, dict(keys))


def _row_keys_of(data_format: type[BaseModel]) -> dict[str, tuple[str, ...]]:
    keys = getattr(data_format, _ROW_KEYS_ATTR, None)
    return keys if isinstance(keys, dict) else {}


def attach_instance_probe(data_format: type[BaseModel]) -> None:
    """Mark ``data_format`` as carrying the multi-instance detection probe (#772)."""
    setattr(data_format, _INSTANCE_PROBE_ATTR, True)


def carries_instance_probe(data_format: Any) -> bool:
    """Whether ``data_format`` was marked by :func:`attach_instance_probe`."""
    return getattr(data_format, _INSTANCE_PROBE_ATTR, False) is True


def _take_shard_probe(
    data_format: Any, extracted_fields: Any, response: dict[str, Any]
) -> tuple[bool, int | None]:
    """Remove the probe from a freshly extracted shard; return ``(probed, value)``.

    The probe comes out of the shard's fields, and out of the shard agent's inline
    per-field assessment, before either is persisted, assessed or merged, so no
    later step sees it as a declared field. ``probed`` is False when the model
    does not carry the probe.
    """
    if not carries_instance_probe(data_format):
        return False, None
    from idp_common.extraction.instance_probe import (
        INSTANCE_PROBE_FIELD,
        pop_probe_value,
    )

    value = pop_probe_value(extracted_fields)
    inline = (response.get("metering") or {}).get("_integrated_field_assessment")
    if isinstance(inline, dict):
        inline.pop(INSTANCE_PROBE_FIELD, None)
    return True, value


def _persisted_probe(response: dict[str, Any]) -> dict[str, Any]:
    """``{"instance_probe": value}`` for a probed shard's persisted record, else {}."""
    if SHARD_INSTANCE_PROBE_KEY in response:
        return {"instance_probe": response[SHARD_INSTANCE_PROBE_KEY]}
    return {}


def _merged_instance_probe(
    results: list[tuple[Any, dict[str, Any]]],
) -> dict[str, Any] | None:
    """The section's lower-bound document count from its shards' probes (#772).

    Each probed shard answered how many documents of the class its own pages hold.
    The section holds at least the largest of those answers, so the maximum is a
    lower bound: summing would count a document that spans a shard boundary twice.
    None when no shard was probed.
    """
    per_shard: list[int | None] = []
    probed = 0
    for _data, response in results:
        if isinstance(response, dict) and SHARD_INSTANCE_PROBE_KEY in response:
            probed += 1
            value = response.get(SHARD_INSTANCE_PROBE_KEY)
            per_shard.append(value if isinstance(value, int) else None)
        else:
            per_shard.append(None)
    if not probed:
        return None
    answered = [v for v in per_shard if v is not None]
    return {
        "value": max(answered) if answered else None,
        "per_shard": per_shard,
        "shards_probed": probed,
        "num_shards": len(results),
    }


def _row_key_value(row: Any, fields: tuple[str, ...]) -> tuple[str, ...] | None:
    """The row's key, normalised, or None when any key field is empty."""
    if not isinstance(row, dict):
        return None
    out: list[str] = []
    for f in fields:
        value = row.get(f)
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        out.append(" ".join(str(value).split()).casefold())
    return tuple(out)


def _key_groups(
    rows: list[Any], fields: tuple[str, ...], origins: list[int] | None = None
) -> list[list[int]]:
    """Indices of ``rows`` grouped by row key, in order of first appearance.

    A row with an empty key is a group of its own, so it is never merged.
    """
    groups: list[list[int]] = []
    by_key: dict[tuple[str, ...], int] = {}
    for i, row in enumerate(rows):
        key = _row_key_value(row, fields)
        if key is None:
            groups.append([i])
            continue
        if key in by_key:
            groups[by_key[key]].append(i)
        else:
            by_key[key] = len(groups)
            groups.append([i])
    if origins is None:
        return groups
    # Merge only rows that different shards returned (#2857): a key one shard
    # returned more than once may be two real rows the schema's key does not tell
    # apart, so that key's rows are all kept as they are.
    split: list[list[int]] = []
    for group in groups:
        shards = [origins[i] for i in group]
        if len(group) > 1 and len(set(shards)) < len(shards):
            split.extend([i] for i in group)
        else:
            split.append(group)
    split.sort(key=lambda g: g[0])
    return split


def _merge_keyed_rows(
    field: str,
    rows: list[Any],
    origins: list[int],
    fields: tuple[str, ...],
    conflicts: list[dict[str, Any]],
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Merge the rows of one list that share a row key (#2857).

    Rows with the same key are merged field by field with :func:`_merge_value`:
    the first non-null value wins, objects merge leaf by leaf, lists inside a row
    concatenate, and a different non-null value is recorded as a conflict under
    ``<field>[<key>].<leaf>``. The merged row takes the place of the first row
    with that key. Returns ``(rows, merges)``, one merge record per key that
    combined more than one row.
    """
    merged_rows: list[Any] = []
    merges: list[dict[str, Any]] = []
    for group in _key_groups(rows, fields, origins):
        row = _copy_json(rows[group[0]])
        if len(group) > 1:
            key = {f: rows[group[0]].get(f) for f in fields}
            label = ",".join(f"{f}={key[f]}" for f in fields)
            for j in group[1:]:
                # The key fields matched once normalised; a difference in case or
                # spacing there is not a conflict.
                incoming = {k: v for k, v in rows[j].items() if k not in fields}
                row = _merge_value(row, incoming, f"{field}[{label}]", conflicts)
            merges.append(
                {
                    "field": field,
                    "key": key,
                    "rows_merged": len(group),
                    "shards": sorted({origins[j] for j in group}),
                }
            )
        merged_rows.append(row)
    return merged_rows, merges


def _scalar_items(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {}
    return {
        k: v
        for k, v in row.items()
        if not isinstance(v, (dict, list))
        and v is not None
        and not (isinstance(v, str) and not v.strip())
    }


def _normalised(value: Any) -> str:
    return " ".join(str(value).split()).casefold()


def _likely_duplicate(a: dict[str, str], b: dict[str, str]) -> bool:
    """Two rows that look like the same record: every value they both hold agrees,
    they both hold at least two, and those cover at least half of the sparser row.

    ``a`` and ``b`` hold values already normalised by :func:`_normalised`.
    """
    common = [k for k in a if k in b]
    if len(common) < 2:
        return False
    if any(a[k] != b[k] for k in common):
        return False
    return len(common) * 2 >= min(len(a), len(b))


def _duplicate_check_deadline() -> float | None:
    """When the unkeyed duplicate check must stop, or None outside Lambda."""
    from idp_common.lambda_deadline import get_lambda_deadline_epoch

    deadline = get_lambda_deadline_epoch()
    if deadline is None:
        return None
    return deadline - DUPLICATE_CHECK_RESERVE_SECONDS


def _suspected_duplicates(
    field: str,
    rows: list[Any],
    origins: list[int],
    deadline_epoch: float | None = None,
) -> dict[str, Any] | None:
    """Rows of an unkeyed list that two shards each seem to have extracted.

    Reported, never changed (#2857). Only rows from different shards are
    compared, and only rows that could be a pair are (#3034): rows identical in
    every value are grouped by a signature, and otherwise two rows are compared
    only when they share a normalised value that at most
    :data:`DUPLICATE_CHECK_BLOCK_LIMIT` rows hold. The cost is therefore about
    linear in the number of rows. A pair whose shared values are all held by more
    rows than that is not found; such values say little about identity.

    The check reads the clock every few rows and stops at ``deadline_epoch``.
    It then returns what it found so far with ``stopped_at_deadline`` and
    ``rows_checked``, so the section can say the check did not finish.
    """
    if len(set(origins)) < 2:
        return None
    items = [{k: _normalised(v) for k, v in _scalar_items(r).items()} for r in rows]
    eligible = [i for i, item in enumerate(items) if len(item) >= 2]
    signatures: dict[int, frozenset[tuple[str, str]]] = {
        i: frozenset(items[i].items()) for i in eligible
    }

    pair_count = 0
    paired_rows: set[int] = set()
    examples: list[tuple[int, int]] = []

    def _record(i: int, j: int) -> None:
        paired_rows.update((i, j))
        if len(examples) < 10:
            examples.append((i, j))

    # Rows identical in every value: counted per signature, so a large group of
    # identical rows costs its size rather than its number of pairs.
    by_signature: dict[frozenset[tuple[str, str]], list[int]] = {}
    for i in eligible:
        by_signature.setdefault(signatures[i], []).append(i)
    for members in by_signature.values():
        shards: dict[int, int] = {}
        for i in members:
            shards[origins[i]] = shards.get(origins[i], 0) + 1
        if len(shards) < 2:
            continue
        n = len(members)
        pair_count += n * (n - 1) // 2 - sum(c * (c - 1) // 2 for c in shards.values())
        paired_rows.update(members)
        for a_pos, i in enumerate(members):
            if len(examples) >= 10:
                break
            for j in members[a_pos + 1 :]:
                if origins[i] != origins[j]:
                    _record(i, j)
                    if len(examples) >= 10:
                        break

    # Every other pair shares at least one value, so rows are compared only with
    # the rows holding one of their values.
    postings: dict[tuple[str, str], list[int]] = {}
    for i in eligible:
        for entry in items[i].items():
            postings.setdefault(entry, []).append(i)

    stopped = False
    rows_checked = 0
    for position, i in enumerate(eligible):
        if (
            deadline_epoch is not None
            and position
            and position % _DUPLICATE_CHECK_CLOCK_EVERY == 0
            and time.time() >= deadline_epoch
        ):
            stopped = True
            break
        rows_checked = position + 1
        candidates: set[int] = set()
        for entry in items[i].items():
            posting = postings[entry]
            if len(posting) > DUPLICATE_CHECK_BLOCK_LIMIT:
                continue
            candidates.update(
                j
                for j in posting
                if j > i and origins[j] != origins[i] and signatures[j] != signatures[i]
            )
        for j in sorted(candidates):
            if _likely_duplicate(items[i], items[j]):
                pair_count += 1
                _record(i, j)

    if not stopped:
        rows_checked = len(eligible)
    if not pair_count and not stopped:
        return None
    found: dict[str, Any] = {
        "field": field,
        "pairs": pair_count,
        "rows": sorted(paired_rows)[:DUPLICATE_CHECK_MAX_REPORTED_ROWS],
        "examples": [list(pair) for pair in sorted(examples)],
    }
    if len(paired_rows) > DUPLICATE_CHECK_MAX_REPORTED_ROWS:
        found["rows_total"] = len(paired_rows)
    if stopped:
        found["stopped_at_deadline"] = True
        found["rows_checked"] = rows_checked
        found["rows_to_check"] = len(eligible)
    return found


def _was_time_limited(response: Any) -> bool:
    """Whether a shard's result was kept after the Lambda time limit cut it short."""
    metering = response.get("metering") if isinstance(response, dict) else None
    if not isinstance(metering, dict):
        return False
    return bool(
        metering.get("_time_limit_reached")
        or metering.get("_time_limit_reached_earlier")
    )


def _resumed_metering(metering: Any) -> dict[str, Any]:
    """A persisted shard's metering as a later invocation reuses it (#2875).

    ``_time_limit_reached`` means "this invocation is nearly spent", which is why
    the in-process merge skips escalation on it. A later invocation that loads the
    shard has its own budget, so the marker becomes
    ``_time_limit_reached_earlier``: the section still reports
    ``extraction_time_limit_reached`` and is still left to the Assessment step,
    but it escalates as usual.
    """
    out = dict(metering) if isinstance(metering, dict) else {}
    if out.pop("_time_limit_reached", False):
        out["_time_limit_reached_earlier"] = True
    return out


def _shard_page_range(response: Any) -> tuple[Any, Any]:
    """The ``(page_start, page_end)`` the scheduler attached to a shard response."""
    page_range = (
        response.get("_shard_page_range") if isinstance(response, dict) else None
    )
    if isinstance(page_range, (list, tuple)) and len(page_range) == 2:
        return page_range[0], page_range[1]
    return None, None


def _merge_shard_results(
    results: list[tuple[Any, dict[str, Any]]],
    data_format: type[BaseModel],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Merge per-shard extraction dicts into one.

    - **List fields** (by the schema's field types) are concatenated in shard
      order; a shard that returns the field as ``None`` contributes nothing.
      Phantom rows are dropped (:func:`_phantom_row_indices`: only a trailing
      row that continues a row counter past a dense row), and every drop is
      recorded in ``merged_metering["_shard_dropped_rows"]`` with the field, the
      shard and its pages, and the count.
    - **Every other field** merges by :func:`_merge_value`: the first non-null
      value wins, objects merge leaf by leaf, and two different non-null leaves
      keep the first and are recorded as a conflict under the leaf's dotted path.
    - ``merged_metering["_shard_process_trace"]`` records how many shards ran and
      their page ranges, which is what the processing report's flow reads
      (#2801). The scheduler adds the runtime and its parallelism.
    - ``merged_metering["_merged_instance_probe"]`` holds the multi-instance
      detection count when any shard was probed (#772): the largest shard answer,
      a lower bound for the section (:func:`_merged_instance_probe`).

    List membership is decided by ``data_format`` field types (not the runtime
    value) so an optional ``list | None`` returned as ``None`` by one shard and
    a list by another merges correctly rather than crashing.

    Shards must arrive in page order; both callers ensure it.

    Returns ``(merged_dict, merged_metering, conflicts)``.
    """
    list_fields = _list_valued_fields(data_format)
    row_keys = _row_keys_of(data_format)
    merged_dict: dict[str, Any] = {}
    merged_metering: dict[str, Any] = {}
    conflicts: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    page_ranges: list[dict[str, Any]] = []
    # The shard each merged list row came from, for the row-identity pass.
    origins: dict[str, list[int]] = {}

    for shard_index, (result_data, result_response) in enumerate(results):
        result_dict = result_data.model_dump(mode="json")
        page_start, page_end = _shard_page_range(result_response)
        page_ranges.append({"page_start": page_start, "page_end": page_end})
        for key, value in result_dict.items():
            is_list_field = key in list_fields or isinstance(value, list)
            if is_list_field:
                existing = merged_dict.get(key)
                if not isinstance(existing, list):
                    merged_dict[key] = []
                if isinstance(value, list):
                    drop = set(_phantom_row_indices(value))
                    kept = [v for i, v in enumerate(value) if i not in drop]
                    merged_dict[key].extend(kept)
                    origins.setdefault(key, []).extend([shard_index] * len(kept))
                    if drop:
                        dropped.append(
                            {
                                "field": key,
                                "shard": shard_index,
                                "page_start": page_start,
                                "page_end": page_end,
                                "count": len(drop),
                                # The rows themselves, so a dropped value is
                                # still recoverable from the section metadata.
                                "rows": [value[i] for i in sorted(drop)],
                            }
                        )
            else:
                merged_dict[key] = _merge_value(
                    merged_dict.get(key), value, key, conflicts
                )
        _accumulate_metering(merged_metering, result_response.get("metering", {}))

    if dropped:
        logger.info(
            "Shard merge dropped %d phantom list row(s): %s",
            sum(d["count"] for d in dropped),
            # Field, shard, pages and count only: the rows hold document content,
            # which belongs in the section metadata, not in the log.
            [{k: v for k, v in d.items() if k != "rows"} for d in dropped],
        )
        merged_metering["_shard_dropped_rows"] = dropped

    # #2857: rows several shards each extracted for the same record. A list whose
    # schema declares a row key has them merged; any other list is checked for
    # likely duplicates, which are reported and left as they are.
    merged_rows: list[dict[str, Any]] = []
    suspected: list[dict[str, Any]] = []
    duplicate_deadline = _duplicate_check_deadline()
    for key, rows in merged_dict.items():
        if not isinstance(rows, list) or len(results) < 2:
            continue
        row_origins = origins.get(key, [])
        if len(row_origins) != len(rows):
            continue
        if key in row_keys:
            merged_dict[key], merges = _merge_keyed_rows(
                key, rows, row_origins, row_keys[key], conflicts
            )
            merged_rows.extend(merges)
        else:
            found = _suspected_duplicates(key, rows, row_origins, duplicate_deadline)
            if found is not None:
                suspected.append(found)
    if merged_rows:
        logger.info(
            "Shard merge combined rows sharing a row key: %s",
            [{k: m[k] for k in ("field", "rows_merged")} for m in merged_rows],
        )
        merged_metering["_shard_merged_rows"] = merged_rows
    if suspected:
        logger.warning(
            "Shard merge found list rows that several shards each seem to have "
            "extracted (no row key declared): %s",
            [
                {k: s[k] for k in ("field", "pairs", "stopped_at_deadline") if k in s}
                for s in suspected
            ],
        )
        merged_metering["_shard_suspected_duplicate_rows"] = suspected
    if results:
        merged_metering["_shard_process_trace"] = {
            "num_shards": len(results),
            "page_ranges": page_ranges,
        }
    # #772: the shards' own document counts, reduced to a lower bound for the
    # section. Not in any shard's metering, which is persisted and summed.
    instance_probe = _merged_instance_probe(results)
    if instance_probe is not None:
        merged_metering[MERGED_INSTANCE_PROBE_KEY] = instance_probe

    return merged_dict, merged_metering, conflicts


def _merge_assessed(
    kept_data: Any, kept_assessment: Any, data: Any, assessment: Any
) -> tuple[Any, Any]:
    """Merge one shard's ``(data, assessment)`` pair the way :func:`_merge_value`
    merges the data, so each leaf's assessment comes from the shard whose value
    the merged data holds.

    Returns ``(merged_data, merged_assessment)``. The data half exists only to
    decide which shard's value won at each leaf; the caller keeps the assessment.

    - The shard whose non-null value is kept supplies the assessment of that
      leaf. When no shard has a value, the first shard to assess it does, which
      is the rule this collation used for every non-list field before (#2803).
    - Two objects recurse key by key.
    - Two lists inside an object are concatenated, as the data is, but only while
      each assessment list is index-aligned with its data list. Otherwise the
      assessment merged so far is kept, so the rows it covers stay aligned and
      the rows after it carry no confidence entry at all, rather than a
      misaligned list scoring the wrong rows. Nothing fills them in later:
      ``reconcile_assessment_to_data`` pads only top-level list fields and does
      not look inside an object.
    """
    if data is None:
        if kept_data is None:
            # No shard has a value yet: the first shard to assess it supplies it.
            return None, (
                kept_assessment if kept_assessment is not None else assessment
            )
        return kept_data, kept_assessment
    if kept_data is None:
        return _copy_json(data), assessment
    if isinstance(kept_data, dict) and isinstance(data, dict):
        kept_a = kept_assessment if isinstance(kept_assessment, dict) else {}
        new_a = assessment if isinstance(assessment, dict) else {}
        if not kept_a and not new_a:
            return _merge_value(kept_data, data, "", []), kept_assessment
        out_data = dict(kept_data)
        out_a = dict(kept_a)
        for key in list(dict.fromkeys([*data, *new_a])):
            merged_d, merged_a = _merge_assessed(
                kept_data.get(key), kept_a.get(key), data.get(key), new_a.get(key)
            )
            out_data[key] = merged_d
            if merged_a is None:
                out_a.pop(key, None)
            else:
                out_a[key] = merged_a
        return out_data, out_a
    if isinstance(kept_data, list) and isinstance(data, list):
        aligned = (
            isinstance(kept_assessment, list)
            and len(kept_assessment) == len(kept_data)
            and isinstance(assessment, list)
            and len(assessment) == len(data)
        )
        merged_list = kept_data + data
        if aligned:
            return merged_list, kept_assessment + assessment
        return merged_list, kept_assessment
    # Two non-null values: the data keeps the first (a conflict), so does this.
    return kept_data, kept_assessment


def merge_assessment_dicts(
    shard_assessments: list[dict[str, Any]],
    list_fields: set[str],
    shard_data: list[dict[str, Any] | None] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Collate per-shard assessment dicts into one section-level assessment.

    Mirrors :func:`_merge_shard_results` so the per-field assessment aligns with
    the merged extraction data:

    - **List-valued fields** (e.g. ``Transactions``) have their per-item
      assessment arrays concatenated in page order — the same order the data
      list items are concatenated — so ``explainability_info[0]["Transactions"][i]``
      lines up with ``inference_result["Transactions"][i]``.
    - **Scalar/group fields**, when ``shard_data`` is given (one extracted-fields
      dict per assessment, in the same order), take each leaf's assessment from
      the shard whose value the merged data kept (:func:`_merge_assessed`). A
      nested object is merged leaf by leaf, so its leaves can come from
      different shards, and the assessment has to follow them.
    - Without ``shard_data`` a scalar/group field takes the FIRST shard that
      assessed it.

    ``shard_assessments`` must already be ordered by ``page_start`` (the caller
    sorts). Each element is the ``{"assessment": {...}, "alerts": [...],
    "page_start": int, "page_end": int}`` dict produced by ``extract_one_shard``.
    Returns ``(merged_assessment, merged_alerts)``.
    """
    merged_assessment: dict[str, Any] = {}
    merged_alerts: list[dict[str, Any]] = []
    merged_data: dict[str, Any] = {}

    for index, shard in enumerate(shard_assessments):
        assessment = shard.get("assessment") or {}
        merged_alerts.extend(shard.get("alerts") or [])
        data = shard_data[index] if shard_data is not None else None
        data = data if isinstance(data, dict) else None
        # Every field this shard assessed, then (data-guided only) every field it
        # holds a value for without assessing it: the data merge keeps that value,
        # so the assessment of an earlier shard's null must not stay attached to it.
        keys = list(assessment)
        if data is not None:
            keys += [k for k in data if k not in assessment]
        for key in keys:
            value = assessment.get(key)
            is_list_field = key in list_fields or isinstance(value, list)
            if data is not None and isinstance(data.get(key), list):
                is_list_field = True
            if is_list_field:
                if key not in assessment:
                    continue
                existing = merged_assessment.get(key)
                if not isinstance(existing, list):
                    merged_assessment[key] = []
                if isinstance(value, list):
                    merged_assessment[key].extend(value)
            elif data is not None:
                merged_data[key], merged = _merge_assessed(
                    merged_data.get(key),
                    merged_assessment.get(key),
                    data.get(key),
                    value,
                )
                if merged is None:
                    merged_assessment.pop(key, None)
                else:
                    merged_assessment[key] = merged
            elif key not in merged_assessment:
                # Scalar/group: first shard to assess it wins.
                merged_assessment[key] = value

    return merged_assessment, merged_alerts


# A shard payload is the dict produced by ExtractionService._build_shard_payloads:
#   {"content": <prompt content blocks>, "page_start": int, "page_end": int,
#    "total_pages": int}
ShardPayload = dict[str, Any]

# A shard runner takes (shard_index, total_shards, payload, **kwargs) and returns
# an awaitable of (data_format instance, response-with-metering dict). Injecting
# it keeps extract_one_shard decoupled from strands for testing.
ShardRunner = Callable[..., Awaitable[tuple[BaseModel, dict[str, Any]]]]

# An assess runner takes (extracted_fields, payload) and returns an awaitable of
# ``{"assessment": {...}, "alerts": [...], "metering": {...}}`` (or None to skip).
# Injected by ExtractionService so runtime.py stays free of the assessment stack.
AssessRunner = Callable[..., Awaitable["dict[str, Any] | None"]]


# --------------------------------------------------------------------------- #
# Per-shard persistence
# --------------------------------------------------------------------------- #
@runtime_checkable
class ShardPersistence(Protocol):
    """Persistence backend for per-shard extraction results.

    Implementations must be idempotent: ``load`` returns a previously persisted
    result (or ``None``) and ``save`` overwrites the deterministic key. Keys are
    derived from ``(section_id, page_start, page_end)`` so a re-run of the same
    shard maps to the same object — this is what lets both asyncio re-entry and
    SFN iteration retry "skip completed shards".
    """

    def load(self, section_id: str, page_start: int, page_end: int) -> dict | None: ...

    def save(
        self, section_id: str, page_start: int, page_end: int, result: dict
    ) -> None: ...


def shard_persistence_section_id(class_label: str, page_ids: Iterable[Any]) -> str:
    """The ``section_id`` a section's per-shard results are keyed under.

    **Not the section's own ``section_id``.** Classification numbers sections by
    ordinal (``"0"``, ``"1"``, …), which is not stable across a reclassify, so
    shard keys use a value derived from the section's content instead:
    ``{class_label}_{first_page}_{last_page}``.

    This is the ONE definition. ``ExtractionService._persist_section_id`` and both
    cleanup callers go through it, because when the cleanup side built the prefix
    from the raw ordinal instead it addressed a prefix nothing had ever been
    written to, and so deleted nothing while reporting success.
    """
    numbered = sorted(int(page_id) for page_id in page_ids)
    if not numbered:
        raise ValueError(
            f"Cannot derive a shard persistence id for class {class_label!r}: the "
            "section carries no page ids."
        )
    return f"{class_label}_{numbered[0]}_{numbered[-1]}"


def shard_results_prefix(execution_arn: str, persist_section_id: str) -> str:
    """The S3 prefix every shard result for one section lives under.

    ``persist_section_id`` must come from :func:`shard_persistence_section_id`.
    :func:`shard_result_key` is built ON this, so the prefix a cleanup lists and
    the prefix a shard is written to cannot diverge by construction rather than
    by agreement between two format strings.
    """
    safe_arn = (execution_arn or "local").replace(":", "_").replace("/", "_")
    return f"checkpoints/{safe_arn}/{persist_section_id}/shards/"


def shard_result_key(
    execution_arn: str, section_id: str, page_start: int, page_end: int
) -> str:
    """Deterministic S3 key for one shard's result.

    Extends the existing whole-section checkpoint convention
    (``checkpoints/{safe_arn}/{section_id}/extraction_state.json``) with a
    ``shards/`` subkey so per-shard results live alongside it.

    ``section_id`` here is the shard-persistence id from
    :func:`shard_persistence_section_id`, not the section's ordinal id.
    """
    prefix = shard_results_prefix(execution_arn, section_id)
    return f"{prefix}shard_{page_start}_{page_end}.json"


def failed_attempts_key(
    execution_arn: str, section_id: str, page_start: int, page_end: int
) -> str:
    """S3 key of the usage ledger for one shard's failed attempts (#2544).

    Beside :func:`shard_result_key` under the same prefix, so the cleanup that
    lists that prefix removes it too, and named so it can never be read as a
    shard result.
    """
    prefix = shard_results_prefix(execution_arn, section_id)
    return f"{prefix}failed_attempts_{page_start}_{page_end}.json"


class NoopShardPersistence:
    """No-op persistence (used by standalone/notebook runs with no S3)."""

    def load(self, section_id: str, page_start: int, page_end: int) -> dict | None:
        return None

    def save(
        self, section_id: str, page_start: int, page_end: int, result: dict
    ) -> None:
        return None

    def record_failed_attempt(
        self, section_id: str, page_start: int, page_end: int, metering: dict
    ) -> None:
        return None

    def load_failed_attempts(
        self, section_id: str, page_start: int, page_end: int
    ) -> list[dict]:
        return []


class S3ShardPersistence:
    """Idempotent per-shard result persistence in S3.

    Stores ``{"extracted_fields": {...}, "metering": {...}, "page_start": int,
    "page_end": int, "timestamp": str}`` at :func:`shard_result_key`, plus
    ``instance_probe`` (an int or null) for a shard that carried the
    multi-instance detection probe (#772). ``load`` returns that dict (or ``None``
    if absent / unreadable).
    """

    def __init__(self, bucket: str, execution_arn: str, s3_client: Any | None = None):
        self.bucket = bucket
        self.execution_arn = execution_arn
        self._s3 = s3_client

    @property
    def s3(self):  # lazy boto3 client
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3")
        return self._s3

    def load(self, section_id: str, page_start: int, page_end: int) -> dict | None:
        key = shard_result_key(self.execution_arn, section_id, page_start, page_end)
        try:
            resp = self.s3.get_object(Bucket=self.bucket, Key=key)
            data = json.loads(resp["Body"].read().decode("utf-8"))
            logger.info(
                "Loaded completed shard result from s3://%s/%s", self.bucket, key
            )
            return data
        except Exception as e:  # noqa: BLE001 - NoSuchKey or transient: treat as miss
            name = type(e).__name__
            if name not in ("NoSuchKey", "ClientError", "404"):
                logger.warning("Shard result load failed (treating as miss): %s", e)
            return None

    def save(
        self, section_id: str, page_start: int, page_end: int, result: dict
    ) -> None:
        import time

        key = shard_result_key(self.execution_arn, section_id, page_start, page_end)
        body = dict(result)
        body.setdefault("page_start", page_start)
        body.setdefault("page_end", page_end)
        body.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        try:
            self.s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=json.dumps(body, default=str).encode("utf-8"),
                ContentType="application/json",
            )
            logger.info("Saved shard result to s3://%s/%s", self.bucket, key)
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to save shard result: %s", e)

    def _read_failed_attempts(
        self, section_id: str, page_start: int, page_end: int
    ) -> list[dict] | None:
        """The ledger's attempts; ``[]`` when there is none; ``None`` when unreadable."""
        key = failed_attempts_key(self.execution_arn, section_id, page_start, page_end)
        try:
            resp = self.s3.get_object(Bucket=self.bucket, Key=key)
            data = json.loads(resp["Body"].read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 - classified below
            code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
            if type(e).__name__ == "NoSuchKey" or code in ("NoSuchKey", "404"):
                return []
            logger.warning(
                "Could not read the failed-attempt usage at s3://%s/%s: %s",
                self.bucket,
                key,
                e,
            )
            return None
        attempts = data.get("attempts") if isinstance(data, dict) else None
        return [a for a in attempts or [] if isinstance(a, dict)]

    def load_failed_attempts(
        self, section_id: str, page_start: int, page_end: int
    ) -> list[dict]:
        """The usage recorded for this shard's earlier failed attempts, or ``[]``."""
        return self._read_failed_attempts(section_id, page_start, page_end) or []

    def record_failed_attempt(
        self, section_id: str, page_start: int, page_end: int, metering: dict
    ) -> None:
        """Append one failed attempt's usage to this shard's ledger.

        Read-modify-write of one object: a shard's attempts run one at a time (the
        Step Functions retry, or the next in-process retry of the section), so no
        two writers race on it. Best effort, like :meth:`save`: losing the ledger
        loses the record of the spend, never the extraction.
        """
        import time

        key = failed_attempts_key(self.execution_arn, section_id, page_start, page_end)
        attempts = self._read_failed_attempts(section_id, page_start, page_end)
        if attempts is None:
            # Writing now would replace the attempts already recorded with this one.
            logger.warning(
                "Not recording failed-attempt usage for shard pages %d-%d: the "
                "existing record could not be read, and overwriting it would lose it",
                page_start,
                page_end,
            )
            return
        attempts.append(
            {
                "metering": metering,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )
        try:
            self.s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=json.dumps({"attempts": attempts}, default=str).encode("utf-8"),
                ContentType="application/json",
            )
            logger.info(
                "Recorded failed-attempt usage for shard pages %d-%d at s3://%s/%s",
                page_start,
                page_end,
                self.bucket,
                key,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to record failed-attempt usage: %s", e)


# --------------------------------------------------------------------------- #
# Usage of failed shard attempts (#2544)
# --------------------------------------------------------------------------- #
def _record_failed_attempt_usage(
    persistence: Any,
    section_id: str,
    page_start: int,
    page_end: int,
    error: BaseException,
) -> None:
    """Record the usage ``error`` carries, if any, in this shard's ledger."""
    from idp_common.utils.metering import failure_metering

    record = getattr(persistence, "record_failed_attempt", None)
    if record is None:
        return
    metering = failure_metering(error)
    if not metering:
        return
    try:
        record(section_id, page_start, page_end, metering)
    except Exception as e:  # noqa: BLE001 - must never mask the shard's own error
        logger.warning("Could not record failed-attempt usage: %s", e)


def _add_failed_attempt_usage(
    response: dict[str, Any],
    persistence: Any,
    section_id: str,
    page_start: int,
    page_end: int,
) -> None:
    """Add every recorded failed attempt's usage to ``response["metering"]``."""
    load = getattr(persistence, "load_failed_attempts", None)
    if load is None:
        return
    try:
        attempts = load(section_id, page_start, page_end)
    except Exception as e:  # noqa: BLE001 - a missing record costs metering only
        logger.warning("Could not load failed-attempt usage: %s", e)
        return
    if not attempts:
        return
    metering = response.setdefault("metering", {})
    for attempt in attempts:
        spent = attempt.get("metering")
        if isinstance(spent, dict):
            _accumulate_metering(metering, spent)
    logger.info(
        "Added the usage of %d failed earlier attempt(s) to shard pages %d-%d",
        len(attempts),
        page_start,
        page_end,
    )


# --------------------------------------------------------------------------- #
# Shard primitive — the single body used by BOTH asyncio and SFN
# --------------------------------------------------------------------------- #
async def extract_one_shard(
    *,
    shard_index: int,
    total_shards: int,
    payload: ShardPayload,
    model_id: str,
    data_format: type[BaseModel],
    config: IDPConfig,
    section_id: str,
    context: str = "Extraction",
    max_retries: int = 7,
    connect_timeout: float = 10.0,
    read_timeout: float = AGENT_READ_TIMEOUT_SECONDS,
    max_tokens: int | None = None,
    checkpoint_callback: Any | None = None,
    custom_instruction: str | None = None,
    persistence: ShardPersistence | None = None,
    shard_runner: ShardRunner | None = None,
    assess_runner: "AssessRunner | None" = None,
    schema_validator: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run ONE shard's agent (or load a previously-completed result).

    Idempotent: if ``persistence`` already holds a complete result for this
    shard's page range, it is loaded and returned **without re-inferring**. This
    is the same function that the asyncio scheduler (:class:`InProcessRuntime`)
    runs as a task body AND that the SFN Distributed Map runs per iteration.

    When ``assess_runner`` is provided (integrated-assessment feature), a
    confidence/bbox assessment is run over THIS shard's pages right after its
    extraction (or carried from the persisted result on a cache hit), so
    assessment inherits the same per-shard scaling + idempotent resume as
    extraction. The per-shard assessment + alerts are persisted alongside the
    extracted fields and also returned inside ``response["_shard_assessment"]``
    for the merge step to collate (tuple arity is unchanged so existing callers
    and tests are unaffected). ``assess_runner`` stays injected (not imported)
    so this module remains free of the assessment/strands stack.

    Returns ``(extracted_fields_dict, response_with_metering)`` so callers that
    persist/serialise (SFN) don't need the live Pydantic instance.
    """
    page_start = payload["page_start"]
    page_end = payload["page_end"]

    # B5 — two-phase resume. A shard persists in two steps: (1) extraction alone
    # (``assessment_pending: True``) the moment the expensive agent loop finishes,
    # then (2) the complete record after assessment. So a shard Lambda that dies
    # DURING assessment (e.g. a slow confidence model) resumes on retry by REUSING
    # the persisted extraction and re-running ONLY assessment — the costly agent
    # loop is never repeated. ``cached_extraction`` carries the reused extraction
    # into the assessment phase below.
    cached_extraction: dict[str, Any] | None = None
    if persistence is not None:
        cached = persistence.load(section_id, page_start, page_end)
        if cached and cached.get("extracted_fields") is not None:
            assessment_done = cached.get("assessment") is not None or not cached.get(
                "assessment_pending", False
            )
            # Fully complete (extraction + assessment, or no assessment expected)
            # → skip entirely. This is the original fast path.
            if assessment_done or assess_runner is None:
                logger.info(
                    "Skipping shard %d/%d (pages %d-%d): complete result already "
                    "persisted",
                    shard_index + 1,
                    total_shards,
                    page_start,
                    page_end,
                )
                hit_response: dict[str, Any] = {
                    "metering": _resumed_metering(cached.get("metering", {}))
                }
                if "instance_probe" in cached:
                    hit_response[SHARD_INSTANCE_PROBE_KEY] = cached["instance_probe"]
                if cached.get("assessment") is not None:
                    hit_response["_shard_assessment"] = {
                        "assessment": cached.get("assessment"),
                        "alerts": cached.get("alerts", []),
                        "page_start": page_start,
                        "page_end": page_end,
                    }
                return cached["extracted_fields"], hit_response
            # Extraction done but assessment did NOT finish (a prior attempt timed
            # out mid-assessment) → reuse the extraction, re-run assessment only.
            logger.info(
                "Resuming shard %d/%d (pages %d-%d): extraction already persisted; "
                "re-running assessment only (prior attempt did not complete it)",
                shard_index + 1,
                total_shards,
                page_start,
                page_end,
            )
            cached_extraction = cached

    # Deterministic fault-injection hook (Phase 3 resume proof). When
    # EXTRACTION_FORCE_FAIL_SHARDS lists a 0-based page_start (comma-separated)
    # the chosen shard fails ONCE: on its first attempt it writes a "fail marker"
    # to persistence and raises; on a later SFN retry the marker is present so it
    # proceeds normally. This makes the *whole section's* first attempt fail
    # (some other shards complete + persist), and the SFN retry then loads those
    # completed shards from S3 and re-runs only the previously-failed one —
    # proving per-shard resume. Safe no-op unless the env var is set.
    _force = os.environ.get("EXTRACTION_FORCE_FAIL_SHARDS", "").strip()
    if _force and persistence is not None:
        fail_starts = {int(x) for x in _force.split(",") if x.strip().isdigit()}
        if page_start in fail_starts:
            marker = persistence.load(section_id, page_start, -page_end - 1)
            if marker is None:
                logger.warning(
                    "FORCED shard failure (test hook) for pages %d-%d — writing "
                    "fail marker so the SFN retry can resume it",
                    page_start,
                    page_end,
                )
                persistence.save(
                    section_id,
                    page_start,
                    -page_end - 1,
                    {"forced_fail": True, "extracted_fields": None},
                )
                raise RuntimeError(
                    f"Injected shard failure for pages {page_start}-{page_end} "
                    "(EXTRACTION_FORCE_FAIL_SHARDS)"
                )
            logger.warning(
                "Forced-fail shard pages %d-%d retrying after marker — proceeding",
                page_start,
                page_end,
            )

    response: dict[str, Any]
    if cached_extraction is not None:
        # B5 resume: reuse the persisted extraction; do NOT re-run the agent.
        extracted_fields = cached_extraction["extracted_fields"]
        # A later invocation reusing the persisted extraction: not nearly spent
        # itself (#2875), so the in-shard assessment and escalation run.
        response = {
            "metering": _resumed_metering(cached_extraction.get("metering", {}))
        }
        if "instance_probe" in cached_extraction:
            response[SHARD_INSTANCE_PROBE_KEY] = cached_extraction["instance_probe"]
    else:
        if shard_runner is None:
            raise ValueError(
                "extract_one_shard requires a shard_runner (the strands-backed agent "
                "callable). Callers in idp_common pass agentic_idp.default_shard_runner; "
                "tests inject a fake. This keeps runtime.py strands-free."
            )
        try:
            data, response = await shard_runner(
                shard_index=shard_index,
                total_shards=total_shards,
                payload=payload,
                model_id=model_id,
                data_format=data_format,
                config=config,
                context=context,
                max_retries=max_retries,
                connect_timeout=connect_timeout,
                read_timeout=read_timeout,
                max_tokens=max_tokens,
                checkpoint_callback=checkpoint_callback,
                custom_instruction=custom_instruction,
                # Opaque to this module (strands-free): the in-loop full-schema
                # check the in-process path has always had. Without it a shard had
                # ONLY the Pydantic guard, and once scalar leaves became nullable
                # (#782) a shard returning nulls had no self-correction round.
                schema_validator=schema_validator,
            )
        except Exception as e:
            # #2544: the attempt failed after the model had answered some of its
            # calls, and that usage rides on the exception (#1923). A failed step
            # returns no output, so it is recorded here, under this shard, and the
            # attempt that completes the shard adds it to the shard's metering.
            _record_failed_attempt_usage(
                persistence, section_id, page_start, page_end, e
            )
            raise
        extracted_fields = data.model_dump(mode="json")
        # #772: the multi-instance detection probe, removed before anything
        # persists, assesses or merges the shard. A record persisted without
        # ``instance_probe`` reads as "not probed" on a later resume.
        probed, probe_value = _take_shard_probe(data_format, extracted_fields, response)
        if probed:
            response[SHARD_INSTANCE_PROBE_KEY] = probe_value
        # Earlier failed attempts of this shard, folded in once, here, where the
        # agent actually ran: a resumed or skipped shard reuses persisted metering
        # that already holds them.
        _add_failed_attempt_usage(
            response, persistence, section_id, page_start, page_end
        )

        # B5 — Persist the EXTRACTION checkpoint before assessment runs, flagged
        # ``assessment_pending`` so a crash during the (potentially slow) assessment
        # phase lets the retry skip the agent loop and re-run assessment only. Only
        # when a separate assessment pass is expected (assess_runner set); integrated
        # mode already carries confidence inline so there is nothing to defer.
        if persistence is not None and assess_runner is not None:
            persistence.save(
                section_id,
                page_start,
                page_end,
                {
                    "extracted_fields": extracted_fields,
                    "metering": response.get("metering", {}),
                    "assessment_pending": True,
                    **_persisted_probe(response),
                },
            )

    # In-shard assessment (integrated-assessment feature). Runs over THIS shard's
    # pages/values only, so it scales the same way extraction does. Best-effort:
    # an assessment failure must never fail the shard's extraction.
    shard_assessment: dict[str, Any] | None = None
    time_limited = bool((response.get("metering") or {}).get("_time_limit_reached"))
    if assess_runner is not None and time_limited:
        # #2875: the Lambda time limit cut this shard's agent short, so there is
        # no time left in this invocation for a confidence pass. The shard keeps
        # no assessment and the section's confidence is left to the Assessment
        # step (``collate_shard_assessments`` refuses a section with an unscored
        # shard).
        logger.warning(
            "Skipping in-shard assessment for pages %d-%d: the time limit cut its "
            "extraction short",
            page_start,
            page_end,
        )
    elif assess_runner is not None:
        try:
            assess_out = await assess_runner(
                extracted_fields=extracted_fields,
                payload=payload,
            )
            if assess_out is not None:
                shard_assessment = {
                    "assessment": assess_out.get("assessment", {}),
                    "alerts": assess_out.get("alerts", []),
                    "split_stats": assess_out.get("split_stats"),
                    "page_start": page_start,
                    "page_end": page_end,
                }
                _accumulate_metering(
                    response.setdefault("metering", {}),
                    assess_out.get("metering", {}),
                )
        except Exception as e:  # noqa: BLE001 - assessment is advisory
            logger.warning(
                "In-shard assessment failed for pages %d-%d (keeping extraction): %s",
                page_start,
                page_end,
                e,
            )
    else:
        # Integrated-assessment mode: the extraction agent emitted per-field
        # confidence/bbox INLINE (one inference, no second pass). The shard
        # runner surfaced it in the response metering; lift it into the same
        # _shard_assessment slot so collation/reconcile/grounding are identical
        # to separate mode. Pop it out of metering so it doesn't leak downstream.
        inline = (response.get("metering") or {}).pop(
            "_integrated_field_assessment", None
        )
        if inline:
            # The same lockstep prune the separate-mode assess runner applies:
            # the merge drops this shard's phantom data rows, so their inline
            # assessment rows must go too or every later row shifts by one.
            if isinstance(inline, dict) and isinstance(extracted_fields, dict):
                _prune_phantom_rows_from_assessment(extracted_fields, inline)
            shard_assessment = {
                "assessment": inline,
                "alerts": [],
                "page_start": page_start,
                "page_end": page_end,
            }

    if persistence is not None:
        persisted: dict[str, Any] = {
            "extracted_fields": extracted_fields,
            "metering": response.get("metering", {}),
            **_persisted_probe(response),
        }
        if shard_assessment is not None:
            persisted["assessment"] = shard_assessment["assessment"]
            persisted["alerts"] = shard_assessment["alerts"]
            if shard_assessment.get("split_stats"):
                persisted["split_stats"] = shard_assessment["split_stats"]
        persistence.save(section_id, page_start, page_end, persisted)

    if shard_assessment is not None:
        response["_shard_assessment"] = shard_assessment

    return extracted_fields, response


# --------------------------------------------------------------------------- #
# Merge primitive — public wrapper over the single merge implementation
# --------------------------------------------------------------------------- #
def merge_shard_results(
    shard_results: list[tuple[Any, dict[str, Any]]],
    data_format: type[BaseModel],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Merge per-shard results into one section result.

    Thin, stable public wrapper over the pure ``_merge_shard_results`` so the
    merge logic has exactly one implementation (``agentic_idp`` re-exports it).
    ``shard_results`` is a list of ``(data_format_instance,
    response_with_metering)`` tuples (the same shape the in-process scheduler
    collects). Returns ``(merged_dict, merged_metering, conflicts)``.
    """
    return _merge_shard_results(shard_results, data_format)


def merge_shard_dicts(
    shard_dicts: list[dict[str, Any]],
    data_format: type[BaseModel],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Merge per-shard results given plain dicts (the SFN path).

    The Distributed Map persists/returns each shard as
    ``{"extracted_fields": {...}, "metering": {...}, "page_start": int, ...}``.
    This validates each into ``data_format`` and reuses :func:`merge_shard_results`
    so the SFN path and the in-process path share one merge implementation.
    Shards are sorted by ``page_start`` so list fields concatenate in page order
    regardless of completion order.
    """
    ordered = sorted(shard_dicts, key=lambda d: d.get("page_start", 0))
    tuples = []
    for d in ordered:
        response: dict[str, Any] = {
            "metering": d.get("metering", {}),
            "_shard_page_range": [d.get("page_start", 0), d.get("page_end", 0)],
        }
        if "instance_probe" in d:
            response[SHARD_INSTANCE_PROBE_KEY] = d["instance_probe"]
        if d.get("assessment") is not None:
            response["_shard_assessment"] = {
                "assessment": d.get("assessment"),
                "alerts": d.get("alerts", []),
                "split_stats": d.get("split_stats"),
                "page_start": d.get("page_start", 0),
                "page_end": d.get("page_end", 0),
            }
        tuples.append((data_format(**d["extracted_fields"]), response))
    merged_dict, merged_metering, conflicts = merge_shard_results(tuples, data_format)
    # Collate in-shard assessments into metering (parity with _finalize_merge) so
    # the SFN merge step surfaces explainability_info exactly like the in-process
    # path. No-op when no shard carried an assessment.
    collated = collate_shard_assessments(tuples, data_format)
    if collated is not None:
        merged_assessment, merged_alerts = collated
        merged_metering["_merged_assessment"] = merged_assessment
        merged_metering["_merged_assessment_alerts"] = merged_alerts
        # The shards' own alerts, concatenated: each row index counts from its
        # shard's first row (upstream #813), so nothing may match them against
        # the merged data by path (#1527).
        merged_metering["_merged_assessment_alerts_shard_local"] = True
        agg_split = _aggregate_shard_split_stats(tuples)
        if agg_split is not None:
            merged_metering["_merged_assessment_split_stats"] = agg_split
    return merged_dict, merged_metering, conflicts


# --------------------------------------------------------------------------- #
# Runtime interface + implementations
# --------------------------------------------------------------------------- #
class ExtractionRuntime(abc.ABC):
    """Pluggable scheduler over the shard primitives. Subclasses only decide
    *how* shards are scheduled; they all call :func:`extract_one_shard` +
    :func:`merge_shard_results` so behaviour cannot diverge."""

    name: str = "abstract"

    @abc.abstractmethod
    async def run(
        self,
        *,
        shard_payloads: list[ShardPayload],
        model_id: str,
        data_format: type[BaseModel],
        config: IDPConfig,
        section_id: str,
        context: str = "Extraction",
        max_retries: int = 7,
        connect_timeout: float = 10.0,
        read_timeout: float = AGENT_READ_TIMEOUT_SECONDS,
        max_tokens: int | None = None,
        checkpoint_callback: Any | None = None,
        custom_instruction: str | None = None,
        persistence: ShardPersistence | None = None,
        shard_runner: ShardRunner | None = None,
        assess_runner: AssessRunner | None = None,
        schema_validator: Any | None = None,
    ) -> tuple[BaseModel, dict[str, Any]]:
        """Run all shards and return ``(merged data_format instance, response)``."""
        raise NotImplementedError


class InProcessRuntime(ExtractionRuntime):
    """Default runtime: asyncio.gather + semaphore over :func:`extract_one_shard`.

    Identical observable behaviour to the historical
    ``concurrent_structured_output_async`` — used by notebook / CLI / single
    Lambda. Sharding fully works here with no SFN dependency.
    """

    name = "in_process"

    def __init__(self, max_parallelism: int):
        self.max_parallelism = max(1, int(max_parallelism))

    async def run(
        self,
        *,
        shard_payloads: list[ShardPayload],
        model_id: str,
        data_format: type[BaseModel],
        config: IDPConfig,
        section_id: str,
        context: str = "Extraction",
        max_retries: int = 7,
        connect_timeout: float = 10.0,
        read_timeout: float = AGENT_READ_TIMEOUT_SECONDS,
        max_tokens: int | None = None,
        checkpoint_callback: Any | None = None,
        custom_instruction: str | None = None,
        persistence: ShardPersistence | None = None,
        shard_runner: ShardRunner | None = None,
        assess_runner: AssessRunner | None = None,
        schema_validator: Any | None = None,
    ) -> tuple[BaseModel, dict[str, Any]]:
        total_shards = len(shard_payloads)
        logger.info(
            "InProcessRuntime: %d shard(s), parallelism %d, ranges %s",
            total_shards,
            self.max_parallelism,
            [(p["page_start"], p["page_end"]) for p in shard_payloads],
        )
        semaphore = asyncio.Semaphore(self.max_parallelism)

        async def _run_one(i: int, payload: ShardPayload):
            async with semaphore:
                fields, response = await extract_one_shard(
                    shard_index=i,
                    total_shards=total_shards,
                    payload=payload,
                    model_id=model_id,
                    data_format=data_format,
                    config=config,
                    section_id=section_id,
                    context=context,
                    max_retries=max_retries,
                    connect_timeout=connect_timeout,
                    read_timeout=read_timeout,
                    max_tokens=max_tokens,
                    checkpoint_callback=checkpoint_callback,
                    custom_instruction=custom_instruction,
                    persistence=persistence,
                    shard_runner=shard_runner,
                    assess_runner=assess_runner,
                    schema_validator=schema_validator,
                )
                # The merge records each shard's pages in its trace and in any
                # dropped-row record; the response carries them to it. Not in
                # metering, which is persisted and summed.
                response["_shard_page_range"] = [
                    payload["page_start"],
                    payload["page_end"],
                ]
                # Re-hydrate into a model instance for the shared merge helper.
                return data_format(**fields), response

        results = await _gather_shards(
            [_run_one(i, p) for i, p in enumerate(shard_payloads)]
        )
        return _finalize_merge(
            results,
            data_format,
            trace={"runtime": self.name, "max_parallelism": self.max_parallelism},
        )


async def _gather_shards(coroutines: list[Awaitable[Any]]) -> list[Any]:
    """Run the shards concurrently and return their results in shard order.

    A failure that a retry cannot fix ends the section at once: the shards still
    running are cancelled and that error is raised, as a plain ``gather`` did, so
    the section is classified by it (a content-filter block fails only this section,
    an input overflow is not retried) and no sibling keeps spending on a section
    that has already failed.

    A transient failure — a throttle that outlasted the ladder, or the agent stopped
    by the Lambda deadline — lets the shards still running finish first (#2544).
    With a plain ``gather`` they were cancelled, and recorded neither their result
    nor the usage of their own failed attempt; one deadline is shared by every
    shard, so a deadline stop reaches all of them at about the same moment. A shard
    that finishes is persisted, so the Step Functions retry skips it. The first
    transient failure in time is then raised, unless a later shard failed in a way
    a retry cannot fix, in which case that one is.
    """
    from idp_common.utils.transient_errors import is_transient_error

    tasks = [asyncio.ensure_future(c) for c in coroutines]
    pending = set(tasks)
    first_transient: BaseException | None = None
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_EXCEPTION
            )
            for task in done:
                if task.cancelled():
                    continue
                error = task.exception()
                if error is None:
                    continue
                if not is_transient_error(error):
                    raise error
                if first_transient is None:
                    first_transient = error
    finally:
        for task in pending:
            task.cancel()
    if first_transient is not None:
        raise first_transient
    return [task.result() for task in tasks]


def collate_shard_assessments(
    results: list[tuple[Any, dict[str, Any]]],
    data_format: type[BaseModel],
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """Pull per-shard ``_shard_assessment`` off the responses and collate them.

    Returns ``(merged_assessment, merged_alerts)`` page-ordered, or ``None`` when
    there is no assessment to collate. Shared by the in-process and SFN merge
    paths so collation has one implementation.

    ⚠️ **It refuses to collate a gap.** :func:`merge_assessment_dicts`
    concatenates the list-field assessments of the shards that HAVE one, in page
    order, and nothing pads for a shard that has none — so if a middle shard went
    unassessed while its neighbours did not, the later shards' per-row confidence
    lands on the earlier shard's data rows. ``reconcile_assessment_to_data``
    cannot repair that: it only truncates or pads at the TAIL, so the lengths
    agree and every row in between is confidently wrong. Emitting it is also
    self-perpetuating, because the standalone Assessment step skips a section
    that already carries ``explainability_info``.

    So when any shard that contributed list rows produced no assessment, this
    returns ``None``: the section writes no ``explainability_info`` and the
    standalone Assessment step scores it whole, with its own batching. That costs
    one assessment pass on a section whose inline confidence was incomplete
    anyway, and it is the only outcome that is both complete and index-aligned.
    A shard with no assessment and no list rows shifts nothing and is ignored.
    """
    # #2875: a shard the Lambda time limit cut short skipped its confidence pass
    # (or had its inline confidence dropped). Collating the other shards would
    # write explainability_info, and the Assessment step skips a section that has
    # it, so the salvaged shard would never be scored. Leave the whole section to
    # the Assessment step instead, whatever the shard holds, unless a later
    # invocation re-ran that shard's assessment (a resume), in which case it is
    # scored and collates like any other.
    if any(
        _was_time_limited(resp)
        and not (isinstance(resp, dict) and resp.get("_shard_assessment"))
        for _data, resp in results
    ):
        logger.warning(
            "Not collating the per-shard confidence assessment: a shard was cut "
            "short by the Lambda time limit and has none. The standalone "
            "Assessment step will score the section instead."
        )
        return None
    list_fields = _list_valued_fields(data_format)
    shard_assessments: list[dict[str, Any]] = []
    # Every shard's extracted fields and assessment, in page order, including the
    # shards with no assessment: an unassessed shard can still hold the value the
    # data merge kept for a scalar or nested-object leaf, and the collation has
    # to know that so it does not attach another shard's assessment to it.
    guided: list[tuple[Any, dict[str, Any]]] = []
    unassessed_rows = 0
    for position, (data, resp) in enumerate(results):
        sa = resp.get("_shard_assessment") if isinstance(resp, dict) else None
        if sa is not None:
            shard_assessments.append(sa)
            order = (sa.get("page_start", 0) or 0, position)
            guided.append((order, {"shard": sa, "data": _shard_fields(data)}))
            continue
        unassessed_rows += _shard_list_row_count(data)
        page_start, _ = _shard_page_range(resp)
        order = (page_start or 0, position)
        guided.append(
            (
                order,
                {
                    "shard": {"assessment": {}, "alerts": []},
                    "data": _shard_fields(data),
                },
            )
        )
    if not shard_assessments:
        return None
    if unassessed_rows:
        logger.warning(
            "Discarding the partial per-shard confidence assessment: %d of %d "
            "shard(s) produced none while contributing %d list row(s), and "
            "concatenating only the rest would attribute confidence (and bounding "
            "boxes) to the wrong rows. The section will be scored by the "
            "standalone Assessment step instead.",
            len(results) - len(shard_assessments),
            len(results),
            unassessed_rows,
        )
        return None
    guided.sort(key=lambda entry: entry[0])
    misaligned = _misaligned_list_fields([entry for _order, entry in guided])
    if misaligned:
        logger.warning(
            "Discarding the per-shard confidence assessment: a shard before the "
            "last one has a different number of assessment rows than data rows "
            "for %s, or keeps rows of it with no assessment list while a later "
            "shard has one (for example a shard persisted under an earlier "
            "phantom-row rule, or one whose assessment skipped the field), so "
            "every later row would be scored with another row's confidence. The "
            "standalone Assessment step will score the section instead.",
            sorted(misaligned),
        )
        return None
    collated = merge_assessment_dicts(
        [entry["shard"] for _order, entry in guided],
        list_fields,
        shard_data=[entry["data"] for _order, entry in guided],
    )
    if len(results) < 2:
        return collated
    return _apply_row_keys_to_assessment(
        collated, [entry["data"] for _order, entry in guided], _row_keys_of(data_format)
    )


def _apply_row_keys_to_assessment(
    collated: tuple[dict[str, Any], list[dict[str, Any]]],
    shard_data: list[dict[str, Any] | None],
    row_keys: dict[str, tuple[str, ...]],
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """Combine the confidence rows of rows the merge combined by row key (#2857).

    The data merge (:func:`_merge_keyed_rows`) replaces the rows sharing a key
    with one row; the concatenated assessment still holds one entry per shard
    row. The same grouping is applied to it here, from the same page-ordered,
    phantom-filtered rows, and each leaf's confidence comes from the row whose
    value the merged row kept (:func:`_merge_assessed`). When the assessment of a
    keyed list is not index-aligned with those rows, no correct combination
    exists, so the collation is refused and the Assessment step scores the
    section.
    """
    merged_assessment, alerts = collated
    for field, fields in row_keys.items():
        rows: list[Any] = []
        origins: list[int] = []
        for position, data in enumerate(shard_data):
            value = (data or {}).get(field)
            if isinstance(value, list):
                drop = set(_phantom_row_indices(value))
                kept = [v for i, v in enumerate(value) if i not in drop]
                rows.extend(kept)
                origins.extend([position] * len(kept))
        groups = _key_groups(rows, fields, origins)
        if all(len(g) == 1 for g in groups):
            continue
        assessed = merged_assessment.get(field)
        if not isinstance(assessed, list) or len(assessed) != len(rows):
            logger.warning(
                "Discarding the per-shard confidence assessment: '%s' had rows "
                "merged by row key, and its %s assessment row(s) do not line up "
                "with its %d data row(s). The standalone Assessment step will "
                "score the section instead.",
                field,
                len(assessed) if isinstance(assessed, list) else "no",
                len(rows),
            )
            return None
        combined: list[Any] = []
        for group in groups:
            data_row, assessment_row = rows[group[0]], assessed[group[0]]
            for j in group[1:]:
                data_row, assessment_row = _merge_assessed(
                    data_row, assessment_row, rows[j], assessed[j]
                )
            combined.append(assessment_row)
        merged_assessment[field] = combined
    return merged_assessment, alerts


def _misaligned_list_fields(entries: list[dict[str, Any]]) -> set[str]:
    """Top-level list fields whose assessment would shift rows after the merge.

    ``entries`` are page-ordered ``{"shard": <assessment dict>, "data": <fields>}``.
    The collation concatenates each shard's assessment list for a field and the
    merge concatenates each shard's kept data rows (its rows less its phantoms),
    so confidence row ``i`` belongs to data row ``i`` only while every shard
    before the last contributes exactly as many assessment rows as data rows. A
    mismatch in the last shard only lengthens or shortens the tail, which
    reconciliation truncates or pads. Before it, a field is misaligned when a
    shard:

    - has an assessment list of a different length from its kept rows,
      including a non-empty list for a field it holds no rows of; or
    - keeps rows of the field but has no assessment list for it at all (the
      key is missing, null or not a list) while a later shard has a non-empty
      one, whose rows would then land on this shard's data.

    A field no later shard has confidence rows for is unscored after the gap
    rather than misplaced, so it is not refused.

    Only fields that some shard returns as a non-empty list are judged. A
    scalar or object field whose confidence a model returned wrapped in a list
    is not a row-aligned list, so it must not discard the collation of the
    fields that are; and a list field no shard returned rows for (missing, null
    or ``[]`` everywhere) merges to an empty list, which reconciliation
    truncates any confidence rows to, so nothing shifts.
    """
    per_field: dict[str, list[tuple[int, Any]]] = {}
    shards: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for entry in entries:
        data = entry.get("data")
        data = data if isinstance(data, dict) else {}
        assessment = (entry.get("shard") or {}).get("assessment") or {}
        assessment = assessment if isinstance(assessment, dict) else {}
        shards.append((data, assessment))
        for field in data:
            # A non-empty data list: an empty one in every shard merges to [],
            # which reconciliation truncates any confidence rows to.
            if isinstance(data.get(field), list) and data[field]:
                per_field.setdefault(field, [])
    for data, assessment in shards:
        for field, column in per_field.items():
            rows = data.get(field)
            rows = rows if isinstance(rows, list) else []
            kept = len(rows) - len(_phantom_row_indices(rows))
            column.append((kept, assessment.get(field)))
    misaligned: set[str] = set()
    for field, column in per_field.items():
        # Shards that contribute nothing to this field at all occupy no index,
        # so the "last" shard is the last one that contributes either side.
        column = [
            (kept, assessed)
            for kept, assessed in column
            if kept or (isinstance(assessed, list) and assessed)
        ]
        for position, (kept, assessed) in enumerate(column[:-1]):
            if isinstance(assessed, list):
                if len(assessed) != kept:
                    misaligned.add(field)
                continue
            later_rows = any(
                isinstance(later, list) and later
                for _kept, later in column[position + 1 :]
            )
            if later_rows:
                misaligned.add(field)
    return misaligned


def _shard_fields(data: Any) -> dict[str, Any] | None:
    """A shard's extracted fields as a JSON-shaped dict (None if unavailable)."""
    if isinstance(data, dict):
        return data
    dump = getattr(data, "model_dump", None)
    if callable(dump):
        try:
            dumped = dump(mode="json")
        except Exception:  # noqa: BLE001 - collation falls back to first-assessed
            return None
        return dumped if isinstance(dumped, dict) else None
    return None


def _shard_list_row_count(data: Any) -> int:
    """Rows this shard contributes to the merged lists.

    Zero means the shard occupies no index in any merged list, so its missing
    assessment cannot shift another shard's rows. ``data`` is the shard's
    ``data_format`` instance (both merge callers hold one); a plain dict is
    accepted too.

    It counts every field whose **value** is a list, deliberately rather than the
    declared ``_list_valued_fields`` set, because that is the rule
    :func:`merge_assessment_dicts` concatenates by — ``key in list_fields or
    isinstance(value, list)``. Anything that rule would concatenate can shift, so
    anything it would concatenate has to be counted here; the declared set is the
    narrower of the two and would leave the difference unguarded. A declared list
    field a shard left ``None`` contributes no rows either way.
    """
    if data is None:
        return 0
    values = data if isinstance(data, dict) else getattr(data, "__dict__", {}) or {}
    if not isinstance(values, dict):
        return 0
    return sum(len(rows) for rows in values.values() if isinstance(rows, list))


def _aggregate_shard_split_stats(
    results: list[tuple[Any, dict[str, Any]]],
) -> dict[str, Any] | None:
    """Sum per-shard assessment ``split_stats`` (adaptive batch-splitting activity)
    across all shards, for visibility. None when no shard recorded any."""
    from idp_common.assessment.batching import merge_split_stats

    merged: dict[str, Any] | None = None
    for _data, resp in results:
        if not isinstance(resp, dict):
            continue
        sa = resp.get("_shard_assessment")
        if isinstance(sa, dict) and sa.get("split_stats"):
            merged = merge_split_stats(merged, sa["split_stats"])
    return merged


def _finalize_merge(
    results: list[tuple[BaseModel, dict[str, Any]]],
    data_format: type[BaseModel],
    trace: dict[str, Any] | None = None,
) -> tuple[BaseModel, dict[str, Any]]:
    """Merge collected shard results and build the merged response envelope.

    Shared by InProcessRuntime and the SFN merge state so the merged-response
    shape (including the ``_shard_scalar_conflicts`` marker) is identical.
    ``trace`` holds what the scheduler knows about the run (its name and
    parallelism) and is added to the merge's ``_shard_process_trace``.
    """
    merged_dict, merged_metering, conflicts = merge_shard_results(results, data_format)
    if trace and isinstance(merged_metering.get("_shard_process_trace"), dict):
        merged_metering["_shard_process_trace"].update(trace)
    merged_result = data_format(**merged_dict)

    total_items = sum(len(v) for v in merged_dict.values() if isinstance(v, list))
    logger.info(
        "Sharded extraction merge complete: %d list-item(s), %d shard(s), %d conflict(s)",
        total_items,
        len(results),
        len(conflicts),
    )
    if conflicts:
        logger.warning("Scalar field conflicts across shards (kept first value)")
        merged_metering["_shard_scalar_conflicts"] = conflicts

    response = {
        "response": {
            "output": {
                "message": {"role": "assistant", "content": [{"text": "merged"}]}
            }
        },
        "metering": merged_metering,
    }
    # Surface the collated per-field assessment (integrated-assessment feature)
    # so the service can ground it and emit explainability_info. Absent (None)
    # when in-shard assessment did not run — zero change to the default path.
    # Rides inside ``metering`` (like ``_shard_scalar_conflicts``) so it survives
    # the typed BedrockInvokeModelResponse envelope that callers re-wrap into;
    # the service pops it out in _save_results.
    collated = collate_shard_assessments(results, data_format)
    if collated is not None:
        merged_assessment, merged_alerts = collated
        merged_metering["_merged_assessment"] = merged_assessment
        merged_metering["_merged_assessment_alerts"] = merged_alerts
        # The shards' own alerts, concatenated: each row index counts from its
        # shard's first row (upstream #813), so nothing may match them against
        # the merged data by path (#1527).
        merged_metering["_merged_assessment_alerts_shard_local"] = True
        agg_split = _aggregate_shard_split_stats(results)
        if agg_split is not None:
            merged_metering["_merged_assessment_split_stats"] = agg_split
    return merged_result, response


class StepFunctionsRuntime(ExtractionRuntime):
    """Marker runtime selected by the infra layer for the nested SFN Distributed
    Map. The library does NOT orchestrate Step Functions; the Lambda/ASL layer
    drives :func:`extract_one_shard` per iteration and :func:`merge_shard_dicts`
    in the merge state. Calling :meth:`run` in-process simply delegates to the
    in-process scheduler so standalone callers never break — the SFN selection is
    purely an infra concern."""

    name = "step_functions"

    def __init__(self, max_parallelism: int):
        self._fallback = InProcessRuntime(max_parallelism)

    async def run(self, **kwargs) -> tuple[BaseModel, dict[str, Any]]:
        logger.info(
            "StepFunctionsRuntime.run() called in-process; delegating to "
            "InProcessRuntime (SFN orchestration is driven by the Lambda/ASL layer)."
        )
        return await self._fallback.run(**kwargs)


# Runtime selection -------------------------------------------------------- #
RUNTIME_ENV_VAR = "EXTRACTION_RUNTIME"


def select_runtime(
    config: IDPConfig,
    max_parallelism: int,
    *,
    override: str | None = None,
) -> ExtractionRuntime:
    """Choose the runtime backend.

    Resolution order: explicit ``override`` arg > ``config.extraction.agentic.
    runtime`` (if present) > ``EXTRACTION_RUNTIME`` env var > default
    ``in_process``. Standalone/notebook usage gets ``InProcessRuntime`` with no
    configuration, preserving today's behaviour.
    """
    choice = override
    if not choice:
        agentic = getattr(config.extraction, "agentic", None)
        choice = getattr(agentic, "runtime", None) if agentic else None
    if not choice:
        choice = os.environ.get(RUNTIME_ENV_VAR)
    choice = (choice or "in_process").strip().lower()

    if choice in ("step_functions", "stepfunctions", "sfn"):
        return StepFunctionsRuntime(max_parallelism)
    return InProcessRuntime(max_parallelism)
