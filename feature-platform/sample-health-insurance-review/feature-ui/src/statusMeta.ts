// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import type { StatusIndicatorProps } from '@cloudscape-design/components';
import type { ClaimStatus } from './types';
import { defineMessages, type MessageDescriptor, type NoMessageValues } from './i18n.generated';

const messages = defineMessages<{
  statusCleanClaim: NoMessageValues;
  statusReviewRequired: NoMessageValues;
  statusInsufficientDocumentation: NoMessageValues;
  recommendationPass: NoMessageValues;
  recommendationFail: NoMessageValues;
  recommendationNotFound: NoMessageValues;
}>({
  statusCleanClaim: {
    id: 'extensions.sampleHealthInsuranceReview.status.cleanClaim',
    defaultMessage: 'Clean claim',
    description: 'Status of a processed health insurance claim, shown in the Status column, in the status filter list and on the claim page: every validation rule passed.',
  },
  statusReviewRequired: {
    id: 'extensions.sampleHealthInsuranceReview.status.reviewRequired',
    defaultMessage: 'Review required',
    description: 'Status of a processed health insurance claim, shown in the Status column, in the status filter list and on the claim page: at least one validation rule failed, so a person must review the claim.',
  },
  statusInsufficientDocumentation: {
    id: 'extensions.sampleHealthInsuranceReview.status.insufficientDocumentation',
    defaultMessage: 'Insufficient documentation',
    description: 'Status of a processed health insurance claim, shown in the Status column, in the status filter list and on the claim page: no rule failed, but information for at least one rule was not found in the documents.',
  },
  recommendationPass: {
    id: 'extensions.sampleHealthInsuranceReview.recommendation.pass',
    defaultMessage: 'Pass',
    description: 'Result of one validation rule on a claim, in the Recommendation column of the rules table on the claim page: the requirement is met. Shown in place of the English word Pass that the rule validation sends.',
  },
  recommendationFail: {
    id: 'extensions.sampleHealthInsuranceReview.recommendation.fail',
    defaultMessage: 'Fail',
    description: 'Result of one validation rule on a claim, in the Recommendation column of the rules table on the claim page: the requirement is not met. Shown in place of the English word Fail that the rule validation sends.',
  },
  recommendationNotFound: {
    id: 'extensions.sampleHealthInsuranceReview.recommendation.notFound',
    defaultMessage: 'Information Not Found',
    description: 'Result of one validation rule on a claim, in the Recommendation column of the rules table on the claim page: the documents do not hold the information the rule needs. Shown in place of the English text Information Not Found that the rule validation sends.',
  },
});

/**
 * Display metadata for each deterministic claim status the hook produces.
 * The status taxonomy is defined in hook/handler.py:
 *   all rules Pass            -> CLEAN_CLAIM
 *   any rule Fail             -> REVIEW_REQUIRED
 *   otherwise (not found etc) -> INSUFFICIENT_DOCUMENTATION
 */
export const STATUS_META: Record<
  ClaimStatus,
  { label: MessageDescriptor<NoMessageValues>; indicator: StatusIndicatorProps.Type }
> = {
  CLEAN_CLAIM: { label: messages.statusCleanClaim, indicator: 'success' },
  REVIEW_REQUIRED: { label: messages.statusReviewRequired, indicator: 'error' },
  INSUFFICIENT_DOCUMENTATION: {
    label: messages.statusInsufficientDocumentation,
    indicator: 'warning',
  },
};

/**
 * The wording of the recommendation values the rule validation sends (Pass, Fail,
 * Information Not Found); any other value is shown as sent (undefined here).
 */
export function recommendationMessage(
  recommendation: string,
): MessageDescriptor<NoMessageValues> | undefined {
  switch (recommendation) {
    case 'Pass':
      return messages.recommendationPass;
    case 'Fail':
      return messages.recommendationFail;
    case 'Information Not Found':
      return messages.recommendationNotFound;
    default:
      return undefined;
  }
}

/** Map a per-rule recommendation to a Cloudscape StatusIndicator type. */
export function recommendationIndicator(
  recommendation: string,
): StatusIndicatorProps.Type {
  switch (recommendation) {
    case 'Pass':
      return 'success';
    case 'Fail':
      return 'error';
    case 'Information Not Found':
      return 'warning';
    default:
      return 'info';
  }
}
