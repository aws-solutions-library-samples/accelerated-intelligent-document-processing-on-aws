# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Queue questionnaires: the questions a person answers when they work an item.

A questionnaire belongs to a production queue and is versioned: every saved change
makes a new version (``QueueDefStore`` keeps each one as a row of its own), and an
item answers the version that was current when it was queued. Answers are checked
here, by the service, never only by the screen:

* every key is a question of the item's version;
* a visible required question is answered (on Submit; a Reject records what was
  answered and does not enforce it);
* each value has its question's type, a choice key exists, a number is within its
  range and a text within its length;
* a question hidden by its **Show when** condition is ``null``.

A refusal is ``ANSWERS_INVALID`` and names the questions and what is wrong with
each, never the values: answers are user input and are not logged.

The JSON shape of a questionnaire and of a result uses snake_case keys, as
``review/status.json`` does.
"""

from __future__ import annotations

import json
import math
import re
from datetime import date
from typing import Any, Literal, Mapping, Optional, Sequence, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .exceptions import ReviewValidationError

#: A question or choice key: what an answer is read by.
KEY_PATTERN = r"^[a-z][a-z0-9_]{0,39}$"
KEY_RE = re.compile(KEY_PATTERN.removesuffix("$") + r"\Z")
MAX_QUESTIONS = 20
MAX_CHOICES = 20
#: The longest text answer a question may allow, in characters.
MAX_TEXT_LENGTH = 2000
MAX_LABEL_LENGTH = 200
MAX_HELP_LENGTH = 500
#: The largest set of answers a result holds, as compact UTF-8 JSON. The rest of
#: a result (the content it showed, the labels of its choices) is bounded by the
#: questionnaire and the document, not by what the person typed.
MAX_ANSWERS_BYTES = 16 * 1024
#: The largest questionnaire, as compact UTF-8 JSON: it is stored twice (the
#: definition and its version row), each well inside DynamoDB's 400 KB item.
MAX_QUESTIONNAIRE_BYTES = 64 * 1024
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: A number answer and a range bound stay within what a JSON consumer reads exactly.
_MAX_NUMBER = 2**53 - 1

QuestionType = Literal["yes_no", "choice", "multi_choice", "text", "number", "date"]
QUESTION_TYPES: tuple[str, ...] = (
    "yes_no",
    "choice",
    "multi_choice",
    "text",
    "number",
    "date",
)
#: The question types a **Show when** condition may read.
CONDITION_SOURCE_TYPES = ("yes_no", "choice")

#: What a queue's items show of the extracted data.
ExtractedDataMode = Literal["edit", "view_only", "hidden"]
EXTRACTED_DATA_MODES: tuple[str, ...] = ("edit", "view_only", "hidden")
#: Whether a queue's items show the document's pages.
DocumentPagesMode = Literal["shown", "not_shown"]
DOCUMENT_PAGES_MODES: tuple[str, ...] = ("shown", "not_shown")

ConditionValue = Union[bool, str]
#: A range bound: an int stays an int (``1``, not ``1.0``).
Bound = Union[int, float]


class _Strict(BaseModel):
    """Admin input: an unknown setting is refused. A stored version is read
    leniently instead (``Questionnaire.from_json``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Choice(_Strict):
    key: str = Field(pattern=KEY_PATTERN)
    label: str = Field(min_length=1, max_length=MAX_LABEL_LENGTH)

    @field_validator("label", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v


class ShowWhen(_Strict):
    """Show the question only when an earlier yes/no or choice question's answer
    ``is``, ``is_not`` or ``is_one_of`` the given values."""

    question: str = Field(pattern=KEY_PATTERN)
    operator: Literal["is", "is_not", "is_one_of"]
    values: list[ConditionValue] = Field(min_length=1, max_length=MAX_CHOICES)

    def holds(self, answer: Any) -> bool:
        """Whether an answer to the source question satisfies the condition.

        An unanswered source satisfies no condition, ``is_not`` included: a
        question that depends on an answer waits for it.
        """
        if answer is None:
            return False
        if self.operator == "is_not":
            return answer not in self.values
        return answer in self.values


class Question(_Strict):
    key: str = Field(pattern=KEY_PATTERN)
    label: str = Field(min_length=1, max_length=MAX_LABEL_LENGTH)
    type: QuestionType
    required: bool = False
    help: str = Field(default="", max_length=MAX_HELP_LENGTH)
    #: Choice and multiple choice: the choices, in the order they are shown.
    choices: list[Choice] = Field(default_factory=list, max_length=MAX_CHOICES)
    #: Text: several lines rather than one.
    multiline: bool = False
    #: Text: the longest answer, in characters.
    max_length: Optional[int] = Field(default=None, ge=1, le=MAX_TEXT_LENGTH)
    #: Number: the smallest and largest answer allowed.
    minimum: Optional[Bound] = None
    maximum: Optional[Bound] = None
    show_when: Optional[ShowWhen] = None

    @field_validator("label", "help", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> Any:
        return "" if v is None else (v.strip() if isinstance(v, str) else v)

    @field_validator("minimum", "maximum")
    @classmethod
    def _finite(cls, v: Optional[Bound]) -> Optional[Bound]:
        if v is not None and (not math.isfinite(v) or abs(v) > _MAX_NUMBER):
            raise ValueError("a range bound must be a finite number")
        return v

    @model_validator(mode="after")
    def _type_rules(self) -> "Question":
        if self.type in ("choice", "multi_choice"):
            if not self.choices:
                raise ValueError(f"question {self.key}: add at least one choice")
            keys = [c.key for c in self.choices]
            if len(set(keys)) != len(keys):
                raise ValueError(f"question {self.key}: choice keys must be unique")
        elif self.choices:
            raise ValueError(f"question {self.key}: only choice questions have choices")
        if self.type != "text" and (self.multiline or self.max_length is not None):
            raise ValueError(f"question {self.key}: only text questions have a length")
        if self.type != "number" and (
            self.minimum is not None or self.maximum is not None
        ):
            raise ValueError(f"question {self.key}: only number questions have a range")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError(f"question {self.key}: the minimum exceeds the maximum")
        return self

    @property
    def text_limit(self) -> int:
        return self.max_length or MAX_TEXT_LENGTH

    def choice_label(self, key: str) -> Optional[str]:
        return next((c.label for c in self.choices if c.key == key), None)


def _check_questions(questions: Sequence[Question]) -> None:
    """The rules that span questions: unique keys, and Show when conditions that
    read an earlier yes/no or choice question with values it can have."""
    seen: dict[str, Question] = {}
    for question in questions:
        if question.key in seen:
            raise ValueError(f"question keys must be unique: {question.key}")
        condition = question.show_when
        if condition is not None:
            source = seen.get(condition.question)
            if source is None:
                raise ValueError(
                    f"question {question.key}: Show when must name an earlier question"
                )
            if source.type not in CONDITION_SOURCE_TYPES:
                raise ValueError(
                    f"question {question.key}: Show when reads a yes/no or choice "
                    "question"
                )
            if condition.operator != "is_one_of" and len(condition.values) != 1:
                raise ValueError(
                    f"question {question.key}: is and is not take one value"
                )
            for value in condition.values:
                if source.type == "yes_no" and not isinstance(value, bool):
                    raise ValueError(
                        f"question {question.key}: a yes/no condition compares "
                        "true or false"
                    )
                if source.type == "choice" and (
                    isinstance(value, bool) or source.choice_label(value) is None
                ):
                    raise ValueError(
                        f"question {question.key}: a choice condition compares "
                        f"choice keys of {source.key}"
                    )
        seen[question.key] = question


class QuestionnaireSpec(_Strict):
    """The questions, as an Admin edits them (no id or version yet)."""

    questions: list[Question] = Field(default_factory=list, max_length=MAX_QUESTIONS)

    @model_validator(mode="after")
    def _cross_rules(self) -> "QuestionnaireSpec":
        _check_questions(self.questions)
        return self

    def question(self, key: str) -> Optional[Question]:
        return next((q for q in self.questions if q.key == key), None)

    def same_questions(self, other: Optional["QuestionnaireSpec"]) -> bool:
        if other is None:
            return False
        return [q.model_dump() for q in self.questions] == [
            q.model_dump() for q in other.questions
        ]


class Questionnaire(QuestionnaireSpec):
    """One saved version of a queue's questionnaire.

    ``id`` is the queue's id for now; a field of its own so that one questionnaire
    can later serve several queues.
    """

    id: str
    version: int = Field(ge=1)

    def to_json(self) -> str:
        # Not ASCII-escaped: a non-Latin label would otherwise take six bytes a
        # character and a questionnaire inside every limit could not be stored.
        return json.dumps(
            self.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=False
        )

    @classmethod
    def from_json(cls, text: str) -> "Questionnaire":
        """A stored version, read leniently: a setting this release does not know
        (one a later release added, read after a rollback) is ignored rather than
        making the queue unreadable."""
        return cls.model_validate(_known_fields(cls, json.loads(text)))


def _known_fields(model: Any, data: Any) -> Any:
    """``data`` with the keys ``model`` (and its nested models) does not declare
    removed, so a stored row written by a later release still parses."""
    if not isinstance(data, dict):
        return data
    nested = {
        "questions": Question,
        "choices": Choice,
        "show_when": ShowWhen,
    }
    out = {}
    for key, value in data.items():
        if key not in model.model_fields:
            continue
        child = nested.get(key)
        if child is not None and isinstance(value, list):
            value = [_known_fields(child, v) for v in value]
        elif child is not None:
            value = _known_fields(child, value)
        out[key] = value
    return out


# ------------------------------------------------------------------ editing


def key_from_label(label: str, taken: Sequence[str] = ()) -> str:
    """A key generated from a label, unique among ``taken``.

    ``"Approve this name change?"`` -> ``"approve_this_name_change"``.
    """
    base = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")
    if not base or not base[0].isalpha():
        base = f"q_{base}".rstrip("_")
    base = base[:40].rstrip("_")
    used = set(taken)
    if base not in used:
        return base
    for n in range(2, 1000):
        suffix = f"_{n}"
        candidate = f"{base[: 40 - len(suffix)].rstrip('_')}{suffix}"
        if candidate not in used:
            return candidate
    raise ValueError("no free key for this label")


def spec_from_input(raw: Any) -> QuestionnaireSpec:
    """The questionnaire an Admin submitted: a JSON object (or its text) with
    ``questions``. A question or choice with no key gets one from its label.

    Raises ``ReviewValidationError`` (``BAD_QUESTIONNAIRE``) naming what is wrong.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise ReviewValidationError(
                "BAD_QUESTIONNAIRE", "the questionnaire is not JSON"
            ) from None
    if not isinstance(raw, dict):
        raise ReviewValidationError(
            "BAD_QUESTIONNAIRE", "the questionnaire must be an object with questions"
        )
    raw = {k: v for k, v in raw.items() if k not in ("id", "version")}
    questions = raw.get("questions")
    if isinstance(questions, list):
        filled: list[Any] = []
        keys: list[str] = []
        for question in questions:
            if isinstance(question, dict):
                question = dict(question)
                if not question.get("key") and isinstance(question.get("label"), str):
                    question["key"] = key_from_label(question["label"], keys)
                choices = question.get("choices")
                if isinstance(choices, list):
                    choice_keys: list[str] = []
                    filled_choices = []
                    for choice in choices:
                        if isinstance(choice, dict):
                            choice = dict(choice)
                            if not choice.get("key") and isinstance(
                                choice.get("label"), str
                            ):
                                choice["key"] = key_from_label(
                                    choice["label"], choice_keys
                                )
                            choice_keys.append(str(choice.get("key")))
                        filled_choices.append(choice)
                    question["choices"] = filled_choices
                keys.append(str(question.get("key")))
            filled.append(question)
        raw = {**raw, "questions": filled}
    try:
        spec = QuestionnaireSpec.model_validate(raw)
    except ValueError as exc:
        raise ReviewValidationError("BAD_QUESTIONNAIRE", _first_error(exc)) from None
    _check_size(spec)
    return spec


def _check_size(spec: QuestionnaireSpec) -> None:
    size = len(
        json.dumps(
            spec.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    )
    if size > MAX_QUESTIONNAIRE_BYTES:
        raise ReviewValidationError(
            "BAD_QUESTIONNAIRE",
            f"the questionnaire is larger than {MAX_QUESTIONNAIRE_BYTES // 1024} KB; "
            "shorten its labels and help text",
        )


def _first_error(exc: ValueError) -> str:
    """The first problem of a refused definition, as ``<location>: <message>``."""
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        if errors:
            first = errors[0]
            location = ".".join(str(p) for p in first.get("loc", ()))
            message = str(first.get("msg", "")).removeprefix("Value error, ")
            return f"{location}: {message}" if location else message
    return str(exc)


def checklist_questions(checklist: Sequence[str]) -> list[Question]:
    """A checklist's items as optional yes/no questions ``check_1``, ``check_2``, …"""
    return [
        Question(key=f"check_{i}", label=item[:MAX_LABEL_LENGTH], type="yes_no")
        for i, item in enumerate((c for c in checklist if c.strip()), start=1)
    ]


def with_checklist(
    spec: QuestionnaireSpec, checklist: Sequence[str]
) -> QuestionnaireSpec:
    """The first saved questionnaire of a queue that had a checklist.

    Each checklist item becomes an optional yes/no question ``check_<n>``, ahead of
    the submitted questions, unless the submission already has a question with that
    key (an editor that showed the checklist as questions sends them back).
    """
    present = {q.key for q in spec.questions}
    added = [q for q in checklist_questions(checklist) if q.key not in present]
    if not added:
        return spec
    try:
        migrated = QuestionnaireSpec(questions=[*added, *spec.questions])
        _check_size(migrated)
        return migrated
    except ValueError as exc:
        raise ReviewValidationError(
            "BAD_QUESTIONNAIRE",
            "the queue's checklist becomes yes/no questions check_1, check_2, …; "
            + _first_error(exc),
        ) from None


# ------------------------------------------------------------------ answering

AnswerMode = Literal["submit", "reject", "draft"]


def _invalid(problems: Sequence[tuple[str, str]]) -> ReviewValidationError:
    named = ", ".join(f"{key} ({why})" for key, why in problems)
    error = ReviewValidationError(
        "ANSWERS_INVALID", f"the answers are not valid: {named}"
    )
    error.questions = [key for key, _ in problems]  # type: ignore[attr-defined]
    return error


def _value_problem(question: Question, value: Any) -> tuple[Any, Optional[str]]:
    """The answer normalised, or why it is not valid for the question."""
    kind = question.type
    if kind == "yes_no":
        return (value, None) if isinstance(value, bool) else (None, "not yes or no")
    if kind == "choice":
        if not isinstance(value, str) or question.choice_label(value) is None:
            return None, "not one of its choices"
        return value, None
    if kind == "multi_choice":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None, "not a list of its choices"
        if len(set(value)) != len(value):
            return None, "a choice is repeated"
        if any(question.choice_label(v) is None for v in value):
            return None, "not one of its choices"
        order = [c.key for c in question.choices]
        return sorted(value, key=order.index), None
    if kind == "text":
        if not isinstance(value, str):
            return None, "not text"
        if len(value) > question.text_limit:
            return None, f"longer than {question.text_limit} characters"
        return value, None
    if kind == "number":
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or abs(value) > _MAX_NUMBER
        ):
            return None, "not a number"
        if question.minimum is not None and value < question.minimum:
            return None, "below its minimum"
        if question.maximum is not None and value > question.maximum:
            return None, "above its maximum"
        return value, None
    # date
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None, "not a date (YYYY-MM-DD)"
    try:
        date.fromisoformat(value)
    except ValueError:
        return None, "not a date (YYYY-MM-DD)"
    return value, None


def _unanswered(value: Any) -> bool:
    """No answer: ``None``, an empty list, or text that is empty or only spaces."""
    if isinstance(value, str):
        return not value.strip()
    return value is None or value == []


def check_answers(
    questionnaire: QuestionnaireSpec, answers: Any, *, mode: AnswerMode
) -> dict[str, Any]:
    """Every question's answer, checked and normalised, in the questionnaire's order.

    ``mode`` is ``submit`` (every rule), ``reject`` (every rule but required
    answers) or ``draft`` (an answer saved on the way: required answers are not
    enforced, and the answer of a hidden question is cleared rather than refused,
    because the person may still change the answer that hides it).

    An unanswered question is ``None``; an empty text or an empty list of choices
    is unanswered. Raises ``ANSWERS_INVALID`` naming every question in error.
    """
    if answers is None:
        answers = {}
    if not isinstance(answers, Mapping):
        raise ReviewValidationError(
            "ANSWERS_INVALID", "the answers must be an object keyed by question"
        )
    problems: list[tuple[str, str]] = []
    known = {q.key for q in questionnaire.questions}
    for key in answers:
        if key not in known:
            problems.append((str(key)[:40], "not a question of this questionnaire"))
    normalised: dict[str, Any] = {}
    for question in questionnaire.questions:
        value = answers.get(question.key)
        condition = question.show_when
        # A source question that is hidden was normalised to None, which no
        # condition holds for, so a chain of conditions hides everything below a
        # hidden question.
        visible = condition is None or condition.holds(
            normalised.get(condition.question)
        )
        if not visible:
            if not _unanswered(value) and mode != "draft":
                problems.append((question.key, "hidden, so it must be null"))
            normalised[question.key] = None
            continue
        if _unanswered(value):
            if question.required and mode == "submit":
                problems.append((question.key, "required"))
            normalised[question.key] = None
            continue
        clean, problem = _value_problem(question, value)
        if problem:
            problems.append((question.key, problem))
        normalised[question.key] = clean
    if problems:
        raise _invalid(problems)
    return normalised


def _visible(
    questionnaire: QuestionnaireSpec, key: str, answered: Mapping[str, Any]
) -> bool:
    """Whether question ``key`` is shown, given the answers checked so far."""
    question = questionnaire.question(key)
    if question is None or question.show_when is None:
        return True
    condition = question.show_when
    return condition.holds(answered.get(condition.question)) and _visible(
        questionnaire, condition.question, answered
    )


def visible_keys(questionnaire: QuestionnaireSpec, answers: Mapping[str, Any]) -> list:
    """The keys of the questions shown for these (normalised) answers."""
    return [
        q.key
        for q in questionnaire.questions
        if _visible(questionnaire, q.key, answers)
    ]


def answer_labels(
    questionnaire: QuestionnaireSpec, answers: Mapping[str, Any]
) -> dict[str, Any]:
    """The labels of choice answers: a string for a choice, a list for a multiple
    choice. Questions with no choice answer are left out."""
    labels: dict[str, Any] = {}
    for question in questionnaire.questions:
        value = answers.get(question.key)
        if value is None:
            continue
        if question.type == "choice":
            labels[question.key] = question.choice_label(value)
        elif question.type == "multi_choice":
            labels[question.key] = [question.choice_label(v) for v in value]
    return labels


def has_questions(questionnaire: Optional[QuestionnaireSpec]) -> bool:
    return questionnaire is not None and bool(questionnaire.questions)


def answers_size(answers: Mapping[str, Any]) -> int:
    """The answers' size as compact UTF-8 JSON, which ``MAX_ANSWERS_BYTES`` bounds."""
    return len(
        json.dumps(dict(answers), separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    )


def check_answers_size(answers: Mapping[str, Any]) -> None:
    if answers_size(answers) > MAX_ANSWERS_BYTES:
        raise ReviewValidationError(
            "ANSWERS_TOO_LARGE",
            f"the answers are larger than {MAX_ANSWERS_BYTES // 1024} KB; "
            "shorten the text answers",
        )


def check_key_stability(
    spec: QuestionnaireSpec, earlier: Sequence[QuestionnaireSpec]
) -> None:
    """Refuse a key an earlier version used for another type of question.

    A key is the name downstream code reads an answer by, so once saved it keeps
    its meaning: a question may be removed, but its key never comes back as a
    different type (or, for a choice question, without the choice keys it had).
    """
    seen: dict[str, Question] = {}
    for version in earlier:
        for question in version.questions:
            seen.setdefault(question.key, question)
    problems = []
    for question in spec.questions:
        before = seen.get(question.key)
        if before is None:
            continue
        if before.type != question.type:
            problems.append(f"{question.key} was a {before.type} question")
        elif before.type in ("choice", "multi_choice"):
            missing = {c.key for c in before.choices} - {
                c.key for c in question.choices
            }
            # Removing a choice is allowed; this guards a key reused for a question
            # that shares none of its choices, which is a different question.
            if missing == {c.key for c in before.choices}:
                problems.append(f"{question.key} had other choices")
    if problems:
        raise ReviewValidationError(
            "BAD_QUESTIONNAIRE",
            "a saved key keeps its meaning; use a new key instead: "
            + "; ".join(problems),
        )
