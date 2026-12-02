# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Questionnaires: the definition rules and the answer checks (issue #1980).

The answer checks are the service's, not the screen's: everything here is what a
call through the API, the SDK or the CLI is held to.
"""

import pytest

from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.questionnaire import (
    MAX_CHOICES,
    MAX_QUESTIONS,
    MAX_TEXT_LENGTH,
    Questionnaire,
    QuestionnaireSpec,
    answer_labels,
    check_answers,
    checklist_questions,
    key_from_label,
    spec_from_input,
    visible_keys,
    with_checklist,
)


def _approval():
    """The issue's example: Why not? is shown only when the answer is No."""
    return spec_from_input(
        {
            "questions": [
                {
                    "key": "approve_change",
                    "label": "Approve this name change?",
                    "type": "yes_no",
                    "required": True,
                },
                {
                    "key": "decline_reason",
                    "label": "Why not?",
                    "type": "choice",
                    "required": True,
                    "choices": [
                        {"key": "name_mismatch", "label": "Name doesn't match"},
                        {"key": "other", "label": "Other"},
                    ],
                    "show_when": {
                        "question": "approve_change",
                        "operator": "is",
                        "values": [False],
                    },
                },
                {
                    "key": "customer_note",
                    "label": "Note for the customer",
                    "type": "text",
                    "multiline": True,
                    "max_length": 50,
                    "show_when": {
                        "question": "decline_reason",
                        "operator": "is_one_of",
                        "values": ["name_mismatch", "other"],
                    },
                },
                {"key": "evidence_ref", "label": "Evidence", "type": "text"},
            ]
        }
    )


def _q(**question):
    return {"key": "q", "label": "Q", **question}


@pytest.mark.unit
class TestDefinitionRules:
    def test_the_issue_example_is_a_valid_questionnaire(self):
        assert [q.key for q in _approval().questions] == [
            "approve_change",
            "decline_reason",
            "customer_note",
            "evidence_ref",
        ]

    @pytest.mark.parametrize("key", ["1abc", "Abc", "a-b", "a" * 41, "_a"])
    def test_a_key_outside_the_pattern_is_refused(self, key):
        with pytest.raises(ReviewValidationError) as exc:
            spec_from_input({"questions": [_q(key=key, type="yes_no")]})
        assert exc.value.code == "BAD_QUESTIONNAIRE"

    def test_a_forty_character_key_is_accepted(self):
        spec = spec_from_input({"questions": [_q(key="a" * 40, type="yes_no")]})
        assert spec.questions[0].key == "a" * 40

    def test_at_most_twenty_questions(self):
        ok = [{"key": f"q{i}", "label": "L", "type": "yes_no"} for i in range(20)]
        assert len(spec_from_input({"questions": ok}).questions) == MAX_QUESTIONS == 20
        with pytest.raises(ReviewValidationError):
            spec_from_input(
                {"questions": [*ok, {"key": "q20", "label": "L", "type": "yes_no"}]}
            )

    def test_at_most_twenty_choices(self):
        choices = [{"key": f"c{i}", "label": "L"} for i in range(MAX_CHOICES)]
        spec_from_input({"questions": [_q(type="choice", choices=choices)]})
        with pytest.raises(ReviewValidationError):
            spec_from_input(
                {
                    "questions": [
                        _q(
                            type="choice",
                            choices=[*choices, {"key": "cx", "label": "L"}],
                        )
                    ]
                }
            )

    def test_a_text_limit_above_two_thousand_is_refused(self):
        spec_from_input({"questions": [_q(type="text", max_length=MAX_TEXT_LENGTH)]})
        with pytest.raises(ReviewValidationError):
            spec_from_input({"questions": [_q(type="text", max_length=2001)]})

    def test_keys_are_unique(self):
        with pytest.raises(ReviewValidationError, match="unique"):
            spec_from_input({"questions": [_q(type="yes_no"), _q(type="text")]})

    def test_choice_keys_are_unique_and_match_the_pattern(self):
        for choices in (
            [{"key": "a", "label": "A"}, {"key": "a", "label": "B"}],
            [{"key": "A", "label": "A"}],
        ):
            with pytest.raises(ReviewValidationError):
                spec_from_input({"questions": [_q(type="choice", choices=choices)]})

    def test_show_when_reads_an_earlier_yes_no_or_choice_question(self):
        later = {
            "questions": [
                {
                    "key": "b",
                    "label": "B",
                    "type": "text",
                    "show_when": {"question": "a", "operator": "is", "values": [True]},
                },
                {"key": "a", "label": "A", "type": "yes_no"},
            ]
        }
        with pytest.raises(ReviewValidationError, match="earlier"):
            spec_from_input(later)
        text_source = {
            "questions": [
                {"key": "a", "label": "A", "type": "text"},
                {
                    "key": "b",
                    "label": "B",
                    "type": "text",
                    "show_when": {"question": "a", "operator": "is", "values": ["x"]},
                },
            ]
        }
        with pytest.raises(ReviewValidationError, match="yes/no or choice"):
            spec_from_input(text_source)

    def test_a_condition_compares_values_its_source_can_have(self):
        base = {"key": "a", "label": "A", "type": "yes_no"}
        for operator, values in (("is", ["yes"]), ("is", [True, False])):
            with pytest.raises(ReviewValidationError):
                spec_from_input(
                    {
                        "questions": [
                            base,
                            {
                                "key": "b",
                                "label": "B",
                                "type": "text",
                                "show_when": {
                                    "question": "a",
                                    "operator": operator,
                                    "values": values,
                                },
                            },
                        ]
                    }
                )

    def test_settings_of_another_type_are_refused(self):
        for question in (
            _q(type="yes_no", choices=[{"key": "a", "label": "A"}]),
            _q(type="number", max_length=5),
            _q(type="text", minimum=1),
            _q(type="choice", choices=[]),
            _q(type="number", minimum=5, maximum=1),
        ):
            with pytest.raises(ReviewValidationError):
                spec_from_input({"questions": [question]})

    def test_an_unknown_setting_is_refused(self):
        with pytest.raises(ReviewValidationError):
            spec_from_input({"questions": [_q(type="yes_no", colour="red")]})

    def test_missing_keys_are_generated_from_labels(self):
        spec = spec_from_input(
            {
                "questions": [
                    {"label": "Approve this name change?", "type": "yes_no"},
                    {"label": "Approve this name change?", "type": "yes_no"},
                    {
                        "label": "Why not?",
                        "type": "choice",
                        "choices": [{"label": "Name mismatch"}, {"label": "Other"}],
                    },
                ]
            }
        )
        assert [q.key for q in spec.questions] == [
            "approve_this_name_change",
            "approve_this_name_change_2",
            "why_not",
        ]
        assert [c.key for c in spec.questions[2].choices] == ["name_mismatch", "other"]

    def test_key_from_label_always_matches_the_pattern(self):
        assert key_from_label("123 Go!") == "q_123_go"
        assert key_from_label("???") == "q"
        assert len(key_from_label("x" * 80)) == 40


@pytest.mark.unit
class TestChecklistMigration:
    def test_checklist_items_become_optional_yes_no_questions(self):
        questions = checklist_questions(["Check the name", "Check the date"])
        assert [(q.key, q.label, q.type, q.required) for q in questions] == [
            ("check_1", "Check the name", "yes_no", False),
            ("check_2", "Check the date", "yes_no", False),
        ]

    def test_they_go_first_and_are_not_added_twice(self):
        spec = spec_from_input({"questions": [_q(type="yes_no")]})
        migrated = with_checklist(spec, ["Check the name"])
        assert [q.key for q in migrated.questions] == ["check_1", "q"]
        assert [
            q.key for q in with_checklist(migrated, ["Check the name"]).questions
        ] == [
            "check_1",
            "q",
        ]


@pytest.mark.unit
class TestAnswerChecks:
    def test_an_approval_needs_no_reason(self):
        answers = check_answers(_approval(), {"approve_change": True}, mode="submit")
        assert answers == {
            "approve_change": True,
            "decline_reason": None,
            "customer_note": None,
            "evidence_ref": None,
        }

    def test_a_required_question_shown_by_its_condition_is_enforced(self):
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(_approval(), {"approve_change": False}, mode="submit")
        assert exc.value.code == "ANSWERS_INVALID"
        assert exc.value.questions == ["decline_reason"]

    def test_every_missing_required_answer_is_named(self):
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(_approval(), {}, mode="submit")
        assert exc.value.questions == ["approve_change"]

    def test_reject_records_without_enforcing_required(self):
        assert check_answers(_approval(), {}, mode="reject")["approve_change"] is None

    def test_reject_still_checks_types(self):
        with pytest.raises(ReviewValidationError):
            check_answers(_approval(), {"approve_change": "no"}, mode="reject")

    def test_a_hidden_question_must_be_null_on_submit(self):
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(
                _approval(),
                {"approve_change": True, "decline_reason": "other"},
                mode="submit",
            )
        assert exc.value.questions == ["decline_reason"]

    def test_a_draft_clears_a_hidden_answer_instead(self):
        answers = check_answers(
            _approval(),
            {"approve_change": True, "decline_reason": "other"},
            mode="draft",
        )
        assert answers["decline_reason"] is None

    def test_a_question_below_a_hidden_one_is_hidden_too(self):
        # customer_note depends on decline_reason, which is hidden when approving.
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(
                _approval(),
                {"approve_change": True, "customer_note": "x"},
                mode="submit",
            )
        assert exc.value.questions == ["customer_note"]
        assert visible_keys(_approval(), {"approve_change": True}) == [
            "approve_change",
            "evidence_ref",
        ]

    def test_a_choice_key_must_exist(self):
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(
                _approval(),
                {"approve_change": False, "decline_reason": "Name doesn't match"},
                mode="submit",
            )
        assert "not one of its choices" in str(exc.value)

    def test_text_is_within_its_length(self):
        answers = {"approve_change": False, "decline_reason": "other"}
        check_answers(
            _approval(), {**answers, "customer_note": "x" * 50}, mode="submit"
        )
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(
                _approval(), {**answers, "customer_note": "x" * 51}, mode="submit"
            )
        assert exc.value.questions == ["customer_note"]

    def test_an_unknown_key_is_refused(self):
        with pytest.raises(ReviewValidationError, match="not a question"):
            check_answers(_approval(), {"approve_change": True, "x": 1}, mode="submit")

    def test_the_refusal_never_echoes_a_value(self):
        secret = "the-answer-value-1234"
        with pytest.raises(ReviewValidationError) as exc:
            check_answers(_approval(), {"approve_change": secret}, mode="submit")
        assert secret not in str(exc.value)

    def test_numbers_and_dates(self):
        spec = spec_from_input(
            {
                "questions": [
                    {
                        "key": "n",
                        "label": "N",
                        "type": "number",
                        "minimum": 0,
                        "maximum": 10,
                    },
                    {"key": "d", "label": "D", "type": "date"},
                ]
            }
        )
        assert check_answers(spec, {"n": 10, "d": "2026-02-28"}, mode="submit") == {
            "n": 10,
            "d": "2026-02-28",
        }
        for bad in ({"n": 11}, {"n": -1}, {"n": True}, {"n": "5"}, {"n": float("nan")}):
            with pytest.raises(ReviewValidationError):
                check_answers(spec, bad, mode="submit")
        for bad in ("2026-02-30", "26-01-01", "2026/01/01", 20260101):
            with pytest.raises(ReviewValidationError):
                check_answers(spec, {"d": bad}, mode="submit")

    def test_multiple_choice_answers_follow_the_questionnaire_order(self):
        spec = spec_from_input(
            {
                "questions": [
                    {
                        "key": "m",
                        "label": "M",
                        "type": "multi_choice",
                        "choices": [
                            {"key": "a", "label": "A"},
                            {"key": "b", "label": "B"},
                            {"key": "c", "label": "C"},
                        ],
                    }
                ]
            }
        )
        answers = check_answers(spec, {"m": ["c", "a"]}, mode="submit")
        assert answers == {"m": ["a", "c"]}
        assert answer_labels(spec, answers) == {"m": ["A", "C"]}
        for bad in (["a", "a"], ["z"], "a"):
            with pytest.raises(ReviewValidationError):
                check_answers(spec, {"m": bad}, mode="submit")

    def test_labels_name_choice_answers_only(self):
        answers = check_answers(
            _approval(),
            {"approve_change": False, "decline_reason": "name_mismatch"},
            mode="submit",
        )
        assert answer_labels(_approval(), answers) == {
            "decline_reason": "Name doesn't match"
        }

    def test_empty_text_is_unanswered(self):
        spec = spec_from_input({"questions": [_q(type="text", required=True)]})
        with pytest.raises(ReviewValidationError):
            check_answers(spec, {"q": ""}, mode="submit")


@pytest.mark.unit
class TestStoredForm:
    def test_round_trips_through_json(self):
        stored = Questionnaire(id="cc", version=2, questions=_approval().questions)
        assert Questionnaire.from_json(stored.to_json()) == stored

    def test_same_questions_ignores_id_and_version(self):
        a = Questionnaire(id="cc", version=1, questions=_approval().questions)
        assert QuestionnaireSpec(questions=_approval().questions).same_questions(a)


@pytest.mark.unit
class TestReviewFollowUps:
    def test_whitespace_does_not_answer_a_required_text(self):
        spec = spec_from_input({"questions": [_q(type="text", required=True)]})
        with pytest.raises(ReviewValidationError):
            check_answers(spec, {"q": "   \n"}, mode="submit")

    def test_the_key_pattern_refuses_a_trailing_newline(self):
        from idp_common.review_queues.questionnaire import KEY_RE

        assert KEY_RE.match("abc")
        assert not KEY_RE.match("abc\n")
