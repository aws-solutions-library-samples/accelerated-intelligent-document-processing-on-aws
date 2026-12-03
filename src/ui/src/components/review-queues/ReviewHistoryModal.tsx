// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The review item's history for this cycle, opened from the edit screen's
// History button: who claimed, released, completed or rejected it, and why. A release or
// reject reason and its note are shown with the event, with the review result it
// recorded, so the next reviewer can see why the item came back. ReviewResultsTable
// lists a document's review results (the document History report's Review Results).
// The event labels are the document history's (document-history/history-event-labels).
// The routing events say which routing rule placed the document
// in which queue and the reason it gave; a completed review the step the next run starts
// at and the sections it extracts again; and a send-back the step the document is
// processed again from. Kept off the screen itself, which stays on the review.
import React from 'react';
import { Box, Button, Modal, Table, type TableProps } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';

import type { ReviewItemDetail } from '../../graphql/generated/operation-types';
import { useFormatters } from '../../i18n/format';
import { formatDateTime } from '../../utils/date-time';
import { reviewResultLabel } from '../common/review-status';
import TruncatedText from '../common/TruncatedText';
import { eventLabel } from '../document-history/history-event-labels';
import { stepMessage } from '../run-plan/StartStepPicker';
import { routedByFallbackText } from './RoutedBy';

// The event labels live with the document's history, which every History report reads.
export { eventLabel };

type HistoryEntry = ReviewItemDetail['history'][number];
type ReviewResultEntry = ReviewItemDetail['reviewResults'][number];

const messages = defineMessages<{
  columnWhen: NoMessageValues;
  columnEvent: NoMessageValues;
  columnBy: NoMessageValues;
  columnReason: NoMessageValues;
  empty: NoMessageValues;
  title: { readonly count: number };
  close: NoMessageValues;
  columnResult: NoMessageValues;
  columnQueue: NoMessageValues;
  columnReviewReason: NoMessageValues;
  columnReviewNote: NoMessageValues;
  reasonWithTarget: { readonly reason: string; readonly target: string };
  noEarlierReviews: NoMessageValues;
}>({
  columnWhen: {
    id: 'reviewQueues.reviewHistory.column.when',
    defaultMessage: 'When',
    description: "Column header of a review item's history table (History › Review Activity on the edit page): when the event happened.",
  },
  columnEvent: {
    id: 'reviewQueues.reviewHistory.column.event',
    defaultMessage: 'Event',
    description: "Column header of a review item's history table: what happened, such as Claimed or Skipped.",
  },
  columnBy: {
    id: 'reviewQueues.reviewHistory.column.by',
    defaultMessage: 'By',
    description: "Column header of a review item's history table: who did it (an e-mail address).",
  },
  columnReason: {
    id: 'reviewQueues.reviewHistory.column.reason',
    defaultMessage: 'Reason',
    description: "Column header of a review item's history table: the reason and note given with the event, as written.",
  },
  empty: {
    id: 'reviewQueues.reviewHistory.empty',
    defaultMessage: 'Nothing has happened to this item yet.',
    description: "Shown in a review item's history table when it has no events.",
  },
  title: {
    id: 'reviewQueues.reviewHistory.title',
    defaultMessage: 'Review history ({count})',
    description: "Header of the dialog listing a review item's history. {count} is the number of events.",
  },
  close: {
    id: 'reviewQueues.reviewHistory.close',
    defaultMessage: 'Close',
    description: "Button that closes the review item's history dialog.",
  },
  columnResult: {
    id: 'reviewQueues.reviewHistory.column.result',
    defaultMessage: 'Review result',
    description: 'Column header of the table of earlier reviews: how each review ended, such as Accepted or Rerouted.',
  },
  columnQueue: {
    id: 'reviewQueues.reviewHistory.column.queue',
    defaultMessage: 'Queue',
    description:
      'Column header of the table of earlier reviews: the review queue the review ended in (for a move, the queue the item left).',
  },
  columnReviewReason: {
    id: 'reviewQueues.reviewHistory.column.reviewReason',
    defaultMessage: 'Review reason',
    description: "Column header of the table of earlier reviews: the reason the reviewer chose from the queue's list.",
  },
  columnReviewNote: {
    id: 'reviewQueues.reviewHistory.column.reviewNote',
    defaultMessage: 'Review note',
    description: 'Column header of the table of earlier reviews: the free-text review note the reviewer wrote, as written.',
  },
  reasonWithTarget: {
    id: 'reviewQueues.reviewHistory.reasonWithTarget',
    defaultMessage: '{reason} → {target}',
    description:
      'A reroute reason in the table of earlier reviews, with where it sent the document. {reason} is the reason as the queue words it, {target} a review queue or a named team.',
  },
  noEarlierReviews: {
    id: 'reviewQueues.reviewHistory.noEarlierReviews',
    defaultMessage: 'No earlier reviews',
    description: 'Shown in the table of earlier reviews when the document has had no review before this one.',
  },
});

const detailMessages = defineMessages<{
  queue: { readonly queue: string };
  rule: { readonly rule: string };
  defaultOutcome: NoMessageValues;
  routingReason: { readonly reason: string };
  restartStep: { readonly step: string };
  restartSections: { readonly sections: string };
  startStep: { readonly step: string };
  limit: { readonly limit: number };
  result: { readonly result: string };
}>({
  queue: {
    id: 'reviewQueues.reviewHistory.detail.queue',
    defaultMessage: 'Queue: {queue}',
    description: 'Review history detail of a routing event: the id of the review queue the document was placed in.',
  },
  rule: {
    id: 'reviewQueues.reviewHistory.detail.rule',
    defaultMessage: 'Routing rule: {rule}',
    description: 'Review history detail of a routing event: the routing rule that decided, by its label or its id.',
  },
  defaultOutcome: {
    id: 'reviewQueues.reviewHistory.detail.defaultOutcome',
    defaultMessage: 'Default outcome',
    description: 'Review history detail of a routing event: no routing rule matched, and the default outcome of the routing table decided.',
  },
  routingReason: {
    id: 'reviewQueues.reviewHistory.detail.routingReason',
    defaultMessage: 'Routing reason: {reason}',
    description:
      'Review history detail of a routing event: the reason the routing rule gave for placing the document in the queue, with the values the document had. {reason} is that text.',
  },
  restartStep: {
    id: 'reviewQueues.reviewHistory.detail.restartStep',
    defaultMessage: 'Run starts at: {step}',
    description:
      'Review history detail of a completed review: the processing step the run that follows the review starts at. {step} is the name of the step.',
  },
  restartSections: {
    id: 'reviewQueues.reviewHistory.detail.restartSections',
    defaultMessage: 'Sections extracted again: {sections}',
    description:
      'Review history detail of a completed review whose next run extracts some sections again, because the reviewer regrouped their pages. {sections} is the list of their ids.',
  },
  startStep: {
    id: 'reviewQueues.reviewHistory.detail.startStep',
    defaultMessage: 'Start step: {step}',
    description: 'Review history detail of a send-back: the processing step the document is processed again from.',
  },
  limit: {
    id: 'reviewQueues.reviewHistory.detail.limit',
    defaultMessage: 'Limit: {limit, number} in a row',
    description: 'Review history detail: how many times in a row a document may be placed in a review queue.',
  },
  result: {
    id: 'reviewQueues.reviewHistory.detail.result',
    defaultMessage: 'Review result: {result}',
    description: 'Review history detail of an event that ended a review: the review result it recorded, such as Accepted or Released.',
  },
});

/** The label of an event, in the UI's language (`eventLabel` with `intl`). */
export const eventText = (intl: IntlShape, event: string): string => eventLabel(event, intl);

/** The events whose `reason` detail is the event's own name, not something a person chose. */
const EVENTS_WITH_NO_CHOSEN_REASON = new Set(['sent_back']);

interface EntryDetails {
  reason?: string;
  note?: string;
  /** A routing event: the queue the document was placed in. */
  queue?: string;
  /** A routing event: the rule that decided; empty for the table's default outcome. */
  ruleId?: string;
  ruleLabel?: string;
  /** A routing event: why the document is in the Default queue and not the rule's. */
  fallbackReason?: string;
  /** A routing event: the reason the routing rule gave, with the document's values. */
  routingReason?: string;
  /** A completed review: the step the run that follows starts at, and the sections it extracts again. */
  restartStep?: string;
  restartSections?: string[];
  /** A send-back: the step processing starts at again. */
  startStep?: string;
  /** A placement limit: how many placements in a row the profile allows. */
  limit?: number;
  /** An event that ended a review: the review result it recorded. */
  result?: string;
}

const text = (value: unknown): string | undefined => (typeof value === 'string' ? value : undefined);

/** The texts of a list; undefined when it is not a list, or holds none. */
const texts = (value: unknown): string[] | undefined => {
  const items = Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item !== '') : [];
  return items.length > 0 ? items : undefined;
};

export const entryDetails = (entry: HistoryEntry): EntryDetails => {
  if (!entry.details) return {};
  try {
    const parsed = JSON.parse(entry.details) as Record<string, unknown>;
    return {
      // A send-back stores its own name as the reason; nobody chose it.
      reason: EVENTS_WITH_NO_CHOSEN_REASON.has(entry.event) ? undefined : text(parsed.reason),
      note: text(parsed.note) || undefined,
      queue: text(parsed.queue),
      ruleId: text(parsed.rule_id),
      ruleLabel: text(parsed.rule_label) || undefined,
      fallbackReason: text(parsed.fallback_reason) || undefined,
      // Its own key: `reason` is what a person chose.
      routingReason: text(parsed.routing_reason)?.trim() || undefined,
      restartStep: text(parsed.restart_step) || undefined,
      restartSections: texts(parsed.restart_sections),
      startStep: text(parsed.start_step),
      limit: typeof parsed.limit === 'number' ? parsed.limit : undefined,
      result: text(parsed.result) || undefined,
    };
  } catch {
    return {};
  }
};

/** The name of a processing step; a step this UI has no name for is shown as the server sent it. */
const stepName = (intl: IntlShape, stepId: string): string => {
  const step = stepMessage(stepId);
  return step ? intl.formatMessage(step) : stepId;
};

/** What an entry's details say, one line each: the routing lines first, then the steps of the next run, then the chosen reason. */
export const entryDetailLines = (intl: IntlShape, entry: HistoryEntry): string[] => {
  const details = entryDetails(entry);
  const lines: string[] = [];
  if (details.queue) lines.push(intl.formatMessage(detailMessages.queue, { queue: details.queue }));
  if (details.ruleId !== undefined) {
    lines.push(
      details.ruleId
        ? intl.formatMessage(detailMessages.rule, { rule: details.ruleLabel || details.ruleId })
        : intl.formatMessage(detailMessages.defaultOutcome),
    );
  }
  const fallback = routedByFallbackText(intl, { fallbackReason: details.fallbackReason ?? '' });
  if (fallback) lines.push(fallback);
  if (details.routingReason) lines.push(intl.formatMessage(detailMessages.routingReason, { reason: details.routingReason }));
  if (details.restartStep) lines.push(intl.formatMessage(detailMessages.restartStep, { step: stepName(intl, details.restartStep) }));
  if (details.restartSections) {
    lines.push(
      intl.formatMessage(detailMessages.restartSections, {
        sections: intl.formatList(details.restartSections, { type: 'conjunction' }),
      }),
    );
  }
  if (details.startStep) lines.push(intl.formatMessage(detailMessages.startStep, { step: stepName(intl, details.startStep) }));
  if (details.limit !== undefined) lines.push(intl.formatMessage(detailMessages.limit, { limit: details.limit }));
  if (details.result) lines.push(intl.formatMessage(detailMessages.result, { result: reviewResultLabel(details.result, intl) }));
  if (details.reason) lines.push(details.reason);
  return lines;
};

/** The review activity of one cycle, newest first. Shared with the unified editor's History. */
export const ReviewHistoryTable = ({ history }: { history: ReviewItemDetail['history'] }): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  return (
    <Table
      variant="embedded"
      // A routing reason is a sentence or two: it is shown whole, on as many lines as it takes.
      wrapLines
      items={[...history].reverse()}
      trackBy={(entry) => `${entry.at}-${entry.event}`}
      columnDefinitions={[
        { id: 'at', header: intl.formatMessage(messages.columnWhen), cell: (entry) => formatDateTime(entry.at, locale) },
        { id: 'event', header: intl.formatMessage(messages.columnEvent), cell: (entry) => eventText(intl, entry.event) },
        { id: 'actor', header: intl.formatMessage(messages.columnBy), cell: (entry) => entry.actor || '-' },
        {
          id: 'reason',
          header: intl.formatMessage(messages.columnReason),
          cell: (entry) => {
            const lines = entryDetailLines(intl, entry);
            const { note } = entryDetails(entry);
            if (lines.length === 0 && !note) return '-';
            return (
              <Box>
                {lines.map((line) => (
                  <div key={line}>{line}</div>
                ))}
                {note && (
                  <Box variant="small" color="text-body-secondary">
                    {note}
                  </Box>
                )}
              </Box>
            );
          },
        },
      ]}
      empty={
        <Box color="text-body-secondary">
          <FormattedMessage {...messages.empty} />
        </Box>
      }
    />
  );
};

/** A review result's reason as it reads: the queue's label, with a reroute's target. */
const reviewReasonText = (intl: IntlShape, entry: ReviewResultEntry): string => {
  const reason = entry.reviewReasonLabel || entry.reviewReason;
  if (!reason) return '-';
  return entry.reviewTarget ? intl.formatMessage(messages.reasonWithTarget, { reason, target: entry.reviewTarget }) : reason;
};

/** The Table states and paging a caller that loads the results itself passes through. */
export type ReviewResultsTableState = Pick<TableProps<ReviewResultEntry>, 'loading' | 'loadingText' | 'empty' | 'pagination' | 'footer'>;

/**
 * A document's review results, in the order given: how each ended, who ended it, in which
 * queue, the reason chosen and the review note. The same Table pattern as
 * ReviewHistoryTable. `tableState` replaces the default empty state and adds loading and paging.
 */
export const ReviewResultsTable = ({
  results,
  tableState,
}: {
  results: readonly ReviewResultEntry[];
  tableState?: ReviewResultsTableState;
}): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  return (
    <Table
      variant="embedded"
      wrapLines
      items={[...results]}
      trackBy={(entry) => `${entry.reviewedAt}-${entry.reviewResult}`}
      columnDefinitions={[
        { id: 'at', header: intl.formatMessage(messages.columnWhen), cell: (entry) => formatDateTime(entry.reviewedAt, locale) },
        { id: 'result', header: intl.formatMessage(messages.columnResult), cell: (entry) => reviewResultLabel(entry.reviewResult, intl) },
        { id: 'by', header: intl.formatMessage(messages.columnBy), cell: (entry) => entry.reviewedBy || '-' },
        {
          id: 'queue',
          header: intl.formatMessage(messages.columnQueue),
          cell: (entry) => entry.reviewQueueName || entry.reviewQueue || '-',
        },
        { id: 'reason', header: intl.formatMessage(messages.columnReviewReason), cell: (entry) => reviewReasonText(intl, entry) },
        {
          id: 'note',
          header: intl.formatMessage(messages.columnReviewNote),
          cell: (entry) => (entry.reviewNote ? <TruncatedText>{entry.reviewNote}</TruncatedText> : '-'),
        },
      ]}
      empty={
        <Box color="text-body-secondary">
          <FormattedMessage {...messages.noEarlierReviews} />
        </Box>
      }
      {...tableState}
    />
  );
};

interface ReviewHistoryModalProps {
  history: ReviewItemDetail['history'];
  onDismiss: () => void;
}

const ReviewHistoryModal = ({ history, onDismiss }: ReviewHistoryModalProps): React.JSX.Element => {
  const intl = useIntl();
  return (
    <Modal
      visible
      size="large"
      onDismiss={onDismiss}
      header={intl.formatMessage(messages.title, { count: history.length })}
      footer={
        <Box float="right">
          <Button variant="primary" onClick={onDismiss}>
            <FormattedMessage {...messages.close} />
          </Button>
        </Box>
      }
    >
      <ReviewHistoryTable history={history} />
    </Modal>
  );
};

export default ReviewHistoryModal;
