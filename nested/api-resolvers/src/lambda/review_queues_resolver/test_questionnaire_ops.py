# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Questionnaire operations through the resolver (issue #1980).

The handler parses each call into its argument model and hands it to the service,
which does every check. These cases pin the API shape: what reaches the service,
what a direct invoke may read, and that nothing a direct invoke sends can answer a
questionnaire.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from _harness import direct_event, event, load

from idp_common.review_queues import caller_scope as _caller_scope
from idp_common.review_queues.questionnaire import Questionnaire, spec_from_input
from idp_common.review_queues.queue_defs import QueueDefinition

pytestmark = pytest.mark.unit

ITEM = {"objectKey": "a.pdf", "cycleId": "0" * 21}


@pytest.fixture
def module():
    m = load()
    m._SERVICE = MagicMock(name="ReviewQueueService")
    # The caller's scope comes from the Users table; these cases are about the
    # API shape, so a worker's scope is unlimited.
    with patch.object(
        _caller_scope, "resolve_allowed_config_versions", return_value=None
    ):
        yield m


def _worker(field, args):
    return event(field, args, groups=("Annotator",), email="ann@example.com")


class TestAnswering:
    def test_complete_passes_the_answers_drafts_and_channel(self, module):
        module._SERVICE.complete.return_value = MagicMock(
            model_dump=lambda **_: {"ok": True}
        )
        module.handler(
            _worker(
                "completeReviewItem",
                {
                    **ITEM,
                    "answers": json.dumps({"approve_change": True}),
                    "drafts": json.dumps({"letter": "Dear clinic"}),
                    "channel": "web_ui",
                },
            ),
            None,
        )
        kwargs = module._SERVICE.complete.call_args.kwargs
        assert kwargs == {
            "review_result": "accepted",
            "reason": None,
            "review_note": None,
            "answers": {"approve_change": True},
            "drafts": {"letter": "Dear clinic"},
            "channel": "web_ui",
        }

    def test_reject_passes_the_answers_and_drafts(self, module):
        module._SERVICE.reject.return_value = MagicMock(model_dump=lambda **_: {})
        module.handler(
            _worker(
                "rejectReviewItem",
                {**ITEM, "reason": "Other (see note)", "answers": "{}", "drafts": "{}"},
            ),
            None,
        )
        kwargs = module._SERVICE.reject.call_args.kwargs
        assert (kwargs["answers"], kwargs["drafts"]) == ({}, {})

    @pytest.mark.parametrize("channel", ["sdk", "cli", "agent", ""])
    def test_a_channel_other_than_web_ui_or_api_is_a_bad_request(self, module, channel):
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(
                _worker("completeReviewItem", {**ITEM, "channel": channel}), None
            )
        assert module._SERVICE.complete.call_count == 0

    def test_answers_that_are_not_json_are_a_bad_request(self, module):
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(
                _worker("saveReviewAnswers", {**ITEM, "answers": "{nope"}), None
            )

    def test_save_answers_reaches_the_service(self, module):
        module._SERVICE.save_answers.return_value = MagicMock(
            model_dump=lambda **_: {"revision": 1}
        )
        module.handler(
            _worker(
                "saveReviewAnswers",
                {**ITEM, "answers": "{}", "baseRevision": 0, "drafts": '{"l": "x"}'},
            ),
            None,
        )
        assert module._SERVICE.save_answers.call_args.args[1:] == (
            "a.pdf",
            "0" * 21,
            {},
            0,
            {"l": "x"},
        )

    @pytest.mark.parametrize(
        "field", ["saveReviewAnswers", "completeReviewItem", "rejectReviewItem"]
    )
    def test_a_direct_invoke_cannot_answer(self, module, field):
        with pytest.raises(PermissionError, match="ROLE"):
            module.handler(direct_event(field, {**ITEM, "answers": "{}"}), None)
        assert module._SERVICE.mock_calls == []

    def test_a_viewer_cannot_answer(self, module):
        with pytest.raises(PermissionError, match="ROLE"):
            module.handler(
                event(
                    "saveReviewAnswers", {**ITEM, "answers": "{}"}, groups=("Viewer",)
                ),
                None,
            )


class TestReading:
    def test_a_direct_invoke_reads_a_result_as_json_text(self, module):
        module._SERVICE.get_result.return_value = {"outcome": "complete"}
        out = module.handler(direct_event("getReviewResult", ITEM), None)
        assert json.loads(out) == {"outcome": "complete"}
        caller = module._SERVICE.get_result.call_args.args[0]
        assert caller.reviewer_key == "iam:direct-invoke"

    def test_no_result_is_null(self, module):
        module._SERVICE.get_result.return_value = None
        assert module.handler(direct_event("getReviewResult", ITEM), None) is None

    def test_an_annotator_cannot_read_results(self, module):
        with pytest.raises(PermissionError, match="ROLE"):
            module.handler(_worker("getReviewResult", ITEM), None)

    def test_a_questionnaire_version_is_read(self, module):
        spec = spec_from_input(
            {"questions": [{"key": "a", "label": "A", "type": "yes_no"}]}
        )
        module._SERVICE.get_questionnaire_version.return_value = Questionnaire(
            id="cc", version=2, questions=spec.questions
        )
        out = module.handler(
            direct_event("getReviewQuestionnaire", {"queueId": "cc", "version": 2}),
            None,
        )
        assert json.loads(out)["version"] == 2


class TestQueueView:
    def test_the_view_carries_the_questionnaire_and_the_settings(self, module):
        spec = spec_from_input(
            {"questions": [{"key": "a", "label": "A", "type": "yes_no"}]}
        )
        view = module._queue_view(
            QueueDefinition(
                id="cc",
                questionnaire=Questionnaire(
                    id="cc", version=1, questions=spec.questions
                ),
                extracted_data="view_only",
                document_pages="not_shown",
            )
        )
        assert json.loads(view["questionnaire"])["version"] == 1
        assert (view["extractedData"], view["documentPages"]) == (
            "view_only",
            "not_shown",
        )

    def test_a_queue_never_edited_has_none(self, module):
        view = module._queue_view(QueueDefinition(id="cc", checklist=["Check"]))
        assert view["questionnaire"] is None
        assert view["checklist"] == ["Check"]
        assert (view["extractedData"], view["documentPages"]) == ("edit", "shown")
