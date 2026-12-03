# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``client.review_queues``: the production review queues, through the stack.

The four operations hold no queue logic. Each invokes the stack's review queues
resolver with an event that carries no identity, which the resolver runs as a
system Admin, so a queue created from the SDK passes the checks one created in
Review Management does. These tests pin what is sent and how the answer, or the
resolver's refusal, reaches the caller.

CloudFormation and Lambda are the stand-ins of ``conftest.py`` (``resolver_stack``,
``api_resolver``): a real botocore Lambda client behind a ``Stubber``.
"""

from __future__ import annotations

import json

import pytest

from idp_sdk import (
    IDPClient,
    IDPError,
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPValidationError,
    ReviewQueueDefinition,
    ReviewQueuePage,
    ReviewReasonEntry,
)
from idp_sdk._core import resolver_invoke
from idp_sdk.operations.review_queues import REVIEW_QUEUES_OUTPUT

pytestmark = pytest.mark.unit

STACK = "idp-queues-test"
REGION = "us-east-1"


def _view(queue_id: str, **fields) -> dict:
    """A queue as the resolver returns it."""
    view = {
        "id": queue_id,
        "name": queue_id.title(),
        "description": None,
        "priority": 50,
        "checklist": [],
        "rejectReasons": ["Illegible"],
        "releaseReasons": ["Not mine"],
        "acceptedReasons": [],
        "reroutedReasons": [],
        "timeLimitMinutes": 120,
        "eligibleAnnotators": [],
        "isDefaultQueue": queue_id == "default",
        "enabled": True,
        "version": 1,
    }
    view.update(fields)
    return view


@pytest.fixture(autouse=True)
def stack(resolver_stack):
    resolver_stack.has(REVIEW_QUEUES_OUTPUT)
    return resolver_stack


@pytest.fixture
def resolver(api_resolver):
    return api_resolver


@pytest.fixture
def queues():
    return IDPClient(stack_name=STACK, region=REGION).review_queues


class TestList:
    def test_a_page_of_queues(self, queues, resolver, stack):
        resolver.answers(
            "listReviewQueues",
            {"limit": 25},
            {
                "items": [_view("claims", priority=80), _view("default")],
                "nextToken": None,
            },
        )

        page = queues.list()

        resolver.done()
        assert isinstance(page, ReviewQueuePage)
        assert (page.count, page.next_token, len(page)) == (2, None, 2)
        claims, default = page
        assert isinstance(claims, ReviewQueueDefinition)
        assert (claims.id, claims.priority, claims.is_default_queue) == (
            "claims",
            80,
            False,
        )
        assert claims.reject_reasons == ["Illegible"]
        assert claims.release_reasons == ["Not mine"]
        assert claims.accepted_reasons == [] and claims.rerouted_reasons == []
        assert claims.time_limit_minutes == 120
        assert default.is_default_queue is True and page[1] is default
        assert stack.lookups == [(STACK, "apiresolver", REVIEW_QUEUES_OUTPUT)]
        assert resolver.regions == [REGION]

    def test_the_limit_and_the_token_are_sent(self, queues, resolver):
        resolver.answers(
            "listReviewQueues",
            {"limit": 2, "nextToken": "token-1"},
            {"items": [_view("x")], "nextToken": "token-2"},
        )

        page = queues.list(limit=2, next_token="token-1")

        resolver.done()
        assert page.next_token == "token-2"

    def test_every_page_can_be_read_by_following_the_token(self, queues, resolver):
        resolver.answers(
            "listReviewQueues",
            {"limit": 1},
            {"items": [_view("a")], "nextToken": "t"},
        )
        resolver.answers(
            "listReviewQueues",
            {"limit": 1, "nextToken": "t"},
            {"items": [_view("b")], "nextToken": None},
        )

        found, token = [], None
        while True:
            page = queues.list(limit=1, next_token=token)
            found.extend(queue.id for queue in page)
            token = page.next_token
            if not token:
                break

        resolver.done()
        assert found == ["a", "b"]

    def test_no_queues_is_an_empty_page(self, queues, resolver):
        resolver.answers(
            "listReviewQueues", {"limit": 25}, {"items": [], "nextToken": None}
        )

        page = queues.list()

        assert (page.queues, page.count, page.next_token) == ([], 0, None)

    def test_a_refused_argument_is_a_validation_error(self, queues, resolver):
        resolver.raises(
            "listReviewQueues",
            {"limit": 25, "nextToken": "garbage"},
            "ValueError",
            "BAD_ARGUMENT: nextToken is not a token this operation returned",
        )

        with pytest.raises(IDPValidationError, match="BAD_ARGUMENT: nextToken"):
            queues.list(next_token="garbage")


class TestCreate:
    def test_a_definition_is_sent_under_the_api_names(self, queues, resolver):
        resolver.answers(
            "createReviewQueue",
            {
                "input": {
                    "id": "claims",
                    "name": "Claims",
                    "priority": 80,
                    "rejectReasons": ["Illegible"],
                    "timeLimitMinutes": 30,
                    "eligibleAnnotators": ["a@example.com"],
                    "enabled": True,
                }
            },
            _view("claims", priority=80, timeLimitMinutes=30),
        )

        created = queues.create(
            ReviewQueueDefinition(
                id="claims",
                name="Claims",
                priority=80,
                reject_reasons=["Illegible"],
                time_limit_minutes=30,
                eligible_annotators=["a@example.com"],
                enabled=True,
            )
        )

        resolver.done()
        assert isinstance(created, ReviewQueueDefinition)
        assert (created.id, created.priority, created.version) == ("claims", 80, 1)

    @pytest.mark.parametrize(
        "definition",
        [
            {"id": "claims", "reject_reasons": ["Illegible"], "time_limit_minutes": 30},
            {"id": "claims", "rejectReasons": ["Illegible"], "timeLimitMinutes": 30},
        ],
        ids=["python-names", "api-names"],
    )
    def test_a_dict_may_use_either_spelling(self, queues, resolver, definition):
        resolver.answers(
            "createReviewQueue",
            {
                "input": {
                    "id": "claims",
                    "rejectReasons": ["Illegible"],
                    "timeLimitMinutes": 30,
                }
            },
            _view("claims"),
        )

        queues.create(definition)

        resolver.done()

    def test_reason_lists_for_each_result_are_sent_under_the_api_names(
        self, queues, resolver
    ):
        resolver.answers(
            "createReviewQueue",
            {
                "input": {
                    "id": "claims",
                    "releaseReasons": ["Out of time"],
                    "acceptedReasons": [{"key": "verified", "label": "Verified"}],
                    "reroutedReasons": [
                        {
                            "key": "fraud_team",
                            "label": "Reroute to Fraud team",
                            "target": "Fraud team",
                        }
                    ],
                }
            },
            _view(
                "claims",
                acceptedReasons=[{"key": "verified", "label": "Verified"}],
                reroutedReasons=[
                    {
                        "key": "fraud_team",
                        "label": "Reroute to Fraud team",
                        "target": "Fraud team",
                    }
                ],
            ),
        )

        created = queues.create(
            {
                "id": "claims",
                "release_reasons": ["Out of time"],
                "accepted_reasons": [{"key": "verified", "label": "Verified"}],
                "rerouted_reasons": [
                    ReviewReasonEntry(
                        key="fraud_team",
                        label="Reroute to Fraud team",
                        target="Fraud team",
                    )
                ],
            }
        )

        resolver.done()
        assert created.rerouted_reasons[0].target == "Fraud team"
        assert created.accepted_reasons[0].key == "verified"

    def test_what_a_read_adds_is_not_sent_back(self, queues, resolver):
        """A definition read with ``list`` carries ``version`` and
        ``is_default_queue``; neither is part of what a create sends."""
        resolver.answers(
            "createReviewQueue",
            {"input": {"id": "claims", "name": "Claims"}},
            _view("claims"),
        )

        queues.create(
            ReviewQueueDefinition(
                id="claims", name="Claims", version=4, is_default_queue=False
            )
        )

        resolver.done()

    def test_an_id_that_is_taken_is_a_validation_error(self, queues, resolver):
        resolver.raises(
            "createReviewQueue",
            {"input": {"id": "claims"}},
            "ValueError",
            "QUEUE_EXISTS: a queue with this id exists",
        )

        with pytest.raises(IDPValidationError, match="QUEUE_EXISTS"):
            queues.create({"id": "claims"})

    @pytest.mark.parametrize("definition", [{}, {"name": "No id"}, {"id": 7}, "claims"])
    def test_something_that_is_not_a_definition_is_refused_before_any_request(
        self, queues, stack, definition
    ):
        with pytest.raises(IDPValidationError, match="Not a review queue definition"):
            queues.create(definition)
        assert stack.lookups == []


class TestUpdate:
    def test_an_empty_list_is_sent_to_clear_it(self, queues, resolver):
        """Left out, a reason list keeps its stored value; ``[]`` clears it."""
        resolver.answers(
            "updateReviewQueue",
            {"input": {"id": "claims", "acceptedReasons": []}},
            _view("claims", version=2),
        )

        queues.update({"id": "claims", "accepted_reasons": []})

        resolver.done()

    def test_the_definition_replaces_the_stored_one(self, queues, resolver):
        resolver.answers(
            "updateReviewQueue",
            {"input": {"id": "claims", "priority": 90}},
            _view("claims", priority=90, version=2),
        )

        updated = queues.update({"id": "claims", "priority": 90})

        resolver.done()
        assert (updated.priority, updated.version) == (90, 2)

    def test_the_expected_version_is_sent_when_given(self, queues, resolver):
        resolver.answers(
            "updateReviewQueue",
            {"input": {"id": "claims", "priority": 90, "version": 4}},
            _view("claims", priority=90, version=5),
        )

        queues.update({"id": "claims", "priority": 90}, expected_version=4)

        resolver.done()

    def test_version_zero_is_an_expected_version(self, queues, resolver):
        resolver.answers(
            "updateReviewQueue",
            {"input": {"id": "default", "enabled": False, "version": 0}},
            _view("default", enabled=False),
        )

        queues.update({"id": "default", "enabled": False}, expected_version=0)

        resolver.done()

    def test_the_version_of_the_definition_is_not_an_expected_version(
        self, queues, resolver
    ):
        """Only ``expected_version`` asks for the check, so a definition read
        earlier does not refuse an update by carrying its version along."""
        resolver.answers(
            "updateReviewQueue", {"input": {"id": "claims"}}, _view("claims", version=9)
        )

        queues.update(ReviewQueueDefinition(id="claims", version=3))

        resolver.done()

    def test_a_queue_changed_since_it_was_read_is_a_validation_error(
        self, queues, resolver
    ):
        resolver.raises(
            "updateReviewQueue",
            {"input": {"id": "claims", "version": 1}},
            "ValueError",
            "QUEUE_CHANGED: the queue was changed by someone else",
        )

        with pytest.raises(IDPValidationError, match="QUEUE_CHANGED"):
            queues.update({"id": "claims"}, expected_version=1)

    def test_a_queue_that_does_not_exist_is_not_found(self, queues, resolver):
        resolver.raises(
            "updateReviewQueue",
            {"input": {"id": "gone"}},
            "ResourceNotFound",
            "QUEUE_NOT_FOUND: no such queue",
        )

        with pytest.raises(IDPResourceNotFoundError, match="QUEUE_NOT_FOUND"):
            queues.update({"id": "gone"})


class TestDelete:
    @pytest.mark.parametrize("moved", [3, 0])
    def test_it_returns_how_many_documents_moved(self, queues, resolver, moved):
        resolver.answers("deleteReviewQueue", {"id": "claims"}, moved)

        assert queues.delete("claims") == moved
        resolver.done()

    def test_a_stack_that_answers_true_reports_no_count(self, queues, resolver):
        resolver.answers("deleteReviewQueue", {"id": "claims"}, True)

        answer = queues.delete("claims")

        assert answer == 0 and answer is not True

    def test_the_default_queue_cannot_be_deleted(self, queues, resolver):
        resolver.raises(
            "deleteReviewQueue",
            {"id": "default"},
            "ValueError",
            "PROTECTED_QUEUE: the Default queue can't be deleted",
        )

        with pytest.raises(IDPValidationError, match="PROTECTED_QUEUE"):
            queues.delete("default")


class TestErrors:
    def test_a_fault_in_the_function_is_a_processing_error(self, queues, resolver):
        resolver.raises(
            "listReviewQueues", {"limit": 25}, "RuntimeError", "not configured"
        )

        with pytest.raises(IDPProcessingError, match="not configured") as failed:
            queues.list()

        assert isinstance(failed.value, resolver_invoke.ResolverFunctionError)
        assert not isinstance(failed.value, IDPValidationError)

    def test_a_refusal_for_a_caller_is_not_called_a_bad_argument(
        self, queues, resolver
    ):
        resolver.raises(
            "listReviewQueues", {"limit": 25}, "PermissionError", "ROLE: requires Admin"
        )

        with pytest.raises(IDPError, match="ROLE") as refused:
            queues.list()

        assert not isinstance(refused.value, IDPValidationError)

    def test_a_stack_without_the_output_says_it_has_to_be_updated(self, queues, stack):
        stack.outputs = {}

        with pytest.raises(IDPResourceNotFoundError) as missing:
            queues.list()

        message = str(missing.value)
        assert REVIEW_QUEUES_OUTPUT in message and STACK in message
        assert "after release 0.6.15" in message

    def test_another_stack_may_be_named(self, queues, resolver, stack):
        resolver.answers("listReviewQueues", {"limit": 25}, {"items": []})

        queues.list(stack_name="another-stack")

        assert stack.lookups == [("another-stack", "apiresolver", REVIEW_QUEUES_OUTPUT)]

    def test_a_client_with_no_stack_is_a_configuration_error(self):
        from idp_sdk import IDPConfigurationError

        with pytest.raises(IDPConfigurationError):
            IDPClient(region=REGION).review_queues.list()


QUESTIONNAIRE = {
    "id": "claims",
    "version": 2,
    "questions": [
        {"key": "name_matches", "label": "Does the name match?", "type": "yes_no"}
    ],
}

RESULT = {
    "queue": "claims",
    "cycle_id": "c-1",
    "content": [
        {
            "type": "document",
            "key": "inbox/a.pdf",
            "version": "v1",
            "sections": [{"id": "1", "data_version": 3}],
        }
    ],
    "questionnaire": {"id": "claims", "version": 2},
    "outcome": "complete",
    "submitted_by": {"user": "r@example.com", "kind": "person", "via": "web_ui"},
    "submitted_at": "2026-12-01T10:00:00Z",
    "answers": {"name_matches": True},
    "labels": {"name_matches": "Does the name match?"},
}


def _json(value) -> str:
    """An AWSJSON value as JSON text, compact, as the SDK writes one."""
    return json.dumps(value, separators=(",", ":"))


class TestQuestionnaireDefinition:
    def test_a_read_definition_exposes_the_questionnaire_as_an_object(
        self, queues, resolver
    ):
        resolver.answers(
            "listReviewQueues",
            {"limit": 25},
            {
                "items": [
                    _view(
                        "claims",
                        questionnaire=_json(QUESTIONNAIRE),
                        extractedData="view_only",
                        documentPages="not_shown",
                    )
                ]
            },
        )

        (claims,) = queues.list()

        assert claims.questionnaire == QUESTIONNAIRE
        assert (claims.extracted_data, claims.document_pages) == (
            "view_only",
            "not_shown",
        )

    def test_a_queue_never_given_a_questionnaire_reads_as_none(self, queues, resolver):
        resolver.answers(
            "listReviewQueues",
            {"limit": 25},
            {"items": [_view("claims", questionnaire=None)]},
        )

        (claims,) = queues.list()

        assert claims.questionnaire is None

    def test_create_sends_the_questionnaire_as_json_text(self, queues, resolver):
        questions = {"questions": QUESTIONNAIRE["questions"]}
        resolver.answers(
            "createReviewQueue",
            {
                "input": {
                    "id": "claims",
                    "questionnaire": _json(questions),
                    "extractedData": "hidden",
                    "documentPages": "shown",
                }
            },
            _view(
                "claims",
                questionnaire=_json({**questions, "id": "claims", "version": 1}),
            ),
        )

        created = queues.create(
            {
                "id": "claims",
                "questionnaire": questions,
                "extracted_data": "hidden",
                "document_pages": "shown",
            }
        )

        resolver.done()
        assert created.questionnaire["version"] == 1

    def test_a_definition_read_back_can_be_sent_back_unchanged(self, queues, resolver):
        """What ``list`` returns is a valid update: the questionnaire goes back as
        the text the server takes, its id and version with it (the server reads
        only the questions)."""
        resolver.answers(
            "listReviewQueues",
            {"limit": 25},
            {"items": [_view("claims", questionnaire=_json(QUESTIONNAIRE))]},
        )
        resolver.answers(
            "updateReviewQueue",
            {
                "input": {
                    "id": "claims",
                    "name": "Claims",
                    "priority": 50,
                    "checklist": [],
                    "questionnaire": _json(QUESTIONNAIRE),
                    "rejectReasons": ["Illegible"],
                    "releaseReasons": ["Not mine"],
                    "acceptedReasons": [],
                    "reroutedReasons": [],
                    "timeLimitMinutes": 120,
                    "eligibleAnnotators": [],
                    "enabled": True,
                }
            },
            _view("claims", questionnaire=_json(QUESTIONNAIRE)),
        )

        (claims,) = queues.list()
        queues.update(claims)

        resolver.done()

    def test_update_leaves_out_what_was_not_given(self, queues, resolver):
        """Left out, the stored questionnaire and settings are kept, so nothing
        is sent for them."""
        resolver.answers(
            "updateReviewQueue",
            {"input": {"id": "claims", "extractedData": "edit"}},
            _view("claims"),
        )

        queues.update({"id": "claims", "extractedData": "edit"})

        resolver.done()

    @pytest.mark.parametrize(
        "field", [{"extracted_data": "editable"}, {"document_pages": "maybe"}]
    )
    def test_a_setting_the_api_does_not_have_is_refused_before_any_request(
        self, queues, stack, field
    ):
        with pytest.raises(IDPValidationError, match="Not a review queue definition"):
            queues.create({"id": "claims", **field})
        assert stack.lookups == []

    def test_a_refused_questionnaire_is_a_validation_error(self, queues, resolver):
        resolver.raises(
            "createReviewQueue",
            {"input": {"id": "claims", "questionnaire": '{"questions":[]}'}},
            "ValueError",
            "BAD_QUESTIONNAIRE: add at least one question",
        )

        with pytest.raises(IDPValidationError, match="BAD_QUESTIONNAIRE"):
            queues.create({"id": "claims", "questionnaire": {"questions": []}})


class TestResults:
    def test_one_result_is_read_by_document_and_cycle(self, queues, resolver):
        resolver.answers(
            "getReviewResult",
            {"objectKey": "inbox/a.pdf", "cycleId": "c-1"},
            _json(RESULT),
        )

        result = queues.get_result("inbox/a.pdf", "c-1")

        resolver.done()
        assert result == RESULT

    def test_a_review_with_no_result_is_none(self, queues, resolver):
        resolver.answers(
            "getReviewResult", {"objectKey": "inbox/a.pdf", "cycleId": "c-1"}, None
        )

        assert queues.get_result("inbox/a.pdf", "c-1") is None

    def test_a_documents_results_are_a_list_in_the_order_given(self, queues, resolver):
        second = {**RESULT, "cycle_id": "c-2", "outcome": "rejected"}
        resolver.answers(
            "listDocumentReviewResults",
            {"objectKey": "inbox/a.pdf"},
            _json([RESULT, second]),
        )

        results = queues.list_document_results("inbox/a.pdf")

        resolver.done()
        assert [r["cycle_id"] for r in results] == ["c-1", "c-2"]
        assert results[1] == second

    def test_a_document_with_no_results_is_an_empty_list(self, queues, resolver):
        resolver.answers(
            "listDocumentReviewResults", {"objectKey": "inbox/a.pdf"}, _json([])
        )

        assert queues.list_document_results("inbox/a.pdf") == []

    def test_a_bad_cycle_id_is_a_validation_error(self, queues, resolver):
        resolver.raises(
            "getReviewResult",
            {"objectKey": "inbox/a.pdf", "cycleId": "x"},
            "ValueError",
            "BAD_ARGUMENT: cycleId is not valid",
        )

        with pytest.raises(IDPValidationError, match="cycleId"):
            queues.get_result("inbox/a.pdf", "x")

    def test_an_answer_that_is_not_json_is_a_processing_error(self, queues, resolver):
        resolver.answers(
            "listDocumentReviewResults", {"objectKey": "inbox/a.pdf"}, "not json"
        )

        with pytest.raises(IDPProcessingError, match="not JSON"):
            queues.list_document_results("inbox/a.pdf")


class TestQuestionnaireVersions:
    def test_a_version_is_read_by_queue_and_number(self, queues, resolver):
        resolver.answers(
            "getReviewQuestionnaire",
            {"queueId": "claims", "version": 2},
            _json(QUESTIONNAIRE),
        )

        assert queues.get_questionnaire("claims", 2) == QUESTIONNAIRE
        resolver.done()

    def test_a_version_that_does_not_exist_is_not_found(self, queues, resolver):
        resolver.raises(
            "getReviewQuestionnaire",
            {"queueId": "claims", "version": 9},
            "ResourceNotFound",
            "QUESTIONNAIRE_NOT_FOUND: no such questionnaire version",
        )

        with pytest.raises(IDPResourceNotFoundError, match="QUESTIONNAIRE_NOT_FOUND"):
            queues.get_questionnaire("claims", 9)


def test_the_sdk_offers_no_way_to_answer_complete_or_reject():
    """People answer only in the web UI or through the REST API; the resolver
    refuses those operations from a direct invoke, and the SDK does not offer
    them."""
    from idp_sdk.operations.review_queues import ReviewQueueOperation

    public = {name for name in dir(ReviewQueueOperation) if not name.startswith("_")}
    assert public == {
        "list",
        "create",
        "update",
        "delete",
        "get_result",
        "list_document_results",
        "get_questionnaire",
    }


def test_a_stack_from_before_the_reads_says_which_release_it_needs(monkeypatch):
    """A 0.6.16 resolver refuses the new fields as unsupported (#1980)."""
    from idp_sdk import IDPClient
    from idp_sdk._core import resolver_invoke
    from idp_sdk.exceptions import IDPValidationError

    def refuse(stack, region, output, field, arguments):
        raise resolver_invoke.ResolverFunctionError(
            field, "ValueError", "BAD_ARGUMENT: unsupported field"
        )

    monkeypatch.setattr(resolver_invoke, "invoke_api_resolver", refuse)
    client = IDPClient(stack_name="old-stack", region="us-east-1")
    for call in (
        lambda: client.review_queues.get_result("a.pdf", "0" * 21),
        lambda: client.review_queues.list_document_results("a.pdf"),
        lambda: client.review_queues.get_questionnaire("cc", 1),
    ):
        try:
            call()
        except IDPValidationError as e:
            assert "0.6.17" in str(e)
        else:
            raise AssertionError("not refused")


def test_a_questionnaire_that_is_not_json_is_refused_by_the_model():
    import pytest as _pytest

    from idp_sdk.models import ReviewQueueDefinition

    with _pytest.raises(ValueError, match="questionnaire is not JSON"):
        ReviewQueueDefinition.model_validate({"id": "cc", "questionnaire": "{nope"})
    parsed = ReviewQueueDefinition.model_validate(
        {"id": "cc", "questionnaire": '{"questions": []}'}
    )
    assert parsed.questionnaire == {"questions": []}
