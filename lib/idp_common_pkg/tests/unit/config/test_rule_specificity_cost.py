# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The document-specific check reads rule text in time linear in its length.

``config.rule_specificity`` runs over every policy rule's name and description
when a profile is read, so its cost is part of every configuration read. The
previous masked-number pattern was ambiguous on a run of mask characters, and
the previous reference pattern split a run of spaces between three ``\\s*`` and
scanned the rest of a word run for a digit at every reference word in it, so
their cost grew faster than the text.

The timing tests below hold text of those shapes, and a long input of every
other shape, under a bound far above what the current code needs and far below
what the previous patterns took. The equivalence tests compare the rewritten
patterns with the previous ones over generated text, so the rewrite changes the
cost and nothing it reports.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from idp_common.config import rule_specificity
from idp_common.config.rule_specificity import rule_triggers

pytestmark = pytest.mark.unit

#: The bound each input below must be read within. The current code needs
#: milliseconds for each; the previous patterns needed seconds to minutes.
SECONDS = 1.0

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

LONG = 100_000
LONG_INPUTS = {
    "asterisks": "*" * LONG,
    "asterisk groups": "** " * (LONG // 3),
    "asterisks then a lone digit": "*" * LONG + " a*1",
    "x characters": "x" * LONG,
    "reference word then spaces": "account" + " " * LONG,
    "repeated reference words": ("account" + " " * 300 + "\n") * (LONG // 300),
    "reference word then letters": "account " + "a" * LONG,
    "hyphen-joined reference words": "acct-" * (LONG // 5),
    "hyphen-joined words after a reference word": "loan-a-" * (LONG // 7),
    "label then a word run": ("ref no.abc-" * (LONG // 11)),
    "limit words and amounts": ("over" + " " * 38 + "1.23 ") * (LONG // 40),
    "digits": "1" * LONG,
    "spaces": " " * LONG,
    "hyphenated digits": "12-" * (LONG // 3),
    "month names": "jan " * (LONG // 4),
}


def _timed(text: str) -> float:
    start = time.perf_counter()
    rule_triggers("rule", text)
    return time.perf_counter() - start


@pytest.mark.parametrize("text", list(SLOW_BEFORE.values()), ids=list(SLOW_BEFORE))
def test_text_the_previous_patterns_were_slow_on_is_read_quickly(text):
    assert _timed(text) < SECONDS


@pytest.mark.parametrize("text", list(LONG_INPUTS.values()), ids=list(LONG_INPUTS))
def test_long_text_of_every_shape_is_read_quickly(text):
    assert _timed(text) < SECONDS


def test_a_whole_policy_class_of_long_rules_is_read_quickly():
    rules = {
        f"rule_{i}": {"description": "*" * 2000 + " account" + " " * 2000}
        for i in range(50)
    }
    start = time.perf_counter()
    rule_specificity.find_document_specific_rules(
        [{"x-aws-idp-policy-type": "p", "rule_properties": rules}]
    )
    assert time.perf_counter() - start < SECONDS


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
