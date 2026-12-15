# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Detection: spans of PII in a text, from Amazon Comprehend and regex, merged.

Each detector returns :class:`Span` objects over the same text. :func:`merge_spans`
takes their union: overlapping spans become one span covering all of them, typed by
the longest contributor (spans that only touch stay separate, which is what keeps an
address split into its street, city, state and ZIP tokens), so a run with several methods tokenizes
everything any of them found.

Comprehend's ``DetectPiiEntities`` accepts at most 100 KB of UTF-8 per request, so
:func:`detect_comprehend` sends the text in line-aligned chunks below that bound and
shifts each chunk's offsets back onto the whole text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, List, Optional, Sequence

import regex

from .patterns import Pattern

#: The last part of a postal address: a state or province, then a US ZIP or a
#: Canadian postal code.
_STATE_ZIP = regex.compile(
    r"^(?P<state>[\p{L}][\p{L} .]*?)\s+(?P<zip>\d{5}(?:-\d{4})?|[A-Z]\d[A-Z] ?\d[A-Z]\d)$"
)

#: Comprehend PII entity types tokenized by default: every type except DATE_TIME,
#: so statement and transaction dates stay usable. Dates of birth are covered by
#: the ``dob_labelled`` built-in regex.
COMPREHEND_DEFAULT_EXCLUDED = frozenset({"DATE_TIME"})
#: Comprehend's per-request bound is 100 KB of UTF-8; stay well below it.
COMPREHEND_CHUNK_BYTES = 90_000
DEFAULT_MIN_SCORE = 0.5


@dataclass
class Span:
    start: int
    end: int
    entity_type: str
    sources: set = field(default_factory=set)
    score: Optional[float] = None

    @property
    def length(self) -> int:
        return self.end - self.start


def merge_spans(spans: Iterable[Span]) -> List[Span]:
    """Union of overlapping spans, ordered by start."""
    ordered = sorted(
        (s for s in spans if s.end > s.start), key=lambda s: (s.start, -s.end)
    )
    merged: List[Span] = []
    longest: List[Span] = []
    for span in ordered:
        if merged and span.start < merged[-1].end:
            current = merged[-1]
            current.end = max(current.end, span.end)
            current.sources |= span.sources
            if span.length > longest[-1].length:
                longest[-1] = span
                current.entity_type = span.entity_type
        else:
            merged.append(
                Span(
                    span.start,
                    span.end,
                    span.entity_type,
                    set(span.sources),
                    span.score,
                )
            )
            longest.append(span)
    return merged


def detect_regex(text: str, patterns: Sequence[Pattern]) -> List[Span]:
    spans: List[Span] = []
    for pattern in patterns:
        for start, end, _value in pattern.finditer(text):
            spans.append(
                Span(start, end, pattern.entity_type, {f"regex:{pattern.name}"})
            )
    return spans


def _chunks(text: str, limit: int) -> Iterable[tuple[int, str]]:
    """Line-aligned chunks of ``text`` whose UTF-8 size stays at or below ``limit``."""
    start = 0
    current: List[str] = []
    size = 0
    offset = 0
    for line in text.splitlines(keepends=True):
        encoded = len(line.encode("utf-8"))
        if current and size + encoded > limit:
            yield start, "".join(current)
            start, current, size = offset, [], 0
        if encoded > limit:
            # One line longer than the bound: split it on characters.
            piece_start = offset
            piece: List[str] = []
            piece_size = 0
            for ch in line:
                ch_size = len(ch.encode("utf-8"))
                if piece and piece_size + ch_size > limit:
                    yield piece_start, "".join(piece)
                    piece_start += len(piece)
                    piece, piece_size = [], 0
                piece.append(ch)
                piece_size += ch_size
            if piece:
                yield piece_start, "".join(piece)
            offset += len(line)
            start = offset
            continue
        current.append(line)
        size += encoded
        offset += len(line)
    if current:
        yield start, "".join(current)


def detect_comprehend(
    text: str,
    detect_pii_entities: Callable[..., Any],
    *,
    language_code: str = "en",
    entity_types: Optional[Iterable[str]] = None,
    min_score: float = DEFAULT_MIN_SCORE,
    chunk_bytes: int = COMPREHEND_CHUNK_BYTES,
) -> List[Span]:
    """Spans Comprehend reports, filtered to ``entity_types`` (default: all but dates).

    ``detect_pii_entities`` is ``comprehend_client.detect_pii_entities``, passed in
    so the caller owns the client and the tests need no AWS.
    """
    allowed = None if entity_types is None else {t.upper() for t in entity_types}
    spans: List[Span] = []
    for base, chunk in _chunks(text, chunk_bytes):
        if not chunk.strip():
            continue
        response = detect_pii_entities(Text=chunk, LanguageCode=language_code)
        for entity in response.get("Entities") or []:
            entity_type = str(entity.get("Type") or "").upper()
            if allowed is None:
                if entity_type in COMPREHEND_DEFAULT_EXCLUDED:
                    continue
            elif entity_type not in allowed:
                continue
            score = entity.get("Score")
            if isinstance(score, (int, float)) and score < min_score:
                continue
            begin, end = entity.get("BeginOffset"), entity.get("EndOffset")
            if not isinstance(begin, int) or not isinstance(end, int):
                continue
            # Comprehend offsets are in characters of the request text.
            spans.append(
                Span(base + begin, base + end, entity_type, {"comprehend"}, score)
            )
    return spans


def split_address_spans(text: str, spans: Iterable[Span]) -> List[Span]:
    """Split each ``ADDRESS`` span into street, city, state and ZIP spans.

    Comprehend reports a whole postal address as one ``ADDRESS`` entity, and one
    token cannot fill a schema that extracts the address as separate fields: the
    field stays empty and there is nothing to restore. The span is split on commas
    and line breaks; the first part is the street (``ADDRESS``), the part before the
    last is the city (``CITY``), and a last part of the form ``<state> <ZIP>`` becomes
    ``STATE`` and ``ZIP``. Any further middle parts (a unit, a district) stay
    ``ADDRESS``. A part that is only separators is dropped, so every character the
    span covered either stays inside a component or is punctuation.
    """
    out: List[Span] = []
    for span in spans:
        if span.entity_type != "ADDRESS":
            out.append(span)
            continue
        parts = []
        for match in regex.finditer(r"[^,\n]+", text[span.start : span.end]):
            raw = match.group(0)
            lead = len(raw) - len(raw.lstrip())
            body = raw.strip()
            if regex.search(r"[\p{L}\p{N}]", body):
                start = span.start + match.start() + lead
                parts.append((start, start + len(body), body))
        if len(parts) < 2:
            out.append(span)
            continue
        typed = []
        last_start, last_end, last_body = parts[-1]
        tail = _STATE_ZIP.match(last_body)
        middle = parts[1:-1]
        if tail:
            typed.append(
                (
                    last_start + tail.start("state"),
                    last_start + tail.end("state"),
                    "STATE",
                )
            )
            typed.append(
                (last_start + tail.start("zip"), last_start + tail.end("zip"), "ZIP")
            )
        else:
            middle = parts[1:]
        for index, (start, end, _body) in enumerate(middle):
            typed.append(
                (start, end, "CITY" if index == len(middle) - 1 else "ADDRESS")
            )
        typed.append((parts[0][0], parts[0][1], "ADDRESS"))
        for start, end, entity_type in sorted(typed):
            out.append(
                Span(
                    start,
                    end,
                    entity_type,
                    set(span.sources) | {"address_split"},
                    span.score,
                )
            )
    return out
