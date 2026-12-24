# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Find policy rules that look specific to one document.

A policy rule should state a general requirement that any document of its type
can be checked against. A rule written from one sample ("Does the balance of
$5,657.47 equal …?") asks that sample's question of every document. This module
is a deterministic check for that: it reads a rule's name and description and
reports the text that looks like a value of one document (an amount with cents,
several amounts, a date, an account or reference number, a person's name).

Limits a policy states are not flagged: an amount after a limit word ("over
$10,000.00", "at most $499.99") or before one ("2,499.99 or more"), and a date
after a boundary word ("on or after January 1, 2025", "by 12/31/2025").

Standard library only: the configuration resolver runs it on the base layer.
Policy Discovery warns on what it finds, and the Policy Schema tab flags saved
rules, until an admin rewords a rule or marks it as reviewed
(``x-aws-idp-specificity-reviewed``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from idp_common.config.schema_constants import (
    X_AWS_IDP_POLICY_TYPE,
    X_AWS_IDP_RULE_TYPE,
    X_AWS_IDP_SPECIFICITY_REVIEWED,
)

#: The longest trigger text kept, and the most triggers one finding lists.
MAX_TRIGGER_TEXT = 40
MAX_TRIGGERS = 5

_CURRENCY = r"[$€£¥]"
_AMOUNT = re.compile(
    rf"(?<![\w.,])(?:{_CURRENCY}\s?)?(\d{{1,3}}(?:,\d{{3}})+|\d+)\.(\d{{2}})(?!\d)"
)
_LIMIT_BEFORE = re.compile(
    r"\b(?:over|above|more than|greater than|exceed(?:s|ing)?|in excess of|"
    r"less than|below|under|at least|at most|up to|no (?:more|less) than|"
    r"not (?:more|less) than|not exceeding|"
    r"(?:minimum|maximum|limit|threshold|cap)(?: of)?)"
    rf"\s*(?:of\s*)?(?:\(\s*)?(?:{_CURRENCY}\s?)?$",
    re.I,
)
_LIMIT_AFTER = re.compile(
    r"^\s*(?:or (?:more|less|above|below|greater|higher|lower|over|under)|"
    r"and (?:above|over|under|below))\b",
    re.I,
)

_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_YEAR = r"(?:19|20)\d{2}"
_DATES = (
    re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-](?:\d{4}|\d{2})\b"),
    re.compile(rf"\b{_YEAR}-\d{{2}}-\d{{2}}\b"),
    re.compile(
        rf"\b{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+{_YEAR}\b",
        re.I,
    ),
    re.compile(
        rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\.?,?\s+{_YEAR}\b",
        re.I,
    ),
)
_DATE_BOUNDARY_BEFORE = re.compile(
    r"\b(?:after|before|on or (?:after|before)|from|since|until|till|through|by|"
    r"prior to|no (?:later|earlier) than|not later than|"
    r"effective(?: (?:from|on|as of))?|starting|beginning)\s*$",
    re.I,
)

#: Account numbers found by one pattern each, in the order they are reported.
#: Masked numbers ("xxxx-xxxx-1234", "**** 1234") are found by
#: :func:`_masked_numbers` between the second and third of these.
_ACCOUNTS_BEFORE_MASKED = (
    re.compile(r"(?<!\w)\d{8,}(?!\w)"),
    re.compile(r"(?<!\d)\d{4}(?: \d{4}){2,}(?!\d)"),
)
_ACCOUNTS_AFTER_MASKED = (re.compile(r"\bending (?:in|with) \d{3,}\b", re.I),)

# A masked number is one or more groups of at least two mask characters, each
# group optionally followed by a separator, then two to six digits; it starts
# at a mask character not preceded by a word character. Written as one pattern,
# (?<!\w)(?:[x*•#]{2,}[-\s]?)+\d{2,6}(?!\d), that reading is ambiguous (a run
# of mask characters splits into groups in many ways), so its cost grew faster
# than the text. _MASK_REGION reads each maximal run of mask characters and
# separators once, and _masked_numbers finds the earliest start in it the
# single pattern would have used, which keeps the cost linear.
_MASK_REGION = re.compile(r"[x*•#]+(?:[-\s][x*•#]+)*", re.I)
_MASK_GROUP = re.compile(r"[x*•#]+", re.I)
_MASK_TAIL = re.compile(r"[-\s]?\d{2,6}(?!\d)")
_WORD_CHAR = re.compile(r"\w")


def _masked_numbers(text: str) -> list[str]:
    """Every masked number in ``text``, in time linear in its length."""
    found: list[str] = []
    for region in _MASK_REGION.finditer(text):
        tail = _MASK_TAIL.match(text, region.end())
        if not tail:
            continue
        groups = [
            (m.start(), m.end())
            for m in _MASK_GROUP.finditer(text, region.start(), region.end())
        ]
        # Every group after the one a match starts in needs two characters.
        first = len(groups) - 1
        while first > 0 and groups[first][1] - groups[first][0] >= 2:
            first -= 1
        if groups[first][1] - groups[first][0] < 2 and first < len(groups) - 1:
            first += 1
        start = next(
            (
                p
                for g_start, g_end in groups[first:]
                for p in range(g_start, g_end - 1)
                if p == 0 or not _WORD_CHAR.match(text, p - 1)
            ),
            None,
        )
        if start is not None:
            found.append(text[start : tail.end()])
    return found


_HYPHENATED_NUMBER = re.compile(r"(?<!\d)\d{2,6}(?:-\d{2,6}){2,}(?!\d)")
# Each run of spaces is read by one \s*: the optional label and the colon carry
# their own trailing \s*. The identifier's first character is checked before the
# lookahead that looks for a digit in it, so a reference word followed by a
# hyphen fails at once instead of scanning the rest of the word run. Both keep
# the cost linear in the text's length.
_REFERENCE = re.compile(
    r"\b(?:account|acct|invoice|inv|claim|member|reference|ref|check|cheque|"
    r"receipt|transaction|order|loan|confirmation|case|ticket)\b\.?\s*"
    r"(?:(?:number|no\.?|num|id|#)\s*)?(?:[:#]\s*)?"
    r"(?=[a-z0-9])(?=[a-z0-9-]*\d)[a-z0-9][a-z0-9-]{3,}\b",
    re.I,
)
_PERSON = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Mx|Dr)\.?\s+[A-Z][a-z]+")


@dataclass(frozen=True)
class Trigger:
    """Text that looks like a value of one document."""

    #: ``AMOUNT``, ``AMOUNTS``, ``DATE``, ``ACCOUNT``, ``REFERENCE`` or ``PERSON``.
    kind: str
    text: str


@dataclass(frozen=True)
class RuleFinding:
    """A policy rule whose name or description may hold values from one document."""

    policy_type: str
    rule: str
    description: str
    triggers: tuple[Trigger, ...]
    #: An admin marked the rule as reviewed for its current name and description.
    reviewed: bool

    def message(self) -> str:
        found = ", ".join(t.text for t in self.triggers)
        return f"Rule '{self.rule}' may hold values from one document: {found}"

    def to_dict(self) -> dict[str, Any]:
        """The finding as ``policyRuleFindings`` carries it (camelCase keys)."""
        return {
            "policyType": self.policy_type,
            "rule": self.rule,
            "description": self.description,
            "triggers": [{"kind": t.kind, "text": t.text} for t in self.triggers],
            "reviewed": self.reviewed,
            "message": self.message(),
        }


def _amount_is_limit(text: str, start: int, end: int) -> bool:
    return bool(
        _LIMIT_BEFORE.search(text[max(0, start - 40) : start])
        or _LIMIT_AFTER.search(text[end : end + 25])
    )


def _text_triggers(text: str) -> list[Trigger]:
    found: list[Trigger] = []
    amounts: dict[str, str] = {}
    for match in _AMOUNT.finditer(text):
        if _amount_is_limit(text, match.start(), match.end()):
            continue
        amounts.setdefault(match.group(1).replace(",", "") + match.group(2), match[0])
        if match.group(2) != "00":
            found.append(Trigger("AMOUNT", match[0]))
    if len(amounts) >= 2:
        found.append(Trigger("AMOUNTS", ", ".join(amounts.values())))

    date_matches = [m for pattern in _DATES for m in pattern.finditer(text)]
    for match in date_matches:
        if not _DATE_BOUNDARY_BEFORE.search(
            text[max(0, match.start() - 40) : match.start()]
        ):
            found.append(Trigger("DATE", match[0]))

    for pattern in _ACCOUNTS_BEFORE_MASKED:
        found.extend(Trigger("ACCOUNT", m[0]) for m in pattern.finditer(text))
    found.extend(Trigger("ACCOUNT", masked) for masked in _masked_numbers(text))
    for pattern in _ACCOUNTS_AFTER_MASKED:
        found.extend(Trigger("ACCOUNT", m[0]) for m in pattern.finditer(text))
    found.extend(
        Trigger("ACCOUNT", m[0])
        for m in _HYPHENATED_NUMBER.finditer(text)
        if sum(c.isdigit() for c in m[0]) >= 8
    )
    found.extend(Trigger("REFERENCE", m[0]) for m in _REFERENCE.finditer(text))
    found.extend(Trigger("PERSON", m[0]) for m in _PERSON.finditer(text))
    return found


def rule_triggers(name: str, description: str) -> list[Trigger]:
    """What in a rule's name or description looks like a value of one document.

    Each trigger's text is cut to :data:`MAX_TRIGGER_TEXT` characters; at most
    :data:`MAX_TRIGGERS` are returned, without repeats.
    """
    out: list[Trigger] = []
    for text in (name.replace("_", " "), description):
        for trigger in _text_triggers(text):
            trigger = Trigger(trigger.kind, trigger.text.strip()[:MAX_TRIGGER_TEXT])
            if trigger not in out:
                out.append(trigger)
    return out[:MAX_TRIGGERS]


def is_reviewed(name: str, rule_property: Mapping[str, Any]) -> bool:
    """Whether the rule's mark matches its current name and description."""
    mark = rule_property.get(X_AWS_IDP_SPECIFICITY_REVIEWED)
    return (
        isinstance(mark, Mapping)
        and mark.get("name") == name
        and mark.get("description") == rule_property.get("description")
    )


def _rules_of(policy_class: Mapping[str, Any]) -> Mapping[str, Any]:
    rules = policy_class.get("rule_properties")
    if not isinstance(rules, Mapping):
        rules = policy_class.get("properties")
    return rules if isinstance(rules, Mapping) else {}


def find_document_specific_rules(
    policy_classes: Iterable[Mapping[str, Any]],
) -> list[RuleFinding]:
    """Every rule that may hold values from one document, reviewed or not.

    Reads each class's ``rule_properties`` (or ``properties``). The policy type
    is ``x-aws-idp-policy-type``, falling back to ``x-aws-idp-rule-type``. Rules
    that are not objects, and descriptions that are not strings, are skipped.
    """
    findings: list[RuleFinding] = []
    for policy_class in policy_classes or []:
        if not isinstance(policy_class, Mapping):
            continue
        policy_type = str(
            policy_class.get(X_AWS_IDP_POLICY_TYPE)
            or policy_class.get(X_AWS_IDP_RULE_TYPE)
            or ""
        )
        for name, rule_property in _rules_of(policy_class).items():
            if not isinstance(rule_property, Mapping):
                continue
            description = rule_property.get("description", "")
            if not isinstance(description, str):
                continue
            triggers = rule_triggers(str(name), description)
            if triggers:
                findings.append(
                    RuleFinding(
                        policy_type=policy_type,
                        rule=str(name),
                        description=description,
                        triggers=tuple(triggers),
                        reviewed=is_reviewed(str(name), rule_property),
                    )
                )
    return findings
