# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The values an edit changed between two extraction results, with list rows
matched by content.

One implementation for every edit history the solution records: a production
section's ``_editHistory`` (``document_history.field_edits.diff_fields``) and a
Test Studio label's (``review_queues.testset_labels.field_diffs``). Both describe
the same kind of edit to the same kind of object, so they must say the same thing
about it.

Paths are the confidence curve's (``evaluation.curve_store.flatten_values``,
``field_child_path`` and ``list_child_path``), so a changed path names the same
field to the audit trail and to the calibration signal.

Lists are compared by row rather than by position (:func:`aligned_rows`): a row
removed or added is **one** change at the row's path, carrying the whole row, and
only the rows paired with a differing row are diffed value by value. Compared by
position, removing one row from a table recorded every value of every later row as
changed.
"""

from __future__ import annotations

import json
from typing import Any

# Through the module, so the path rules are read where they are defined, per call.
from idp_common.evaluation import curve_store

__all__ = [
    "MAX_ALIGNMENT_CELLS",
    "aligned_rows",
    "diff_field_values",
    "row_gaps",
    "row_gaps_capped",
]

#: The most row comparisons a list alignment makes (rows left after the unchanged
#: head and tail are set aside, before times after). Beyond it the remaining rows
#: are one gap, paired by position, so an edit history entry costs bounded time.
#: :func:`row_gaps_capped` says when that happened, for a caller that writes values
#: and so cannot take a positional pairing as a match.
MAX_ALIGNMENT_CELLS = 250_000

_ABSENT = object()


def diff_field_values(before: Any, after: Any) -> dict[str, dict[str, Any]]:
    """Field path -> ``{originalValue, newValue}`` for every value that differs
    between two ``inference_result`` objects.

    A scalar only one side has is a change from or to ``None``. A list row removed
    or added is one change at the row's path whose other side is ``None``; a row
    removed and another added at the same index (from two different gaps) is one
    replacement carrying both rows. Paths are in walk order: the keys of ``before``
    first, then the keys only ``after`` has.
    """
    diffs: dict[str, dict[str, Any]] = {}
    _diff_into(diffs, before, after, "")
    return diffs


def _record(diffs: dict, path: str, original: Any, new: Any) -> None:
    """One change. A path already recorded (a row removed and another added at the
    same index, from two different gaps) becomes the replacement it is: each side
    keeps the value one of the two records carried."""
    if path in diffs:
        entry = diffs[path]
        if entry["originalValue"] is None:
            entry["originalValue"] = original
        if new is not None:
            entry["newValue"] = new
        return
    diffs[path] = {"originalValue": original, "newValue": new}


def _diff_into(diffs: dict, before: Any, after: Any, path: str) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in [*before, *(k for k in after if k not in before)]:
            _diff_into(
                diffs,
                before.get(key, _ABSENT),
                after.get(key, _ABSENT),
                curve_store.field_child_path(path, key),
            )
        return
    if isinstance(before, list) and isinstance(after, list) and path:
        for b_index, a_index in aligned_rows(before, after):
            if b_index is None:
                _record(
                    diffs,
                    curve_store.list_child_path(path, a_index),
                    None,
                    after[a_index],
                )
            elif a_index is None:
                _record(
                    diffs,
                    curve_store.list_child_path(path, b_index),
                    before[b_index],
                    None,
                )
            else:
                _diff_into(
                    diffs,
                    before[b_index],
                    after[a_index],
                    curve_store.list_child_path(path, a_index),
                )
        return
    # Anything else (scalars, a value only one side has, a type change): the
    # scalar leaves on each side, by path, as the curve flattens them.
    old = {} if before is _ABSENT else curve_store.flatten_values(before, path)
    new = {} if after is _ABSENT else curve_store.flatten_values(after, path)
    for leaf in [*old, *(p for p in new if p not in old)]:
        if old.get(leaf) != new.get(leaf):
            _record(diffs, leaf, old.get(leaf), new.get(leaf))


def _row_identity(row: Any) -> str:
    return json.dumps(row, sort_keys=True, default=str)


def aligned_rows(before: list, after: list) -> list:
    """``(before index, after index)`` for each row that differs between two lists.

    An unchanged row is matched with its copy on the other side and left out; a
    pair with ``None`` on one side is a row removed or added; a pair of two indices
    is a row that changed in place. Rows are matched on their content
    (:func:`row_gaps`), and the rows of each gap between two matches are paired by
    position, the surplus on the longer side being removed or added.
    """
    out: list = []
    for gap_b, gap_a in row_gaps(before, after):
        paired = min(len(gap_b), len(gap_a))
        out.extend(zip(gap_b[:paired], gap_a[:paired]))
        out.extend((b, None) for b in gap_b[paired:])
        out.extend((None, a) for a in gap_a[paired:])
    return out


def row_gaps(before: list, after: list) -> list:
    """The rows of two lists that are not matched by content, gap by gap.

    Each entry is ``(before indices, after indices)``: the rows that lie between
    two consecutive matched rows (or before the first, or after the last), in
    order. Gaps where neither side has a row are left out. Rows are matched on
    their content: the unchanged head and tail first, then a longest common
    subsequence of the rest. Beyond :data:`MAX_ALIGNMENT_CELLS` the middle is one
    gap, so its rows are paired by position alone.

    A gap with rows on one side only is rows removed or added; a gap with the same
    number on each side is rows changed in place. A gap with a different number on
    each side does not say which row became which: pairing it by position is a
    guess, which an edit history can afford and a step that writes values cannot.
    Nor can such a step take the one gap left beyond :data:`MAX_ALIGNMENT_CELLS` as
    rows changed in place, whatever its counts: :func:`row_gaps_capped` says when
    the rows were not aligned.
    """
    return row_gaps_capped(before, after)[0]


def row_gaps_capped(before: list, after: list) -> tuple:
    """:func:`row_gaps`, and whether the rows between the unchanged head and tail
    were too many to align (:data:`MAX_ALIGNMENT_CELLS`), so that they are one gap
    paired by position rather than matched by content."""
    ids_b = [_row_identity(r) for r in before]
    ids_a = [_row_identity(r) for r in after]
    n, m = len(ids_b), len(ids_a)
    head = 0
    while head < n and head < m and ids_b[head] == ids_a[head]:
        head += 1
    tail = 0
    while (
        tail < n - head
        and tail < m - head
        and ids_b[n - 1 - tail] == ids_a[m - 1 - tail]
    ):
        tail += 1
    mid_b = list(range(head, n - tail))
    mid_a = list(range(head, m - tail))

    matches: list = []
    capped = len(mid_b) * len(mid_a) > MAX_ALIGNMENT_CELLS
    if mid_b and mid_a and not capped:
        rows, cols = len(mid_b), len(mid_a)
        table = [[0] * (cols + 1) for _ in range(rows + 1)]
        for i in range(rows - 1, -1, -1):
            for j in range(cols - 1, -1, -1):
                if ids_b[mid_b[i]] == ids_a[mid_a[j]]:
                    table[i][j] = table[i + 1][j + 1] + 1
                else:
                    table[i][j] = max(table[i + 1][j], table[i][j + 1])
        i = j = 0
        while i < rows and j < cols:
            if ids_b[mid_b[i]] == ids_a[mid_a[j]]:
                matches.append((mid_b[i], mid_a[j]))
                i += 1
                j += 1
            elif table[i + 1][j] >= table[i][j + 1]:
                i += 1
            else:
                j += 1

    gaps: list = []
    prev_b, prev_a = head - 1, head - 1
    for b_match, a_match in [*matches, (n - tail, m - tail)]:
        gap_b = list(range(prev_b + 1, b_match))
        gap_a = list(range(prev_a + 1, a_match))
        if gap_b or gap_a:
            gaps.append((gap_b, gap_a))
        prev_b, prev_a = b_match, a_match
    return gaps, capped
