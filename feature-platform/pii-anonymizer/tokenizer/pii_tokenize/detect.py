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


#: A US ZIP, the one letterless value an address part can be: five digits, then
#: optionally the four of a ZIP+4 after a hyphen or a space, of which OCR may have
#: lost some ("19628-813"). Matching that loosely keeps a misread ZIP tokenized.
_US_ZIP = regex.compile(r"\d{5}(?:[- ]?\d{1,4})?")
_WORD_CHAR = regex.compile(r"[\p{L}\p{N}]")


def _cuts_a_word(text: str, start: int, end: int) -> bool:
    """Whether ``text[start:end]`` is a piece of a longer word or number.

    True when a letter or digit touches either end, or when a decimal point or a
    thousands separator joins it to a digit beyond ("67588" of "67588.01", "93" of
    "9061.93").
    """
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    if _WORD_CHAR.match(before) or _WORD_CHAR.match(after):
        return True
    if before in (".", ",") and start >= 2 and text[start - 2].isdigit():
        return True
    return after in (".", ",") and end + 1 < len(text) and text[end + 1].isdigit()


def is_implausible_address(text: str, start: int, end: int) -> bool:
    """Whether a Comprehend ``ADDRESS`` at ``text[start:end]`` cannot be an address.

    Comprehend reads a form's text one line at a time, out of its layout, and on a
    W-2 it reports box numbers ("12", "14"), box 12 amounts ("8500"), state ID
    numbers ("786-41-049") and the cents or dollars of an amount ("93" of
    "9061.93") as addresses. Tokenized, they replace the values the model has to
    extract, and their tokens sit beside real ones, so a field can be filled with
    the wrong token (an employee name restored as "210").

    Only a value with no letter at all is judged here, and it is kept when it is a
    whole US ZIP or ZIP+4 (also one OCR misread by a digit or more of the +4), the
    one part of an address written with digits alone.
    A street, a city, a state code, a Canadian postal code, or any value with a
    letter in it is always kept, so a real address is tokenized as before; a
    number that is only part of a longer number is never a ZIP.
    """
    value = text[start:end]
    if regex.search(r"\p{L}", value):
        return False
    # Judge the value without the whitespace Comprehend may include around it, so
    # the word-cut test reads the characters beside the number itself.
    body = value.strip()
    body_start = start + len(value) - len(value.lstrip())
    body_end = body_start + len(body)
    if _US_ZIP.fullmatch(body) and not _cuts_a_word(text, body_start, body_end):
        return False
    return True


#: The fewest digits a phone number is taken to have: a seven-digit North
#: American local number. Shorter national numbers are left untokenized.
MIN_PHONE_DIGITS = 7
#: A number token that is an amount: digits with cents, a thousands grouping, or
#: both ("109979.48", "8,178", "8,178.06"). Plain digits are not one, since an
#: unspaced phone number is written that way.
_AMOUNT = regex.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+\.\d{1,2}")
#: The characters a number token is made of when it is written without spaces.
_NUMBER_CHAR = regex.compile(r"[\d.,-]")


def _number_token(text: str, start: int, end: int) -> tuple[int, int]:
    """The run of digits and number separators around ``text[start:end]``."""
    while start > 0 and _NUMBER_CHAR.match(text[start - 1]):
        start -= 1
    while end < len(text) and _NUMBER_CHAR.match(text[end]):
        end += 1
    # A separator at either end belongs to the text around the number.
    while start < end and not text[start].isdigit():
        start += 1
    while end > start and not text[end - 1].isdigit():
        end -= 1
    return start, end


def is_implausible_phone(text: str, start: int, end: int) -> bool:
    """Whether a Comprehend ``PHONE`` at ``text[start:end]`` cannot be a phone number.

    Comprehend reports pieces of a form's amounts as phone numbers: the cents of
    "109979.48" ("48"), the dollars of "8178.06" ("8178"). Tokenized, the amount
    the model has to read is gone, and the residual check can then fail the
    document over a two-digit value. A span is dropped when it has fewer than
    seven digits, which a North American number never has, or when it is an amount or part of
    one (a number token of digits with cents or thousands commas). Anything else stays tokenized: a seven-digit or longer span on its own,
    with dashes, dots, brackets, a country code or an extension, and any slice of a
    number token that is not an amount (an unspaced phone number).
    """
    value = text[start:end]
    if len(regex.findall(r"\d", value)) < MIN_PHONE_DIGITS:
        return True
    body = value.strip()
    body_start = start + len(value) - len(value.lstrip())
    body_end = body_start + len(body)
    token_start, token_end = _number_token(text, body_start, body_end)
    return bool(_AMOUNT.fullmatch(text[token_start:token_end]))


#: Words that make a letters-only value an address rather than a name: street
#: types (the USPS street suffixes, and the words street generators write in
#: full), unit words, and the words of a PO box. Some are also surnames or common
#: words ("Brooks", "Green", "Hill", "Is"); a name holding one keeps its
#: ``ADDRESS`` type, which is the old behaviour and still tokenizes it.
_STREET_WORDS = frozenset(
    (
        "alley allee aly ally anex annex anx arcade arc avenue av ave aven avenu avn "
        "avnue bayou bayoo byu beach bch bend bnd bluff bluffs blf bluf blfs bottom "
        "bot btm bottm boulevard blvd boul boulv branch br brnch bridge brg brdge "
        "brook brooks brk brks burg burgs bg bgs bypass byp bypa bypas byps camp cp "
        "cmp canyon cyn canyn cnyn cape cpe causeway cswy causwa center centers ctr "
        "cen cent centr centre cnter cntr ctrs circle circles cir circ circl crcl "
        "crcle cirs cliff cliffs clf clfs club clb common commons cmn cmns corner "
        "corners cor cors course crse court courts ct cts cove coves cv cvs creek crk "
        "crescent cres crsent crsnt crest crst crossing xing crssng crossroad "
        "crossroads xrd xrds curve curv dale dl dam dm divide dv div dvd drive drives "
        "dr driv drv drs estate estates est ests expressway expy exp expr express "
        "expw extension extensions ext extn extnsn exts falls fall fls ferry fry frry "
        "field fields fld flds flat flats flt flts ford fords frd frds forest forests "
        "frst forge forges frg frgs fork forks frk frks fort ft frt freeway fwy freewy "
        "frway frwy garden gardens gdn gdns gardn grden grdn grdns gateway gtwy gatewy "
        "gatway gtway glen glens gln glns green greens grn grns grove groves grv grvs "
        "grov harbor harbors hbr hbrs harb harbr hrbor heights hts ht haven hvn "
        "highway hwy highwy hiway hiwy hway hill hills hl hls hollow hollows holw "
        "hllw holws inlet inlt island islands is iss islnd islnds isle isles "
        "junction junctions jct jcts jction jctn junctn juncton key keys ky kys knoll "
        "knolls knl knls knol lake lakes lk lks land landing lndg lndng lane ln light "
        "lights lgt lgts loaf lf lock locks lck lcks lodge ldg ldge lodg loop loops "
        "mall manor manors mnr mnrs meadow meadows mdw mdws medows mews mill mills ml "
        "mls mission missn msn mssn motorway mtwy mount mt mnt mountain mountains mtn "
        "mtns mntain mntn mountin mtin neck nck orchard orch orchrd oval ovl overpass "
        "opas park parks prk parkway parkways pkwy pkway pky pkwys pass passage psge "
        "path paths pike pikes pine pines pne pnes place pl plain plains pln plns "
        "plaza plz plza point points pt pts port ports prt prts prairie pr prr radial "
        "radl rad radiel ramp ranch ranches rnch rnchs rapid rapids rpd rpds rest rst "
        "ridge ridges rdg rdgs rdge river riv rvr rivr road roads rd rds route rte "
        "row rue run shoal shoals shl shls shore shores shr shrs skyway skwy spring "
        "springs spg spgs spng sprng spur spurs square squares sq sqs sqr sqre squ "
        "station sta statn stn stravenue stra strav straven stravn strvn strvnue "
        "stream streme strm street streets st str strt sts summit smt sumit sumitt "
        "terrace ter terr throughway trwy trace traces trce track tracks trak trk trks "
        "trafficway trfy trail trails trl trls trailer trlr trlrs tunnel tunl tunel "
        "tunls tunnels tunnl turnpike tpke trnpk turnpk underpass upas union unions "
        "un uns valley valleys vly vlys vally vlly via viaduct vdct viadct view views "
        "vw vws village villages vlg vlgs vill villag villg ville vl vista vis vist "
        "vst vsta walk walks wall way ways wy well wells wl wls "
        # Unit words and a PO box.
        "apartment apt suite ste unit floor fl room rm building bldg lot space spc "
        "department dept box pob po"
    ).split()
)
#: The street words that make a numbered line a street: a PO box does not.
_STREET_LINE_WORDS = _STREET_WORDS - {"box", "po", "pob"}
#: The US state, district and territory names, for a value that ends in one
#: ("Richmond, Virginia"). Only the end counts, so "Virginia Smith" is a name.
_STATE_NAMES = tuple(
    name.split()
    for name in (
        "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|"
        "florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|"
        "louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|"
        "missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|"
        "new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|"
        "rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|"
        "virginia|washington|west virginia|wisconsin|wyoming|district of columbia|"
        "puerto rico|guam|american samoa|us virgin islands|virgin islands|"
        "northern mariana islands"
    ).split("|")
)
#: A line that is a state code, a ZIP, or both ("NV", "NV, 89123", "44735-6958").
_STATE_OR_ZIP_LINE = regex.compile(
    r"^(?:(?P<state>[A-Z]{2})\.?,?(?:\s+(?:\d{5}(?:-\d{1,4})?))?|\d{5}(?:-\d{1,4})?)$"
)
#: A house number, then words: the start of a street line.
_HOUSE_NUMBER = regex.compile(r"^\d+[A-Za-z]?\s+(?P<rest>\p{L}.*)$")
#: How many lines before and after a letters-only value are read for an address
#: around it.
_ADDRESS_CONTEXT_LINES = 3


def _is_street_line(line: str) -> bool:
    """A house number, then words, one of them a street type or unit word.

    A PO box does not count: a form's label ("12a See instructions for box 12")
    has the same shape.
    """
    match = _HOUSE_NUMBER.match(line.strip())
    if not match:
        return False
    words = {
        w.rstrip(".").lower() for w in regex.findall(r"\p{L}[\p{L}.]*", match["rest"])
    }
    return bool(words & _STREET_LINE_WORDS)


def _is_state_or_zip_line(line: str) -> bool:
    match = _STATE_OR_ZIP_LINE.match(line.strip())
    return bool(match) and (
        match.group("state") is None or match.group("state") in _STATE_CODES
    )


def is_name_like_address(text: str, start: int, end: int) -> bool:
    """Whether a Comprehend ``ADDRESS`` at ``text[start:end]`` reads as a name.

    Comprehend reads a form's text out of its layout and on a W-2 reports the
    employee's and employer's names as addresses ("April Hensley", "Mitchell",
    "Richardson-Brown PLC"). Typed ``ADDRESS``, their tokens look like addresses to
    the extraction model, which then fills the name field from the wrong token.
    Such a value is retyped ``NAME``; it stays tokenized either way, so only the
    label changes.

    A value is name-like when it has letters and no digit, no word that makes it an
    address (a street type, a unit word, a PO box), no two-letter state code in
    capitals, and does not end in a US state name; and when no address is around
    it: no line within three lines after it is a state code or ZIP (a city on its
    own line, with the state below it), and no line within three before it is a
    street (a house number, then words with a street type or unit word among
    them). Anything else keeps its type.
    """
    value = text[start:end]
    if regex.search(r"\d", value) or not regex.search(r"\p{L}", value):
        return False
    words = regex.findall(r"\p{L}[\p{L}'.]*", value)
    for word in words:
        if word.rstrip(".").lower() in _STREET_WORDS:
            return False
        if regex.fullmatch(r"[A-Z]{2}\.?", word) and word.rstrip(".") in _STATE_CODES:
            return False
    lowered = [w.rstrip(".").lower() for w in words]
    if any(lowered[-len(name) :] == name for name in _STATE_NAMES):
        return False
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    after = text[line_end + 1 :].split("\n")[:_ADDRESS_CONTEXT_LINES]
    before = text[: max(line_start - 1, 0)].split("\n")[-_ADDRESS_CONTEXT_LINES:]
    if line_start == 0:
        before = []
    if any(_is_state_or_zip_line(line) for line in after):
        return False
    return not any(_is_street_line(line) for line in before)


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

    An ``ADDRESS`` that cannot be one (``is_implausible_address``: no letter, and
    not a whole US ZIP or ZIP+4) is dropped rather than tokenized, and one that
    reads as a name (``is_name_like_address``) is typed ``NAME``. A ``PHONE`` that
    cannot be a phone number (``is_implausible_phone``: fewer than seven digits, or
    a piece of an amount) is dropped.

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
            if entity_type == "ADDRESS":
                if is_implausible_address(chunk, begin, end):
                    continue
                # Only when NAME is a selected type: otherwise it stays ADDRESS,
                # which still tokenizes it.
                if (allowed is None or "NAME" in allowed) and is_name_like_address(
                    chunk, begin, end
                ):
                    entity_type = "NAME"
            if entity_type == "PHONE" and is_implausible_phone(chunk, begin, end):
                continue
            # Comprehend offsets are in characters of the request text.
            spans.append(
                Span(base + begin, base + end, entity_type, {"comprehend"}, score)
            )
    return spans


#: A part that is a city, a two-letter state code in capitals and, optionally, a
#: ZIP: "West Raymond NV 44735-6958", "West Erinfort WY". The city starts with a
#: letter, so a street ("2936 Howard Radial NV") is never read as one.
_CITY_STATE = regex.compile(
    r"^(?P<city>\p{L}[\p{L} .'-]*?)\s+(?P<state>[A-Z]{2})\.?"
    r"(?:,?\s+(?P<zip>\d{5}(?:-\d{4})?))?$"
)


#: The codes a state in a "<city> <ST>" part can be: the US states, DC, the US
#: territories and military mail codes, and the Canadian provinces and territories.
_STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC "
    "AS GU MP PR VI UM AA AE AP "
    "AB BC MB NB NL NS NT NU ON PE QC SK YT".split()
)
#: Words that end a street name, so a "<words> <XX>" part ending in one is a street
#: with a direction ("Main Street NE"), not a city and state.
_STREET_TYPES = frozenset(
    "street st road rd avenue ave av drive dr lane ln way court ct place pl "
    "boulevard blvd terrace ter circle cir parkway pkwy highway hwy trail trl "
    "square sq crescent cres close row walk alley aly loop pike".split()
)


def _city_state_zip(start: int, body: str) -> tuple:
    """``(typed, has_zip)`` for a part that is a city, state and optional ZIP.

    ``typed`` is ``(start, end, type)`` for the city, the state and any ZIP, and is
    empty when the part is not one: the state is not a state code, or the words
    before it end in a street type.
    """
    match = _CITY_STATE.match(body)
    if not match or match.group("state") not in _STATE_CODES:
        return [], False
    last_word = match.group("city").split()[-1].rstrip(".").lower()
    if last_word in _STREET_TYPES:
        return [], False
    typed = [
        (start + match.start("city"), start + match.end("city"), "CITY"),
        (start + match.start("state"), start + match.end("state"), "STATE"),
    ]
    if match.group("zip"):
        typed.append((start + match.start("zip"), start + match.end("zip"), "ZIP"))
    return typed, bool(match.group("zip"))


#: An address that already ends in a ZIP or postal code is complete.
_ENDS_WITH_ZIP = regex.compile(r"(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z] ?\d[A-Z]\d)\W*$")
#: The most parts (street, city, state, ZIP and a unit or two) one address may have.
_MAX_ADDRESS_PARTS = 6


#: A run of address lines ends an address only when its last part (after its last
#: comma or line break) is a ZIP, a state followed by a ZIP, or a state code written in
#: capitals on its own ("NV"). A capitalised word at the end of a street ("Main Street
#: NE") is not a part of its own, so it does not end an address.
_STATE_CODE_PART = regex.compile(r"^[A-Z]{2}\.?$")


def _ends_an_address(body: str) -> bool:
    last = regex.split(r"[,\n]", body)[-1].strip().rstrip(".,;:")
    return bool(
        _ZIP_ONLY.match(last) or _STATE_ZIP.match(last) or _STATE_CODE_PART.match(last)
    )


#: A line that opens with a house number starts a street, so it starts a new address.
_STARTS_A_STREET = regex.compile(r"^\W*\d")


def _continues_address(previous: str, line: str) -> bool:
    """Whether ``line`` can be the next line of the address ``previous`` began.

    A line that is only a ZIP continues an address that has no ZIP yet ("NV", then
    "89123"). Otherwise an address that already ends in a ZIP or a state is complete,
    and a line that opens with a house number starts a new street.
    """
    if _ENDS_WITH_ZIP.search(previous):
        return False
    if _ZIP_ONLY.match(line.strip().rstrip(".,;:")):
        return True
    return not _ends_an_address(previous) and not _STARTS_A_STREET.match(line)


def _join_address_lines(text: str, spans: Iterable[Span]) -> List[Span]:
    """Join ``ADDRESS`` spans that are the lines of one address into one span.

    Handwriting is read line by line, and a detector can report each line of an address
    as an address of its own ("2006 Uphon Drive", "Las vegas", "NV, 89123"). Split on
    their own, none of them is a city or a state, so the model fills the street, city
    and state fields from the wrong tokens. Spans joined here are split as one address.

    Two different addresses can also sit on adjacent lines (a sender and a recipient,
    or a list of properties), and joining them would label the second street a city. So
    a run of spans on consecutive lines is joined only when it reads as one address:
    every line after the first continues the address (see ``_continues_address``),
    the run's last part is a ZIP, a state and ZIP, or a capitalised state
    code on its own, and it has at most six parts. A span that ends in a ZIP closes its run. Otherwise every span is kept
    as it was detected.
    """
    ordered = sorted(spans, key=lambda s: (s.start, -s.end))
    runs: List[List[Span]] = []
    for span in ordered:
        run = runs[-1] if runs else None
        previous = run[-1] if run else None
        if (
            previous is not None
            and previous.entity_type == "ADDRESS"
            and span.entity_type == "ADDRESS"
            and regex.fullmatch(r"[ \t]*\n[ \t]*", text[previous.end : span.start])
            and _continues_address(
                text[previous.start : previous.end], text[span.start : span.end]
            )
        ):
            run.append(span)
        else:
            runs.append([span])
    joined: List[Span] = []
    for run in runs:
        first, last = run[0], run[-1]
        body = text[first.start : last.end]
        if (
            len(run) > 1
            and _ends_an_address(body)
            and len(regex.findall(r"[^,\n]+", body)) <= _MAX_ADDRESS_PARTS
        ):
            joined.append(
                Span(
                    first.start,
                    last.end,
                    "ADDRESS",
                    set().union(*(s.sources for s in run)),
                    first.score,
                )
            )
        else:
            joined.extend(run)
    return joined


def split_address_spans(text: str, spans: Iterable[Span]) -> List[Span]:
    """Split each ``ADDRESS`` span into street, city, state and ZIP spans.

    Comprehend reports a whole postal address as one ``ADDRESS`` entity, and one
    token cannot fill a schema that extracts the address as separate fields: the
    field stays empty and there is nothing to restore. The span is split on commas
    and line breaks; the first part is the street (``ADDRESS``), the part before the
    last is the city (``CITY``), and a last part of the form ``<state> <ZIP>`` becomes
    ``STATE`` and ``ZIP``. Any further middle parts (a unit, a district) stay
    ``ADDRESS``. A part of the form ``<city> <ST> <ZIP>``, or ``<city> <ST>`` before a
    ZIP of its own, is the city, state and ZIP itself, even with no street before it
    (a form puts the city line apart from the street, and Comprehend then reports
    it alone): typed so, the model reads a city-state-ZIP line as one rather than
    as a second street. A part that is only separators is dropped, so every character the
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
        if len(parts) == 1:
            # One part of its own can still be a city, state and ZIP.
            typed, has_zip = _city_state_zip(parts[0][0], parts[0][2])
            if not has_zip:
                out.append(span)
                continue
            out.extend(
                Span(s, e, t, set(span.sources) | {"address_split"}, span.score)
                for s, e, t in typed
            )
            continue
        if len(parts) < 2:
            out.append(span)
            continue
        typed = []
        last_start, last_end, last_body = parts[-1]
        tail = _STATE_ZIP.match(last_body)
        middle = parts[1:-1]
        city_state_zip, last_has_zip = _city_state_zip(last_start, last_body)
        if last_has_zip:
            # "<city> <ST> <ZIP>": the city is in this part, so every part between
            # it and the street is a unit or a district.
            typed.extend(city_state_zip)
            for start, end, _body in middle:
                typed.append((start, end, "ADDRESS"))
            middle = []
        elif tail:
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
            elif middle and _city_state_zip(middle[-1][0], middle[-1][2])[0]:
                # "<city> <ST>" before the ZIP: its own CITY and STATE.
                city_start, _end, city_body = middle.pop()
                typed.extend(_city_state_zip(city_start, city_body)[0])
                for start, end, _body in middle:
                    typed.append((start, end, "ADDRESS"))
                middle = []
            elif not middle and _city_state_zip(parts[0][0], parts[0][2])[0]:
                # Only "<city> <ST>" and a ZIP: no street.
                typed.extend(_city_state_zip(parts[0][0], parts[0][2])[0])
                parts = []
        elif _STATE_ONLY.match(last_body):
            # The address ends in a state code with no ZIP after it.
            typed.append((last_start, last_end, "STATE"))
        else:
            middle = parts[1:]
        for index, (start, end, _body) in enumerate(middle):
            typed.append(
                (start, end, "CITY" if index == len(middle) - 1 else "ADDRESS")
            )
        if parts:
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
