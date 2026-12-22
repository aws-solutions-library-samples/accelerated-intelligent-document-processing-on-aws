# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The event codes a document history entry may carry, and their English labels.

Stdlib only: the CLI prints ``EVENT_LABELS`` and the UI's
``components/document-history/history-event-labels.ts`` holds the same codes with
the same English text. ``scripts/tests/test_history_event_ui_parity.py`` keeps the
two sides equal in both directions.
"""

from types import MappingProxyType

#: Events a review queue writes to its own history (``DOC#<key>`` / ``H#…``) and
#: that are mirrored, as they are, into the document's history. ``created`` is a
#: case item's alone, and a case item's history has no document to mirror into.
QUEUE_EVENTS = frozenset(
    {
        "created",
        "claimed",
        "reclaimed_expired",
        "released",
        "force_released",
        "taken_over",
        "reassigned",
        "draft_saved",
        "answers_saved",
        "completed",
        "rejected",
        "removed",
        "skipped",
        "finalize_send_failed",
        "sent_to_review",
        "moved",
        "withdrawn",
        "superseded",
        "rerouted",
        "routed",
        "sent_back",
        "lease_expired",
        "routing_evaluation_failed",
        "placement_limit_reached",
    }
)

#: Events of the legacy (per-section) review, kept on the tracking row's
#: ``HITLReviewHistory`` and recorded in the document's history too.
#: ``review_history_elided`` is the marker that stands for entries removed from a
#: review history too long for the row (``idp_common.stored_pages``); it is shown
#: only when some of them had no history entry of their own.
LEGACY_EVENTS = frozenset(
    {
        "skip_all",
        "section_reviewed",
        "superseded_by_reprocess",
        "review_history_elided",
    }
)

#: Events about the document itself: its uploads, runs and edits.
DOCUMENT_EVENTS = frozenset(
    {
        "uploaded",
        "reuploaded",
        "run_finished",
        "rerun_by_routing",
        "rerun_by_routing_not_run",
        "overridden_by_routing",
        "reprocessed",
        "changes_processed",
        "page_text_edited",
        "page_class_reset",
        "reextracted",
        "page_grouping_edited",
        "field_edited",
    }
)

#: Every event code a history entry may carry.
HISTORY_EVENTS = QUEUE_EVENTS | LEGACY_EVENTS | DOCUMENT_EVENTS

#: Review events (queue and legacy).
REVIEW_EVENTS = QUEUE_EVENTS | LEGACY_EVENTS

#: Field edits.
FIELD_EDIT_EVENTS = frozenset({"field_edited"})

#: Events whose ``details.review`` holds the review result just recorded.
RESULT_EVENTS = frozenset(
    {"completed", "rejected", "removed", "skipped", "released", "moved", "sent_back"}
)

#: The English label of each event, as the UI shows it.
EVENT_LABELS = MappingProxyType(
    {
        "created": "Created by a workflow",
        "claimed": "Claimed",
        "reclaimed_expired": "Claimed (previous claim expired)",
        "released": "Released",
        "force_released": "Unassigned by an Admin",
        "taken_over": "Taken over",
        "reassigned": "Reassigned",
        "draft_saved": "Edits saved",
        "answers_saved": "Answers saved",
        "completed": "Completed",
        "rejected": "Rejected",
        "removed": "Review skipped",
        "skipped": "Review skipped (Skip All Reviews)",
        "finalize_send_failed": "Finalize pending retry",
        "sent_to_review": "Sent to review",
        "moved": "Moved",
        "withdrawn": "Withdrawn",
        "superseded": "Superseded",
        "rerouted": "Routed to a queue again after review",
        "routed": "Routed to a queue",
        "sent_back": "Sent back for reprocessing",
        "lease_expired": "Claim expired",
        "routing_evaluation_failed": "Routing rules could not be evaluated",
        "placement_limit_reached": "Not routed again: placement limit reached",
        "skip_all": "Review skipped (Skip All Reviews)",
        "section_reviewed": "Section review completed",
        "superseded_by_reprocess": "Finished review superseded by reprocessing",
        "review_history_elided": "Older review records removed to fit the size limit",
        "uploaded": "Uploaded",
        "reuploaded": "Uploaded again",
        "run_finished": "Processing run finished",
        "rerun_by_routing": "Run again by a routing rule",
        "rerun_by_routing_not_run": "Run again by a routing rule: not started",
        "overridden_by_routing": "Settings changed by a routing rule",
        "reprocessed": "Reprocessed",
        "changes_processed": "Changes processed",
        "page_text_edited": "Page text edited",
        "page_class_reset": "Page class reset",
        "reextracted": "Sections extracted again",
        "page_grouping_edited": "Page grouping edited",
        "field_edited": "Fields edited",
    }
)

#: The sources an entry comes from (part of its sort key).
SOURCES = frozenset({"queue", "doc", "edit", "run", "legacy"})
