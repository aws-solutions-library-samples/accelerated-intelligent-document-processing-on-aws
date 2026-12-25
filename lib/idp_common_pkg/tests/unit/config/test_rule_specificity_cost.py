# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The document-specific check reads rule text in time linear in its length.

``config.rule_specificity`` runs over every policy rule's name and description
when a profile is read, so its cost is part of every configuration read. The
previous masked-number pattern was ambiguous on a run of mask characters, and
the previous reference pattern split a run of spaces between three ``\\s*`` and
scanned the rest of a word run for a digit at every reference word in it, so
their cost grew faster than the text.

Two kinds of timing test follow, and neither compares wall-clock time with a
fixed bound, because that measures the machine as much as the code: one such
bound failed on a loaded runner with the code unchanged.

- Short text of the shapes the previous patterns were slow on is held under a
  bound on **CPU time** (``time.process_time``), which other processes on the
  host do not add to. The current code needs well under a millisecond for most
  of them and about ten for the slowest; the previous patterns needed seconds to
  minutes, so the bound sits a hundred times above the one and far below the
  other.
- Long text of every shape is read at two sizes, and the test bounds the
  **ratio** of the CPU times. A linear reader takes about ``SCALE`` times as
  long on text ``SCALE`` times longer, a quadratic one about ``SCALE**2`` times.
  The bound, twice the linear ratio, holds on a fast or slow
  machine alike, because both sizes are timed on the same one. Writing the cost
  at the large size as a linear part ``A`` plus a quadratic part ``B``, the
  ratio is ``64(A+B) / (8A+B)``, so the test fails once ``B`` reaches about 1.3
  times ``A``. The large size is also held under a generous CPU-time ceiling, so
  a slowdown that stays linear but multiplies the cost many times over fails
  too.

The equivalence tests compare the rewritten patterns with the previous ones over
generated text, so the rewrite changes the cost and nothing it reports.
"""

from __future__ import annotations

import gc
import random
import re
import time
from collections.abc import Callable

import pytest

from idp_common.config import rule_specificity
from idp_common.config.rule_specificity import rule_triggers

pytestmark = pytest.mark.unit

#: The CPU time each short input must be read within. The current code needs
#: milliseconds at most; the previous patterns needed seconds to minutes.
CPU_SECONDS = 1.0

#: How many times longer the large input of each shape is than the small one.
SCALE = 8
#: The bound on large-over-small CPU time. Linear cost measures 7.6 to 9.4, on an
#: idle host, on one running five other copies and under coverage; a cost that
#: grows with the square of the length measures about 64. Twice the linear ratio
#: leaves 1.7 times the worst linear measurement, because contention that touches
#: the longer timings more often than the shorter ones raises the ratio.
MAX_RATIO = 2 * SCALE
#: The CPU time the large input of each shape must be read within. The slowest
#: shape needs about 0.09 s on an idle host, so this fails a linear slowdown of
#: fifty times or more without timing the machine as closely as a tight bound.
LONG_CPU_SECONDS = 5.0
#: Each size is timed this many times, interleaved, and the fastest run kept, so
#: one interruption in either measurement does not decide the ratio.
REPEATS = 5

PREVIOUS_MASKED = re.compile(r"(?<!\w)(?:[x*•#]{2,}[-\s]?)+\d{2,6}(?!\d)", re.I)
PREVIOUS_REFERENCE = re.compile(
    r"\b(?:account|acct|invoice|inv|claim|member|reference|ref|check|cheque|"
    r"receipt|transaction|order|loan|confirmation|case|ticket)\b\.?\s*"
    r"(?:number|no\.?|num|id|#)?\s*[:#]?\s*(?=[a-z0-9-]*\d)[a-z0-9][a-z0-9-]{3,}\b",
    re.I,
)
PREVIOUS_LIMIT_BEFORE = re.compile(
    r"\b(?:over|above|more than|greater than|exceed(?:s|ing)?|in excess of|"
    r"less than|below|under|at least|at most|up to|no (?:more|less) than|"
    r"not (?:more|less) than|not exceeding|"
    r"(?:minimum|maximum|limit|threshold|cap)(?: of)?)"
    r"\s*(?:of\s*)?\(?\s*(?:[$€£¥]\s?)?$",
    re.I,
)

SLOW_BEFORE = {
    "asterisks": "*" * 34,
    "hashes": "#" * 34,
    "mixed mask characters": "*#•*" * 9,
    "reference word then spaces": "account" + " " * 1000,
    "hyphen-joined reference words": "acct-" * 8000,
}

#: The large input of every shape is about this many characters long.
LONG = 100_000
#: Each shape, as a function from an approximate length to text of that length.
LONG_SHAPES: dict[str, Callable[[int], str]] = {
    "asterisks": lambda n: "*" * n,
    "asterisk groups": lambda n: "** " * (n // 3),
    "asterisks then a lone digit": lambda n: "*" * n + " a*1",
    "x characters": lambda n: "x" * n,
    "reference word then spaces": lambda n: "account" + " " * n,
    "repeated reference words": lambda n: ("account" + " " * 300 + "\n") * (n // 300),
    "reference word then letters": lambda n: "account " + "a" * n,
    "hyphen-joined reference words": lambda n: "acct-" * (n // 5),
    "hyphen-joined words after a reference word": lambda n: "loan-a-" * (n // 7),
    "label then a word run": lambda n: "ref no.abc-" * (n // 11),
    "limit words and amounts": lambda n: ("over" + " " * 38 + "1.23 ") * (n // 40),
    "digits": lambda n: "1" * n,
    "spaces": lambda n: " " * n,
    "hyphenated digits": lambda n: "12-" * (n // 3),
    "month names": lambda n: "jan " * (n // 4),
}


def _cpu_time(call: Callable[[], object]) -> float:
    """The CPU time ``call`` takes, with the collector off so it is not counted."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.process_time()
        call()
        return time.process_time() - start
    finally:
        if enabled:
            gc.enable()


def _growth(build: Callable[[int], str]) -> tuple[float, float]:
    """The large input's CPU time, and how many times the small input's it is."""
    small, large = build(LONG // SCALE), build(LONG)
    small_times, large_times = [], []
    for _ in range(REPEATS):
        small_times.append(_cpu_time(lambda: rule_triggers("rule", small)))
        large_times.append(_cpu_time(lambda: rule_triggers("rule", large)))
    # The small input takes tens of microseconds against a clock that reads in
    # nanoseconds, so its time is never zero; the floor only keeps a clock that
    # did not advance from raising ZeroDivisionError instead of failing the bound.
    floor = time.get_clock_info("process_time").resolution
    return min(large_times), min(large_times) / max(min(small_times), floor)


@pytest.mark.parametrize("text", list(SLOW_BEFORE.values()), ids=list(SLOW_BEFORE))
def test_text_the_previous_patterns_were_slow_on_is_read_quickly(text):
    assert _cpu_time(lambda: rule_triggers("rule", text)) < CPU_SECONDS


@pytest.mark.parametrize("build", list(LONG_SHAPES.values()), ids=list(LONG_SHAPES))
def test_long_text_of_every_shape_is_read_in_linear_time(build):
    large_seconds, ratio = _growth(build)
    assert ratio < MAX_RATIO, ratio
    assert large_seconds < LONG_CPU_SECONDS, large_seconds


def test_a_whole_policy_class_of_long_rules_is_read_quickly():
    rules = {
        f"rule_{i}": {"description": "*" * 2000 + " account" + " " * 2000}
        for i in range(50)
    }
    policy = [{"x-aws-idp-policy-type": "p", "rule_properties": rules}]
    elapsed = _cpu_time(lambda: rule_specificity.find_document_specific_rules(policy))
    assert elapsed < CPU_SECONDS


def _random_text(rng: random.Random, alphabet: list[str], max_parts: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, max_parts)))


def test_masked_numbers_match_what_the_previous_pattern_matched():
    rng = random.Random(1729)
    alphabet = ["x", "X", "*", "#", "•", "-", " ", "\n", "1", "2", "a", ".", "_"]
    for _ in range(40_000):
        text = _random_text(rng, alphabet, 14)
        expected = [m[0] for m in PREVIOUS_MASKED.finditer(text)]
        assert rule_specificity._masked_numbers(text) == expected, repr(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Card ****1234 was used", ["****1234"]),
        ("ending xxxx-xxxx-xxxx-4321", ["xxxx-xxxx-xxxx-4321"]),
        ("account #**** 5678", ["#**** 5678"]),
        ("ref x* **12", ["x* **12"]),
        ("refx* **12", ["**12"]),
        ("taxxx1234", []),
        ("** x1234", []),
        ("****1234567", []),
    ],
)
def test_masked_numbers_examples(text, expected):
    assert [m[0] for m in PREVIOUS_MASKED.finditer(text)] == expected
    assert rule_specificity._masked_numbers(text) == expected


def test_the_reference_pattern_matches_what_the_previous_one_matched():
    rng = random.Random(4104)
    alphabet = [
        "account", "ref", "no.", "no", "number", "id", "#", ":", ".",
        " ", "  ", "\t", "a1b2", "1234", "abcd", "x", "-", "9",
    ]  # fmt: skip
    for _ in range(20_000):
        text = _random_text(rng, alphabet, 8)
        expected = [m.span() for m in PREVIOUS_REFERENCE.finditer(text)]
        actual = [m.span() for m in rule_specificity._REFERENCE.finditer(text)]
        assert actual == expected, repr(text)


def test_the_limit_pattern_matches_what_the_previous_one_matched():
    rng = random.Random(6174)
    alphabet = ["over", "at least", "cap", "of", " ", "  ", "(", "$", "€", "x", "\t"]
    for _ in range(20_000):
        text = _random_text(rng, alphabet, 7)
        previous = PREVIOUS_LIMIT_BEFORE.search(text)
        current = rule_specificity._LIMIT_BEFORE.search(text)
        assert (current and current.span()) == (previous and previous.span()), repr(
            text
        )
