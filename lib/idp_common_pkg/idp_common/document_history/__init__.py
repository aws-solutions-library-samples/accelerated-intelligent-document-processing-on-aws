# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Durable, server-written document history (``idp_common.document_history``).

Append-only entries beside the tracking row (``doc#<key>`` / ``hist#…``), written
by every server action that changes a document or its review, kept for the row's
retention and read newest first. See ``README.md``.
"""

from .carry import (
    carry_before_row_replaced,
    carry_review_history,
    carry_section_edits,
)
from .events import (
    DOCUMENT_EVENTS,
    EVENT_LABELS,
    FIELD_EDIT_EVENTS,
    HISTORY_EVENTS,
    LEGACY_EVENTS,
    QUEUE_EVENTS,
    RESULT_EVENTS,
    REVIEW_EVENTS,
)
from .field_edits import (
    SavedSection,
    StaleEditError,
    entry_to_history,
    save_section_edits,
)
from .keys import HISTORY_SK_PREFIX, from_item, history_sk, queue_twin_put, to_item
from .models import DocumentHistoryEntry, DocumentHistoryPage, HistoryKind
from .reader import (
    HistoryRead,
    decode_unsealed_token,
    encode_unsealed_token,
    list_history,
    list_history_page,
)
from .store import ROW_MISSING, USE_ROW, DocumentHistoryStore, history_store_from_env

__all__ = [
    "DOCUMENT_EVENTS",
    "EVENT_LABELS",
    "FIELD_EDIT_EVENTS",
    "HISTORY_EVENTS",
    "HISTORY_SK_PREFIX",
    "LEGACY_EVENTS",
    "QUEUE_EVENTS",
    "RESULT_EVENTS",
    "REVIEW_EVENTS",
    "ROW_MISSING",
    "USE_ROW",
    "DocumentHistoryEntry",
    "DocumentHistoryPage",
    "DocumentHistoryStore",
    "HistoryKind",
    "SavedSection",
    "StaleEditError",
    "carry_before_row_replaced",
    "carry_review_history",
    "carry_section_edits",
    "entry_to_history",
    "HistoryRead",
    "decode_unsealed_token",
    "encode_unsealed_token",
    "from_item",
    "history_sk",
    "history_store_from_env",
    "list_history",
    "list_history_page",
    "queue_twin_put",
    "save_section_edits",
    "to_item",
]
