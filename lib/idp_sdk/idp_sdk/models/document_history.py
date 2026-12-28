# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Models for a document's history (``document.get_history``, IDP-0015)."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class DocumentHistoryItem(BaseModel):
    """One entry of a document's history, as the History report shows it."""

    id: str = Field(description="Stable entry id")
    at: str = Field(description="ISO-8601 UTC time of the event")
    event: str = Field(description="Event code, e.g. 'completed' or 'field_edited'")
    label: str = Field(description="The event's English label, as the UI shows it")
    actor: Optional[str] = Field(default=None, description="Who acted, when known")
    source: str = Field(description="queue, doc, edit, run or legacy")
    cycle_id: Optional[str] = Field(default=None, description="Review cycle id")
    run_id: Optional[str] = Field(default=None, description="Processing run id")
    legacy: bool = Field(
        default=False,
        description="True for history recorded before durable history existed",
    )
    details: Dict[str, Any] = Field(
        default_factory=dict,
        description="Event details; may hold review notes",
    )


class DocumentHistoryResult(BaseModel):
    """One page of a document's history, newest first.

    A page can hold fewer entries than asked for, and even none, while
    ``next_token`` says there are more.
    """

    document_id: str = Field(description="Document identifier (its input key)")
    entries: List[DocumentHistoryItem] = Field(default_factory=list)
    next_token: Optional[str] = Field(
        default=None, description="Pass back to read the next page"
    )
