// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Review information: why the document is in review. First the routing rule that sent it
// to its queue, with the reason the routing rule gives (and why it is in the Default queue
// instead, when that applies); then any send-to-review note. The failed policy rules and the
// alert chips are behind one "Show details (n)" section, where n counts both: the only count
// on the panel. An item no routing rule placed and nobody sent to review has nothing to show
// first, so that section opens expanded. The document's earlier reviews are in the History
// report, not here. The one panel above the editor, kept to what the reviewer needs first.
//
// The reason the document is in review (the routing notice, or the note of whoever sent
// it to review) is a warning alert: the yellow notice this UI uses wherever something
// needs the reader's attention before they act (the Test Studio editor's notices, the
// dialogs' cautions).
//
// The panel stays short. A long routing reason and a long list of failed policy rules
// are shortened, with the rest one click away (RoutedBy.tsx).
//
// Reasons arrive worst first (largest gap below the threshold), so the first few are
// the ones to look at. Only TOP_REASONS are shown until the reviewer asks for the
// rest; the server stores at most its own cap, so the total beyond that is a count.
// Each reason is a yellow (severity-medium) badge inside an inline-link button, so it
// stays a highlighted chip yet moves focus to its field (`onReasonClick`) by mouse or
// keyboard. Its details are on the popover, and Next alert steps through the stored
// reasons in order.
import React, { useState } from 'react';
import { Alert, Badge, Box, Button, Container, ExpandableSection, Header, Popover, SpaceBetween } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import type { ReviewItemDetail } from '../../graphql/generated/operation-types';
import { sharedLabelMessages } from '../common/labels';
import { EXTRACTION_FAILED_KIND, MISSING_REQUIRED_KIND, reasonText } from './review-api';
import { PolicyFailureList, RoutedByReason, policyFailureTotal, routedByFallbackText, routedByText } from './RoutedBy';
import { useFormatters } from '../../i18n/format';

const messages = defineMessages<{
  title: NoMessageValues;
  showDetails: { readonly count: number };
  sentToReview: { readonly reason: string };
  sentBy: { readonly requestedBy: string };
  sentByWithNote: { readonly requestedBy: string; readonly note: string };
  extractionFailed: NoMessageValues;
  section: { readonly sectionId: string };
  field: { readonly field: string };
  missingValue: NoMessageValues;
  confidence: { readonly score: string; readonly threshold: string };
  moreAlerts: { readonly count: number };
  showMoreAlerts: { readonly count: number };
  onlyLowest: { readonly count: number };
  showFewer: NoMessageValues;
}>({
  title: {
    id: 'reviewQueues.taskContext.title',
    defaultMessage: 'Review information',
    description:
      'Heading of the panel above the editor of a review item that says why the document is in review: the routing rule and its reason first, then the failed policy rules and the alerts behind Show details.',
  },
  showDetails: {
    id: 'reviewQueues.taskContext.showDetails',
    defaultMessage: 'Show details ({count, number})',
    description:
      'Header of the expandable section of the Review information panel that holds the failed policy rules and the alert chips. {count} is how many failed policy rules and alerts the item has in all; it is the only count on the panel.',
  },
  extractionFailed: {
    id: 'reviewQueues.taskContext.extractionFailed',
    defaultMessage: 'Extraction failed for this section, so it has no extracted data to check.',
    description:
      'Popover text on an "Extraction failed" review reason: the section was held for review because its extraction did not succeed (for example, a content filter withheld the model reply), not because of a field confidence.',
  },
  sentToReview: {
    id: 'reviewQueues.taskContext.sentToReview',
    defaultMessage: 'Sent to review: {reason}',
    description:
      'Header of the alert on a review task whose document was sent to review by hand. {reason} is the reason chosen when sending it.',
  },
  sentBy: {
    id: 'reviewQueues.taskContext.sentBy',
    defaultMessage: 'By {requestedBy}',
    description: 'Body of the Sent to review alert. {requestedBy} is the user (e-mail) who sent the document to review.',
  },
  sentByWithNote: {
    id: 'reviewQueues.taskContext.sentByWithNote',
    defaultMessage: 'By {requestedBy} — {note}',
    description:
      'Body of the Sent to review alert when the sender left a note. {requestedBy} is the user (e-mail) who sent it; {note} is their free-text note.',
  },
  section: {
    id: 'reviewQueues.taskContext.section',
    defaultMessage: 'Section {sectionId}',
    description:
      "Popover line on a review reason chip: the document section it belongs to. {sectionId} is the section's id, usually a number.",
  },
  field: {
    id: 'reviewQueues.taskContext.field',
    defaultMessage: 'Field: {field}',
    description: "Popover line on a review reason chip: the field it is about. {field} is the field's name or path in the extracted data.",
  },
  missingValue: {
    id: 'reviewQueues.taskContext.missingValue',
    defaultMessage: 'No extracted value; the class schema requires this field.',
    description: 'Popover text on a Missing required review reason: extraction left a field empty that the document class schema requires.',
  },
  confidence: {
    id: 'reviewQueues.taskContext.confidence',
    defaultMessage: 'Confidence {score}, threshold {threshold}',
    description:
      "Popover text on a low-confidence review reason. {score} is the extracted value's confidence and {threshold} the threshold it fell below, both already formatted with two decimals.",
  },
  moreAlerts: {
    id: 'reviewQueues.taskContext.moreAlerts',
    defaultMessage: '{count, plural, one {# more alert} other {# more alerts}}',
    description: 'Grey badge after the review reason chips: how many more reasons the item has that are not listed. {count} is at least 1.',
  },
  showMoreAlerts: {
    id: 'reviewQueues.taskContext.showMoreAlerts',
    defaultMessage: 'Show {count, plural, one {# more alert} other {# more alerts}}',
    description:
      'Button after the first review reason chips that shows the rest of them. {count} is how many more alerts the item has, at least 1.',
  },
  onlyLowest: {
    id: 'reviewQueues.taskContext.onlyLowest',
    defaultMessage: 'Only the {count} lowest-confidence alerts are listed.',
    description:
      'Popover on the grey badge counting the review reasons that are not listed: only the worst ones are kept. {count} is how many are listed.',
  },
  showFewer: {
    id: 'reviewQueues.taskContext.showFewer',
    defaultMessage: 'Show fewer alerts',
    description: 'Button that collapses the review reason chips back to the first few.',
  },
});

export const TOP_REASONS = 5;

/** The panel's title, which a case item's Review information panel shares (case-item-edit-model.tsx). */
export const reviewInformationTitle = messages.title;

export type ReviewReason = ReviewItemDetail['item']['reasons'][number];

interface ReviewTaskContextProps {
  detail: ReviewItemDetail;
  /** Move to the reason's field: its chip was chosen, or Next alert reached it. */
  onReasonClick?: (reason: ReviewReason) => void;
}

const ReviewTaskContext = ({ detail, onReasonClick }: ReviewTaskContextProps): React.JSX.Element => {
  const intl = useIntl();
  const { formatFixed } = useFormatters();
  const { item } = detail;
  const [showAll, setShowAll] = useState(false);
  // The reason Next alert moves to next.
  const [nextIndex, setNextIndex] = useState(0);
  const shown = showAll ? item.reasons : item.reasons.slice(0, TOP_REASONS);
  const collapsed = item.reasons.length - shown.length;
  const unlisted = Math.max(item.reasonCount - item.reasons.length, 0);
  const { routedBy } = item;
  const failedPolicyRules = policyFailureTotal(routedBy);
  // The one count on the panel: the failed policy rules and the alerts behind Show details.
  const detailCount = failedPolicyRules + item.reasonCount;
  // Nothing says first why the item is in review, so its details open at once.
  const openDetails = !routedBy && !item.sentToReview;

  const handleNextAlert = () => {
    if (!onReasonClick || item.reasons.length === 0) return;
    const at = nextIndex % item.reasons.length;
    onReasonClick(item.reasons[at]);
    setNextIndex(at + 1);
  };

  return (
    <Container
      header={
        <Header
          variant="h2"
          actions={
            onReasonClick && item.reasons.length > 0 ? (
              <Button onClick={handleNextAlert}>
                <FormattedMessage {...sharedLabelMessages.nextAlert} />
              </Button>
            ) : undefined
          }
        >
          <FormattedMessage {...messages.title} />
        </Header>
      }
    >
      <SpaceBetween size="m">
        {routedBy && (
          <Alert type="warning" header={routedByText(intl, routedBy)}>
            <SpaceBetween size="xs">
              <RoutedByReason routedBy={routedBy} />
              {routedByFallbackText(intl, routedBy)}
            </SpaceBetween>
          </Alert>
        )}
        {item.sentToReview && (
          <Alert type="warning" header={intl.formatMessage(messages.sentToReview, { reason: item.sentToReview.reason })}>
            {item.sentToReview.note ? (
              <FormattedMessage
                {...messages.sentByWithNote}
                values={{ requestedBy: item.sentToReview.requestedBy, note: item.sentToReview.note }}
              />
            ) : (
              <FormattedMessage {...messages.sentBy} values={{ requestedBy: item.sentToReview.requestedBy }} />
            )}
          </Alert>
        )}
        {detailCount > 0 && (
          <ExpandableSection headerText={intl.formatMessage(messages.showDetails, { count: detailCount })} defaultExpanded={openDetails}>
            <SpaceBetween size="m">
              {routedBy && <PolicyFailureList failures={routedBy.policyFailures ?? []} count={failedPolicyRules} />}
              {item.reasonCount > 0 && (
                <SpaceBetween direction="horizontal" size="xs">
                  {shown.map((reason) => (
                    <Popover
                      key={`${reason.sectionId}-${reason.kind}-${reason.field ?? ''}-${reason.score}`}
                      triggerType="custom"
                      dismissButton={false}
                      size="small"
                      content={
                        <SpaceBetween size="xxs">
                          <Box>
                            <FormattedMessage {...messages.section} values={{ sectionId: reason.sectionId }} />
                          </Box>
                          {reason.field && (
                            <Box>
                              <FormattedMessage {...messages.field} values={{ field: reason.field }} />
                            </Box>
                          )}
                          {reason.kind === EXTRACTION_FAILED_KIND ? (
                            <>
                              <Box>
                                <FormattedMessage {...messages.extractionFailed} />
                              </Box>
                              {reason.label && <Box>{reason.label}</Box>}
                            </>
                          ) : reason.kind === MISSING_REQUIRED_KIND ? (
                            <Box>
                              <FormattedMessage {...messages.missingValue} />
                            </Box>
                          ) : (
                            <Box>
                              <FormattedMessage
                                {...messages.confidence}
                                values={{ score: formatFixed(reason.score, 2), threshold: formatFixed(reason.threshold, 2) }}
                              />
                            </Box>
                          )}
                        </SpaceBetween>
                      }
                    >
                      <Button variant="inline-link" ariaLabel={reasonText(reason, intl)} onClick={() => onReasonClick?.(reason)}>
                        <Badge color="severity-medium">{reasonText(reason, intl)}</Badge>
                      </Button>
                    </Popover>
                  ))}
                  {collapsed > 0 && (
                    <Button variant="inline-link" onClick={() => setShowAll(true)}>
                      <FormattedMessage {...messages.showMoreAlerts} values={{ count: collapsed + unlisted }} />
                    </Button>
                  )}
                  {collapsed === 0 && unlisted > 0 && (
                    <Popover
                      triggerType="custom"
                      dismissButton={false}
                      size="small"
                      content={intl.formatMessage(messages.onlyLowest, { count: item.reasons.length })}
                    >
                      {/* A button, so the popover opens from the keyboard too. */}
                      <Button variant="inline-link">
                        <Badge color="grey">
                          <FormattedMessage {...messages.moreAlerts} values={{ count: unlisted }} />
                        </Badge>
                      </Button>
                    </Popover>
                  )}
                  {showAll && item.reasons.length > TOP_REASONS && (
                    <Button variant="inline-link" onClick={() => setShowAll(false)}>
                      <FormattedMessage {...messages.showFewer} />
                    </Button>
                  )}
                </SpaceBetween>
              )}
            </SpaceBetween>
          </ExpandableSection>
        )}
      </SpaceBetween>
    </Container>
  );
};

export default ReviewTaskContext;
