# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Remove the repetition loop an extraction response ends in.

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

:class:`RepetitionStreamWatch` reads the same rows while the reply streams, and
stops it once the loop is certain, so the call does not spend the rest of its output
budget on it (#3083). On the invoice above it stopped six of seven runs after 29,000
to 37,000 characters, where each of four further runs without it, at temperature 0,
spent 64,000 tokens.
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
    keys: List[str],
    min_period: int = 1,
    min_loop_rows: int = MIN_LOOP_ROWS,
    min_periods: int = MIN_PERIODS,
    walk_only_to_evidence: bool = False,
) -> Optional[Tuple[int, int]]:
    """``(start, period)`` of the shortest block of at least ``min_period``
    distinct rows that ``keys`` ends in at least ``min_periods`` times, over at
    least ``min_loop_rows`` rows, or None.

    ``walk_only_to_evidence`` stops each period's backward walk once the
    repeated region is long enough to qualify, so a long repeated region costs
    no more than the evidence asked for. ``start`` is then where the walk
    stopped, not where the region begins, which is all a caller that only asks
    whether there is a loop needs."""
    n = len(keys)
    for period in range(min_period, min(MAX_PERIOD, n // min_periods) + 1):
        floor = (
            n - max(min_periods * period, min_loop_rows) + period
            if walk_only_to_evidence
            else 0
        )
        i = n - 1
        while i - period >= 0 and i >= floor and keys[i] == keys[i - period]:
            i -= 1
        start = i + 1 - period
        if (
            n - start >= min_periods * period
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


#: The evidence :class:`RepetitionStreamWatch` asks for before it stops a streamed
#: response. It is stronger than the finished-response trim above, because a stop
#: cannot see what the model would have written next: a block of at least
#: :data:`STOP_MIN_PERIOD` distinct rows, ...
STOP_MIN_PERIOD = MIN_PERIOD_FINISHED
#: ... repeated at least this many times in full, ...
STOP_MIN_PERIODS = 4
#: ... over at least this many rows of one list.
STOP_MIN_LOOP_ROWS = 40


#: How much already-read text :class:`RepetitionStreamWatch` keeps before it
#: drops what no open row needs any more.
_DROP_AFTER_CHARS = 1 << 16


class RepetitionStreamWatch:
    """Reads a JSON answer as it streams in and says when it has fallen into a
    repetition loop, so the caller can stop the stream instead of paying for the
    rest of the loop.

    :meth:`feed` takes each text delta and returns True once some list in the
    answer ends in a block of at least :data:`STOP_MIN_PERIOD` distinct rows
    repeated at least :data:`STOP_MIN_PERIODS` times over at least
    :data:`STOP_MIN_LOOP_ROWS` rows. Rows are compared as
    :func:`collapse_list` compares them, so whatever the stop leaves, the cut-off
    trim removes the repeats from. Text before the first ``{`` or ``[`` (a code
    fence, a sentence) is skipped. Anything the scanner cannot follow, such as a
    bracket that closes the wrong container, switches the watch off for the rest
    of the response rather than guessing, so it can only ever fail to stop.

    ``fired`` holds ``{"rows": ..., "period": ..., "loop_rows": ..., "chars": ...}``
    for the list that fired: the rows of that list received, the block length,
    the rows of the repeated region the check walked (it stops walking once the
    evidence is met, so this is at least the evidence asked for, not the whole
    region), and the characters of the answer read.
    """

    def __init__(self) -> None:
        self._buf = ""
        # Characters already dropped from the front of ``_buf``; offsets in the
        # frames are into ``_buf``.
        self._dropped = 0
        self._pos = 0
        self._started = False
        self._in_string = False
        self._escape = False
        # One frame per open container: [kind, element start or None, row keys].
        self._stack: List[List[Any]] = []
        self._off = False
        self.fired: Optional[Dict[str, int]] = None

    def feed(self, delta: str) -> bool:
        """Read ``delta``; True once the answer is in a repetition loop."""
        if self.fired is not None:
            return True
        if self._off or not delta:
            return False
        self._buf += delta
        buf = self._buf
        for i in range(self._pos, len(buf)):
            c = buf[i]
            if self._in_string:
                if self._escape:
                    self._escape = False
                elif c == "\\":
                    self._escape = True
                elif c == '"':
                    self._in_string = False
                continue
            if not self._started:
                if c not in "{[":
                    continue
                self._started = True
            if c in " \t\r\n":
                continue
            top = self._stack[-1] if self._stack else None
            if c in "]}":
                if top is None or top[0] != ("[" if c == "]" else "{"):
                    self._off = True
                    break
                if c == "]" and self._end_element(top, buf, i):
                    self._pos = i + 1
                    return True
                self._stack.pop()
                if not self._stack:
                    # The whole answer has closed; nothing after it is read.
                    self._off = True
                    break
                continue
            if c == "," and top is not None and top[0] == "[":
                if self._end_element(top, buf, i):
                    self._pos = i + 1
                    return True
                continue
            if top is not None and top[0] == "[" and top[1] is None:
                top[1] = i
            if c == '"':
                self._in_string = True
            elif c in "{[":
                self._stack.append([c, None, []])
        self._pos = len(buf)
        self._drop_read_prefix()
        return False

    def _drop_read_prefix(self) -> None:
        """Drop the text before the earliest element still open, so the buffer
        holds only what a row key may still need. In a flat list that is the
        current row; when the list sits inside an element of an outer array
        (``instances[0].Rows``), that element stays open, so nothing is dropped
        and the buffer holds the reply up to the output ceiling."""
        starts = [frame[1] for frame in self._stack if frame[1] is not None]
        keep = min(starts) if starts else self._pos
        if keep < _DROP_AFTER_CHARS:
            return
        self._buf = self._buf[keep:]
        self._dropped += keep
        self._pos -= keep
        for frame in self._stack:
            if frame[1] is not None:
                frame[1] -= keep

    def _end_element(self, frame: List[Any], buf: str, end: int) -> bool:
        start = frame[1]
        if start is None:
            return False
        frame[1] = None
        raw = buf[start:end]
        try:
            key = _key(json.loads(raw))
        except ValueError:
            key = raw.strip()
        keys: List[str] = frame[2]
        keys.append(key)
        if len(keys) < STOP_MIN_LOOP_ROWS:
            return False
        # A qualifying region covers at least the last STOP_MIN_LOOP_ROWS rows,
        # and its block holds STOP_MIN_PERIOD distinct rows. A block no longer
        # than that window lies inside it, so the window holds them too. A
        # longer block need not: one whose distinct rows sit further apart than
        # the window (40 "a" rows, 40 "b", 40 "c") never passes this check, so
        # such a loop is not stopped, which is the safe direction. This check is
        # what keeps a run of identical rows longer than the window, which can
        # never qualify, from paying for a periodicity search on every row.
        if len(set(keys[-STOP_MIN_LOOP_ROWS:])) < STOP_MIN_PERIOD:
            return False
        found = _periodic_tail(
            keys,
            STOP_MIN_PERIOD,
            STOP_MIN_LOOP_ROWS,
            STOP_MIN_PERIODS,
            walk_only_to_evidence=True,
        )
        if found is None:
            return False
        loop_start, period = found
        self.fired = {
            "rows": len(keys),
            "period": period,
            "loop_rows": len(keys) - loop_start,
            "chars": self._dropped + end + 1,
        }
        return True
