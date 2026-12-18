// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { Alert } from '@cloudscape-design/components';
import React from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';

// When a run's metrics are too large for its tracking record even compressed, the
// results resolver drops its per-field and per-document metrics and returns their
// names in ``omittedDetail``; the panels built from them then read as empty. Without
// this notice that is indistinguishable from a run that produced no such metrics
// (#2687). The names are the resolver's ``_CACHE_DETAIL_KEYS``; a name not listed
// here is left out of the notice rather than shown raw.
const messages = defineMessages<{
  header: NoMessageValues;
  body: { readonly parts: string; readonly count: number };
  weightedOverallScores: NoMessageValues;
  confidenceMetrics: NoMessageValues;
  fieldMetrics: NoMessageValues;
  splitClassificationMetrics: NoMessageValues;
  gradedPacketMetrics: NoMessageValues;
  classificationErrors: NoMessageValues;
  costBreakdown: NoMessageValues;
}>({
  header: {
    id: 'testStudio.results.omittedDetail.header',
    defaultMessage: 'Some detailed metrics for this run were too large to store',
    description:
      'Header of a notice on a test run results page, shown when parts of the run’s metrics were not stored because of their size.',
  },
  body: {
    id: 'testStudio.results.omittedDetail.body',
    defaultMessage:
      '{count, plural, one {The {parts} panel is empty because its metrics could not be stored in the run’s record, even compressed.} other {The {parts} panels are empty because their metrics could not be stored in the run’s record, even compressed.}} The run’s cost, accuracy, weighted score and confidence figures are complete.',
    description:
      'Body of the notice on a test run results page. {parts} is a list of the names of the results panels whose metrics were not stored, joined with "and"; {count} is how many there are.',
  },
  weightedOverallScores: {
    id: 'testStudio.results.omittedDetail.weightedOverallScores',
    defaultMessage: 'per-document weighted scores',
    description: 'Name of a results panel in the notice about metrics that were not stored: the weighted score of each document.',
  },
  confidenceMetrics: {
    id: 'testStudio.results.omittedDetail.confidenceMetrics',
    defaultMessage: 'confidence calibration',
    description:
      'Name of a results panel in the notice about metrics that were not stored: how well confidence scores predicted correctness.',
  },
  fieldMetrics: {
    id: 'testStudio.results.omittedDetail.fieldMetrics',
    defaultMessage: 'field metrics',
    description: 'Name of a results panel in the notice about metrics that were not stored: accuracy per extracted field.',
  },
  splitClassificationMetrics: {
    id: 'testStudio.results.omittedDetail.splitClassificationMetrics',
    defaultMessage: 'split and classification metrics',
    description:
      'Name of a results panel in the notice about metrics that were not stored: page classification and document splitting accuracy.',
  },
  gradedPacketMetrics: {
    id: 'testStudio.results.omittedDetail.gradedPacketMetrics',
    defaultMessage: 'packet metrics',
    description: 'Name of a results panel in the notice about metrics that were not stored: scores for multi-document packets.',
  },
  classificationErrors: {
    id: 'testStudio.results.omittedDetail.classificationErrors',
    defaultMessage: 'classification errors',
    description: 'Name of a results panel in the notice about metrics that were not stored: the list of misclassified sections.',
  },
  costBreakdown: {
    id: 'testStudio.results.omittedDetail.costBreakdown',
    defaultMessage: 'cost breakdown',
    description: 'Name of a results panel in the notice about metrics that were not stored: cost per service and step.',
  },
});

const PART_LABELS: Readonly<Record<string, MessageDescriptor>> = {
  weightedOverallScores: messages.weightedOverallScores,
  confidenceMetrics: messages.confidenceMetrics,
  fieldMetrics: messages.fieldMetrics,
  splitClassificationMetrics: messages.splitClassificationMetrics,
  gradedPacketMetrics: messages.gradedPacketMetrics,
  classificationErrors: messages.classificationErrors,
  costBreakdown: messages.costBreakdown,
};

interface OmittedDetailNoticeProps {
  omittedDetail: unknown;
}

const OmittedDetailNotice = ({ omittedDetail }: OmittedDetailNoticeProps): React.JSX.Element | null => {
  const intl = useIntl();
  if (!Array.isArray(omittedDetail)) return null;
  const labels = omittedDetail
    .filter((name): name is string => typeof name === 'string' && name in PART_LABELS)
    .map((name) => intl.formatMessage(PART_LABELS[name]));
  if (labels.length === 0) return null;
  return (
    <Alert type="info" header={intl.formatMessage(messages.header)}>
      <FormattedMessage {...messages.body} values={{ parts: intl.formatList(labels, { type: 'conjunction' }), count: labels.length }} />
    </Alert>
  );
};

export default OmittedDetailNotice;
