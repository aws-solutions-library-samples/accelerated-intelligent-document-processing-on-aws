# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review queue models: the production queues documents are routed to for review."""

import json
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel


class ReviewReasonEntry(BaseModel):
    """One accepted or reroute reason of a queue.

    ``key`` is stable: routing rules test it as ``review_reason``.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    key: str = Field(
        description="Lower-case letters, digits and underscores, at most 64"
    )
    label: str = Field(description="What the reviewer chooses")
    target: Optional[str] = Field(
        default=None,
        description="A reroute reason's target: a queue or a named external team",
    )


class ReviewQueueDefinition(BaseModel):
    """A production review queue.

    Fields may be given by their Python names or by the names the API uses
    (``reject_reasons`` or ``rejectReasons``), so a definition can be built from
    a YAML or JSON file written either way.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: str = Field(
        description=(
            "Queue id: lower-case letters, digits and hyphens. Routing rules "
            "name a queue by its id, so it does not change"
        )
    )
    name: Optional[str] = Field(default=None, description="Name shown to people")
    description: Optional[str] = Field(
        default=None, description="What the queue is for"
    )
    priority: Optional[int] = Field(
        default=None, description="Queues with a higher priority are worked first"
    )
    checklist: Optional[List[str]] = Field(
        default=None,
        description=(
            "What a reviewer confirms before completing. Once the queue has a "
            "questionnaire this is empty: its items became the first questions"
        ),
    )
    questionnaire: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "The questions a reviewer answers: an object with ``questions``. Read "
            "back it also carries ``id`` and ``version``; None when the queue's "
            "questionnaire was never edited. Left out of an update, the stored one "
            "is kept; a changed set of questions is saved as a new version"
        ),
    )
    extracted_data: Optional[Literal["edit", "view_only", "hidden"]] = Field(
        default=None,
        description=(
            "What a reviewer may do with the extracted data: edit, view_only or "
            "hidden. Left out of an update, the stored value is kept"
        ),
    )
    document_pages: Optional[Literal["shown", "not_shown"]] = Field(
        default=None,
        description=(
            "Whether a reviewer sees the document's pages: shown or not_shown. "
            "Left out of an update, the stored value is kept"
        ),
    )
    reject_reasons: Optional[List[str]] = Field(
        default=None, description="Reasons a reviewer can reject a document for"
    )
    release_reasons: Optional[List[str]] = Field(
        default=None,
        description="Reasons a reviewer can release a document back to the queue for",
    )
    accepted_reasons: Optional[List[ReviewReasonEntry]] = Field(
        default=None,
        description="Reasons a reviewer can give on Complete (empty: none asked)",
    )
    rerouted_reasons: Optional[List[ReviewReasonEntry]] = Field(
        default=None,
        description=(
            "Reasons a reviewer can reroute a document for, each with a target "
            "(empty: the queue offers no reroute)"
        ),
    )
    time_limit_minutes: Optional[int] = Field(
        default=None, description="Minutes a claimed document is held for its reviewer"
    )
    eligible_annotators: Optional[List[str]] = Field(
        default=None,
        description="Emails of the Annotators who work this queue (none means none)",
    )
    enabled: Optional[bool] = Field(
        default=None,
        description="A disabled queue takes no new documents; they go to Default",
    )
    is_default_queue: Optional[bool] = Field(
        default=None, description="Whether this is the Default queue (read only)"
    )
    version: Optional[int] = Field(
        default=None,
        description="Changes with every write; pass it to update() as expected_version",
    )

    @field_validator("questionnaire", mode="before")
    @classmethod
    def _questionnaire_from_text(cls, v: Any) -> Any:
        """The API returns the questionnaire as JSON text (AWSJSON); a definition
        file holds it as an object. Both are read as the object."""
        if isinstance(v, str):
            try:
                return json.loads(v)
            except ValueError as e:
                raise ValueError(f"questionnaire is not JSON: {e}") from None
        return v


class ReviewQueuePage(BaseModel):
    """One page of review queues.

    Iterating the page iterates its queues. ``next_token`` is set when there are
    more: pass it to the next ``list`` call.
    """

    queues: List[ReviewQueueDefinition] = Field(description="The queues of this page")
    count: int = Field(description="Number of queues in this page")
    next_token: Optional[str] = Field(
        default=None, description="Token for the next page; None on the last one"
    )

    def __iter__(self):
        return iter(self.queues)

    def __len__(self):
        return len(self.queues)

    def __getitem__(self, index):
        return self.queues[index]
