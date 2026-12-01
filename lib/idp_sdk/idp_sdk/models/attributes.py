# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Models for document-attribute lookups (#1851)."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class AttributeLookupDocument(BaseModel):
    """One document an attribute lookup found."""

    document_id: str = Field(description="Document identifier (its input key)")
    status: Optional[str] = Field(default=None, description="Processing status")
    config_version: Optional[str] = Field(
        default=None, description="Configuration profile the document ran under"
    )
    initial_event_time: Optional[str] = Field(default=None, description="Upload time")
    completion_time: Optional[str] = Field(default=None, description="Completion time")
    attributes: Dict[str, Any] = Field(
        default_factory=dict, description="The document's caller-supplied attributes"
    )


class AttributeLookupResult(BaseModel):
    """One page of an attribute lookup.

    A page can hold fewer documents than asked for, and even none, while
    ``next_token`` says there are more.
    """

    documents: List[AttributeLookupDocument] = Field(default_factory=list)
    next_token: Optional[str] = Field(
        default=None, description="Pass back to read the next page"
    )


class AttributeIndexBackfillResult(BaseModel):
    """What a backfill of the attribute index did (or, in a dry run, would do)."""

    indexed_keys: List[str] = Field(default_factory=list)
    documents: int = Field(description="Documents examined")
    written: int = Field(description="Lookup items written (dry run: to be added)")
    deleted: int = Field(description="Stale lookup items deleted (or to be)")
    skipped_values: int = Field(
        description="Attribute values not indexed because they exceed a bound"
    )
    dry_run: bool = False
