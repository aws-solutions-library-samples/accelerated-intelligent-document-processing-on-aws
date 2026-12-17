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
#: A part that is only a US ZIP or a Canadian postal code, and a part that is only a
#: two-letter state or province code: handwriting often puts them on lines of their
#: own, where there is no "<state> <ZIP>" part to match.
_ZIP_ONLY = regex.compile(r"^(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z] ?\d[A-Z]\d)$")
_STATE_ONLY = regex.compile(r"^[A-Za-z]{2}\.?$")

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


#: An address that already ends in a ZIP or postal code is complete.
_ENDS_WITH_ZIP = regex.compile(r"(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z] ?\d[A-Z]\d)\W*$")
#: The most parts (street, city, state, ZIP and a unit or two) one address may have.
_MAX_ADDRESS_PARTS = 6


def _join_address_lines(text: str, spans: Iterable[Span]) -> List[Span]:
    """Join ``ADDRESS`` spans that sit on consecutive lines into one address.

    Handwriting is read line by line, and a detector can report each line of an address
    as an address of its own ("2006 Uphon Drive", "Las vegas", "NV, 89123"). Split on
    their own, none of them is a city or a state, so the model fills the street, city
    and state fields from the wrong tokens. Spans joined here are split as one address.
    Only spans on adjacent lines are joined, a span that already ends in a ZIP closes
    its address, and an address never grows past six parts.
    """
    joined: List[Span] = []
    for span in sorted(spans, key=lambda s: (s.start, -s.end)):
        previous = joined[-1] if joined else None
        if (
            previous is not None
            and previous.entity_type == "ADDRESS"
            and span.entity_type == "ADDRESS"
            and regex.fullmatch(r"[ \t]*\n[ \t]*", text[previous.end : span.start])
            and not _ENDS_WITH_ZIP.search(text[previous.start : previous.end])
            and len(regex.findall(r"[^,\n]+", text[previous.start : span.end]))
            <= _MAX_ADDRESS_PARTS
        ):
            joined[-1] = Span(
                previous.start,
                span.end,
                "ADDRESS",
                set(previous.sources) | set(span.sources),
                previous.score,
            )
        else:
            joined.append(span)
    return joined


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
    for span in _join_address_lines(text, spans):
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
        elif _ZIP_ONLY.match(last_body):
            # The ZIP is a part of its own, and so may the state be: label them as
            # such, so the last middle part is the city and not the ZIP.
            typed.append((last_start, last_end, "ZIP"))
            if middle and _STATE_ONLY.match(middle[-1][2]):
                state_start, state_end, _state = middle.pop()
                typed.append((state_start, state_end, "STATE"))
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
