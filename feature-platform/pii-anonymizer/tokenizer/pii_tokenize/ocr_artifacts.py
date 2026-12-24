# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Rewrite one page's OCR artifacts so that every copy of its text holds tokens.

The host's OCR step writes four text-bearing artifacts per page, and the steps after
it read different ones: classification, extraction, summarization and rule
validation read ``result.json``; extraction and assessment also read
``textConfidence.json``; field bounding boxes are placed by matching extracted
values against ``pageData.json``; ``rawText.json`` is the full Textract response,
from which assessment regenerates ``textConfidence.json`` if it is missing. A value
left in any one of them reaches a model or a reviewer, so all four are rewritten from
one detection pass.

The canonical text is the page's Textract LINE blocks, joined with newlines.
Detection runs on that text, and its spans are applied as character edits to every
LINE and WORD (in ``rawText.json`` and ``pageData.json``), so the words a value
spans become the token and grounding can still place a box for it: the token sits
on the value's first word. ``textConfidence.json`` is rebuilt from the tokenized
LINE blocks in the host's own format. ``result.json`` (Textract's markdown, a
different rendering of the same words) and any remaining text field are rewritten
by surface: each detected value is matched case-insensitively with any short run of
separators between its words, which also catches the same value wrapped or
punctuated differently.

After rewriting, :func:`assert_no_residual` scans the serialized artifacts for every
detected value and raises :class:`ResidualPII` naming the token (never the value)
when one survives. The hook treats that as a failure, so a value the rewrite missed
stops the document rather than reaching a model. The confidence column of
``textConfidence.json`` is left out of that scan, because the rewrite writes those
scores itself and a value such as ``93`` would match a score such as ``93.0``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import regex

from .detect import Span, merge_spans, split_address_spans
from .vault import TOKEN_RE, TokenVault

Detector = Callable[[str], List[Span]]


#: Prepended to a page's ``result.json`` text when it holds a token. Every model
#: step reads that text, and without this a model treats a token as redacted data
#: and leaves the field empty, so there is nothing to restore (observed in a test
#: run of this mode on a dev stack: a bank statement's tokenized address came back
#: null). Only ``result.json``
#: carries it: ``pageData.json`` is what bounding boxes are matched against, and
#: ``textConfidence.json`` is a per-line table.
PLACEHOLDER_NOTE = (
    "[Note: text of the form [PII_<TYPE>_<NNNN>] is a placeholder for a personal "
    "value removed before this document was shared. Each placeholder stands for one "
    "real value. Where that value answers a field, copy the placeholder exactly, "
    "brackets included, as the field's value.]"
)


#: A value needs at least this many letters or digits to be tokenized. A detector can
#: report a single character ("S" out of "U.S."), and a one-character surface matches
#: every standalone letter of the page ("customer's"), which is never PII.
MIN_VALUE_CHARS = 2


def is_tokenizable(value: str) -> bool:
    """Whether ``value`` has enough letters or digits to be tokenized."""
    return len(regex.findall(r"[\p{L}\p{N}]", value or "")) >= MIN_VALUE_CHARS


#: What the host's OCR step writes after handwritten text (``ocr.mark_handwriting``).
#: The line-based artifacts carry it only in the confidence table this module builds,
#: so a detected value that includes it would match no Textract line.
HANDWRITING_MARKER = "(HANDWRITING)"


class ResidualPII(RuntimeError):
    """A detected value is still present in a rewritten artifact."""


class ArtifactMismatch(RuntimeError):
    """The page's artifacts do not describe the same lines, so they cannot be
    rewritten consistently."""


@dataclass
class Edit:
    start: int
    end: int
    token: str


@dataclass
class PageResult:
    raw_text: Dict[str, Any]
    text_confidence: Dict[str, Any]
    page_data: Optional[Dict[str, Any]]
    parsed_text: Dict[str, Any]
    #: token -> the surface spellings replaced on this page
    surfaces: Dict[str, List[str]] = field(default_factory=dict)
    #: boxes (normalised 0-1 {left, top, width, height}) of tokenized words
    pii_boxes: List[Dict[str, float]] = field(default_factory=list)
    #: Tokenized words with no box to mask: neither the word nor its line carries
    #: a BoundingBox. Masked mode refuses the page rather than leave one visible;
    #: text-only mode skips the page's review image.
    unboxed_words: int = 0
    #: One region per run of words a token replaced on a line: its box (the union
    #: of the words' boxes) and the text the words now read, to draw on the image.
    pii_regions: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def token_count(self) -> int:
        return len(self.surfaces)


def _line_blocks(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        b
        for b in raw.get("Blocks") or []
        if b.get("BlockType") == "LINE" and b.get("Text")
    ]


def _child_words(
    block: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    words = []
    for rel in block.get("Relationships") or []:
        if rel.get("Type") != "CHILD":
            continue
        for child_id in rel.get("Ids") or []:
            child = by_id.get(child_id)
            if child and child.get("BlockType") == "WORD":
                words.append(child)
    return words


def _union(a: Dict[str, float], b: Dict[str, float]) -> Dict[str, float]:
    left = min(a["Left"], b["Left"])
    top = min(a["Top"], b["Top"])
    right = max(a["Left"] + a["Width"], b["Left"] + b["Width"])
    bottom = max(a["Top"] + a["Height"], b["Top"] + b["Height"])
    return {"Left": left, "Top": top, "Width": right - left, "Height": bottom - top}


def _region_label(texts: Sequence[str]) -> str:
    """The words' new text joined, with no space before trailing punctuation."""
    label = " ".join(t for t in texts if t)
    return regex.sub(r"\s+([,.;:!?)])", r"\1", label).strip()


def _word_ranges(
    line_text: str, words: Sequence[str]
) -> List[Optional[Tuple[int, int]]]:
    """Character range of each word inside its line, found left to right."""
    ranges: List[Optional[Tuple[int, int]]] = []
    cursor = 0
    for word in words:
        index = line_text.find(word, cursor) if word else -1
        if index < 0:
            ranges.append(None)
            continue
        ranges.append((index, index + len(word)))
        cursor = index + len(word)
    return ranges


def _apply_edits(text: str, seg_start: int, edits: Sequence[Edit]) -> str:
    """Apply the edits overlapping ``text`` (which starts at ``seg_start``).

    An edit that starts inside the segment writes its token there; one that only
    continues into the segment removes its part, so a value wrapped across two lines
    or words becomes a single token on the first.
    """
    seg_end = seg_start + len(text)
    out = text
    for edit in sorted(edits, key=lambda e: e.start, reverse=True):
        if edit.end <= seg_start or edit.start >= seg_end:
            continue
        local_start = max(edit.start, seg_start) - seg_start
        local_end = min(edit.end, seg_end) - seg_start
        replacement = edit.token if seg_start <= edit.start < seg_end else ""
        out = out[:local_start] + replacement + out[local_end:]
    return out


def _collapse(text: str) -> str:
    return regex.sub(r"[ \t]{2,}", " ", text).strip()


def surface_pattern(surface: str) -> Optional[Any]:
    """A pattern matching ``surface`` case-insensitively with flexible separators."""
    chunks = regex.findall(r"[\p{L}\p{N}]+", surface)
    if not chunks:
        return None
    body = r"[^\p{L}\p{N}]{1,5}".join(regex.escape(c) for c in chunks)
    return regex.compile(
        rf"(?<![\p{{L}}\p{{N}}]){body}(?![\p{{L}}\p{{N}}])", regex.IGNORECASE | regex.V1
    )


class SurfaceMap:
    """Replace every detected spelling with its token, longest spelling first."""

    def __init__(self) -> None:
        self._entries: Dict[str, str] = {}
        self._compiled: Optional[List[Tuple[Any, str, str]]] = None

    def add(self, surface: str, token: str) -> None:
        if surface.strip():
            self._entries[surface] = token
            self._compiled = None

    def patterns(self) -> List[Tuple[Any, str, str]]:
        # Compiled once per set of entries: apply() runs over every string of
        # every artifact, and rebuilding the list each time was the cost.
        if self._compiled is None:
            ordered = sorted(self._entries.items(), key=lambda kv: -len(kv[0]))
            self._compiled = [
                (pattern, token, surface)
                for surface, token in ordered
                if (pattern := surface_pattern(surface)) is not None
            ]
        return self._compiled

    def apply(self, text: str) -> str:
        if not text:
            return text
        for pattern, token, _surface in self.patterns():
            text = _replace_outside_tokens(pattern, token, text)
        return text


def _replace_outside_tokens(pattern: Any, token: str, text: str) -> str:
    """Replace matches of ``pattern`` that do not fall inside an existing token."""
    protected = [m.span() for m in TOKEN_RE.finditer(text)]

    def _sub(match: Any) -> str:
        start, end = match.span()
        if any(s < end and start < e for s, e in protected):
            return match.group(0)
        return token

    return pattern.sub(_sub, text)


def _apply_surface_map_deep(
    node: Any, surfaces: SurfaceMap, skip_keys: frozenset
) -> Any:
    if isinstance(node, str):
        return surfaces.apply(node)
    if isinstance(node, list):
        return [_apply_surface_map_deep(v, surfaces, skip_keys) for v in node]
    if isinstance(node, dict):
        return {
            k: (
                v if k in skip_keys else _apply_surface_map_deep(v, surfaces, skip_keys)
            )
            for k, v in node.items()
        }
    return node


#: Keys whose values are identifiers or enumerations, never document text.
_NON_TEXT_KEYS = frozenset(
    {
        "Id",
        "Ids",
        "BlockType",
        "Type",
        "TextType",
        "EntityTypes",
        "SelectionStatus",
        "id",
        "geometrySource",
        "textType",
        "provider",
        "schemaVersion",
    }
)


def _text_confidence_table(lines: Sequence[Dict[str, Any]]) -> str:
    """The host's ``textConfidence.json`` table (``OcrService._generate_text_confidence_data``)."""
    rows = ["| Text | Confidence |", "|:-----|:-----------|"]
    for block in lines:
        text = str(block.get("Text", "")).replace("|", "\\|")
        raw_confidence = block.get("Confidence")
        confidence = (
            round(raw_confidence, 1)
            if isinstance(raw_confidence, (int, float))
            and not isinstance(raw_confidence, bool)
            else "N/A"
        )
        if block.get("TextType") == "HANDWRITING":
            rows.append(f"| {text} {HANDWRITING_MARKER} | {confidence} |")
        else:
            rows.append(f"| {text} | {confidence} |")
    return "\n".join(rows)


def canonical_text(raw_text: Dict[str, Any]) -> str:
    """The page text detection runs on: its Textract LINE blocks, one per line."""
    return "\n".join(b["Text"] for b in _line_blocks(raw_text))


def detect_page(raw_text: Dict[str, Any], detectors: Sequence[Detector]) -> List[Span]:
    """Pass one: the merged spans every detector finds on the page's canonical text."""
    text = canonical_text(raw_text)
    merged = merge_spans(s for detector in detectors for s in detector(text))
    return split_address_spans(text, merged)


def mint_tokens(
    raw_text: Dict[str, Any], spans: Sequence[Span], vault: TokenVault, page_id: str
) -> None:
    """Record every detected value in the vault, so pass two knows all of them."""
    text = canonical_text(raw_text)
    for span in spans:
        value = regex.sub(r"\s+", " ", text[span.start : span.end]).strip()
        if is_tokenizable(value):
            vault.token_for(value, span.entity_type, page_id)


def _detected_values(text: str, detectors: Sequence[Detector]) -> List[Tuple[str, str]]:
    """``(value, entity_type)`` the detectors find on ``text``, one per table cell."""
    # Tokens from an earlier run are blanked, keeping the offsets, so they are never
    # detected again. So are handwriting markers: a value detected across one would
    # carry the marker and match no Textract line, which fails the residual check.
    text = TOKEN_RE.sub(lambda m: " " * len(m.group(0)), text)
    text = text.replace(HANDWRITING_MARKER, " " * len(HANDWRITING_MARKER))
    if not text.strip():
        return []
    merged = merge_spans(s for detector in detectors for s in detector(text))
    found: List[Tuple[str, str]] = []
    for span in split_address_spans(text, merged):
        for piece in regex.split(r"[|\n]", text[span.start : span.end]):
            value = regex.sub(r"\s+", " ", piece).strip(" \t,;:")
            # A cell holding only a number is a confidence score, not a value.
            if regex.fullmatch(r"\d+(\.\d+)?", value):
                continue
            if is_tokenizable(value):
                found.append((value, span.entity_type))
    return found


def parsed_text_values(
    parsed_text: Dict[str, Any], detectors: Sequence[Detector]
) -> List[Tuple[str, str]]:
    """``(value, entity_type)`` the detectors find on the page's ``result.json`` text.

    The canonical text puts each Textract LINE on a line of its own, which breaks a
    table row apart ("ELEANOR ROSE" and "SMITH" end up on different lines, with other
    cells between them). Detectors, Comprehend in particular, can miss a name in that
    shape that they find whole in Textract's markdown, where a row stays together.
    Only the values matter here, not their offsets: they are minted into the vault, and
    the rewrite then replaces them wherever they appear, as it does a value another
    page found. A value that crosses a table-cell separator is split into its cells.
    """
    text = str((parsed_text or {}).get("text") or "")
    if text.startswith(PLACEHOLDER_NOTE):
        text = text[len(PLACEHOLDER_NOTE) :]
    return _detected_values(text, detectors)


def text_confidence_values(
    text_confidence: Dict[str, Any], detectors: Sequence[Detector]
) -> List[Tuple[str, str]]:
    """``(value, entity_type)`` the detectors find on the page's ``textConfidence.json``.

    That file holds one table row per Textract line ("| line | 99.0 |"). A detector can
    read a name whole in a row, with its separators, where it stops short in the plain
    lines or in the markdown (a judge's "ELIZABETH V. VANCE" was found whole only
    there). The values are used like those of :func:`parsed_text_values`.
    """
    return _detected_values(str((text_confidence or {}).get("text") or ""), detectors)


def line_parts(raw_text: Dict[str, Any], value: str) -> List[str]:
    """The Textract lines that, in order, make up a multi-word ``value``.

    A value found on the markdown text can be spread over several LINE blocks in the
    canonical text ("ELEANOR ROSE", then, further down, "SMITH"), where the whole
    value never appears. When whole lines, in order, hold exactly the value's words,
    each line's text is returned so it can be tokenized on its own. Nothing is
    returned unless every word is accounted for, and a line that holds anything
    besides the value's words is never used, so an unrelated line that merely shares a
    word is left alone.
    """
    wanted = [w.casefold() for w in regex.findall(r"[\p{L}\p{N}]+", value)]
    if len(wanted) < 2:
        return []
    parts: List[str] = []
    done = 0
    for line in canonical_text(raw_text).split("\n"):
        words = regex.findall(r"[\p{L}\p{N}]+", line)
        folded = [w.casefold() for w in words]
        if not folded or len(folded) > len(wanted) - done:
            continue
        if wanted[done : done + len(folded)] == folded:
            parts.append(" ".join(words))
            done += len(folded)
            if done == len(wanted):
                return parts
    return []


def covered_by_vault(value: str, vault: TokenVault) -> bool:
    """Whether values the vault already holds make up ``value``, word for word.

    The extra detection passes read renderings in which a line can stand alone ("NV
    89052" as a row of its own), so a detector can find, as one value and under a
    type of its own, what the line-based detection already split into components (a
    STATE and a ZIP). Minted, the whole value would win the rewrite as the longer
    match and replace both components with one token. A value whose words are, in
    order, a run of values the vault already holds is protected already, so nothing
    more is minted for it.
    """
    words = regex.findall(r"[\p{L}\p{N}]+", value)
    if not words:
        return False
    start = 0
    while start < len(words):
        for end in range(len(words), start, -1):
            if vault.lookup(" ".join(words[start:end])):
                start = end
                break
        else:
            return False
    return True


def values_to_mint(
    raw_text: Dict[str, Any], value: str, entity_type: str
) -> List[Tuple[str, str]]:
    """``(value, entity_type)`` to mint for a value another rendering of the page found.

    A value is minted whole, and also line by line where whole Textract lines hold
    its words in order (:func:`line_parts`), so a name split over a table's lines is
    tokenized in the line-based artifacts too.

    An address is the exception. Textract's markdown joins consecutive lines into one
    paragraph ("2006 Upton Drive Henderson NV 89052"), so a detector reading it finds
    a whole address, or two unrelated street lines, as one value with no comma or line
    break left to split on. Minted whole, that value would replace every line it spans
    with a single ADDRESS token, because the rewrite matches across line breaks, and
    the street, city, state and ZIP could no longer be extracted or restored apart. So
    an address that spans several lines is minted only as its lines, each split into
    its components the way the line-based detection splits them; the joined value is
    not minted.
    """
    parts = line_parts(raw_text, value)
    if entity_type != "ADDRESS" or len(parts) < 2:
        return [(value, entity_type)] + [(part, entity_type) for part in parts]
    text = "\n".join(parts)
    spans: List[Span] = []
    offset = 0
    for part in parts:
        spans.append(Span(offset, offset + len(part), "ADDRESS"))
        offset += len(part) + 1
    found: List[Tuple[str, str]] = []
    for span in split_address_spans(text, spans):
        piece = regex.sub(r"\s+", " ", text[span.start : span.end]).strip(" \t,;:")
        if is_tokenizable(piece):
            found.append((piece, span.entity_type))
    return found


#: A misread must be at least this long to be matched: shorter words are too likely
#: to be ordinary words one letter away from a name.
_MISREAD_MIN_LETTERS = 6


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance of ``a`` and ``b``, or ``limit + 1`` once it exceeds it."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ca != cb),
                )
            )
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def misread_name_variants(raw_text: Dict[str, Any], vault: TokenVault) -> List[str]:
    """Handwritten words that look like a misread of a name the vault already holds.

    OCR misreads handwriting ("Vacentine" for "Valentine"), and a detector does not flag
    the misspelling as a name even when the correct spelling was detected elsewhere on
    the page. A word is returned when Textract typed it as handwriting, it has at least
    six letters, it starts with the same letter as a word of a NAME the vault holds, and
    it is one edit away from that word (two for a word of nine letters or more). Printed
    words are never matched: a printed word one letter off a name is far more likely to
    be a different word than a misread.
    """
    names: Dict[str, str] = {}
    for record in vault.by_token.values():
        if record.entity_type != "NAME":
            continue
        for text in [record.first_spelling, *(e.get("text") for e in record.spellings)]:
            for word in regex.findall(r"\p{L}+", str(text or "")):
                if len(word) >= _MISREAD_MIN_LETTERS:
                    names.setdefault(word.casefold(), word)
    if not names:
        return []
    found: List[str] = []
    for block in raw_text.get("Blocks") or []:
        if block.get("BlockType") != "WORD" or block.get("TextType") != "HANDWRITING":
            continue
        text = regex.sub(r"[^\p{L}]", "", str(block.get("Text") or ""))
        folded = text.casefold()
        if len(folded) < _MISREAD_MIN_LETTERS or folded in names:
            continue
        limit = 2 if len(folded) >= 9 else 1
        if any(
            name[0] == folded[0] and _edit_distance(folded, name, limit) <= limit
            for name in names
        ):
            if text not in found:
                found.append(text)
    return found


def vault_surfaces(vault: TokenVault) -> SurfaceMap:
    """Every spelling the vault holds, for the whole upload."""
    surfaces = SurfaceMap()
    for record in vault.by_token.values():
        # A vault written before MIN_VALUE_CHARS can hold one-character values.
        for text in [record.first_spelling, *(e.get("text") for e in record.spellings)]:
            if is_tokenizable(str(text or "")):
                surfaces.add(str(text), record.token)
    return surfaces


def tokenize_page(
    *,
    page_id: str,
    raw_text: Dict[str, Any],
    text_confidence: Dict[str, Any],
    page_data: Optional[Dict[str, Any]],
    parsed_text: Dict[str, Any],
    spans: Sequence[Span],
    vault: TokenVault,
) -> PageResult:
    """Pass two: rewrite one page's four artifacts with tokens.

    ``spans`` are this page's detections from :func:`detect_page`; every value the
    vault already knows (from any page, or an earlier run on the same upload) is
    also replaced wherever it appears, so a value one page's detection missed is
    still tokenized if another page's caught it.
    """
    raw = json.loads(json.dumps(raw_text))
    blocks = raw.get("Blocks") or []
    by_id = {b.get("Id"): b for b in blocks if b.get("Id")}
    lines = _line_blocks(raw)

    line_starts: List[int] = []
    cursor = 0
    for block in lines:
        line_starts.append(cursor)
        cursor += len(block["Text"]) + 1
    canonical = canonical_text(raw)

    surfaces = vault_surfaces(vault)
    known: List[Span] = []
    for pattern, token, _surface in surfaces.patterns():
        record = vault.record(token)
        entity_type = record.entity_type if record else "PII"
        for match in pattern.finditer(canonical):
            known.append(Span(match.start(), match.end(), entity_type, {"vault"}))
    all_spans = merge_spans(
        [*[Span(s.start, s.end, s.entity_type, set(s.sources)) for s in spans], *known]
    )
    edits: List[Edit] = []
    page_surfaces: Dict[str, List[str]] = {}
    for span in all_spans:
        surface = canonical[span.start : span.end]
        value = regex.sub(r"\s+", " ", surface).strip()
        if not is_tokenizable(value):
            continue
        token = vault.token_for(value, span.entity_type, page_id)
        edits.append(Edit(span.start, span.end, token))
        surfaces.add(value, token)
        page_surfaces.setdefault(token, [])
        if value not in page_surfaces[token]:
            page_surfaces[token].append(value)

    pii_boxes: List[Dict[str, float]] = []
    pii_regions: List[Dict[str, Any]] = []
    unboxed_words = 0
    tokenized_line_text: Dict[str, str] = {}
    tokenized_words: Dict[str, List[str]] = {}
    for block, start in zip(lines, line_starts):
        original = block["Text"]
        words = _child_words(block, by_id)
        ranges = _word_ranges(original, [str(w.get("Text", "")) for w in words])
        new_words: List[str] = []
        line_box = ((block.get("Geometry") or {}).get("BoundingBox")) or None
        region: Optional[Dict[str, Any]] = None
        for word, rng in zip(words, ranges):
            if rng is None:
                new_text = surfaces.apply(str(word.get("Text", "")))
            else:
                new_text = _collapse(_apply_edits(word["Text"], start + rng[0], edits))
            if new_text != word.get("Text"):
                # Every tokenized word gets a box, however its text was rewritten:
                # its own, else its line's (covering more, never less), and a
                # count when there is neither, so no image is drawn with a value
                # left showing (masked mode refuses the page; text-only mode
                # skips its review image).
                box = ((word.get("Geometry") or {}).get("BoundingBox")) or line_box
                if box:
                    # A box missing a side fails here, loudly, rather than as a
                    # KeyError in masking or as a word left unmasked.
                    sides = {
                        k: float(box[k]) for k in ("Left", "Top", "Width", "Height")
                    }
                    pii_boxes.append(sides)
                    if TOKEN_RE.search(new_text) or region is None:
                        # A word carrying a token starts a region; the words after
                        # it that the same value covered (their text is now gone or
                        # only punctuation) widen it.
                        region = {"box": dict(sides), "texts": [new_text]}
                        pii_regions.append(region)
                    else:
                        region["box"] = _union(region["box"], sides)
                        region["texts"].append(new_text)
                else:
                    unboxed_words += 1
            else:
                region = None
            word["Text"] = new_text
            new_words.append(new_text)
        new_line = _collapse(_apply_edits(original, start, edits))
        block["Text"] = new_line
        if block.get("Id"):
            tokenized_line_text[block["Id"]] = new_line
            tokenized_words[block["Id"]] = new_words

    # Every other text-bearing field of the response (QUERY_RESULT and the like).
    line_ids = {id(b) for b in lines}
    word_ids = {id(w) for b in lines for w in _child_words(b, by_id)}
    for block in blocks:
        if id(block) in line_ids or id(block) in word_ids:
            continue
        if isinstance(block.get("Text"), str):
            block["Text"] = surfaces.apply(block["Text"])

    new_page_data = None
    if page_data is not None:
        new_page_data = json.loads(json.dumps(page_data))
        for line in new_page_data.get("lines") or []:
            line_id = line.get("id")
            if line_id not in tokenized_line_text:
                if line.get("text"):
                    raise ArtifactMismatch(
                        f"pageData line {line_id!r} on page {page_id} has no matching "
                        f"Textract LINE block"
                    )
                continue
            line["text"] = tokenized_line_text[line_id]
            words = line.get("words") or []
            replacement = tokenized_words.get(line_id) or []
            if words and len(words) != len(replacement):
                raise ArtifactMismatch(
                    f"pageData line {line_id!r} on page {page_id} has {len(words)} "
                    f"words where Textract has {len(replacement)}"
                )
            for word, text in zip(words, replacement):
                word["text"] = text
        new_page_data = _apply_surface_map_deep(new_page_data, surfaces, _NON_TEXT_KEYS)

    old_conf_text = str((text_confidence or {}).get("text") or "")
    tail = old_conf_text.split("\n\n", 1)[1] if "\n\n" in old_conf_text else ""
    table = _text_confidence_table(lines)
    new_conf_text = table + (f"\n\n{surfaces.apply(tail)}" if tail else "")
    new_text_confidence = dict(text_confidence or {})
    new_text_confidence["text"] = new_conf_text

    new_parsed = _apply_surface_map_deep(
        json.loads(json.dumps(parsed_text)), surfaces, frozenset()
    )
    text = new_parsed.get("text")
    if (
        isinstance(text, str)
        and TOKEN_RE.search(text)
        and not text.startswith(PLACEHOLDER_NOTE)
    ):
        new_parsed["text"] = f"{PLACEHOLDER_NOTE}\n\n{text}"

    result = PageResult(
        raw_text=raw,
        text_confidence=new_text_confidence,
        page_data=new_page_data,
        parsed_text=new_parsed,
        surfaces=page_surfaces,
        pii_boxes=pii_boxes,
        pii_regions=[
            {"box": r["box"], "label": _region_label(r["texts"])} for r in pii_regions
        ],
        unboxed_words=unboxed_words,
    )
    assert_no_residual(result, surfaces)
    return result


#: The confidence cell that ends each row of the ``textConfidence.json`` table
#: (``| <line> | 93.0 |``): a number, or ``N/A``, written by :func:`_text_confidence_table`
#: from the line's OCR confidence. Only the last cell of a row matches (the end
#: anchor), only when another cell comes before it on the row, and never at a pipe a
#: line's own text holds, which the table escapes as ``\|``.
_CONFIDENCE_CELL = regex.compile(
    r"(?<=[^\\\n])\|[ \t]*(?:\d+(?:\.\d+)?|N/A)[ \t]*\|[ \t]*$", regex.MULTILINE
)


def _without_confidence_scores(text_confidence: Dict[str, Any]) -> Dict[str, Any]:
    """``textConfidence.json`` with each row's confidence cell blanked.

    The confidence column is not document text: the rewrite rebuilds the table from
    the tokenized lines and writes each score itself. A detected value spelled like a
    score (Comprehend can report the ``93`` of an amount ``9061.93`` as an address)
    would otherwise match a score such as ``93.0`` and fail a document whose text holds
    no copy of it. Every other character of the file, the lines' text included, is
    still checked.
    """
    copy = dict(text_confidence)
    text = copy.get("text")
    if isinstance(text, str):
        copy["text"] = _CONFIDENCE_CELL.sub("|", text)
    return copy


def assert_no_residual(result: PageResult, surfaces: SurfaceMap) -> None:
    """Raise :class:`ResidualPII` if any detected value survives in any artifact."""
    artifacts = {
        "rawText.json": result.raw_text,
        "textConfidence.json": (
            _without_confidence_scores(result.text_confidence)
            if result.text_confidence is not None
            else None
        ),
        "pageData.json": result.page_data,
        "result.json": result.parsed_text,
    }
    for name, artifact in artifacts.items():
        if artifact is None:
            continue
        # Tokens stripped once per string, then every detected value checked. The
        # placeholder note is the tokenizer's own text, not the document's.
        stripped_strings = [
            TOKEN_RE.sub(" ", text.replace(PLACEHOLDER_NOTE, " "))
            for text in _strings(artifact)
        ]
        for pattern, token, _surface in surfaces.patterns():
            for stripped in stripped_strings:
                if pattern.search(stripped):
                    raise ResidualPII(
                        f"the value tokenized as {token} is still present in {name} "
                        f"after rewriting"
                    )


def _strings(node: Any, key: Optional[str] = None):
    if isinstance(node, str):
        if key not in _NON_TEXT_KEYS:
            yield node
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v, key)
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, k)
