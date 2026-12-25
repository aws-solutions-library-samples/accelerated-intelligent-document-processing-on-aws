// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { Link, StatusIndicator } from '@cloudscape-design/components';
import { defineMessages, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import { normalizeHitlStatus } from './review-status';

interface HitlItem {
  hitlTriggered?: boolean;
  hitlStatus?: string;
  hitlCompleted?: boolean;
}

const messages = defineMessages<{
  inReview: NoMessageValues;
  inReviewLinkAriaLabel: NoMessageValues;
  completed: NoMessageValues;
  rejected: NoMessageValues;
  notApplicable: NoMessageValues;
  failed: NoMessageValues;
  skipped: NoMessageValues;
  inProgress: NoMessageValues;
  pending: NoMessageValues;
}>({
  inReview: {
    id: 'documents.reviewStatus.inReview',
    defaultMessage: 'In Review',
    description: 'Review Status of a document that is waiting in a review queue for a human reviewer.',
  },
  inReviewLinkAriaLabel: {
    id: 'documents.reviewStatus.inReviewLinkAriaLabel',
    defaultMessage: 'In Review: open the review queue item',
    description: 'Accessible name of the In Review status when it links to the document in its review queue.',
  },
  completed: {
    id: 'documents.reviewStatus.completed',
    defaultMessage: 'Review Completed',
    description: 'Review Status of a document whose human review is finished.',
  },
  rejected: {
    id: 'documents.reviewStatus.rejected',
    defaultMessage: 'Review Rejected',
    description: 'Review Status of a document a human reviewer rejected.',
  },
  notApplicable: {
    id: 'documents.reviewStatus.notApplicable',
    defaultMessage: 'N/A',
    description: 'Review Status of a document that never needed a human review.',
  },
  failed: {
    id: 'documents.reviewStatus.failed',
    defaultMessage: 'Review Failed',
    description: 'Review Status of a document whose human review step failed.',
  },
  skipped: {
    id: 'documents.reviewStatus.skipped',
    defaultMessage: 'Review Skipped',
    description: 'Review Status of a document whose human review was skipped.',
  },
  inProgress: {
    id: 'documents.reviewStatus.inProgress',
    defaultMessage: 'Review In Progress',
    description: 'Review Status of a document a human reviewer is working on (legacy review flow).',
  },
  pending: {
    id: 'documents.reviewStatus.pending',
    defaultMessage: 'Review Pending',
    description: 'Review Status of a document that needs a human review nobody has started.',
  },
});

/** The label in the UI's language; without `intl`, the English source text. */
const labelOf = (message: TypedMessageDescriptor<NoMessageValues>, intl?: IntlShape): string =>
  intl ? intl.formatMessage(message) : String(message.defaultMessage);

type HitlStatusType = 'in-progress' | 'success' | 'stopped' | 'error' | 'pending';

/** What the Review Status column shows for a document: its indicator type and its label. */
export const hitlStatusView = (item: HitlItem, intl?: IntlShape): { type: HitlStatusType; label: string; inReviewQueue: boolean } => {
  const view = normalizeHitlStatus(item.hitlStatus);
  const shown = (type: HitlStatusType, message: TypedMessageDescriptor<NoMessageValues>, inReviewQueue = false) => ({
    type,
    label: labelOf(message, intl),
    inReviewQueue,
  });

  // Queue-managed documents carry their status whether or not the legacy flag is set.
  if (view.queueManaged) {
    if (view.kind === 'in_review') return shown('in-progress', messages.inReview, true);
    if (view.kind === 'complete') return shown('success', messages.completed);
    return shown('stopped', messages.rejected);
  }

  if (!item.hitlTriggered) return shown('stopped', messages.notApplicable);

  const status = item.hitlStatus?.toLowerCase().replace(/\s+/g, '') || '';

  if (status === 'failed' || status === 'reviewfailed') return shown('error', messages.failed);
  if (view.kind === 'skipped') return shown('stopped', messages.skipped);
  if (item.hitlCompleted || view.kind === 'complete') return shown('success', messages.completed);
  if (view.kind === 'in_progress') return shown('in-progress', messages.inProgress);

  // HITL triggered but not completed - pending review
  return shown('pending', messages.pending);
};

/** The Review Status label in the UI's language, as the column shows it. */
export const hitlStatusLabel = (item: HitlItem, intl?: IntlShape): string => hitlStatusView(item, intl).label;

/**
 * `reviewHref`, when given, links an In Review status to the document's queue item, so
 * a queued document is opened for review the same way from every place it is listed.
 */
export const renderHitlStatus = (item: HitlItem, reviewHref?: string, intl?: IntlShape): React.JSX.Element => {
  const { type, label, inReviewQueue } = hitlStatusView(item, intl);
  const status = <StatusIndicator type={type}>{label}</StatusIndicator>;
  if (inReviewQueue && reviewHref) {
    return (
      <Link href={reviewHref} ariaLabel={labelOf(messages.inReviewLinkAriaLabel, intl)}>
        {status}
      </Link>
    );
  }
  return status;
};

export default renderHitlStatus;
