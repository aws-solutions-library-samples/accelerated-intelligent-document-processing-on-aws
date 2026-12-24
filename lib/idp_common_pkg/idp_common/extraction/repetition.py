# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Remove the repetition loop a truncated extraction response ends in.

At temperature 0 a model can fall into a loop near the end of a long list: it
emits the same block of rows again and again until the output token ceiling stops
it. Amazon Nova 2 Lite did this on a RealKIE invoice of 80 line items, measured on
2026-12-24: 64,000 output tokens, cut off at the ceiling, 1,021 rows of which 83
were distinct, the last ~900 a block of 25 rows repeated (#3031). JSON repair then
returns every repeated row, and the confidence pass scores each one, which is what
tripled its token use once Nova 2 Lite's ceiling rose from 10,000 to 64,000.

:func:`collapse_repetition_loops` collapses a list only when it ends in at least
:data:`MIN_PERIODS` full copies of one block of rows. In a response that was cut off
(``ExtractionResult.output_truncated``), which is already known to be incomplete, the
repeated region must cover at least :data:`MIN_LOOP_ROWS` rows. A response the model
finished can loop too and then stop on its own (Nova 2 Lite did, on the same invoice:
286 rows, 85 distinct, the last 165 a block of 42 rows nearly four times over), and
there the evidence asked for is stronger, since nothing else says the answer is
wrong: a block of at least :data:`MIN_PERIOD_FINISHED` distinct rows covering at least
:data:`MIN_LOOP_ROWS_FINISHED` rows. From the point where every row belongs to that
block, each row is kept the first time it appears and dropped after that; the rows
before it, duplicates included, are untouched. A list that does not end in such a
loop is returned unchanged. A model that re-emits its list out of order, without a
repeating block at the end, is not detected.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

#: Full copies of the repeated block a list must end in.
MIN_PERIODS = 3
#: Rows the repeated region must cover, so a few identical rows at the end of a
#: cut-off list (two identical charges, say) are never read as a loop.
MIN_LOOP_ROWS = 10
#: Longest block looked for.
MAX_PERIOD = 200
#: The stronger evidence asked of a response the model finished: a block of at
#: least this many distinct rows, so a run of identical rows is never read as a
#: loop ...
MIN_PERIOD_FINISHED = 3
#: ... and a repeated region of at least this many rows.
MIN_LOOP_ROWS_FINISHED = 30


def _key(item: Any) -> str:
    return json.dumps(item, sort_keys=True, default=str)


def _periodic_tail(
    keys: List[str], min_period: int = 1, min_loop_rows: int = MIN_LOOP_ROWS
) -> Optional[Tuple[int, int]]:
    """``(start, period)`` of the shortest block of at least ``min_period``
    distinct rows that ``keys`` ends in at least :data:`MIN_PERIODS` times, over
    at least ``min_loop_rows`` rows, or None."""
    n = len(keys)
    for period in range(min_period, min(MAX_PERIOD, n // MIN_PERIODS) + 1):
        i = n - 1
        while i - period >= 0 and keys[i] == keys[i - period]:
            i -= 1
        start = i + 1 - period
        if (
            n - start >= MIN_PERIODS * period
            and n - start >= min_loop_rows
            and len(set(keys[start : start + period])) >= min_period
        ):
            return start, period
    return None


def collapse_list(items: List[Any], *, finished: bool = False) -> List[Any]:
    """``items`` without the repetition loop it ends in, or ``items`` itself.

    ``finished`` for a response the model ended itself, which asks for the
    stronger evidence the module docstring describes.
    """
    keys = [_key(item) for item in items]
    if finished:
        ends = (len(keys),)
        thresholds = (MIN_PERIOD_FINISHED, MIN_LOOP_ROWS_FINISHED)
    else:
        # The last row of a cut-off response is the one the cut went through,
        # which repair completes with whatever fields it had, so the loop is
        # looked for with and without it; found without it, it goes with the loop.
        ends = (len(keys), len(keys) - 1)
        thresholds = (1, MIN_LOOP_ROWS)
    for end in ends:
        found = _periodic_tail(keys[:end], *thresholds)
        if found is None:
            continue
        start, period = found
        block = set(keys[start : start + period])
        loop_start = start
        while loop_start > 0 and keys[loop_start - 1] in block:
            loop_start -= 1
        kept = list(items[:loop_start])
        seen = set(keys[:loop_start])
        for item, key in zip(items[loop_start:end], keys[loop_start:end]):
            if key not in seen:
                seen.add(key)
                kept.append(item)
        return kept
    return items


def collapse_repetition_loops(
    value: Any, path: str = "", *, finished: bool = False
) -> Tuple[Any, Dict[str, int]]:
    """``value`` with every list's repetition loop removed, and the rows removed
    per path (``LineItems``, ``instances[0].Rows``). ``finished`` as for
    :func:`collapse_list`."""
    removed: Dict[str, int] = {}
    if isinstance(value, dict):
        out = {}
        for name, child in value.items():
            child_path = f"{path}.{name}" if path else str(name)
            out[name], child_removed = collapse_repetition_loops(
                child, child_path, finished=finished
            )
            removed.update(child_removed)
        return out, removed
    if isinstance(value, list):
        collapsed = collapse_list(value, finished=finished)
        if len(collapsed) < len(value):
            removed[path or "$"] = len(value) - len(collapsed)
        items = []
        for index, child in enumerate(collapsed):
            child_value, child_removed = collapse_repetition_loops(
                child, f"{path}[{index}]", finished=finished
            )
            items.append(child_value)
            removed.update(child_removed)
        return items, removed
    return value, removed
