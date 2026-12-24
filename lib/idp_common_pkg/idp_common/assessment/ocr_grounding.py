# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Ground assessment ``explainability_info`` geometry in real OCR data.

After the assessment LLM produces per-field bounding boxes (LLM-estimated, on a
0-1000 scale that the service rescales to 0-1), this module matches each extracted
attribute *value* against the real OCR lines in the consolidated ``pageData.json``
artifact (LINE-primary, geometry already normalized 0-1) and, on a confident match,
replaces the LLM-estimated box with the real OCR box and tags its provenance.

Design notes (see scratch/assessment-ocr-grounding-plan.md):

- **Coordinate space:** ``pageData`` geometry is already 0-1, so grounded boxes skip
  the /1000 rescale that LLM boxes go through. This module never rescales; it only
  ever produces 0-1 boxes, matching what the UI bounding-box renderer consumes.
- **Backward compatible / safe fallback:** when ``pageData.json`` is absent (older
  documents, missing URI), a page has ``geometryAvailable: false`` (plain LLM OCR,
  Chandra, ``none`` backend), or no OCR line matches the extracted value, the
  field's existing LLM-estimated box is left untouched. Worst case == today.
- **explainability_info contract:** the grounded box *replaces* the contents of the
  existing ``geometry`` array (same shape, ``[{boundingBox:{left,top,width,height},
  page}]``, 0-1, 1-indexed page). Two additive keys are written on the field
  assessment: ``geometry_source`` ("ocr" | "ocr-paragraph" | "ocr-normalized" |
  "ocr-fuzzy" | "ocr-weak" | "llm") and, when a
  matched line carries OCR confidence, ``ocr_confidence`` (0-1). This module never
  overwrites the LLM ``confidence`` / ``confidence_reason``. The callers then run
  :mod:`idp_common.assessment.repeated_text_confidence`, which may replace a list
  row's score the model read off another line with the same text, and rebuilds
  that field's ``confidence_threshold_alerts`` entry to match.
"""

import bisect
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple

from idp_common import s3

logger = logging.getLogger(__name__)


@dataclass
class GroundingOutcome:
    """What one :func:`ground_assessment_geometry` call did, for a caller that bounds it.

    ``stopped_at_deadline`` is True when the call reached its ``deadline_epoch``
    before every leaf was visited; ``leaves_left`` then counts the leaves it did
    not ground, which keep whatever geometry they carried before the call.
    ``leaves_grounded`` counts the leaves it did try to match. ``seconds`` is the
    call's duration.
    """

    leaves_grounded: int = 0
    leaves_left: int = 0
    stopped_at_deadline: bool = False
    seconds: float = 0.0


class _GroundingBudget:
    """The deadline one grounding call works to, checked once per leaf.

    Grounding is pure CPU, so nothing else can interrupt it: a whole-section
    sweep over thousands of rows and every page of a long section, where most
    values match no OCR line verbatim and take the per-page fuzzy ladder, was
    measured at about 170 s for 3,000 rows over 100 pages, which is longer than
    the time a confidence pass that stopped at its own deadline leaves the
    invocation. A leaf is the unit because one leaf's match is the longest step
    that cannot be cut, and it takes milliseconds.
    """

    def __init__(self, deadline_epoch: Optional[float], outcome: GroundingOutcome):
        self.deadline_epoch = deadline_epoch
        self.outcome = outcome

    def allows_another_leaf(self) -> bool:
        if self.outcome.stopped_at_deadline:
            self.outcome.leaves_left += 1
            return False
        if self.deadline_epoch is not None and time.time() >= self.deadline_epoch:
            self.outcome.stopped_at_deadline = True
            self.outcome.leaves_left += 1
            return False
        self.outcome.leaves_grounded += 1
        return True


#: Time kept back from the invocation's end when grounding runs after a
#: confidence pass. What follows grounding in the extraction and assessment
#: steps (the coverage audit, the processing report, writing the section result
#: and the document) has to fit in it. 60 s is a judgement, not a measurement:
#: those steps take a few seconds on the largest measured sections, and the
#: margin covers a slow S3 write.
GROUNDING_RESERVE_SECONDS = 60.0

#: Code of the processing issue recorded when grounding stopped at its deadline.
GEOMETRY_DEADLINE_CODE = "assessment_geometry_deadline_reached"


def grounding_deadline(deadline_epoch: Optional[float]) -> Optional[float]:
    """The epoch grounding stops at: the invocation's deadline less the reserve."""
    if deadline_epoch is None:
        return None
    return deadline_epoch - GROUNDING_RESERVE_SECONDS


def geometry_deadline_issue(outcome: "GroundingOutcome", section_id: Any) -> Any:
    """The processing issue for a grounding call that stopped at its deadline.

    A warning: the stop changes no extracted value or confidence score; only
    the bounding boxes of the leaves grounding did not reach are missing. Other
    issues on the section (an incomplete confidence pass) are reported apart.
    """
    from idp_common.models import ProcessingIssue

    return ProcessingIssue(
        stage="assessment",
        severity="warning",
        code=GEOMETRY_DEADLINE_CODE,
        message=(
            f"Bounding boxes were located for {outcome.leaves_grounded} value(s) "
            f"and not for the other {outcome.leaves_left}: locating them stopped "
            "to stay within the Lambda time limit. The stop changed no extracted "
            "value or confidence score; any other issue on this section still "
            "applies."
        ),
        root_cause=(
            "OCR geometry grounding reached the invocation's deadline after "
            f"{outcome.seconds:.0f} s; a long section processed by one agent leaves "
            "it little time"
        ),
        section_id=section_id,
        details={
            "leaves_grounded": outcome.leaves_grounded,
            "leaves_left": outcome.leaves_left,
            "seconds": round(outcome.seconds, 1),
        },
    )


# Minimum Jaccard token-overlap for a fuzzy single-line match.
_FUZZY_MATCH_THRESHOLD = 0.6

# Minimum character-level Levenshtein similarity for the last-resort fuzzy tier
# (matches the evaluation module's default FUZZY threshold). Catches OCR noise /
# near-misses (e.g. "Acme Corp" vs "Acrne Corp"), NOT reformatting — that is
# handled by format variants + type-aware equality below.
_LEVENSHTEIN_MATCH_THRESHOLD = 0.8

# Cap on how many adjacent lines a single value may span (multi-line union).
# Keeps unions tight; multi-line addresses/cells are typically 2-4 lines.
_MAX_SPAN_LINES = 6

#: Separator punctuation collapsed to a space *inside* a string before matching.
#:
#: The defect this closes is in the SPAN tier rather than in anything about lists
#: (#1520). A value written across two OCR lines carries a separator **at the line
#: break that the page does not have**: the document reads ``"510 W. 24th Street,
#: #2"`` then ``"Sioux Falls, SD 57105"``, and extraction returns the two joined by
#: ``", "``. :func:`_collect_span_candidates` joins consecutive lines with a single
#: space and requires exact equality, so that one extra comma defeats the span and
#: the field falls back to whatever fragment matched — measured cases include a box
#: on the OCR line ``"1"`` for a full street address and on ``"A."`` for a thesis
#: title. Collapsing the separators on both sides makes the two agree.
#:
#: ⚠️ **Only ``,`` and ``;``, and the exclusions are measured rather than cautious.**
#: Adding ``/`` and ``|`` was tried over the same corpus and is worse on both counts:
#: it loses a box, and it moves five date boxes to a *different* rendering of the
#: same date (two of them onto another page), because ``/`` is the separator
#: :func:`_value_variants` builds its ``%m/%d/%Y`` forms from — so stripping it lets
#: a reformatted variant outrank the line carrying the value verbatim. ``/`` is also
#: how a model composes a label that is nowhere on the page (``"Request/Approval"``,
#: ``"Yes/No"``), and giving those a box is the #1519 harm rather than a fix.
#:
#: ⚠️ **The trailing ``\s`` is the load-bearing part, not a tidiness detail.** A
#: separator a model inserted at a join is followed by whitespace (``", "``); one
#: *inside* a token is digit grouping or OCR noise and must be left alone. Collapsing
#: those too costs 60 boxes on a deliberately-garbled OCR corpus: the line
#: ``"2,6,6914"`` is a mangled ``"2,669.14"`` that the Levenshtein tier matches at
#: 0.875, and substituting a space **adds a character that was never there**, pushing
#: the character distance past the threshold. Those boxes were correct — they sat on
#: the amount — so the narrower rule keeps a tier this one has no business touching.
#:
#: This runs on **both** an extracted value and an OCR line, since one function
#: normalizes both. It can therefore only make the two *agree* about punctuation
#: they already differ on; it never adds text to either side.
_INTERNAL_SEPARATORS = re.compile(r"[,;]+\s")


def _normalize(text: Any) -> str:
    """Casefold, collapse separators and whitespace, strip surrounding punctuation."""
    if text is None:
        return ""
    s = str(text).casefold()
    # Internal separator punctuation -> space, so a value and the OCR line it came
    # from compare equal when only their separators differ (see the constant).
    s = _INTERNAL_SEPARATORS.sub(" ", s)
    # Collapse all whitespace runs to single spaces.
    s = re.sub(r"\s+", " ", s).strip()
    # Strip leading/trailing punctuation that commonly differs between an
    # extracted value and the OCR line it came from (e.g. "$1,234.00" vs "1,234.00").
    s = s.strip(" \t\n\r.,;:!?\"'()[]{}<>|$%*#-_=")
    return s


def _tokens(text: str) -> set:
    """Word-token set of an already-normalized string."""
    return set(re.findall(r"[^\W_]+", text)) if text else set()


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / len(a | b)


# --------------------------------------------------------------------------- #
# Format-aware matching helpers
#
# Extraction often canonicalizes a value to a schema-prescribed format that does
# NOT match how it is rendered in the document (and thus in OCR text): a date
# extracted as "2022-04-04" appears as "04/04/2022"; an amount "1234.00" appears
# as "$1,234.00"; a phone "+15551234567" appears as "(555) 123-4567". Plain text
# matching then fails and the field gets no geometry. These helpers bridge that
# gap two ways: (1) type-aware equality — parse both the value and an OCR line as
# the same logical type (date/number) and compare the parsed forms; (2) value
# variants — render the value in the common surface forms so the existing
# exact/substring/span matcher can hit. Both are precision-preserving: a parse
# must succeed on BOTH sides, so unrelated text never spuriously matches.
# --------------------------------------------------------------------------- #

# Hint values describing the logical type of a field, used to choose which
# format bridges to attempt. Resolved from the JSON-Schema (type/format) when
# available, else inferred from the value itself.
HINT_DATE = "date"
HINT_NUMBER = "number"
HINT_PHONE = "phone"
HINT_STRING = "string"


def _parse_date(text: Any):
    """Parse a string as a date, returning a ``date`` or None.

    Uses dateutil when available (handles most human formats). Conservative:
    requires the string to actually contain digits so plain words ("March")
    or arbitrary tokens don't parse into today's date.
    """
    if text is None:
        return None
    s = str(text).strip()
    if not s or not any(ch.isdigit() for ch in s):
        return None
    # A real date needs a separator or a month name — otherwise a bare number
    # like "1234.00" or "100" would parse as a date (dateutil is permissive).
    if not (re.search(r"[/\-.:]", s) or re.search(r"[A-Za-z]", s)):
        return None
    try:
        from dateutil import parser as _dateparser

        if len(re.sub(r"\D", "", s)) < 4:
            return None
        return _dateparser.parse(s, fuzzy=False).date()
    except Exception:  # noqa: BLE001 - any parse failure -> not a date
        return None


def _parse_number(text: Any) -> Optional[float]:
    """Parse a string as a number, stripping currency/commas/parens, or None."""
    if text is None:
        return None
    s = str(text).strip()
    if not s or not any(ch.isdigit() for ch in s):
        return None
    # Accounting negatives: (1,234.00) -> -1234.00
    neg = s.startswith("(") and s.endswith(")")
    cleaned = re.sub(r"[,$%\s()]", "", s)
    # Reject things that aren't basically a number (e.g. "12 Main St" -> "12MainSt").
    if not re.fullmatch(r"[-+]?\d*\.?\d+", cleaned):
        return None
    try:
        val = float(cleaned)
        return -val if neg else val
    except (ValueError, TypeError):
        return None


def _digits(text: Any) -> str:
    """All digits in a string (for phone-number comparison)."""
    return re.sub(r"\D", "", str(text)) if text is not None else ""


def _levenshtein_sim(a: str, b: str) -> float:
    """Character-level Levenshtein similarity (0-1), reusing the evaluation module.

    Returns 0.0 on import failure (the tier is then simply inert). Guarded so an
    empty/degenerate string never claims a spurious match.
    """
    if not a or not b:
        return 0.0
    try:
        from idp_common.evaluation.text_matching import fuzz_score

        return fuzz_score(a, b)
    except Exception:  # noqa: BLE001 - keep grounding resilient if eval is absent
        return 0.0


def _stripped_len(text: str) -> Optional[int]:
    """Length of ``text`` after the stripping :func:`fuzz_score` applies.

    Split out so a caller sweeping many lines against ONE value can compute the
    value's length once instead of per line — see the ``a_stripped_len`` argument
    of :func:`_levenshtein_can_reach`. None when the evaluation module is absent,
    which callers must read as "cannot bound" rather than as a length of zero.
    """
    try:
        from idp_common.evaluation.text_matching import strip_punctuation_space

        return len(strip_punctuation_space(text))
    except Exception:  # noqa: BLE001 - keep grounding resilient if eval is absent
        return None


def _levenshtein_can_reach(
    a: str, b: str, threshold: float, a_stripped_len: Optional[int] = None
) -> bool:
    """Could character similarity between ``a`` and ``b`` reach ``threshold``?

    An **exact** bound, not a heuristic, so skipping on a False answer cannot
    change any result. :func:`fuzz_score` is ``1 - distance / max(len)`` over
    punctuation-stripped strings, and Levenshtein distance is at least the
    difference in length, so::

        similarity <= 1 - |la - lb| / max(la, lb) == min(la, lb) / max(la, lb)

    When that ceiling is below the threshold the O(n·m) dynamic program cannot
    produce a match and is pure cost. It is computed over the SAME stripping
    ``fuzz_score`` applies, because stripping changes both lengths and a bound
    taken before it is not a bound after it.

    Why it is worth having: this sweep runs whenever no whole-string candidate
    exists, and #1519 made that far more common by stopping a ``_TIER_WEAK_PARTIAL``
    fragment from short-circuiting it. Reaching the verdict "nothing here resembles
    this value" then means a full DP against every line on the page, for every long
    value. Measured over 50 real sections, grounding went from 4.6s to 25.4s with
    98% of it inside ``fuzz_score`` at 165M inner comparisons; with this guard it is
    0.5s and the grounding results are identical. That cost lands in the Assessment
    Lambda, which has a wall-clock budget, so leaving it would trade wrong boxes for
    unscored rows.

    Returns True when the bound cannot be computed, so a missing evaluation
    module leaves behaviour unchanged rather than silently narrowing the tier.
    """
    if not a or not b:
        return False
    try:
        from idp_common.evaluation.text_matching import strip_punctuation_space

        la = _stripped_len(a) if a_stripped_len is None else a_stripped_len
        lb = len(strip_punctuation_space(b))
    except Exception:  # noqa: BLE001 - keep grounding resilient if eval is absent
        return True
    if la is None:
        return True
    return _length_can_reach(la, lb, threshold)


def _length_can_reach(la: int, lb: int, threshold: float) -> bool:
    """The length half of :func:`_levenshtein_can_reach`, on stripped lengths."""
    if not la or not lb:
        return False
    return min(la, lb) / max(la, lb) >= threshold


def _infer_hint(value: Any) -> str:
    """Infer a field's logical type from the value itself (heuristic fallback).

    Order matters:
    - PHONE before NUMBER: a phone-shaped value ("+1 (555) 123-4567") would parse
      as a number and then miss digit-suffix matching against "(555) 123-4567".
      Requires 7-15 digits AND phone punctuation (+, (), -, space) and nothing
      else, so a bare integer falls through to NUMBER.
    - NUMBER before DATE: a genuine date ("04/04/2022") fails the strict numeric
      regex, while a bare number ("1234.00") must NOT be mistaken for a date
      (dateutil is permissive).
    """
    s = str(value).strip() if value is not None else ""
    digits = _digits(value)
    # PHONE: 7-15 digits with phone punctuation and nothing else, AND not a date
    # ("2022-04-04" is digits+dashes but is a date) and not a plain decimal.
    if (
        7 <= len(digits) <= 15
        and len(digits) == len(re.sub(r"[\s\-().+]", "", s))
        and re.search(r"[()+]|\d[\s\-]\d", s)
        and "." not in s
        and _parse_date(value) is None
    ):
        return HINT_PHONE
    if _parse_number(value) is not None:
        return HINT_NUMBER
    if _parse_date(value) is not None:
        return HINT_DATE
    return HINT_STRING


# JSON-Schema 'format' values that imply a date.
_SCHEMA_DATE_FORMATS = {"date", "date-time", "datetime"}
_SCHEMA_NUMBER_TYPES = {"number", "integer"}


def _resolve_hint(value: Any, schema_hint: Optional[Dict[str, Any]]) -> str:
    """Resolve a field's logical type: JSON-Schema hint first, else value-based.

    ``schema_hint`` is the field's JSON-Schema fragment (``{"type":..,"format":..}``).
    When it names a date/number type we trust it; otherwise (or absent) we infer
    from the value so any config benefits without declaring formats.
    """
    if isinstance(schema_hint, dict):
        fmt = str(schema_hint.get("format", "")).lower()
        typ = str(schema_hint.get("type", "")).lower()
        if fmt in _SCHEMA_DATE_FORMATS:
            return HINT_DATE
        if typ in _SCHEMA_NUMBER_TYPES:
            return HINT_NUMBER
        # A string field whose value still looks like a date/number/phone is
        # bridged via the value-based inference (the schema didn't forbid it).
    return _infer_hint(value)


def _value_variants(value: Any, hint: str) -> List[str]:
    """Surface-form renderings of ``value`` to try against OCR text.

    Always includes the value as-is. For dates/numbers, adds the common ways the
    same logical value is written in documents so the exact/substring matcher can
    hit despite reformatting. All variants are returned RAW (the caller normalizes).
    """
    variants: List[str] = [str(value)] if value is not None else []
    if hint == HINT_DATE:
        d = _parse_date(value)
        if d is not None:
            for fmt in (
                "%m/%d/%Y",
                "%-m/%-d/%Y",
                "%d/%m/%Y",
                "%m-%d-%Y",
                "%d-%m-%Y",
                "%Y/%m/%d",
                "%Y-%m-%d",
                "%B %d, %Y",
                "%b %d, %Y",
                "%d %B %Y",
                "%d %b %Y",
                "%m/%d/%y",
                "%-m/%-d/%y",
            ):
                try:
                    variants.append(d.strftime(fmt))
                except ValueError:
                    continue
    elif hint == HINT_NUMBER:
        n = _parse_number(value)
        if n is not None:
            # Integer-valued -> also a no-decimal form; always a thousands form.
            as_int = int(n) if n == int(n) else None
            cores = []
            if as_int is not None:
                cores += [f"{as_int}", f"{as_int:,}"]
            cores += [f"{n:.2f}", f"{abs(n):,.2f}", f"{n}"]
            for core in cores:
                variants.append(core)
                variants.append(f"${core}")
    return variants


def _type_equal(value: Any, line_text: Any, hint: str) -> bool:
    """True when ``value`` and an OCR line are the SAME logical value by type.

    This is the robust bridge for reformatting (e.g. 2022-04-04 == 04/04/2022),
    where character/­token similarity is low but the parsed values are identical.
    Requires a successful parse on BOTH sides, so it never matches unrelated text.
    """
    if hint == HINT_DATE:
        dv = _parse_date(value)
        return dv is not None and dv == _parse_date(line_text)
    if hint == HINT_NUMBER:
        nv = _parse_number(value)
        nl = _parse_number(line_text)
        return nv is not None and nl is not None and nv == nl
    if hint == HINT_PHONE:
        dv = _digits(value)
        dl = _digits(line_text)
        if len(dv) < 7 or len(dl) < 7:
            return False
        # Exact, or one is a suffix of the other (country-code prefix differs,
        # e.g. "+1 555 123 4567" vs "(555) 123-4567"). Bounded to phone lengths.
        return dv == dl or (
            len(dl) <= 15 and len(dv) <= 15 and (dv.endswith(dl) or dl.endswith(dv))
        )
    return False


def _is_digit(ch: str) -> bool:
    """An ASCII digit. ``str.isdigit`` also accepts superscripts such as ``"²"``."""
    return "0" <= ch <= "9"


#: A date written with slashes: two slashes (``12/17/2024``, ``2024/12/17``), or
#: one slash beside a four-digit year (``12/2024``). Matched against the whole
#: maximal run of digits and slashes around a slash.
_SLASH_DATE = re.compile(r"\d{1,4}/\d{1,2}/\d{1,4}|\d{1,2}/\d{4}|\d{4}/\d{1,2}")
#: The longest such run (``2024/12/17``); a longer run is not a date.
_SLASH_DATE_MAX_LEN = 10


def _slash_in_date(text: str, i: int) -> bool:
    """Is the slash at ``text[i]`` part of a date, rather than a ratio or fraction?

    Only a date's slash joins digits into one run. ``120/80`` (blood pressure),
    ``75/100`` (a score), ``10/325`` (a dose) and ``3/12`` (page 3 of 12) print
    numbers that are values in their own right. The scan is bounded by the
    longest date, so it costs the same however long the line is.
    """
    lo = i
    while lo > 0 and i - lo <= _SLASH_DATE_MAX_LEN and text[lo - 1] in "0123456789/":
        lo -= 1
    hi = i + 1
    while (
        hi < len(text) and hi - i <= _SLASH_DATE_MAX_LEN and text[hi] in "0123456789/"
    ):
        hi += 1
    run = text[lo:hi]
    return len(run) <= _SLASH_DATE_MAX_LEN and _SLASH_DATE.fullmatch(run) is not None


def _joins_digit(text: str, i: int, step: int) -> bool:
    """Does the character at ``text[i]`` continue a digit run, reading by ``step``?

    True for a digit, and for a decimal point, thousands comma or date slash whose
    next character in the same direction is a digit (``"75"`` in ``"75.34"``,
    ``"1,275"`` or the date ``"12/17/2024"``). Anything else — space, ``$``,
    ``%``, a unit, a sign, a hyphen, a colon, a ratio's slash, closing punctuation,
    the end of the line — is a token boundary.

    A date's slash is there because a date component is part of a date, not a
    number printed on its own: without it a value with its decimals dropped (``17``
    for ``$17.49``) found a "whole" ``17`` inside ``12/17/2024``, which then
    outranked the line that really holds the amount. Only a date's slash joins —
    see :func:`_slash_in_date`.

    One exception, reading rightwards: a comma followed by one or two digits and
    then a non-digit is a **decimal comma** (``"1250,00"``), since a thousands group
    is always three digits. The integer part ends there, so it is a boundary. No
    surface form of a number renders a decimal comma, so for a European amount the
    integer part is the only form that can match at all, and demoting it would
    hand the box to any other line printing that integer.
    """
    if not 0 <= i < len(text):
        return False
    ch = text[i]
    if _is_digit(ch):
        return True
    j = i + step
    if not (ch in ".,/" and 0 <= j < len(text) and _is_digit(text[j])):
        return False
    if ch == "/":
        return _slash_in_date(text, i)
    if ch == "," and step > 0:
        run = 0
        while j + run < len(text) and _is_digit(text[j + run]):
            run += 1
        return run not in (1, 2)
    return True


def _containing_number(text: str, start: int, end: int) -> Tuple[int, int]:
    """Bounds of the run of digits joined by ``.`` or ``,`` holding ``[start:end]``."""
    while start > 0 and (
        _is_digit(text[start - 1])
        or (text[start - 1] in ".," and start >= 2 and _is_digit(text[start - 2]))
    ):
        start -= 1
    while end < len(text) and (
        _is_digit(text[end])
        or (text[end] in ".," and end + 1 < len(text) and _is_digit(text[end + 1]))
    ):
        end += 1
    return start, end


def _only_inside_longer_number(
    norm_variant: str, norm_text: str, value_number: Optional[float] = None
) -> bool:
    """True when every occurrence of a numeric variant in a line is digit-embedded.

    The question is whether the line prints the number as a whole token, or only
    contains its digits inside a longer number; :func:`_whole_number_starts`
    answers it per occurrence, and one whole occurrence anywhere in the line is
    enough. False when the variant does not occur at all. Callers apply this to
    NUMBER values only.
    """
    if not norm_variant or norm_variant not in norm_text:
        return False
    return (
        next(_whole_number_starts(norm_variant, norm_text, value_number), None) is None
    )


def _whole_number_starts(
    norm_variant: str, norm_text: str, value_number: Optional[float] = None
) -> Iterator[int]:
    """Start of every occurrence of a numeric variant that is a whole number (#1565).

    An occurrence is whole when neither neighbour continues a digit run (see
    :func:`_joins_digit`). A side is only checked where the variant itself ends
    in a digit, so a sign or symbol that is part of the variant is never mistaken
    for a neighbour.

    An occurrence also counts as whole when the longer number around it is the
    value itself written with more zeros (``"075.00"``, ``"75.000"``, or an item
    number ``"0075"`` for 75), compared via ``value_number`` (unsigned, as the
    unsigned variant already matches a value printed without its sign). Only a
    number joined by ``.`` or ``,`` is read this way, so a date component still
    counts as embedded. Such a longer number yields one start, however many times
    the variant recurs inside it.

    The same rule decides two things, so they cannot disagree: the tier of a line
    (:func:`_only_inside_longer_number`) and which word of the line a whole-number
    match narrows to (:func:`_word_span_box`), so ``"75"`` on the line ``"Total 75
    and 750"`` is boxed to the word ``"75"``.
    """
    if not norm_variant:
        return
    check_left = _is_digit(norm_variant[0])
    check_right = _is_digit(norm_variant[-1])
    # The skip below relies on the longer number around an occurrence holding only
    # digits, "." and ",", which holds only when the variant itself does ("10 10"
    # can recur just past the number around its first occurrence).
    can_skip = all(_is_digit(c) or c in ".," for c in norm_variant)
    start = norm_text.find(norm_variant)
    while start != -1:
        end = start + len(norm_variant)
        left_joined = check_left and _joins_digit(norm_text, start - 1, -1)
        right_joined = check_right and _joins_digit(norm_text, end, 1)
        resume = start + 1
        if not left_joined and not right_joined:
            yield start
        elif value_number is not None:
            lo, hi = _containing_number(norm_text, start, end)
            if hi - lo > len(norm_variant) and _parse_number(norm_text[lo:hi]) == abs(
                value_number
            ):
                yield start
            # Every later occurrence inside the same longer number is joined on
            # its left and has the same number around it, so it cannot decide
            # anything; skipping it keeps a long digit run linear, not quadratic.
            if can_skip:
                resume = max(resume, hi)
        start = norm_text.find(norm_variant, resume)


#: Scripts whose words are separated by spaces and written without attached
#: clitics, so two adjacent letters are inside one word and a letter beside a space
#: or punctuation starts or ends one. Only there does a word boundary carry
#: information: Han, Kana and Thai text has no spaces between words, and Arabic,
#: Hebrew and Hangul attach articles, prepositions and particles to the word they
#: govern (``والرياض``, ``서울에서``), so a value inside a longer run of those scripts
#: is often the word itself. Letters of other scripts are therefore never read
#: as continuing a word, which leaves letter matching there as it was. Digits are
#: read in every script: a ``"3"`` inside ``"13号楼"`` is part of the number 13.
_SPACE_DELIMITED_SCRIPTS = ("LATIN ", "GREEK ", "CYRILLIC ")


#: Character classes for :func:`_word_class`.
_WORD_LETTER = "letter"
_WORD_DIGIT = "digit"


def _word_class(ch: str) -> Optional[str]:
    """``_WORD_LETTER``, ``_WORD_DIGIT``, or None for a character that is a boundary.

    A letter is an ASCII letter, a letter of one of
    :data:`_SPACE_DELIMITED_SCRIPTS`, or a combining mark (the accent of a
    decomposed ``"é"`` belongs to the letter before it). A digit is any decimal
    digit, in any script. Everything else is None: underscore and punctuation,
    as in :func:`_tokens`; letters of other scripts; and a character with no
    Unicode name, which cannot be placed in a script.
    """
    if ch.isascii():
        if ch.isalpha():
            return _WORD_LETTER
        return _WORD_DIGIT if ch.isdigit() else None
    if ch.isdecimal():
        return _WORD_DIGIT
    if unicodedata.category(ch).startswith("M"):
        return _WORD_LETTER
    if ch.isalpha() and unicodedata.name(ch, "").startswith(_SPACE_DELIMITED_SCRIPTS):
        return _WORD_LETTER
    return None


def _edge_kind(edge: str, neighbour: str) -> str:
    """How an occurrence ending in ``edge`` meets ``neighbour`` on the line.

    ``"cut"`` when both are letters or both are digits: the occurrence is part
    of a longer word or number (``"pa"`` in ``"patient"``, ``"75"`` in
    ``"750"``). ``"glued"`` when one is a letter and the other a digit: a unit,
    currency code or state code written against a number (``"10kg"``,
    ``"USD1,250.00"``, ``"CA95112"``), which is usually the word, and sometimes a
    letter of a code (``"m"`` in ``"m1"``). ``"clear"`` otherwise.
    """
    cls = _word_class(edge)
    other = _word_class(neighbour)
    if cls is None or other is None:
        return "clear"
    return "cut" if cls == other else "glued"


def _internal_marks(needle: str) -> frozenset:
    """Punctuation printed inside ``needle``, between its first and last character.

    Spaces are not marks: they separate words of a phrase rather than joining the
    parts of one token.
    """
    return frozenset(
        ch for ch in needle[1:-1] if not ch.isspace() and _word_class(ch) is None
    )


def _edge_kind_at(edge: str, hay: str, i: int, step: int, marks: frozenset) -> str:
    """:func:`_edge_kind` of an occurrence edge against ``hay[i]``, reading by ``step``.

    A value spelled with internal punctuation is a token made of parts joined by
    that mark: ``"p.a"`` (``"P.A."``), ``"a-1"``, ``"12/05"``. The same mark
    followed by a letter or digit therefore continues the token rather than ending
    it, so ``"p.a"`` is cut, not whole, in ``"p.a.c.e"`` — it is a prefix of a
    longer abbreviation exactly as ``"pa"`` is a prefix of ``"patient"``. The
    character after the mark decides the kind, as a direct neighbour would.

    Only a mark the value itself contains is read this way. For a value without it
    the mark is a boundary as before: ``"co"`` is whole in ``"co-op"``, ``"smith"``
    in ``"smith-jones"`` and ``"neil"`` in ``"o'neil"``, where the punctuation
    joins two words rather than continuing one.
    """
    if not 0 <= i < len(hay):
        return "clear"
    ch = hay[i]
    if ch in marks:
        j = i + step
        if _is_possessive(hay, i, step):
            return "clear"
        if 0 <= j < len(hay) and _word_class(hay[j]) is not None:
            return _edge_kind(edge, hay[j])
    return _edge_kind(edge, ch)


def _is_possessive(hay: str, i: int, step: int) -> bool:
    """Is ``hay[i]`` the apostrophe of a possessive ``'s`` ending a word?

    ``"o'neil"`` in ``"o'neil's"``: the apostrophe is a mark of the value, but
    ``'s`` is a clitic on the name, not more of it, so it ends the token.
    """
    if step < 0 or hay[i] not in "'’":
        return False
    j = i + 1
    return (
        j < len(hay)
        and hay[j] == "s"
        and (j + 1 >= len(hay) or _word_class(hay[j + 1]) is None)
    )


def _word_starts(needle: str, hay: str, allow_glued: bool = False) -> List[int]:
    """Start of every occurrence of ``needle`` in ``hay`` that is a whole word.

    An occurrence is whole when neither edge is ``"cut"`` nor, unless
    ``allow_glued``, ``"glued"`` (see :func:`_edge_kind_at`). So ``"pa"`` is whole
    in ``"philadelphia pa 19104"`` and ``"pa."``, whole only with ``allow_glued``
    in ``"pa19104"``, and never in ``"patient"`` or ``"spa"``; ``"suite 75"`` is
    never whole in ``"suite 750"``, nor ``"p.a"`` in ``"p.a.c.e"``. An edge that
    is itself punctuation (``"a+"``) is always clear.
    """
    starts: List[int] = []
    if not needle:
        return starts
    blocked = ("cut",) if allow_glued else ("cut", "glued")
    first, last = needle[0], needle[-1]
    marks = _internal_marks(needle)
    start = hay.find(needle)
    while start != -1:
        end = start + len(needle)
        left = _edge_kind_at(first, hay, start - 1, -1, marks) in blocked
        right = _edge_kind_at(last, hay, end, 1, marks) in blocked
        if not left and not right:
            starts.append(start)
        start = hay.find(needle, start + 1)
    return starts


def _best_occurrence(needle: str, hay: str) -> Optional[str]:
    """The best occurrence of ``needle`` in ``hay``: ``"clear"``, ``"glued"``, ``"cut"``.

    ``"clear"`` when some occurrence is a whole word (``_word_starts(needle, hay)``
    is non-empty), else ``"glued"`` when some occurrence is whole allowing glue
    (``_word_starts(needle, hay, allow_glued=True)`` is non-empty), else ``"cut"``;
    None when ``needle`` does not occur. One pass that stops at the first whole
    occurrence, instead of the two full passes those calls make: on a short value
    such as ``"m"`` most lines of a page hold it somewhere, and each occurrence
    reads both its edges.
    """
    if not needle:
        return None
    first, last = needle[0], needle[-1]
    marks = _internal_marks(needle)
    best: Optional[str] = None
    start = hay.find(needle)
    while start != -1:
        left = _edge_kind_at(first, hay, start - 1, -1, marks)
        if left != "cut":
            right = _edge_kind_at(last, hay, start + len(needle), 1, marks)
            if right != "cut":
                if left != "glued" and right != "glued":
                    return "clear"
                best = "glued"
        if best is None:
            best = "cut"
        start = hay.find(needle, start + 1)
    return best


def _whole_starts_of(
    norm_value: str, hint: str, value_number: Optional[float]
) -> Callable[[str], List[int]]:
    """The whole-occurrence rule for a value of this ``hint``, as a function of a text.

    A number is whole by the digit-run rule (:func:`_whole_number_starts`, #1565),
    anything else on word boundaries (:func:`_word_starts`, #2456). This is what a
    line matched at ``_TIER_SUBSTRING`` was matched on, so narrowing the box uses
    the same rule.
    """
    if hint == HINT_NUMBER:
        return lambda text: list(_whole_number_starts(norm_value, text, value_number))
    return lambda text: _word_starts(norm_value, text)


def _short_value_max_len(threshold: float) -> int:
    """Longest value the character-similarity tier cannot match with one typo.

    That tier accepts a line at ``1 - distance / length >= threshold``, so a value
    of ``n`` characters tolerates a single differing character only when
    ``(n - 1) / n >= threshold``. Below that length the ladder already treats the
    value as too short for any approximate evidence; a value found *inside* a
    longer word is approximate evidence of the same kind. Computed in integers
    so a float rounding of ``1 / (1 - threshold)`` cannot move the bound.
    """
    n = 1
    while (n - 1) < threshold * n:
        n += 1
    return n - 1


#: A value other than a NUMBER that is at most this long (after
#: :func:`_normalize`) is matched only on word boundaries (#2456). Derived from
#: :data:`_LEVENSHTEIN_MATCH_THRESHOLD`: four
#: characters at the 0.8 threshold. See :func:`_short_value_max_len`.
#:
#: The coincidence rate is what makes these values different. Over the PDF text
#: layers in ``samples/``, grounding every distinct word with no disambiguator put
#: the box on a line holding the word only inside a longer word for 62% of
#: one-character values, 57% of two, 16% of three and 13% of four, against 4% or
#: less from five characters on — although every one of them was printed as a
#: whole word in the same section. ``"PA"`` inside ``"Patient"`` or ``"M"`` inside
#: ``"Medical"`` says nothing about where the value is, so such a hit is not a
#: candidate at all: the field takes the no-match path (no box under
#: ``ocr_only``, the model's box tagged ``"llm"`` under ``llm_grounded``) rather
#: than a box that reads as a verbatim OCR match.
_SHORT_VALUE_MAX_LEN = _short_value_max_len(_LEVENSHTEIN_MATCH_THRESHOLD)


def load_page_ocr_data(
    pages: Dict[str, Any], page_ids: List[str], page_offset: int = 0
) -> Dict[int, Dict[str, Any]]:
    """
    Load ``pageData.json`` for each page in ``page_ids`` keyed by its **1-based
    SECTION-RELATIVE page number** (NOT the document-absolute page id).

    The returned key becomes ``geometry.page`` on every grounded field, and the UI
    navigates with ``sectionPageIds[geometry.page - 1]`` — i.e. it expects page 1 to
    be the FIRST page of the section. Keying by ``int(page_id)`` (document-absolute)
    made a section that starts at doc page 2 emit ``page: 2`` for its first page, so
    the viewer jumped to the wrong page (off by the section's start offset). Keying
    by position within the section fixes this for every grounding path (ocr_only,
    llm_grounded, standalone Assessment step, and the sharded agentic path).

    ``page_ids`` MUST be in section reading order (callers pass ``sorted_page_ids``).
    ``page_offset`` shifts the section-relative numbering for callers that pass only
    a *slice* of the section's pages — the sharded path passes
    ``sorted_page_ids[page_start:page_end]`` with ``page_offset=page_start`` so a
    shard's pages still number relative to the WHOLE section (e.g. a shard over
    section pages 6-10 yields keys 6-10, not 1-5).

    Pages without an ``ocr_page_data_uri`` (older documents) or whose artifact cannot
    be read are simply omitted from the result, so callers degrade gracefully — the
    section-relative numbering of the surviving pages is unaffected (it is derived
    from the page's position in ``page_ids``, not from how many loaded).

    Args:
        pages: Document.pages mapping (page_id -> Page).
        page_ids: Page IDs belonging to the section (or shard), in reading order.
        page_offset: 0-based offset of ``page_ids[0]`` within the full section.

    Returns:
        Mapping of ``section-relative 1-based page number`` -> parsed pageData dict,
        only for pages that have usable data.
    """
    result: Dict[int, Dict[str, Any]] = {}
    for local_idx, page_id in enumerate(page_ids):
        section_page = page_offset + local_idx + 1  # 1-based, section-relative
        page = pages.get(page_id)
        if page is None:
            continue
        uri = getattr(page, "ocr_page_data_uri", None)
        if not uri:
            continue
        try:
            page_data = s3.get_json_content(uri)
        except Exception as e:
            logger.warning(
                f"Could not read pageData.json for page {page_id} ({uri}): {e}"
            )
            continue
        if isinstance(page_data, dict):
            result[section_page] = page_data
    return result


def _union_box(boxes: List[Dict[str, float]]) -> Dict[str, float]:
    """Union a list of 0-1 ``{left,top,width,height}`` boxes into a bounding box."""
    lefts = [b["left"] for b in boxes]
    tops = [b["top"] for b in boxes]
    rights = [b["left"] + b["width"] for b in boxes]
    bottoms = [b["top"] + b["height"] for b in boxes]
    left = min(lefts)
    top = min(tops)
    return {
        "left": left,
        "top": top,
        "width": max(rights) - left,
        "height": max(bottoms) - top,
    }


def _line_box(line: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Return a line's 0-1 boundingBox dict, or None if it has no geometry."""
    geom = line.get("geometry")
    if not isinstance(geom, dict):
        return None
    bb = geom.get("boundingBox")
    if not isinstance(bb, dict):
        return None
    # Defensive: require the four expected keys.
    if not all(k in bb for k in ("left", "top", "width", "height")):
        return None
    return {
        "left": bb["left"],
        "top": bb["top"],
        "width": bb["width"],
        "height": bb["height"],
    }


def _normalized_words(texts: List[str]) -> Tuple[str, List[int]]:
    """Words joined with single spaces and normalized like a line, with the index
    of the word each character came from (-1 for a joining space).

    This re-applies :func:`_normalize`'s rules per character, so that a position
    in the result can be mapped back to a word: casefold, a run of ``,``/``;``
    followed by whitespace dropped (the whitespace stays), every whitespace run
    collapsed to one space. ``_normalize``'s last step, stripping leading and
    trailing punctuation, is deliberately not applied: the result is only
    searched for a value as a substring. Should the two ever drift apart, the
    search misses and the caller keeps the line box, so the failure is benign;
    ``TestWordSpanNormalizationMatchesTheLine`` pins them together.
    """
    chars: List[str] = []
    owner: List[int] = []
    for k, text in enumerate(texts):
        if chars:
            chars.append(" ")
            owner.append(-1)
        for ch in text.casefold():
            chars.append(ch)
            owner.append(k)
    norm: List[str] = []
    norm_owner: List[int] = []
    n = len(chars)
    i = 0
    while i < n:
        ch = chars[i]
        if ch in ",;":
            j = i
            while j < n and chars[j] in ",;":
                j += 1
            if j < n and chars[j].isspace():
                i = j
                continue
        if ch.isspace():
            if norm and norm[-1] != " ":
                norm.append(" ")
                norm_owner.append(-1)
            i += 1
            continue
        norm.append(ch)
        norm_owner.append(owner[i])
        i += 1
    return "".join(norm), norm_owner


#: Private key under which a line caches its normalized words (see
#: :func:`_word_span_index`). Like the page-level ``__*_cache__`` keys, it lives
#: only on the in-memory page data grounding reads, which is never written back.
_WORD_SPAN_CACHE_KEY = "__word_span_cache__"


def _word_span_index(
    line: Dict[str, Any],
) -> Optional[Tuple[str, List[int], List[Optional[Dict[str, float]]]]]:
    """``(joined, owner per character, box per word)`` for a line, or None.

    Computed once per line and cached on it. It depends only on the line's
    words, but a value that recurs down a table (a currency code, a unit, a
    repeated amount) substring-matches every row, and without the cache each
    candidate build re-normalized its line character by character. Measured on a
    300-row table where every value matches every row (900 values): 0.43 s with
    line boxes, 1.64 s narrowing uncached, 0.68 s with this cache. None (also
    cached) when the line has fewer than two words or no word carries a box -
    a blocks-based backend whose WORD children carry no Geometry, for instance - so such
    lines skip the normalization entirely.
    """
    cached = line.get(_WORD_SPAN_CACHE_KEY)
    if cached is not None:
        return cached or None
    words = line.get("words")
    result: Optional[Tuple[str, List[int], List[Optional[Dict[str, float]]]]] = None
    if isinstance(words, list) and len(words) >= 2:
        boxes: List[Optional[Dict[str, float]]] = []
        for w in words:
            geom = w.get("geometry") if isinstance(w, dict) else None
            bb = geom.get("boundingBox") if isinstance(geom, dict) else None
            valid = isinstance(bb, dict) and all(
                key in bb for key in ("left", "top", "width", "height")
            )
            boxes.append(bb if valid else None)
        if any(bb is not None for bb in boxes):
            joined, owners = _normalized_words(
                [str(w.get("text") or "") if isinstance(w, dict) else "" for w in words]
            )
            result = (joined, owners, boxes)
    line[_WORD_SPAN_CACHE_KEY] = result if result is not None else False
    return result


def _word_span_box(
    line: Dict[str, Any],
    norm_value: str,
    whole_starts: Optional[Callable[[str], List[int]]] = None,
) -> Optional[Dict[str, float]]:
    """Box of the words inside ``line`` that spell ``norm_value``, or None.

    A value found as a SUBSTRING of a longer OCR line (``"14.05.2024"`` in
    ``"Issue Date 14.05.2024"``) would otherwise get the whole line's box, which
    highlights the label and any other value on the line with it. Textract (and
    the BDA OCR backend, which adapts to the Textract shape) returns a box per
    WORD, and :meth:`OcrService._build_page_data` keeps them as
    ``line["words"]``, so the box can be narrowed to exactly the words the value
    covers.

    The words are joined with single spaces in the order the line lists them - the
    order of the line's own text, which the value just matched - and normalized the
    way :func:`_normalize` normalizes a line (casefold, ``", "``/``"; "`` to a space,
    whitespace collapsed), keeping track of which word each character came from. So
    ``"mr. omar"`` is found in the words ``"To:" "Mr." "Omar"`` exactly as it was
    found in the line text.

    Returns None, and the caller keeps the line box, whenever narrowing is not
    certain: fewer than two words, the value not found in the joined words (for
    instance words listed in another order than the line text), found there more
    than once, or covering a word that has no box. Lines without word geometry
    (plain LLM OCR, paragraph-level Mistral boxes) are therefore unchanged.

    ``whole_starts``, given the joined words, returns the start of every whole
    occurrence of the value, and only those are counted. It is passed for a line
    that matched on a whole occurrence, so the box goes to the occurrence the line
    was matched on: ``"pa"`` in ``"Patient ... PA 19104"`` occurs twice as a
    substring and once as a word (:func:`_word_starts`, #2456), and ``"75"`` in
    ``"Total 75 and 750"`` twice as a substring and once as a whole number
    (:func:`_whole_number_starts`).
    """
    prepared = _word_span_index(line)
    if prepared is None:
        return None
    joined, norm_owner, boxes = prepared
    if whole_starts is not None:
        starts = whole_starts(joined)
        if len(starts) != 1:
            return None
        start = starts[0]
    else:
        start = joined.find(norm_value)
        if start < 0 or joined.find(norm_value, start + 1) >= 0:
            return None
    covered = sorted({k for k in norm_owner[start : start + len(norm_value)] if k >= 0})
    covered_boxes = [boxes[k] for k in covered]
    if not covered_boxes or any(bb is None for bb in covered_boxes):
        return None
    return _union_box([bb for bb in covered_boxes if bb is not None])


# Match precision tiers (lower = more precise). The caller keeps only the best tier
# that matched, then disambiguates ties spatially. Ordering rationale:
#   EXACT     - line text equals the value
#   SUBSTRING - value contained in a single line (whole value covered)
#   SUBSTRING_EMBEDDED - a NUMBER contained in a single line only inside a longer
#               digit run ("75" in "08337510"); any other value written against
#               a number ("kg" in "10kg"); see _TIER_SUBSTRING_EMBEDDED
#   SUBSTRING_INSIDE_WORD - a non-numeric value longer than _SHORT_VALUE_MAX_LEN
#               contained in a single line only inside a longer word
#               ("Smith" in "Smithson"); see _TIER_SUBSTRING_INSIDE_WORD
#   SPAN      - value reconstructed by joining consecutive lines (whole value covered)
#   PARTIAL   - a single line is a fragment of the value (partial coverage)
#   FUZZY     - token-overlap only
# Full-coverage matches (SUBSTRING/SPAN) rank above PARTIAL fragments so a multi-line
# value grounds to the unioned span rather than to one of its individual fragments.
_TIER_EXACT = 1
_TIER_SUBSTRING = 2
#: A NUMBER found in a line only as part of a longer digit run — ``"75"`` inside
#: the invoice id ``"08337510"``, ``"6.0"`` inside ``"126.00 total"`` (#1565).
#:
#: Number values are searched in several surface forms (``75.0`` is also tried as
#: ``"75"`` and ``"75.00"``), and a short form is contained by coincidence in any
#: longer number. Ranked at ``_TIER_SUBSTRING``, such a hit would tie with the line
#: that genuinely prints the value, and which box won would be decided by reading
#: order or by proximity to the LLM's estimate rather than by evidence.
#:
#: **Demotion by exactly one place, not rejection.** A digit run containing the
#: value is not always a coincidence: a model that drops the cents (``272243`` for
#: ``272243.34``) or misreads one digit of a long number still points at the right
#: line, and that is the case where a box matters most — the value is wrong and the
#: box is how a reviewer finds out. Rejecting the hit would remove those boxes.
#: Ranking it immediately below ``_TIER_SUBSTRING`` changes exactly one thing: a
#: line printing the number as a whole token now beats one where it is embedded.
#: Every other comparison is as before — this tier sits above SPAN, so the same
#: sweeps are skipped as for a substring hit, and an embedded hit still supplies
#: the box wherever it did when nothing better exists.
#:
#: Any other value (string, date, phone) takes this tier when it is written
#: against a number (``"kg"`` in ``"10kg"``, ``"M"`` in ``"M1"``), with a word
#: boundary read by :func:`_word_starts` rather than by the digit-run rule
#: (#2456). It does so at any length: such a value is usually the word, so it
#: keeps a box, and sometimes a letter of a code, so a line printing the value on
#: its own outranks it.
_TIER_SUBSTRING_EMBEDDED = 3
#: A non-numeric value found in a line only inside a longer word: ``"Suite 75"``
#: in ``"Suite 750"``, ``"Smith"`` in ``"Smithson"`` (#2456). Only a value longer
#: than :data:`_SHORT_VALUE_MAX_LEN` reaches it; a shorter one found only inside a
#: word is not a candidate at all.
#:
#: It ranks one place below ``_TIER_SUBSTRING_EMBEDDED``, as the short-value rule
#: orders the same two shapes: a value written against a number is usually the
#: word, a value inside a longer word usually a coincidence. At one tier, reading
#: order would decide between ``"Ref 2Smith"`` and ``"Smithson"``. The reason
#: for demoting rather than rejecting is the number rule's: the line may still be
#: the right one (OCR that ran two words together, a model that dropped a suffix),
#: and with nothing better it keeps the box it had. It sits above SPAN, as the
#: embedded tier does, so the same sweeps are skipped as before.
_TIER_SUBSTRING_INSIDE_WORD = 4
_TIER_SPAN = 5
# Type-aware equality (date/number/phone parse to the same value) — high
# precision (both sides must parse), ranks just below direct text coverage and
# above partial/token/char fuzzy. This is what bridges format reformatting
# (e.g. 2022-04-04 == 04/04/2022) that text similarity cannot.
_TIER_TYPED = 6
_TIER_PARTIAL = 7
_TIER_FUZZY = 8
# Character-level Levenshtein near-miss (OCR noise) — last resort.
_TIER_LEVENSHTEIN = 9
# A substring match covering less than _PARTIAL_MIN_COVERAGE of the value — a
# FRAGMENT. Ranked last, BELOW the whole-string fuzzy tiers, because a line
# accounting for a tenth of a value is weaker evidence of where that value sits
# than a line resembling the whole of it (#1519).
_TIER_WEAK_PARTIAL = 10

#: Coverage below which a substring match is demoted to ``_TIER_WEAK_PARTIAL``
#: rather than ranked as a real ``_TIER_PARTIAL`` hit (#1519).
#:
#: ``_TIER_PARTIAL`` asked only "is this line a substring of the value", with no
#: floor, and that caused two separate failures. A fragment was **accepted** as the
#: value's location — a box sat on a single digit for a form id, on a single letter
#: for an author name, and on a different author entirely. And because any
#: candidate at all short-circuits the fuzzy and Levenshtein sweeps, a fragment also
#: **suppressed** the match that was right: where OCR misread one character inside a
#: sentence, the 10-character column header ``"IDENTIFIED"`` (29% coverage) won over
#: the correct whole line at 0.9706 similarity, which was never computed.
#:
#: **Demotion, not rejection — and that choice is measured.** Rejecting a sub-floor
#: match looks safer and does more harm than good. Over 265 populated non-list
#: fields across five real documents, 83 ground via ``_TIER_PARTIAL``; of the 62
#: below half coverage, **48 matched a line whose value genuinely is on the page**,
#: spread across several lines (a 3-line address, a specification assembled from
#: consecutive rows), and only 14 were coincidences. Rejecting them all removes 14
#: wrong boxes at the cost of 48 right ones. No absolute-size rule does better: the
#: best tested — at least 2 tokens and 8 characters — reaches exactly break-even, 8
#: removed for 8 lost, because short real content (``"Carbon plate"``, ``"12
#: inches"``) is lexically indistinguishable from short junk (``"UN 173"``). The
#: property that separates them is spatial, not lexical.
#:
#: So a fragment is kept and ranked **last** instead. A whole-string match outranks
#: it where one exists, and it still supplies the only box where one does not.
#: Measured over 50 sections through the full grounding path: **no box is lost**, 10
#: move to a better match, and the rest are unchanged.
#:
#: 0.5 is where the measured distribution splits. At or above it, matches are
#: correct prefixes and suffixes of a value spanning two OCR lines — ``"PO Box 307,
#: Shortland Street"`` for a value continuing ``", Auckland 1140"``. Below it they
#: are fragments, which may still be the best available evidence but should never
#: beat a line resembling the whole value.
_PARTIAL_MIN_COVERAGE = 0.5

# geometry_source tags for the format-bridged tiers (distinct from "ocr" so they
# are auditable). _TIER_TYPED / variant matches -> "ocr-normalized";
# _TIER_LEVENSHTEIN -> "ocr-fuzzy".
_SOURCE_NORMALIZED = "ocr-normalized"
_SOURCE_FUZZY = "ocr-fuzzy"
#: Provenance for a ``_TIER_WEAK_PARTIAL`` box — the matched line covers less than
#: half the value, so this is the weakest evidence of location the ladder emits and
#: is only ever used when nothing better matched (#1519).
#:
#: It exists to make the box **auditable in an artifact**. Without a distinct tag a
#: fragment-based box is recorded as plain ``"ocr"``, identical to a verbatim match,
#: so neither a reviewer nor a later measurement can tell how much of the value a
#: box actually rests on. Counting this value over a corpus is how to answer "how
#: many boxes are standing on a fragment" without re-deriving the tiers.
_SOURCE_WEAK = "ocr-weak"


def _dedup_norm_variants(variants: Optional[List[str]], norm_value: str) -> List[str]:
    """Normalize + dedupe a value's format variants, preserving order.

    ``variants[0]`` (the primary value) stays first so callers can tag any
    non-primary hit as a format-normalized match.
    """
    src = variants if variants else [norm_value]
    seen: set = set()
    out: List[str] = []
    for v in src:
        nv = _normalize(v)
        if nv and nv not in seen:
            seen.add(nv)
            out.append(nv)
    return out


def _ensure_page_indexes(page_data: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Build (once, cached on ``page_data``) the normalized-line list and the
    EXACT-match index, returning the index.

    Grounding calls into a page once per extracted value (a 300-row × 6-col table
    → 1,800 values). Without caching, every call re-normalized all ~370 lines —
    O(values × lines) work that pushed per-shard grounding of a large table to
    ~60s and toward the shard Lambda's 900s wall. The normalized lines and an
    ``exact-text -> [lines]`` index are computed once and reused; the EXACT index
    turns the common table-cell case (value == one OCR line verbatim) into an O(1)
    dict hit instead of a linear scan + fuzzy ladder. Cached under private keys the
    caller never serializes.
    """
    idx = page_data.get("__exact_index_cache__")
    if idx is not None:
        return idx
    lines = page_data.get("lines")
    norm_lines: List[Tuple[str, Dict[str, Any]]] = (
        [
            (_normalize(line.get("text")), line)
            for line in lines
            if isinstance(line, dict)
        ]
        if isinstance(lines, list)
        else []
    )
    page_data["__norm_lines_cache__"] = norm_lines
    # Token sets per line, cached for the same reason the normalized lines are: the
    # token-overlap sweep runs once per VALUE, so recomputing them there is
    # O(values x lines). That sweep used to be reached rarely — any candidate at all
    # short-circuited it — and #1519 made it reachable for every value whose best
    # match is a fragment, which is a large minority of fields.
    page_data["__norm_tokens_cache__"] = [_tokens(nt) for nt, _ln in norm_lines]
    idx = {}
    for nt, ln in norm_lines:
        if nt:
            idx.setdefault(nt, []).append(ln)
    page_data["__exact_index_cache__"] = idx
    return idx


def _substring_tier(
    norm_value: str, norm_text: str, hint: str, value_number: Optional[float]
) -> Optional[int]:
    """Tier of a line that contains ``norm_value`` without equalling it, or None.

    None means the occurrence is no evidence at all and the line is not a
    candidate. ``value_number`` is the parsed value for a NUMBER ``hint``.

    - A number found only inside a longer digit run is demoted one place, not
      rejected — see ``_TIER_SUBSTRING_EMBEDDED`` (#1565). A longer number that
      is the value with more zeros (``"075.00"`` for 75) is the value, so it keeps
      the substring tier.
    - Any other value is read on word boundaries (#2456): whole is
      ``_TIER_SUBSTRING``; written against a number (``"kg"`` in ``"10kg"``) is
      kept at any length, one place below, so ``"Sex: M"`` beats ``"Room M1"``;
      only inside a longer word is ``_TIER_SUBSTRING_INSIDE_WORD`` for a value
      longer than :data:`_SHORT_VALUE_MAX_LEN` and no evidence for a shorter one
      (``"pa"`` in ``"patient"``).

    The decomposed-string check in :func:`_ground_node` asks the same question of
    a sub-key and the extracted string, so the two cannot disagree.
    """
    if hint == HINT_NUMBER:
        if _only_inside_longer_number(norm_value, norm_text, value_number):
            return _TIER_SUBSTRING_EMBEDDED
        return _TIER_SUBSTRING
    kind = _best_occurrence(norm_value, norm_text)
    if kind == "clear":
        return _TIER_SUBSTRING
    if kind == "glued":
        return _TIER_SUBSTRING_EMBEDDED
    if len(norm_value) <= _SHORT_VALUE_MAX_LEN:
        return None
    return _TIER_SUBSTRING_INSIDE_WORD


def _is_piece_of(fragment: Any, norm_parent: str, schema_hint: Any = None) -> bool:
    """Does ``fragment`` occur in the normalized string ``norm_parent`` as a piece?

    The test :func:`_ground_node` applies before grounding a sub-key of a
    decomposed string as a fragment of it. It accepts exactly what the matcher
    would accept as a line holding the fragment (see :func:`_substring_tier`), so
    ``"PA"`` is not a piece of ``"Patient Services"``: a plain substring test let
    such a key through, and only the matcher's own boundary rule then kept it off
    the page.
    """
    norm_fragment = _normalize(fragment)
    if not norm_fragment or norm_fragment not in norm_parent:
        return False
    if norm_fragment == norm_parent:
        return True
    hint = _resolve_hint(fragment, schema_hint)
    value_number = _parse_number(fragment) if hint == HINT_NUMBER else None
    return _substring_tier(norm_fragment, norm_parent, hint, value_number) is not None


#: Private page-data key caching :func:`_sweep_indexes`.
_SWEEP_INDEX_CACHE_KEY = "__sweep_index_cache__"


def _sweep_indexes(
    page_data: Dict[str, Any],
    norm_lines: List[Tuple[str, Dict[str, Any]]],
    line_tokens: List[set],
) -> Tuple[Dict[str, List[int]], Optional[Dict[int, List[int]]]]:
    """Per-page indexes that bound the fuzzy and Levenshtein sweeps, built once.

    ``(token -> lines holding it, stripped length -> lines of that length)``, by
    position in ``norm_lines``, empty lines left out. Both sweeps used to visit
    every line on the page for every value that reached them, and since #2456 a
    short value found only inside longer words reaches them where it used to stop
    at its embedded hit: on a 1,800-line page that was about three times the
    per-call cost of the substring scan alone. Neither index changes a result:

    - A line sharing no token with the value has a token overlap of 0, below
      ``_FUZZY_MATCH_THRESHOLD`` (which is positive), so it cannot be a FUZZY
      candidate.
    - A line whose stripped length fails :func:`_length_can_reach` is skipped by
      :func:`_levenshtein_can_reach` already; the index applies the same test
      once per distinct length instead of once per line.

    The length index is None when the evaluation module is absent, and the
    Levenshtein sweep then visits every line as before.
    """
    cached = page_data.get(_SWEEP_INDEX_CACHE_KEY)
    if cached is not None:
        return cached
    by_token: Dict[str, List[int]] = {}
    by_length: Optional[Dict[int, List[int]]] = {}
    for k, ((norm_text, _ln), tokens) in enumerate(zip(norm_lines, line_tokens)):
        if not norm_text:
            continue
        for tok in tokens:
            by_token.setdefault(tok, []).append(k)
        if by_length is not None:
            length = _stripped_len(norm_text)
            if length is None:
                by_length = None
            else:
                by_length.setdefault(length, []).append(k)
    page_data[_SWEEP_INDEX_CACHE_KEY] = (by_token, by_length)
    return page_data[_SWEEP_INDEX_CACHE_KEY]


def _collect_candidates_in_page(
    norm_value: str,
    value_tokens: set,
    page_data: Dict[str, Any],
    page_num: int,
    norm_variants: Optional[List[str]] = None,
    raw_value: Any = None,
    hint: str = HINT_STRING,
) -> List[Tuple[int, Dict[str, Any], str, Optional[float]]]:
    """
    Collect *all* matching OCR lines on one page, each tagged with a precision tier.

    Matching layers (best tier wins; the caller filters to the most precise):
      1. EXACT/SUBSTRING/PARTIAL on the value AND its format variants (``norm_variants``)
         — variants bridge reformatting (e.g. "04/04/2022" for value "2022-04-04").
         A variant hit is tagged ``ocr-normalized``. A substring match covering
         less than ``_PARTIAL_MIN_COVERAGE`` of the value is a FRAGMENT and is
         recorded as ``_TIER_WEAK_PARTIAL`` — still a candidate, but ranked below
         every whole-string tier, and no longer able to short-circuit the sweeps
         below (#1519). Read that constant before changing either. A NUMBER found
         only inside a longer digit run is ``_TIER_SUBSTRING_EMBEDDED``, one place
         below a substring hit on a whole numeric token (#1565). Any other value
         written against a number takes the same tier; one found only inside a
         longer word takes ``_TIER_SUBSTRING_INSIDE_WORD``, one place lower, or is
         no candidate at all when it is no longer than ``_SHORT_VALUE_MAX_LEN``.
         For such a short value a line that is a piece of it cut mid-word is not
         a candidate either (#2456).
      2. SPAN — value text reconstructed across consecutive lines.
      3. TYPED — date/number/phone parse to the SAME logical value (``hint``); the
         robust bridge for reformatting that text similarity misses. Tagged
         ``ocr-normalized``.
      4. FUZZY — token overlap (existing).
      5. LEVENSHTEIN — character similarity >= threshold (OCR noise). Tagged
         ``ocr-fuzzy``.

    Returns ``(tier, geometry, geometry_source, ocr_confidence)`` tuples.
    """
    if not norm_value or not page_data.get("geometryAvailable"):
        return []

    lines = page_data.get("lines")
    if not isinstance(lines, list) or not lines:
        return []

    # Variant forms to text-match against (normalized, deduped, non-empty). The
    # primary value is variant[0]; any OTHER variant that hits is a normalized
    # (format-bridged) match and is tagged accordingly.
    norm_variant_list = _dedup_norm_variants(norm_variants, norm_value)

    # Normalized lines + EXACT index are built (once) and cached on page_data.
    _ensure_page_indexes(page_data)
    norm_lines = page_data.get("__norm_lines_cache__") or []

    candidates: List[Tuple[int, Dict[str, Any], str, Optional[float]]] = []
    value_number = _parse_number(raw_value) if hint == HINT_NUMBER else None

    for norm_text, line in norm_lines:
        if not norm_text:
            continue
        best_tier = None
        best_nv = norm_value
        is_variant_only = True
        for i, nv in enumerate(norm_variant_list):
            if norm_text == nv:
                tier = _TIER_EXACT
            elif nv in norm_text:
                substring_tier = _substring_tier(nv, norm_text, hint, value_number)
                if substring_tier is None:
                    continue
                tier = substring_tier
            elif norm_text in nv:
                # The same boundary rule from the other side: a line that is a
                # piece of a short value cut mid-word (the line "a" for "pa") is
                # a coincidence, not a fragment of it (#2456).
                if (
                    hint != HINT_NUMBER
                    and len(nv) <= _SHORT_VALUE_MAX_LEN
                    and not _word_starts(norm_text, nv, allow_glued=True)
                ):
                    continue
                # A line covering less than half the value is a fragment. It is
                # DEMOTED rather than rejected — see _TIER_WEAK_PARTIAL — so a
                # whole-string match can outrank it where one exists, and it still
                # supplies the only box where one does not.
                tier = (
                    _TIER_PARTIAL
                    if len(norm_text) >= _PARTIAL_MIN_COVERAGE * len(nv)
                    else _TIER_WEAK_PARTIAL
                )
            else:
                continue
            if best_tier is None or tier < best_tier:
                best_tier = tier
                best_nv = nv
                # primary value (i==0) keeps real "ocr" provenance; a non-primary
                # variant hit is a format-normalized match.
                is_variant_only = i != 0
        if best_tier is not None:
            src = _SOURCE_NORMALIZED if is_variant_only else None
            # A value inside a longer line is boxed to its own words, not the
            # whole line (see _word_span_box).
            narrow_to = (
                best_nv
                if best_tier
                in (
                    _TIER_SUBSTRING,
                    _TIER_SUBSTRING_EMBEDDED,
                    _TIER_SUBSTRING_INSIDE_WORD,
                )
                else None
            )
            match = _build_match(
                line,
                page_num,
                best_tier,
                src,
                narrow_to,
                whole_starts=(
                    _whole_starts_of(best_nv, hint, value_number)
                    if best_tier == _TIER_SUBSTRING
                    else None
                ),
            )
            if match is not None:
                candidates.append(match)
            continue

        # TYPED equality: same logical date/number/phone despite formatting.
        if hint in (HINT_DATE, HINT_NUMBER, HINT_PHONE) and _type_equal(
            raw_value, line.get("text"), hint
        ):
            match = _build_match(line, page_num, _TIER_TYPED, _SOURCE_NORMALIZED)
            if match is not None:
                candidates.append(match)

    # Tier-aware early-out. The caller keeps only the MOST PRECISE tier that
    # matched, so a pass that can only produce a WORSE tier than what we already
    # have is pure waste. Tiers: EXACT=1 < SUBSTRING=2 < SUBSTRING_EMBEDDED=3 <
    # SUBSTRING_INSIDE_WORD=4 < SPAN=5 < TYPED=6 < PARTIAL=7 < FUZZY=8 <
    # LEVENSHTEIN=9 < WEAK_PARTIAL=10.
    #   • SPAN (5): skip only if we already have EXACT/SUBSTRING/SUBSTRING_EMBEDDED/
    #     SUBSTRING_INSIDE_WORD
    #     (≤ SPAN). A mere PARTIAL/TYPED/WEAK_PARTIAL (>SPAN) must NOT skip it — a
    #     multi-line span can still win.
    #   • FUZZY/LEVENSHTEIN (8/9): skip whenever a candidate BETTER THAN FUZZY
    #     exists — those they can never beat. A ``_TIER_WEAK_PARTIAL`` (10)
    #     candidate must fall through to them, since they outrank it; that is the
    #     substance of #1519 and the condition below is written on the tier for
    #     exactly this reason. Skipping these O(lines) sweeps where they cannot
    #     win is still the bulk of the speed-up for real documents.
    best_so_far = min((t for t, *_ in candidates), default=None)
    if best_so_far is None or best_so_far > _TIER_SPAN:
        # Multi-line spans (value == concatenation of consecutive lines).
        candidates.extend(_collect_span_candidates(norm_value, norm_lines, page_num))
        best_so_far = min((t for t, *_ in candidates), default=None)

    if candidates and min(t for t, *_ in candidates) < _TIER_FUZZY:
        # Have a PARTIAL-or-better hit → fuzzy/Levenshtein cannot improve on it.
        #
        # ⚠️ The condition is on the tier, not merely on ``candidates`` being
        # non-empty, and that distinction is the whole of #1519. A bare ``if
        # candidates`` let a FRAGMENT short-circuit these sweeps: a line covering
        # 29% of the value returned here, and the line resembling the whole of it
        # at 0.9706 similarity was never computed, so the box landed on a column
        # header. A ``_TIER_WEAK_PARTIAL`` candidate must therefore fall through —
        # it is kept, and a whole-string match simply outranks it.
        return candidates

    # Token-overlap fuzzy. Line token sets come from the page cache (see
    # _ensure_page_indexes) rather than being rebuilt per value, and only lines
    # sharing a token with the value are visited (see _sweep_indexes).
    line_tokens = page_data.get("__norm_tokens_cache__") or [
        _tokens(nt) for nt, _ln in norm_lines
    ]
    by_token, by_length = _sweep_indexes(page_data, norm_lines, line_tokens)
    sharing = sorted({k for tok in value_tokens for k in by_token.get(tok, ())})
    for k in sharing:
        if _jaccard(value_tokens, line_tokens[k]) >= _FUZZY_MATCH_THRESHOLD:
            match = _build_match(norm_lines[k][1], page_num, _TIER_FUZZY)
            if match is not None:
                candidates.append(match)

    # Character-level Levenshtein near-miss (last resort; OCR noise). The value's
    # stripped length is computed ONCE here: it is the same for every line, and
    # recomputing it inside the loop put two regex passes over the value on every
    # line of the page — in the loop the guard exists to make cheap. The lines'
    # stripped lengths are cached on the page (see _sweep_indexes), so the
    # length bound is applied per distinct length rather than per line.
    value_stripped_len = _stripped_len(norm_value)
    if value_stripped_len is None or by_length is None:
        # O(1) exact ceiling before the O(n·m) dynamic program, line by line —
        # see _levenshtein_can_reach. This sweep reaches far more values since the
        # _PARTIAL_MIN_COVERAGE floor stopped fragments from short-circuiting it,
        # and the DP against every line on a page is what made that expensive.
        reachable = [
            k
            for k, (norm_text, _ln) in enumerate(norm_lines)
            if norm_text
            and _levenshtein_can_reach(
                norm_value,
                norm_text,
                _LEVENSHTEIN_MATCH_THRESHOLD,
                a_stripped_len=value_stripped_len,
            )
        ]
    else:
        # The same ceiling, applied once per distinct stripped length.
        reachable = sorted(
            k
            for lb, ks in by_length.items()
            if _length_can_reach(value_stripped_len, lb, _LEVENSHTEIN_MATCH_THRESHOLD)
            for k in ks
        )
    for k in reachable:
        norm_text, line = norm_lines[k]
        if _levenshtein_sim(norm_value, norm_text) >= _LEVENSHTEIN_MATCH_THRESHOLD:
            match = _build_match(line, page_num, _TIER_LEVENSHTEIN, _SOURCE_FUZZY)
            if match is not None:
                candidates.append(match)

    return candidates


def _collect_span_candidates(
    norm_value: str,
    norm_lines: List[Tuple[str, Dict[str, Any]]],
    page_num: int,
) -> List[Tuple[int, Dict[str, Any], str, Optional[float]]]:
    """Collect multi-line span matches (consecutive lines whose text joins to value)."""
    results: List[Tuple[int, Dict[str, Any], str, Optional[float]]] = []
    n = len(norm_lines)
    for i in range(n):
        if not norm_lines[i][0]:
            continue
        combined = norm_lines[i][0]
        # Single lines are handled by exact/substring; spans start at 2 lines.
        for j in range(i + 1, min(i + _MAX_SPAN_LINES, n)):
            nxt = norm_lines[j][0]
            if not nxt:
                continue
            combined = f"{combined} {nxt}"
            if combined == norm_value:
                span_lines = [norm_lines[k][1] for k in range(i, j + 1)]
                boxes = [b for b in (_line_box(line) for line in span_lines) if b]
                if boxes:
                    source = (
                        "ocr-paragraph"
                        if any(
                            line.get("geometrySource") == "paragraph"
                            for line in span_lines
                        )
                        else "ocr"
                    )
                    confs = [
                        float(c)
                        for line in span_lines
                        if isinstance((c := line.get("confidence")), (int, float))
                    ]
                    ocr_conf = (sum(confs) / len(confs) / 100.0) if confs else None
                    results.append(
                        (
                            _TIER_SPAN,
                            {"boundingBox": _union_box(boxes), "page": page_num},
                            source,
                            ocr_conf,
                        )
                    )
                break
            if len(combined) > len(norm_value):
                break
    return results


#: Private key carrying a narrowed candidate's LINE box, for row ordering only.
_ORDER_BOX_KEY = "__order_box__"


def _build_match(
    line: Dict[str, Any],
    page_num: int,
    tier: int,
    source_override: Optional[str] = None,
    narrow_to: Optional[str] = None,
    whole_starts: Optional[Callable[[str], List[int]]] = None,
) -> Optional[Tuple[int, Dict[str, Any], str, Optional[float]]]:
    """Build a candidate tuple from a single OCR line, or None if it lacks geometry.

    ``narrow_to`` and ``whole_starts`` are passed to :func:`_word_span_box`.

    ``source_override`` tags format-bridged matches ("ocr-normalized"/"ocr-fuzzy")
    distinctly; otherwise provenance is "ocr"/"ocr-paragraph" from the line.

    A ``_TIER_WEAK_PARTIAL`` match is always tagged ``"ocr-weak"``, overriding both,
    because how little of the value the box rests on is the more important fact
    about it than which surface form matched — and it is the only way to tell such
    a box from a verbatim one in a stored artifact.
    """
    box = _line_box(line)
    if box is None:
        return None
    line_box = box
    if narrow_to:
        box = _word_span_box(line, narrow_to, whole_starts) or box
    if tier == _TIER_WEAK_PARTIAL:
        source = _SOURCE_WEAK
    elif source_override is not None:
        source = source_override
    else:
        source = "ocr-paragraph" if line.get("geometrySource") == "paragraph" else "ocr"
    conf = line.get("confidence")
    ocr_conf = conf / 100.0 if isinstance(conf, (int, float)) else None
    geometry: Dict[str, Any] = {"boundingBox": box, "page": page_num}
    if box is not line_box:
        # Row order is decided by the line, not by where the value's words sit in
        # it (see _reading_order_key); removed before the geometry is returned.
        geometry[_ORDER_BOX_KEY] = line_box
    return (tier, geometry, source, ocr_conf)


def _box_center(geometry: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Center (cx, cy) of a ``{boundingBox:{...}}`` geometry, or None."""
    bb = geometry.get("boundingBox") if isinstance(geometry, dict) else None
    if not isinstance(bb, dict):
        return None
    try:
        return (bb["left"] + bb["width"] / 2.0, bb["top"] + bb["height"] / 2.0)
    except (KeyError, TypeError):
        return None


def _ref_from_llm_geometry(
    preferred_geometry: Optional[Dict[str, Any]],
) -> Optional[Tuple[int, float, float]]:
    """Extract ``(page, cx, cy)`` from the LLM-estimated geometry, if usable."""
    if not isinstance(preferred_geometry, dict):
        return None
    page_val = preferred_geometry.get("page")
    if isinstance(page_val, str) and page_val.isdigit():
        page_val = int(page_val)
    if not isinstance(page_val, int):
        return None
    center = _box_center(preferred_geometry)
    if center is None:
        return None
    return (page_val, center[0], center[1])


def _public_geometry(geometry: Dict[str, Any]) -> Dict[str, Any]:
    """``geometry`` without the private ordering key, as returned to callers."""
    if _ORDER_BOX_KEY not in geometry:
        return geometry
    return {k: v for k, v in geometry.items() if k != _ORDER_BOX_KEY}


def _reading_order_key(
    candidate: Tuple[int, Dict[str, Any], str, Optional[float]],
) -> Tuple[int, float, float]:
    """Sort key placing candidates in document reading order: page, top, left.

    A narrowed candidate is ordered by its LINE box, so word-span narrowing never
    changes which occurrence a row-mapped list item is given: two candidates on
    one visual row (a unit-price and a total column printing the same amount) keep
    the left-to-right order of their lines rather than being decided by
    sub-line differences in where the value's words sit.
    """
    geometry = candidate[1]
    page = geometry.get("page", 0)
    bb = (
        geometry.get(_ORDER_BOX_KEY) or geometry.get("boundingBox")
        if isinstance(geometry, dict)
        else None
    )
    if isinstance(bb, dict):
        return (page, bb.get("top", 0.0), bb.get("left", 0.0))
    return (page, 0.0, 0.0)


#: One candidate: ``(tier, geometry, geometry_source, ocr_confidence)``.
_Candidate = Tuple[int, Dict[str, Any], str, Optional[float]]


class _RowOccurrence(NamedTuple):
    """Where one list value falls among the occurrences of that value in its list.

    ``before`` holds, for each earlier item carrying the value, how many of its
    fields hold it; ``fields`` is that count for this item and ``within`` this
    field's position among them, in the record's key order; ``others`` holds the
    carrying items' other values. See :func:`_align_row_occurrence`.
    """

    before: Tuple[int, ...]
    fields: int
    within: int
    #: For each earlier carrying item and then this one, its other values, the
    #: evidence :func:`_align_row_occurrence` reads a line as that item's row by.
    others: Tuple[Tuple[Any, ...], ...] = ()
    #: Evidence already read for this value, shared by every leaf holding it.
    cache: Optional[Dict[Any, Any]] = None


def _visual_row_numbers(ordered: List[_Candidate]) -> List[int]:
    """The visual row of each candidate of ``ordered`` (reading order), from 0.

    A candidate joins the current row when it is on the page of the row's first
    candidate and either its vertical centre lies within that candidate's line or
    that line's centre lies within its own, the test :func:`_row_evidence` uses.
    Lines are compared by their line box (:func:`_reading_order_key`), so
    narrowing does not move a candidate between rows.
    """
    numbers: List[int] = []
    row = -1
    first: Optional[Tuple[Any, float, float]] = None
    for candidate in ordered:
        geometry = candidate[1]
        box = geometry.get(_ORDER_BOX_KEY) or geometry.get("boundingBox") or {}
        top = float(box.get("top", 0.0))
        bottom = top + float(box.get("height", 0.0))
        page = geometry.get("page", 0)
        if (
            first is None
            or page != first[0]
            or not (
                first[1] <= (top + bottom) / 2 <= first[2]
                or top <= (first[1] + first[2]) / 2 <= bottom
            )
        ):
            row += 1
            first = (page, top, bottom)
        numbers.append(row)
    return numbers


def _align_row_occurrence(
    ordered: List[_Candidate],
    occurrence: _RowOccurrence,
    page_data_by_page: Optional[Dict[int, Dict[str, Any]]] = None,
    norm_value: str = "",
) -> _Candidate:
    """The candidate holding ``occurrence``, walking the earlier items' share.

    ``ordered`` is non-empty and in reading order. Each item carrying the value
    accounts for one candidate, or for one per field holding the value when its
    visual row (:func:`_visual_row_numbers`) offers that many from where it
    starts: a row printed as one line holds a price equal to its total once, a
    row printed cell by cell holds it twice. This item's field is then its
    ``within``-th candidate on the same test. Past the last candidate, the last.

    An item's share starts at the first candidate from the cursor whose visual
    row carries all of the item's other values (``occurrence.others``, read by
    :func:`_row_evidence`), or failing that the first carrying any of them, so a
    line printing the value that is no row of the list, such as a header, a note
    above the table or another row printing it in a different column, is passed
    over rather than counted as this item's. When no later candidate carries any
    of them (the row's other values are not printed as extracted), nothing is
    passed over. An item does not start on the visual row the previous item's
    share ended on when a later row carries all of its other values: that row
    already belongs to the previous item, and its other line printing the value
    (another box of a form on the same band, a label letter beside a code) carries
    the item's values only because the row does.
    A field that does not take one line per field of its row takes the line on
    its visual row printing the value as extracted before a format-bridged one
    beside it.
    """
    numbers = _visual_row_numbers(ordered)
    cache = occurrence.cache if occurrence.cache is not None else {}
    others = occurrence.others

    def _needles(item: int) -> List[_RowNeedle]:
        if page_data_by_page is None or item >= len(others):
            return []
        key = ("needles", norm_value, item)
        if key not in cache:
            cache[key] = _row_needles(list(others[item]), norm_value)
        return cache[key]

    def _evidence(k: int, item: int) -> int:
        key = ("evidence", norm_value, item, _reading_order_key(ordered[k]))
        if key not in cache:
            cache[key] = _row_evidence(
                ordered[k], page_data_by_page or {}, _needles(item)
            )
        return cache[key]

    def _start(cursor: int, item: int) -> int:
        # A visual row holding the value twice for one field is one row of the
        # list printing it once in its own column and once elsewhere (a form's
        # other box on the same band, a label letter beside a code). The earlier
        # item's share took one of them, and the other carries this item's values
        # only because the row does, so a later row carrying them all is this
        # item's. With none, two items sharing a row (a list printed side by side)
        # keep the row.
        if 0 < cursor < len(ordered) and numbers[cursor] == numbers[cursor - 1]:
            later = cursor
            while later < len(ordered) and numbers[later] == numbers[cursor - 1]:
                later += 1
            if later < len(ordered):
                k = _start_at(later, item)
                if _needles(item) and _evidence(k, item) == len(_needles(item)):
                    return k
        return _start_at(cursor, item)

    def _start_at(cursor: int, item: int) -> int:
        needed = len(_needles(item))
        if not needed:
            return cursor
        first_partial = None
        first_full = None
        for k in range(cursor, len(ordered)):
            found = _evidence(k, item)
            if found == needed:
                # A format-bridged line carrying the row ("10kg" read as the 10
                # of "10.00") gives way to the next such line printing the value
                # as extracted, the item's own row below it.
                if first_full is None:
                    if ordered[k][2] != _SOURCE_NORMALIZED:
                        return k
                    first_full = k
                    continue
                return k if ordered[k][2] != _SOURCE_NORMALIZED else first_full
            if found and first_partial is None:
                first_partial = k
        if first_full is not None:
            return first_full
        return cursor if first_partial is None else first_partial

    def _share(cursor: int, fields: int) -> int:
        run = 1
        while (
            run < fields
            and cursor + run < len(ordered)
            and numbers[cursor + run] == numbers[cursor]
        ):
            run += 1
        return fields if run == fields else 1

    # Every leaf holding this value walks the same earlier items over the same
    # lines, so where the walk stands after each item is kept; without it a leaf
    # rescans for each earlier item and a long list costs the cube of its rows.
    walk = ("walk", norm_value, len(ordered))
    positions: List[int] = cache.setdefault(walk, [])
    done = min(len(positions), len(occurrence.before))
    cursor = positions[done - 1] if done else 0
    for item in range(done, len(occurrence.before)):
        if cursor < len(ordered):
            cursor = _start(cursor, item)
            cursor += _share(cursor, occurrence.before[item])
        positions.append(cursor)
    if cursor >= len(ordered):
        return ordered[-1]
    cursor = _start(cursor, len(occurrence.before))
    if _share(cursor, occurrence.fields) > 1:
        return ordered[cursor + occurrence.within]
    on_row = [
        c for c, n in zip(ordered[cursor:], numbers[cursor:]) if n == numbers[cursor]
    ]
    verbatim = [c for c in on_row if c[2] != _SOURCE_NORMALIZED]
    return verbatim[0] if verbatim else ordered[cursor]


#: A row value prepared for :func:`_row_evidence`: its normalized surface
#: forms, its hint and, for a number, its parsed value.
_RowNeedle = Tuple[List[str], str, Optional[float]]


def _row_needles(row_values: Optional[List[Any]], norm_value: str) -> List[_RowNeedle]:
    """The other values of a value's row, prepared for :func:`_row_evidence`.

    A value repeated down a table column (a unit, a currency, a status) is
    printed on every row, and often once more on its own in the column header:
    ``"Weight (kg)"`` above ``"Flour 10kg"``, ``"Sugar 5kg"``. The header is the
    only line printing ``"kg"`` as a whole word, so it outranks every row, and
    row order then hands that one box to every row. Tier and position cannot
    tell a header from a row; what does is that a row's line also carries the
    row's other values (``"Flour"``, ``"10"``) and the header carries none of
    them. The matcher is given those values for that reason (``row_values``).

    Values equal to ``norm_value``, empty ones and booleans are dropped: they
    say nothing about which occurrence is this row's.
    """
    needles: List[_RowNeedle] = []
    for raw in row_values or ():
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            continue
        norm = _normalize(raw)
        if not norm or norm == norm_value:
            continue
        hint = _infer_hint(raw)
        forms = _dedup_norm_variants(_value_variants(raw, hint), norm)
        number = _parse_number(raw) if hint == HINT_NUMBER else None
        needles.append((forms, hint, number))
    return needles


#: Private page-data key caching :func:`_vertical_index`.
_VERTICAL_INDEX_CACHE_KEY = "__vertical_index_cache__"


def _vertical_index(
    page_data: Dict[str, Any],
) -> Tuple[List[float], List[Tuple[float, float, str]], float]:
    """A page's lines sorted by top: ``(tops, [(top, bottom, text)], max height)``.

    Built once per page, for finding the lines that share a visual row with a
    box in O(log n) rather than O(lines) per candidate.
    """
    cached = page_data.get(_VERTICAL_INDEX_CACHE_KEY)
    if cached is not None:
        return cached
    _ensure_page_indexes(page_data)
    rows: List[Tuple[float, float, str]] = []
    for norm_text, line in page_data.get("__norm_lines_cache__") or []:
        box = _line_box(line)
        if norm_text and box is not None:
            rows.append((box["top"], box["top"] + box["height"], norm_text))
    rows.sort(key=lambda r: r[0])
    tops = [r[0] for r in rows]
    max_height = max((r[1] - r[0] for r in rows), default=0.0)
    page_data[_VERTICAL_INDEX_CACHE_KEY] = (tops, rows, max_height)
    return page_data[_VERTICAL_INDEX_CACHE_KEY]


def _row_evidence(
    candidate: _Candidate,
    page_data_by_page: Dict[int, Dict[str, Any]],
    needles: List[_RowNeedle],
) -> int:
    """How many of the row's values a line on the candidate's visual row carries.

    The visual row is every line on the same page whose vertical centre lies
    within the candidate's line, or which holds the candidate line's centre, so a
    table whose OCR splits each cell into its own line is read as well as one
    printing the row as one line. The candidate's own line is part of it. A row
    value counts when one of those lines prints it as a whole word or number, or
    a word written against a number, by the matcher's own rule
    (:func:`_substring_tier`); a number inside a longer number and a word inside
    a longer word do not.
    """
    geometry = candidate[1]
    page_data = page_data_by_page.get(geometry.get("page"))
    box = geometry.get(_ORDER_BOX_KEY) or geometry.get("boundingBox")
    if not isinstance(page_data, dict) or not isinstance(box, dict):
        return 0
    try:
        top = float(box["top"])
        bottom = top + float(box["height"])
    except (KeyError, TypeError, ValueError):
        return 0
    centre = (top + bottom) / 2
    tops, rows, max_height = _vertical_index(page_data)
    lo = bisect.bisect_left(tops, top - max_height)
    hi = bisect.bisect_right(tops, bottom)
    row_lines = [
        norm_text
        for line_top, line_bottom, norm_text in rows[lo:hi]
        if top <= (line_top + line_bottom) / 2 <= bottom
        or line_top <= centre <= line_bottom
    ]
    # One containment test over the whole visual row before the per-line rule,
    # which is what keeps a row whose values are not printed cheap to rule out.
    row_text = "\n".join(row_lines)
    found = 0
    for forms, hint, number in needles:
        accepted = (
            (_TIER_SUBSTRING,)
            if hint == HINT_NUMBER
            else (_TIER_SUBSTRING, _TIER_SUBSTRING_EMBEDDED)
        )
        if any(
            form in row_text
            and any(
                form == norm_text
                or (
                    form in norm_text
                    and _substring_tier(form, norm_text, hint, number) in accepted
                )
                for norm_text in row_lines
            )
            for form in forms
        ):
            found += 1
    return found


def _prefer_row_evidence(
    pick: _Candidate,
    pick_score: int,
    candidates: List[_Candidate],
    page_data_by_page: Dict[int, Dict[str, Any]],
    needles: List[_RowNeedle],
    occurrence_index: Optional[int],
    ref: Optional[Tuple[int, float, float]],
    norm_value: str,
) -> _Candidate:
    """``pick``, or the candidate whose visual row carries this row's values.

    Consulted when ``pick``'s visual row lacks some of the row's values
    (``pick_score`` is how many it carries). The column-header shape
    :func:`_row_needles` describes is the case with none; a header printed at the
    rows' own tier shifts row order by one instead, so the pick is the previous
    row's line and carries only the values the two rows share (the same quantity,
    the same currency). A pick is replaced only by a line carrying more of the row's
    values than it does. Eligible are the candidates holding the value on one line as a whole
    word or number, or written against a number (``_TIER_SUBSTRING_EMBEDDED`` or
    better), because the header usually wins on tier: it prints ``"kg"`` alone,
    the rows ``"10kg"``. A line holding the value only inside a longer word is not
    eligible, so evidence never moves a whole-word pick onto ``"Smithson"``.

    Evidence is bounded so that it moves a pick only when it identifies a row:

    - The winner must carry at least two of the row's values, or every value when
      the row has only one. A single shared value (a quantity ``"10"``, a word
      like ``"of"``) also sits on other rows, and a correct pick can lack evidence
      of its own (a cell wrapped onto a second visual line, a value OCR misread).
    - Under ``llm_grounded`` (``ref`` set) the winner must also be nearer the
      model's box than ``pick``; the model's box is this mode's own evidence of
      which row it meant.
    - Several equal winners (identical rows) are told apart by row order, counted
      over the eligible candidates that can be rows (not ``pick``, nor another
      line with no evidence at a better tier than the winners, such as a header
      reprinted on a later page): the winner nearest that position, the later
      one on a tie, since a line counted that is not a row sits above the rows
      more often than below them.
    """
    scored = [
        (_row_evidence(c, page_data_by_page, needles), c)
        for c in candidates
        if c[0] <= _TIER_SUBSTRING_EMBEDDED
    ]
    most = max((score for score, _c in scored), default=0)
    if most < min(2, len(needles)) or most <= pick_score:
        return pick
    pool = [c for score, c in scored if score == most]
    top = min(c[0] for c in pool)
    pool = [c for c in pool if c[0] == top]
    if ref is not None:
        chosen = _choose_candidate(pool, None, ref, norm_value)
        if chosen is None or _ref_distance(chosen, ref) >= _ref_distance(pick, ref):
            return pick
        return chosen
    if occurrence_index is None or len(pool) == 1:
        chosen = _choose_candidate(pool, occurrence_index, None, norm_value)
        return chosen if chosen is not None else pick
    # Row order over the eligible candidates that can be rows: not the pick, which
    # has no evidence for this row and is typically a header row order counted as
    # one, and not any other evidence-less line at a better tier than the winners
    # (a header reprinted on a later page). Rows of one column sit at one tier.
    pick_key = _reading_order_key(pick)
    ordered = sorted(
        (
            c
            for score, c in scored
            if _reading_order_key(c) != pick_key and (score or c[0] >= top)
        ),
        key=_reading_order_key,
    )
    target = min(max(occurrence_index, 0), len(ordered) - 1)
    position = {id(c): k for k, c in enumerate(ordered)}
    return min(
        pool,
        key=lambda c: (
            abs(position.get(id(c), target) - target),
            -position.get(id(c), target),
        ),
    )


def _ref_distance(candidate: _Candidate, ref: Tuple[int, float, float]) -> float:
    """Squared distance from a candidate's centre to the model's box, or inf."""
    centre = _box_center(candidate[1])
    if centre is None:
        return float("inf")
    if candidate[1].get("page") != ref[0]:
        return float("inf")
    return (centre[0] - ref[1]) ** 2 + (centre[1] - ref[2]) ** 2


def match_value_to_geometry(
    value: Any,
    page_data_by_page: Dict[int, Dict[str, Any]],
    preferred_geometry: Optional[Dict[str, Any]] = None,
    occurrence_index: Optional[int] = None,
    schema_hint: Optional[Dict[str, Any]] = None,
    row_values: Optional[List[Any]] = None,
    row_occurrence: Optional[_RowOccurrence] = None,
) -> Optional[Tuple[Dict[str, Any], str, Optional[float]]]:
    """
    Match an extracted value to a real OCR line across the section's pages.

    Collects every candidate line across all pages, keeps only the best (most
    precise) tier, and resolves ties between equally-good text matches (e.g. the
    same transaction amount on several rows). Two disambiguation strategies:

    - **Row order** (``occurrence_index`` set — the ``ocr_only`` geometry mode):
      candidates are sorted into document reading order (page, then top, then
      left) and the one at ``occurrence_index`` is chosen. OCR lines read
      top-to-bottom, so the i-th occurrence of a repeated value belongs to the
      i-th of the list items that carry it, which is the index
      :func:`_ground_node` passes (see :class:`_OccurrenceRanks`), with
      ``row_occurrence`` saying how many occurrences each earlier item accounts
      for. Needs no LLM box.
    - **Spatial proximity** (``preferred_geometry`` set, ``occurrence_index`` None —
      the ``llm_grounded`` mode): the candidate whose center is
      nearest the LLM-estimated box wins.

    Safe fallback: if multiple candidates remain and there is no usable
    disambiguator (no ``occurrence_index`` and no usable LLM reference), the match
    is treated as ambiguous and None is returned.

    Args:
        value: The extracted attribute value (scalar; coerced to string).
        page_data_by_page: Mapping of 1-indexed page number -> pageData dict.
        preferred_geometry: The LLM-estimated ``{boundingBox, page}`` reference
            (used only for spatial disambiguation; ignored when occurrence_index set).
        occurrence_index: 0-based position of this value among repeated occurrences,
            used for row-order disambiguation. Out-of-range clamps to the last.
        row_occurrence: Where the value falls among its list's occurrences of it
            (:class:`_RowOccurrence`), when :func:`_ground_node` knows. Row order
            then counts the earlier items' occurrences on the page rather than
            taking ``occurrence_index`` as a candidate position; see
            :func:`_align_row_occurrence`.
        row_values: The other values of the list item this value belongs to (a
            table row's other cells). When the chosen line carries none of them
            on its visual row, a line that does is preferred; see
            :func:`_row_needles`.

    Returns:
        ``(geometry, geometry_source, ocr_confidence)`` where ``geometry`` is
        ``{"boundingBox": {...0-1...}, "page": <int>}``, or None when no confident,
        unambiguous match is found.
    """
    if value is None or not page_data_by_page:
        return None

    norm_value = _normalize(value)
    if not norm_value:
        return None
    value_tokens = _tokens(norm_value)

    # Resolve the logical type (schema hint first, else infer) and build the
    # format variants to text-match against. Bridges reformatting like
    # "2022-04-04" (value) vs "04/04/2022" (document).
    hint = _resolve_hint(value, schema_hint)
    variants = _value_variants(value, hint)

    ref = _ref_from_llm_geometry(preferred_geometry)

    norm_variant_list = _dedup_norm_variants(variants, norm_value)

    # FAST PATH — EXACT index lookup across ALL pages first. EXACT (tier 1) is the
    # best possible tier, so if any page's O(1) index has a verbatim hit for a
    # variant we take those candidates and NEVER run the per-page O(lines) scan +
    # fuzzy/Levenshtein sweeps. This is what keeps grounding a 300-row table fast:
    # every cell value equals its OCR line verbatim, so it's a dict hit, not a scan
    # over ~1,800 lines × the full fuzzy ladder. Falls through to the full scan only
    # when nothing matched exactly (reformatting / OCR noise).
    candidates: List[Tuple[int, Dict[str, Any], str, Optional[float]]] = []
    for page_num in sorted(page_data_by_page):
        page_data = page_data_by_page[page_num]
        if not isinstance(page_data, dict) or not page_data.get("geometryAvailable"):
            continue
        idx = _ensure_page_indexes(page_data)
        for i, nv in enumerate(norm_variant_list):
            for ln in idx.get(nv, ()):
                m = _build_match(
                    ln, page_num, _TIER_EXACT, None if i == 0 else _SOURCE_NORMALIZED
                )
                if m is not None:
                    candidates.append(m)
    if candidates:
        best_tier = _TIER_EXACT  # by construction
    else:
        # Full (slower) collection across all pages: substring/span/typed/fuzzy.
        for page_num in sorted(page_data_by_page):
            candidates.extend(
                _collect_candidates_in_page(
                    norm_value,
                    value_tokens,
                    page_data_by_page[page_num],
                    page_num,
                    norm_variants=variants,
                    raw_value=value,
                    hint=hint,
                )
            )

    if not candidates:
        return None

    # Keep only the most precise tier that matched (exact beats substring beats
    # span beats fuzzy), so a high-precision hit is never displaced by fuzzy noise.
    best_tier = min(tier for tier, *_ in candidates)
    best = [c for c in candidates if c[0] == best_tier]

    pick = _choose_candidate(
        best, occurrence_index, ref, norm_value, row_occurrence, page_data_by_page
    )

    # A row's own values decide between the lines holding a repeated value; see
    # _row_needles. Only consulted when the pick's row lacks some of them.
    needles = _row_needles(row_values, norm_value)
    pick_score = (
        _row_evidence(pick, page_data_by_page, needles)
        if needles and pick is not None
        else 0
    )
    if needles and pick is not None and pick_score < len(needles):
        if best_tier == _TIER_EXACT:
            # The fast path stopped at EXACT; a row's line may hold the value as a
            # substring ("10kg" under a "(kg)" header), so collect those too.
            candidates = []
            for page_num in sorted(page_data_by_page):
                candidates.extend(
                    _collect_candidates_in_page(
                        norm_value,
                        value_tokens,
                        page_data_by_page[page_num],
                        page_num,
                        norm_variants=variants,
                        raw_value=value,
                        hint=hint,
                    )
                )
        pick = _prefer_row_evidence(
            pick,
            pick_score,
            candidates,
            page_data_by_page,
            needles,
            occurrence_index,
            ref,
            norm_value,
        )

    if pick is None:
        return None
    _, geometry, source, ocr_conf = pick
    return (_public_geometry(geometry), source, ocr_conf)


def _choose_candidate(
    best: List[_Candidate],
    occurrence_index: Optional[int],
    ref: Optional[Tuple[int, float, float]],
    norm_value: str,
    row_occurrence: Optional[_RowOccurrence] = None,
    page_data_by_page: Optional[Dict[int, Dict[str, Any]]] = None,
) -> Optional[_Candidate]:
    """Pick one of ``best``, candidates at one tier, or None when it is ambiguous.

    See :func:`match_value_to_geometry` for the two disambiguators.
    """
    # At the best matching tier the tie is about provenance rather than precision, so
    # prefer the line carrying the value as extracted over a format-bridged rendering
    # of it. Without this the tie-break below is positional, and collapsing a
    # separator can promote a variant to EXACT alongside the verbatim hit: a
    # ``"4-15-11"`` whose own line sits on page 2 is then grounded on page 1's
    # ``"APR 15 2011"`` stamp, which reading order reaches first (#1520).
    #
    # ⚠️ **Never when a row mapping is in play.** With ``occurrence_index`` set, row
    # *i* is the *i*-th candidate in reading order, so the position in this list IS
    # the row correspondence — and filtering by provenance destroys it. A column
    # where one occurrence is rendered verbatim and the others only match through a
    # variant then narrows to the single verbatim candidate, the ``len(best) == 1``
    # return below fires, and **every row is handed the same box**; with several
    # survivors, row *i* indexes a pool that no longer contains row *i*. Row order
    # already disambiguates those rows, so the preference has nothing to add there —
    # it exists for the scalar case, which passes no index.
    #
    # ⚠️ **Nor when a spatial signal exists.** Under ``llm_grounded`` the model's own
    # box arrives as ``preferred_geometry`` and the branch below picks the candidate
    # nearest it. Filtering first could discard a separator-bridged candidate sitting
    # exactly where the model said the value was, in favour of a verbatim one
    # elsewhere on the page — which is the opposite of what that signal is for. So the
    # preference runs only when neither disambiguator is present, which is the
    # ``ocr_only`` scalar case it was measured on.
    #
    # ⚠️ **It settles provenance, not candidacy — and needs the demotion above to
    # be sound.** For a number the primary rendering is arbitrary: ``str(6.0)`` is
    # ``"6.0"``, a substring of ``"126.00 total"``. Preferring it over a variant
    # would favour a coincidence if such a hit still ranked equal to the line holding
    # the value, which is what the embedded-number demotion prevents (#1565) — a
    # short number joined to further digits ranks below a whole numeric token, so it
    # is no longer in the tie this block resolves. Bounding the preference from this
    # side instead was tried twice and measured net-negative over an
    # 18,177-section corpus: an EXACT-tier gate cost 15 correct rate boxes, and a
    # token-boundary rejection cost 73 account numbers the model had transcribed one
    # digit short — where the box was on the right field and the highlight is what
    # would have caught the error. Demotion, not rejection, is why those keep a box.
    if occurrence_index is None and ref is None:
        verbatim_at_tier = [c for c in best if c[2] != _SOURCE_NORMALIZED]
        if verbatim_at_tier:
            best = verbatim_at_tier

    if len(best) == 1:
        return best[0]

    # Ambiguous: multiple equally-good text matches (e.g. a value repeated across
    # table rows).
    #
    # Row-order disambiguation (ocr_only mode): pick the occurrence_index-th match
    # in document reading order. This is deterministic and needs no LLM box — the
    # i-th assessed row maps to the i-th occurrence top-to-bottom.
    if occurrence_index is not None:
        ordered = sorted(best, key=_reading_order_key)
        if row_occurrence is not None:
            return _align_row_occurrence(
                ordered, row_occurrence, page_data_by_page, norm_value
            )
        idx = occurrence_index if occurrence_index < len(ordered) else len(ordered) - 1
        if idx < 0:
            idx = 0
        return ordered[idx]

    # Spatial disambiguation (llm_grounded mode): proximity to the
    # LLM-estimated box, which sits at a roughly-correct distinct position per
    # occurrence. Prefer candidates on the LLM's page; among those, nearest center.
    if ref is not None:
        ref_page, ref_cx, ref_cy = ref
        on_ref_page = [c for c in best if c[1].get("page") == ref_page]
        pool = on_ref_page or best

        def _distance(c: Tuple[int, Dict[str, Any], str, Optional[float]]) -> float:
            center = _box_center(c[1])
            if center is None:
                return float("inf")
            return (center[0] - ref_cx) ** 2 + (center[1] - ref_cy) ** 2

        nearest = min(pool, key=_distance)
        if _distance(nearest) != float("inf"):
            return nearest

    # A usable LLM reference was supplied (llm_grounded mode) but
    # couldn't disambiguate -> stay ambiguous and KEEP the LLM box (return None),
    # preserving prior behavior.
    if ref is not None:
        logger.debug(
            "Ambiguous OCR grounding for '%s' (%d candidates, LLM ref didn't "
            "resolve); keeping LLM box",
            norm_value,
            len(best),
        )
        return None

    # No disambiguator at all (ocr_only scalar field whose value legitimately
    # appears on several lines, e.g. a statement date printed in multiple places).
    # A scalar's value is identical wherever it appears, so the FIRST occurrence in
    # reading order is a sound, deterministic choice — better than no geometry.
    # (List items never reach here: they always pass an occurrence_index.)
    return sorted(best, key=_reading_order_key)[0]


def _field_schema_for(schema_node: Any, key: str) -> Optional[Dict[str, Any]]:
    """Return the JSON-Schema fragment for child ``key`` of ``schema_node``, if any."""
    if not isinstance(schema_node, dict):
        return None
    props = schema_node.get("properties")
    if isinstance(props, dict) and key in props and isinstance(props[key], dict):
        return props[key]
    return None


def _item_schema_of(schema_node: Any) -> Optional[Dict[str, Any]]:
    """Return the array ``items`` schema fragment of ``schema_node``, if any."""
    if isinstance(schema_node, dict):
        items = schema_node.get("items")
        if isinstance(items, dict):
            return items
    return None


#: What makes two values one value for :class:`_OccurrenceRanks`.
_OccurrenceKey = Tuple[str, Any]


def _occurrence_key(value: Any, schema_hint: Any) -> Optional[_OccurrenceKey]:
    """The identity two list values share when they are the same value, or None.

    Numbers compare by value and dates by the date they name, as the matcher's
    format variants do (``"100"`` and ``"100.00"``, ``"2024-01-02"`` and
    ``"01/02/2024"`` find the same lines); anything else compares by its
    normalized text. None for a value with no text, which is never grounded.
    """
    norm = _normalize(value)
    if not norm:
        return None
    hint = _resolve_hint(value, schema_hint)
    if hint == HINT_NUMBER:
        number = _parse_number(value)
        if number is not None:
            return (HINT_NUMBER, number)
    elif hint == HINT_DATE:
        date = _parse_date(value)
        if date is not None:
            return (HINT_DATE, date)
    return (HINT_STRING, norm)


def _row_leaves(
    item: Any, schema_node: Any, path: Tuple[str, ...] = ()
) -> Iterator[Tuple[Tuple[str, ...], Any, Any]]:
    """``(path, value, schema fragment)`` for every scalar of one list item.

    A record's scalars and those of the groups inside it belong to the item, in
    the record's key order; a list inside it is a table of its own and is ranked
    on its own.
    """
    if isinstance(item, dict):
        for key, child in item.items():
            child_schema = _field_schema_for(schema_node, key)
            if isinstance(child, dict):
                yield from _row_leaves(child, child_schema, path + (key,))
            elif not isinstance(child, list):
                yield path + (key,), child, child_schema
    elif not isinstance(item, list):
        yield path, item, schema_node


class _OccurrenceRanks:
    """Which occurrence of a repeated value each item of one list is.

    Row order maps the i-th occurrence of a value, in reading order, to the item
    holding the i-th occurrence among the items. So the index a list item's value
    is given is its **rank among the items that carry that value**, not the item's
    position in the list: in rows ``A, X, A`` the third row holds the second
    ``A``, and the list position 2 points one occurrence past the last ``A`` on
    the page. An item carries a value when any of its scalars (see
    :func:`_row_leaves`) is that value by :func:`_occurrence_key`, in any field,
    because a line printing it is a candidate whichever column it sits in: with a
    debit column and a credit column, a ``100.00`` debit above a ``100.00`` credit
    are the first and second lines holding ``100.00``.

    An item holding the value in two fields (a unit price equal to the line
    total) is one occurrence when OCR prints its row as one line and two when it
    prints each cell as a line of its own. The matcher tells the two apart on the
    page, so the item's per-field counts are passed to it (:class:`_RowOccurrence`)
    rather than resolved here.

    A value that is none of its item's scalars is a fragment of one of them (a
    decomposed string; see :func:`_ground_node`), and an earlier item carries it
    when one of its scalars holds it as a piece (:func:`_is_piece_of`).
    """

    def __init__(self, items: List[Any], item_schema: Any) -> None:
        self._leaves: List[List[Tuple[Tuple[str, ...], _OccurrenceKey]]] = []
        self._values: List[List[Any]] = []
        self._caches: Dict[_OccurrenceKey, Dict[Any, Any]] = {}
        self._texts: List[List[str]] = []
        self._rows_by_key: Dict[_OccurrenceKey, List[Tuple[int, int]]] = {}
        for row, item in enumerate(items):
            leaves: List[Tuple[Tuple[str, ...], _OccurrenceKey]] = []
            texts: List[str] = []
            values: List[Any] = []
            for path, value, schema in _row_leaves(item, item_schema):
                key = _occurrence_key(value, schema)
                if key is None:
                    continue
                leaves.append((path, key))
                texts.append(_normalize(value))
                values.append(value)
            fields: Dict[_OccurrenceKey, int] = {}
            for _path, key in leaves:
                fields[key] = fields.get(key, 0) + 1
            for key, count in fields.items():
                self._rows_by_key.setdefault(key, []).append((row, count))
            self._leaves.append(leaves)
            self._texts.append(texts)
            self._values.append(values)

    def __len__(self) -> int:
        return len(self._leaves)

    def rank(
        self, row: int, path: Tuple[str, ...], value: Any, schema_hint: Any
    ) -> Tuple[int, Optional[_RowOccurrence]]:
        """``(items before row carrying value, where it falls among them)``.

        ``path`` names the field from the item down. A value at a path that is
        not one of the item's scalars is a fragment, and the second is None for
        it, as its fields are not counted.
        """
        leaves = self._leaves[row]
        position = next((i for i, (p, _k) in enumerate(leaves) if p == path), None)
        if position is not None:
            key = leaves[position][1]
            carriers = self._rows_by_key[key]
            rank = bisect.bisect_left(carriers, (row, 0))
            occurrence = _RowOccurrence(
                before=tuple(count for _r, count in carriers[:rank]),
                fields=carriers[rank][1],
                within=sum(k == key for _p, k in leaves[:position]),
                others=tuple(
                    tuple(
                        v
                        for (_p, k), v in zip(self._leaves[r], self._values[r])
                        if k != key
                    )
                    for r, _count in carriers[: rank + 1]
                ),
                cache=self._caches.setdefault(key, {}),
            )
            return rank, occurrence
        earlier = sum(
            1
            for texts in self._texts[:row]
            if any(_is_piece_of(value, text, schema_hint) for text in texts)
        )
        return earlier, None


def _ground_node(
    assessment_node: Any,
    extraction_node: Any,
    page_data_by_page: Dict[int, Dict[str, Any]],
    geometry_mode: str = "llm_grounded",
    occurrence_index: Optional[int] = None,
    schema_node: Optional[Dict[str, Any]] = None,
    skip_grounded: bool = False,
    row_values: Optional[List[Any]] = None,
    row_ranks: Optional[_OccurrenceRanks] = None,
    row_path: Tuple[str, ...] = (),
    budget: Optional[_GroundingBudget] = None,
) -> None:
    """
    Recursively walk an assessment subtree, grounding leaf geometries in place.

    The recursion mirrors ``_extract_geometry_from_assessment``: a dict with a
    ``confidence`` key is a leaf assessment; otherwise it is a group; lists are
    walked element-wise alongside the parallel extraction list. ``occurrence_index``
    is the position of the current item within its parent list (None at the top
    level / for scalars), ``row_ranks`` that list's :class:`_OccurrenceRanks` and
    ``row_path`` the keys from the item down to the current node: a leaf is
    matched by its value's rank among the items carrying it, which is what
    row-order disambiguation of a repeated value needs (the position itself is
    used only when the list has no parallel extraction list to rank).
    ``schema_node`` is the JSON-Schema fragment for the current node (its
    ``format``/``type`` give the format-matching hint), descended in parallel.
    ``skip_grounded`` leaves already-grounded leaves untouched (see
    :func:`ground_assessment_geometry`). ``row_values`` are the scalar values of
    the list item the current node belongs to, which the matcher uses to tell a
    row's occurrence of a repeated value from a column header's (see
    :func:`_row_needles`); None outside a list item. ``budget`` is the
    deadline the walk works to (see :class:`_GroundingBudget`): once it is
    spent, every remaining leaf is counted and left as it is.
    """
    if isinstance(assessment_node, dict):
        if "confidence" in assessment_node:
            if skip_grounded and assessment_node.get("geometry_source"):
                return
            if budget is not None and not budget.allows_another_leaf():
                return
            row_occurrence = None
            if row_ranks is not None and occurrence_index is not None:
                occurrence_index, row_occurrence = row_ranks.rank(
                    occurrence_index, row_path, extraction_node, schema_node
                )
            _ground_leaf(
                assessment_node,
                extraction_node,
                page_data_by_page,
                geometry_mode,
                occurrence_index,
                schema_node,
                row_values,
                row_occurrence,
            )
            return
        # Group: descend into each child alongside the matching extraction value.
        #
        # Two extraction shapes occur here:
        #  - True group: the extraction value is a dict, so each child key maps to a
        #    sub-value (e.g. CompanyAddress -> {State, ZipCode}).
        #  - Decomposed string: the schema field is a plain string, but the assessment
        #    LLM split it into sub-keyed assessments where each *key* is a fragment of
        #    the value (e.g. "Insurance Company": {"Fake Insurance Co": {...},
        #    "650 Davis Street": {...}}). The extraction value is then a string, not a
        #    dict. In that case the sub-key name itself is the text to ground, but only
        #    when it is actually a piece of the extracted string, read on the
        #    matcher's boundaries (see _is_piece_of) — otherwise a genuine group with
        #    a missing extraction value could spuriously match label text.
        extraction_is_str = isinstance(extraction_node, str)
        norm_parent = _normalize(extraction_node) if extraction_is_str else ""
        for key, child in assessment_node.items():
            if isinstance(extraction_node, dict):
                child_extraction = extraction_node.get(key)
            elif extraction_is_str and _is_piece_of(
                key, norm_parent, _field_schema_for(schema_node, key)
            ):
                # Decomposed-string fragment: match the fragment key text.
                child_extraction = key
            else:
                child_extraction = None
            # Children of a group inherit this node's occurrence_index (a group
            # field inside list row i still belongs to row i's occurrence) and
            # descend into the matching schema property fragment.
            _ground_node(
                child,
                child_extraction,
                page_data_by_page,
                geometry_mode,
                occurrence_index,
                _field_schema_for(schema_node, key),
                skip_grounded,
                row_values,
                row_ranks,
                row_path + (key,),
                budget,
            )
    elif isinstance(assessment_node, list):
        item_schema = _item_schema_of(schema_node)
        ranks = (
            _OccurrenceRanks(extraction_node, item_schema)
            if isinstance(extraction_node, list)
            else None
        )
        for idx, item in enumerate(assessment_node):
            item_extraction = (
                extraction_node[idx]
                if isinstance(extraction_node, list) and idx < len(extraction_node)
                else None
            )
            # The list index is ranked into an occurrence index at each leaf (see
            # _OccurrenceRanks); list items share the array's ``items`` schema
            # fragment. An item that is a record passes its scalar values down as
            # the row's.
            item_row_values = (
                [v for v in item_extraction.values() if not isinstance(v, (dict, list))]
                if isinstance(item_extraction, dict)
                else None
            )
            _ground_node(
                item,
                item_extraction,
                page_data_by_page,
                geometry_mode,
                idx,
                item_schema,
                skip_grounded,
                item_row_values,
                ranks if ranks is not None and idx < len(ranks) else None,
                (),
                budget,
            )


def _ground_leaf(
    leaf: Dict[str, Any],
    value: Any,
    page_data_by_page: Dict[int, Dict[str, Any]],
    geometry_mode: str = "llm_grounded",
    occurrence_index: Optional[int] = None,
    schema_node: Optional[Dict[str, Any]] = None,
    row_values: Optional[List[Any]] = None,
    row_occurrence: Optional[_RowOccurrence] = None,
) -> None:
    """Ground a single leaf assessment (has a ``confidence`` key) in place."""
    existing_geometry = leaf.get("geometry")

    if geometry_mode == "ocr_only":
        # Derive geometry purely from OCR value-matching; the LLM box (if any) is
        # NOT used as a reference — repeated values are disambiguated by row order
        # via occurrence_index. Match found -> real OCR box; no match -> no box.
        match = match_value_to_geometry(
            value,
            page_data_by_page,
            None,
            occurrence_index,
            schema_node,
            row_values,
            row_occurrence,
        )
        if match is None:
            # No OCR match: drop any stray LLM-provided box so we never emit
            # hallucinated coordinates in ocr_only mode.
            leaf.pop("geometry", None)
            leaf.pop("geometry_source", None)
            return
        geometry, source, ocr_conf = match
        leaf["geometry"] = [geometry]
        leaf["geometry_source"] = source
        if ocr_conf is not None:
            leaf["ocr_confidence"] = round(ocr_conf, 4)
        return

    # llm_grounded: the existing (LLM-estimated) box doubles as
    # the spatial reference used to disambiguate repeated values across table rows.
    preferred_geometry: Optional[Dict[str, Any]] = None
    if (
        isinstance(existing_geometry, list)
        and existing_geometry
        and isinstance(existing_geometry[0], dict)
    ):
        preferred_geometry = existing_geometry[0]

    match = match_value_to_geometry(
        value, page_data_by_page, preferred_geometry, None, schema_node, row_values
    )
    if match is None:
        # No OCR match -> keep the LLM box. Tag provenance only if a box exists.
        if existing_geometry:
            leaf["geometry_source"] = "llm"
        return

    geometry, source, ocr_conf = match
    leaf["geometry"] = [geometry]
    leaf["geometry_source"] = source
    if ocr_conf is not None:
        leaf["ocr_confidence"] = round(ocr_conf, 4)


def ground_assessment_geometry(
    enhanced_assessment: Dict[str, Any],
    extraction_results: Dict[str, Any],
    page_data_by_page: Dict[int, Dict[str, Any]],
    geometry_mode: str = "llm_grounded",
    class_schema: Optional[Dict[str, Any]] = None,
    skip_grounded: bool = False,
    deadline_epoch: Optional[float] = None,
    outcome: Optional[GroundingOutcome] = None,
) -> Dict[str, Any]:
    """
    Produce field geometry from OCR (and optionally the LLM box), in place.

    Mutates and returns ``enhanced_assessment``. ``geometry_mode``:
    - ``"ocr_only"`` (default in AssessmentConfig): geometry is derived purely by
      matching each extracted value to OCR lines; the LLM box is ignored and a
      field with no OCR match is left with no geometry. Repeated values are
      disambiguated by row order. When ``page_data_by_page`` is empty this leaves
      fields without geometry (nothing to ground against).
    - ``"llm_grounded"``: refine LLM-estimated boxes with OCR geometry,
      falling back to the LLM box when unmatched (near no-op when no OCR data).

    Args:
        enhanced_assessment: The per-field assessment dict (the object that becomes
            ``explainability_info[0]``).
        extraction_results: The original ``inference_result`` values, used to look up
            each field's extracted value for matching.
        page_data_by_page: Mapping of 1-indexed page number -> pageData dict, from
            ``load_page_ocr_data``.
        geometry_mode: ``"ocr_only"``, ``"llm_grounded"``, ``"llm"``, or ``"off"``.
        skip_grounded: When True, a leaf that already carries a ``geometry_source``
            is left untouched. This makes a post-merge grounding pass a near-instant
            no-op when the rows were already grounded per-shard (each shard grounds
            its own rows against its own pages), while still grounding any residual
            leaves (e.g. reconcile-padded placeholder rows, or the non-sharded
            single-agent path that grounds only once at the end).
        deadline_epoch: Absolute epoch seconds at which to stop. Grounding is
            checked once per leaf; a leaf not reached keeps the geometry it had.
            None (the default) grounds every leaf, as before.
        outcome: Filled in with what the call did (:class:`GroundingOutcome`),
            so a caller that passes a deadline can tell a finished call from one
            that stopped.

    Returns:
        The same ``enhanced_assessment`` dict, grounded in place.
    """
    outcome = outcome if outcome is not None else GroundingOutcome()
    budget = _GroundingBudget(deadline_epoch, outcome)
    started = time.time()
    try:
        for attr_name, attr_assessment in enhanced_assessment.items():
            extraction_value = (
                extraction_results.get(attr_name)
                if isinstance(extraction_results, dict)
                else None
            )
            _ground_node(
                attr_assessment,
                extraction_value,
                page_data_by_page,
                geometry_mode,
                None,
                _field_schema_for(class_schema, attr_name),
                skip_grounded,
                budget=budget,
            )
    except Exception as e:
        # Grounding is best-effort enrichment; never fail assessment over it.
        logger.warning(f"OCR geometry grounding failed; keeping LLM boxes: {e}")
    outcome.seconds = time.time() - started
    if outcome.stopped_at_deadline:
        logger.warning(
            "OCR geometry grounding stopped at its deadline after %.1f s: %d "
            "leaf(s) grounded, %d left without OCR geometry",
            outcome.seconds,
            outcome.leaves_grounded,
            outcome.leaves_left,
        )
    return enhanced_assessment
