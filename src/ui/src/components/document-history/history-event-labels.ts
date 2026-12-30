// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The label of every event a document's history may carry, by the code the server
// writes. The codes are exactly `idp_common.document_history.events.HISTORY_EVENTS`,
// and each English `defaultMessage` is that module's `EVENT_LABELS[code]`, which the
// CLI prints too: `scripts/tests/test_history_event_ui_parity.py` keeps both sides
// equal in both directions. The queue's own History (ReviewHistoryModal) reads the
// same labels.
import { defineMessages, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

/** Each event code the server records, and its label. */
export const historyEventMessageByCode = defineMessages({
  created: {
    id: 'reviewQueues.reviewHistory.event.created',
    defaultMessage: 'Created by a workflow',
    description: "Event in a review item's history: a workflow created the item, asking a person to review a step of a case.",
  },
  claimed: {
    id: 'reviewQueues.reviewHistory.event.claimed',
    defaultMessage: 'Claimed',
    description: "Event in a review item's history: an Annotator claimed the item.",
  },
  reclaimed_expired: {
    id: 'reviewQueues.reviewHistory.event.reclaimedExpired',
    defaultMessage: 'Claimed (previous claim expired)',
    description: "Event in a review item's history: an Annotator claimed the item after someone else's claim on it expired.",
  },
  released: {
    id: 'reviewQueues.reviewHistory.event.released',
    defaultMessage: 'Released',
    description: "Event in a review item's history: its reviewer gave the item back to its queue unfinished (Release).",
  },
  force_released: {
    id: 'reviewQueues.reviewHistory.event.forceReleased',
    defaultMessage: 'Unassigned by an Admin',
    description: "Event in a review item's history: an Admin took the item away from its Annotator and put it back in its queue.",
  },
  taken_over: {
    id: 'reviewQueues.reviewHistory.event.takenOver',
    defaultMessage: 'Taken over',
    description: "Event in a review item's history: an Admin took over the item from the Annotator it was assigned to.",
  },
  reassigned: {
    id: 'reviewQueues.reviewHistory.event.reassigned',
    defaultMessage: 'Reassigned',
    description: "Event in a review item's history: an Admin assigned the item to another Annotator.",
  },
  draft_saved: {
    id: 'reviewQueues.reviewHistory.event.draftSaved',
    defaultMessage: 'Edits saved',
    description: "Event in a review item's history: the reviewer saved their edits as a draft.",
  },
  answers_saved: {
    id: 'reviewQueues.reviewHistory.event.answersSaved',
    defaultMessage: 'Answers saved',
    description:
      "Event in a review item's history: the reviewer first saved answers to the queue's questionnaire as a draft while holding the item.",
  },
  completed: {
    id: 'reviewQueues.reviewHistory.event.completed',
    defaultMessage: 'Completed',
    description: "Event in a review item's history: the review was completed.",
  },
  rejected: {
    id: 'reviewQueues.reviewHistory.event.rejected',
    defaultMessage: 'Rejected',
    description: "Event in a review item's history: the reviewer rejected the document.",
  },
  removed: {
    id: 'reviewQueues.reviewHistory.event.removed',
    defaultMessage: 'Review skipped',
    description:
      "Event in a review item's history: an Admin skipped the item's review (Skip review, formerly Remove from queue), so the document kept its machine results.",
  },
  skipped: {
    id: 'reviewQueues.reviewHistory.event.skippedAll',
    defaultMessage: 'Review skipped (Skip All Reviews)',
    description:
      "Event in a review item's history: its review was finished without checking, with Skip All Reviews. Skip All Reviews names an action of the app.",
  },
  finalize_send_failed: {
    id: 'reviewQueues.reviewHistory.event.finalizeSendFailed',
    defaultMessage: 'Finalize pending retry',
    description: "Event in a review item's history: applying the review's result could not start and will be tried again.",
  },
  sent_to_review: {
    id: 'reviewQueues.reviewHistory.event.sentToReview',
    defaultMessage: 'Sent to review',
    description: "Event in a review item's history: someone sent the finished document to a review queue by hand.",
  },
  moved: {
    id: 'reviewQueues.reviewHistory.event.moved',
    defaultMessage: 'Moved',
    description: "Event in a review item's history: an Admin moved the item to another queue.",
  },
  withdrawn: {
    id: 'reviewQueues.reviewHistory.event.withdrawn',
    defaultMessage: 'Withdrawn',
    description:
      "Event in a review item's history: the item left review without a result, for example because its document was processed again.",
  },
  superseded: {
    id: 'reviewQueues.reviewHistory.event.superseded',
    defaultMessage: 'Superseded',
    description: "Event in a review item's history: a newer review of the same document replaced this one.",
  },
  rerouted: {
    id: 'reviewQueues.reviewHistory.event.rerouted',
    defaultMessage: 'Routed to a queue again after review',
    description: 'Review history event: after a completed review, a routing rule sent the document to a review queue again.',
  },
  routed: {
    id: 'reviewQueues.reviewHistory.event.routed',
    defaultMessage: 'Routed to a queue',
    description: 'Review history event: a routing rule placed the document in a review queue.',
  },
  sent_back: {
    id: 'reviewQueues.reviewHistory.event.sentBack',
    defaultMessage: 'Sent back for reprocessing',
    description: 'Review history event: the reviewer sent the document back to be processed again from a step.',
  },
  lease_expired: {
    id: 'documentHistory.event.leaseExpired',
    defaultMessage: 'Claim expired',
    description:
      "Event in a document's history: the reviewer's claim on its review item ran out of time, so the item went back to its queue.",
  },
  routing_evaluation_failed: {
    id: 'reviewQueues.reviewHistory.event.routingEvaluationFailed',
    defaultMessage: 'Routing rules could not be evaluated',
    description: 'Review history event: the routing table failed to evaluate after a completed review, so processing continued.',
  },
  placement_limit_reached: {
    id: 'reviewQueues.reviewHistory.event.placementLimitReached',
    defaultMessage: 'Not routed again: placement limit reached',
    description:
      'Review history event: a rule would have sent the document to a queue again, but it had been placed as many times in a row as the profile allows, so processing continued.',
  },
  // The legacy review's records (the document's HITLReviewHistory).
  skip_all: {
    id: 'reviewQueues.reviewHistory.event.skippedAll',
    defaultMessage: 'Review skipped (Skip All Reviews)',
    description:
      "Event in a review item's history: its review was finished without checking, with Skip All Reviews. Skip All Reviews names an action of the app.",
  },
  section_reviewed: {
    id: 'reviewQueues.reviewHistory.event.sectionReviewed',
    defaultMessage: 'Section review completed',
    description: "Event in a document's review history: the review of one of its sections was completed.",
  },
  // The marker of entries removed from a review history too long for the document's record
  // (idp_common.stored_pages); shown only when some of them had no history entry of their own.
  review_history_elided: {
    id: 'documentHistory.event.reviewHistoryElided',
    defaultMessage: 'Older review records removed to fit the size limit',
    description:
      "Event in a document's history: the document's review records had grown too large to store, so its oldest ones that had no history entry of their own were removed and are no longer listed here. It sits where the removed records were.",
  },
  // Written by a reprocess (idp_common.run_plan.reprocess).
  superseded_by_reprocess: {
    id: 'reviewQueues.reviewHistory.event.supersededByReprocess',
    defaultMessage: 'Finished review superseded by reprocessing',
    description:
      "Event in a document's review history: someone reprocessed the document after its review had finished (completed, skipped or rejected), so the new run replaces that review's result. The By column names who asked for the reprocess.",
  },
  // The document's own events: its uploads, runs and edits.
  uploaded: {
    id: 'documentHistory.event.uploaded',
    defaultMessage: 'Uploaded',
    description: "Event in a document's history: the document was uploaded for the first time.",
  },
  reuploaded: {
    id: 'documentHistory.event.reuploaded',
    defaultMessage: 'Uploaded again',
    description: "Event in a document's history: a file with the same name was uploaded again, replacing the document's results.",
  },
  run_finished: {
    id: 'documentHistory.event.runFinished',
    defaultMessage: 'Processing run finished',
    description: "Event in a document's history: a processing run of the document ended (successfully or not).",
  },
  rerun_by_routing: {
    id: 'documentHistory.event.rerunByRouting',
    defaultMessage: 'Run again by a routing rule',
    description:
      "Event in a document's history: a routing rule ended the document's run and processed it again from a step, under another configuration profile.",
  },
  rerun_by_routing_not_run: {
    id: 'documentHistory.event.rerunByRoutingNotRun',
    defaultMessage: 'Run again by a routing rule: not started',
    description:
      "Event in a document's history: a routing rule asked to process the document again under another configuration profile, and that run was not started (the document was aborted, the profile could no longer be used, or the run failed first).",
  },
  overridden_by_routing: {
    id: 'documentHistory.event.overriddenByRouting',
    defaultMessage: 'Settings changed by a routing rule',
    description:
      "Event in a document's history: a routing rule changed settings of the steps still to run in this run, such as the extraction model, without running anything again.",
  },
  reprocessed: {
    id: 'documentHistory.event.reprocessed',
    defaultMessage: 'Reprocessed',
    description: "Event in a document's history: someone asked for the document to be processed again (Reprocess).",
  },
  changes_processed: {
    id: 'documentHistory.event.changesProcessed',
    defaultMessage: 'Changes processed',
    description:
      "Event in a document's history: someone submitted changes to the document (Process Changes), such as new sections or new classes, and it was processed again.",
  },
  page_text_edited: {
    id: 'documentHistory.event.pageTextEdited',
    defaultMessage: 'Page text edited',
    description: "Event in a document's history: someone edited the text of one or more pages, and the document was processed again.",
  },
  page_class_reset: {
    id: 'documentHistory.event.pageClassReset',
    defaultMessage: 'Page class reset',
    description: "Event in a document's history: someone reset the class of one or more pages, and the document was processed again.",
  },
  reextracted: {
    id: 'documentHistory.event.reextracted',
    defaultMessage: 'Sections extracted again',
    description: "Event in a document's history: someone asked for some of its sections to be extracted again (Re-extract Sections).",
  },
  page_grouping_edited: {
    id: 'documentHistory.event.pageGroupingEdited',
    defaultMessage: 'Page grouping edited',
    description: "Event in a document's history: someone changed which pages make up which section (Edit Page Grouping).",
  },
  field_edited: {
    id: 'documentHistory.event.fieldEdited',
    defaultMessage: 'Fields edited',
    description: "Event in a document's history: someone saved changes to the extracted field values of a section.",
  },
});

/** An event code the server records. */
export type HistoryEventCode = keyof typeof historyEventMessageByCode;

const messageOf = (event: string): TypedMessageDescriptor<NoMessageValues> | undefined =>
  Object.hasOwn(historyEventMessageByCode, event) ? historyEventMessageByCode[event as HistoryEventCode] : undefined;

/**
 * An event's label: in the UI's language with `intl`, else the English source text. An event
 * the UI does not know is shown readably, as stored ("something_new" reads "Something new").
 */
export const eventLabel = (event: string, intl?: IntlShape): string => {
  const message = messageOf(event);
  if (!message) return event.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
  return intl ? intl.formatMessage(message) : String(message.defaultMessage);
};
