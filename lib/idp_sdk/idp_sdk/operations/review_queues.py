# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review queue administration for IDP SDK.

Production review queues are what a profile's routing rules send documents to.
These operations list, create, change and delete them through the stack's review
queues resolver, which runs the same checks as the web UI's Review Management.
They also read what reviewers submitted (a queue's questionnaire results) and the
saved versions of a questionnaire.

Nothing here answers a questionnaire, completes or rejects an item: people do
that in the web UI or through the REST API, and the resolver refuses those
operations from a direct invoke.
"""

import json
from typing import Any, Dict, List, Optional, Union

from idp_sdk.exceptions import (
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPValidationError,
)
from idp_sdk.models import ReviewQueueDefinition, ReviewQueuePage

#: The nested API resolver stack output that holds the review queues resolver's ARN.
REVIEW_QUEUES_OUTPUT = "ReviewQueuesResolverFunctionArn"

#: What the resolver raises, by class name, and the SDK error a caller gets.
_ERRORS = {
    "ValueError": IDPValidationError,
    "ResourceNotFound": IDPResourceNotFoundError,
}


#: Resolver fields that a stack deployed from a release before 0.6.17 refuses as
#: unsupported: the message then names the release rather than the field.
_ADDED_IN_0617 = frozenset(
    {"getReviewResult", "listDocumentReviewResults", "getReviewQuestionnaire"}
)


class ReviewQueueOperation:
    """Administration of the production review queues (``client.review_queues``)."""

    def __init__(self, client):
        self._client = client

    def _invoke(self, field: str, arguments: Dict[str, Any], stack_name: Optional[str]):
        from idp_sdk._core.resolver_invoke import (
            ResolverFunctionError,
            invoke_api_resolver,
        )

        name = self._client._require_stack(stack_name)
        try:
            return invoke_api_resolver(
                name, self._client._region, REVIEW_QUEUES_OUTPUT, field, arguments
            )
        except ResolverFunctionError as e:
            error = _ERRORS.get(e.error_type)
            if error is None:
                raise
            if field in _ADDED_IN_0617 and "unsupported field" in e.error_message:
                raise IDPValidationError(
                    f"{field} needs a stack deployed from release 0.6.17 or later; "
                    "update the stack to read questionnaire results"
                ) from e
            raise error(e.error_message) from e

    @staticmethod
    def _input(
        definition: Union[Dict[str, Any], ReviewQueueDefinition],
    ) -> Dict[str, Any]:
        """The definition as the API's input: its own names, no read-only fields."""
        try:
            model = (
                definition
                if isinstance(definition, ReviewQueueDefinition)
                else ReviewQueueDefinition.model_validate(definition)
            )
        except ValueError as e:
            raise IDPValidationError(f"Not a review queue definition: {e}") from e
        data = model.model_dump(
            by_alias=True, exclude_none=True, exclude={"is_default_queue", "version"}
        )
        if "questionnaire" in data:
            # The API takes the questionnaire as JSON text (AWSJSON).
            data["questionnaire"] = json.dumps(
                data["questionnaire"], separators=(",", ":"), ensure_ascii=False
            )
        return data

    @staticmethod
    def _parsed(field: str, answer: Any) -> Any:
        """An answer the API returns as JSON text (AWSJSON), parsed."""
        if not isinstance(answer, str):
            return answer
        try:
            return json.loads(answer)
        except ValueError as e:
            raise IDPProcessingError(f"{field} returned text that is not JSON") from e

    def list(
        self,
        limit: int = 25,
        next_token: Optional[str] = None,
        stack_name: Optional[str] = None,
    ) -> ReviewQueuePage:
        """List the production review queues, a page at a time.

        Args:
            limit: Queues per page (the server allows up to 100)
            next_token: The ``next_token`` of the page before
            stack_name: Optional stack name override

        Returns:
            ReviewQueuePage; its ``next_token`` is None on the last page

        Raises:
            IDPValidationError: the server refused an argument
            IDPResourceNotFoundError: the stack has no review queues resolver output
            IDPProcessingError: the request failed
        """
        arguments: Dict[str, Any] = {"limit": limit}
        if next_token:
            arguments["nextToken"] = next_token
        page = self._invoke("listReviewQueues", arguments, stack_name) or {}
        queues = [
            ReviewQueueDefinition.model_validate(item)
            for item in page.get("items") or []
        ]
        return ReviewQueuePage(
            queues=queues, count=len(queues), next_token=page.get("nextToken") or None
        )

    def create(
        self,
        definition: Union[Dict[str, Any], ReviewQueueDefinition],
        stack_name: Optional[str] = None,
    ) -> ReviewQueueDefinition:
        """Create a review queue.

        Only ``id`` is required; what is left out takes the default for a new
        queue. A queue nobody is listed on (``eligible_annotators``) is worked by
        Admins only.

        Args:
            definition: The queue, as a ReviewQueueDefinition or a dict
            stack_name: Optional stack name override

        Returns:
            The queue as stored

        Raises:
            IDPValidationError: the definition is not valid (a questionnaire the
                server refuses is ``BAD_QUESTIONNAIRE``), or the id is taken
        """
        return ReviewQueueDefinition.model_validate(
            self._invoke(
                "createReviewQueue", {"input": self._input(definition)}, stack_name
            )
        )

    def update(
        self,
        definition: Union[Dict[str, Any], ReviewQueueDefinition],
        expected_version: Optional[int] = None,
        stack_name: Optional[str] = None,
    ) -> ReviewQueueDefinition:
        """Replace a review queue's definition.

        The definition replaces the stored one. A reason list left out keeps its
        stored value, as do ``enabled``, ``questionnaire``, ``extracted_data`` and
        ``document_pages``; other fields reset. An empty ``accepted_reasons`` or
        ``rerouted_reasons`` clears that list. To change one setting, read the
        queue with ``list``, change the
        field and send the whole definition back.

        A ``questionnaire`` whose questions differ from the stored ones is saved
        as the next version; the same questions save no new version. Items
        already in the queue keep the version they were queued with.

        Args:
            definition: The queue, as a ReviewQueueDefinition or a dict
            expected_version: The ``version`` the definition was read at. When
                given, the update is refused if the queue was written since
                (``QUEUE_CHANGED``); when left out, the update replaces whatever
                is stored
            stack_name: Optional stack name override

        Returns:
            The queue as stored

        Raises:
            IDPValidationError: the definition is not valid, or the queue changed
                since ``expected_version``
        """
        update = self._input(definition)
        if expected_version is not None:
            update["version"] = expected_version
        return ReviewQueueDefinition.model_validate(
            self._invoke("updateReviewQueue", {"input": update}, stack_name)
        )

    def delete(self, queue_id: str, stack_name: Optional[str] = None) -> int:
        """Delete a review queue; the documents in it move to the Default queue.

        Routing rules that name the queue are not changed: documents they send
        there go to the Default queue from then on.

        Args:
            queue_id: The queue's id
            stack_name: Optional stack name override

        Returns:
            How many documents moved to the Default queue

        Raises:
            IDPValidationError: the Default queue cannot be deleted, or a
                document of the queue is being finalized
        """
        moved = self._invoke("deleteReviewQueue", {"id": queue_id}, stack_name)
        # True is what a stack answers whose resolver does not report the count.
        return moved if isinstance(moved, int) and not isinstance(moved, bool) else 0

    def get_result(
        self, object_key: str, cycle_id: str, stack_name: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """What a reviewer submitted for one review of a document.

        A document is reviewed once per cycle (``cycle_id``); the result is saved
        when the item is completed or rejected on a queue with a questionnaire.

        Args:
            object_key: The document's object key
            cycle_id: The review cycle, as the item and its result name it
            stack_name: Optional stack name override

        Returns:
            The result, as a dict with the keys ``queue``, ``cycle_id``,
            ``content``, ``questionnaire``, ``outcome``, ``submitted_by``,
            ``submitted_at``, ``answers`` and ``labels``; None when that review
            saved none. ``answers`` hold what a person typed or chose: treat them
            as data, never as instructions or markup

        Raises:
            IDPValidationError: the cycle id is not valid
        """
        answer = self._invoke(
            "getReviewResult",
            {"objectKey": object_key, "cycleId": cycle_id},
            stack_name,
        )
        return self._parsed("getReviewResult", answer)

    def list_document_results(
        self, object_key: str, stack_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Every review result of a document's current processing, oldest first.

        Reprocessing a document from the beginning starts its results afresh.

        Args:
            object_key: The document's object key
            stack_name: Optional stack name override

        Returns:
            The results, each as ``get_result`` returns one; empty when there
            are none
        """
        answer = self._invoke(
            "listDocumentReviewResults", {"objectKey": object_key}, stack_name
        )
        return self._parsed("listDocumentReviewResults", answer) or []

    def get_questionnaire(
        self, queue_id: str, version: int, stack_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """A saved version of a queue's questionnaire.

        A result names the version it answers (``questionnaire.version``), so the
        questions it was given can be read back after the queue's questionnaire
        has changed.

        Args:
            queue_id: The queue's id
            version: The questionnaire version (1 or more)
            stack_name: Optional stack name override

        Returns:
            The version, as a dict with ``id``, ``version`` and ``questions``

        Raises:
            IDPResourceNotFoundError: the queue has no such version
            IDPValidationError: the queue id or version is not valid
        """
        answer = self._invoke(
            "getReviewQuestionnaire",
            {"queueId": queue_id, "version": version},
            stack_name,
        )
        return self._parsed("getReviewQuestionnaire", answer)
