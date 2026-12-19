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
    defaultMessage: 'Some detailed metrics for this run are too large to show',
    description:
      'Header of a notice on a test run results page, shown when parts of the run’s metrics are left out of the page because of their size: either they did not fit the run’s record, or they did not fit the response with the rest of the results.',
  },
  body: {
    id: 'testStudio.results.omittedDetail.body',
    defaultMessage:
      '{count, plural, one {This run’s {parts} is not shown because its data is too large to store or to return with the rest of the results.} other {This run’s {parts} are not shown because their data is too large to store or to return with the rest of the results.}} Its accuracy, average confidence, average weighted score and total cost are complete.',
    description:
      'Body of the notice on a test run results page. {parts} is a list of the names of the results panels and metrics left out of the page because of their size, joined with "and"; {count} is how many there are. Average cost per page is deliberately not in the closing list: it needs the cost breakdown, which can be one of the parts not stored.',
  },
  weightedOverallScores: {
    id: 'testStudio.results.omittedDetail.weightedOverallScores',
    defaultMessage: 'Weighted Overall Score Distribution',
    description:
      'Heading of the results panel charting each document’s weighted overall score, as listed in the notice about metrics that were not stored. The page shows the heading in English in every locale, so quote it exactly as it appears.',
  },
  confidenceMetrics: {
    id: 'testStudio.results.omittedDetail.confidenceMetrics',
    defaultMessage: 'confidence calibration metrics',
    description:
      'Name of a group of results metrics (AUROC, ECE, Brier score) in the notice about metrics that were not stored: how well confidence scores predicted correctness.',
  },
  fieldMetrics: {
    id: 'testStudio.results.omittedDetail.fieldMetrics',
    defaultMessage: 'Field Level Metrics',
    description:
      'Heading of the results panel of accuracy per extracted field, as listed in the notice about metrics that were not stored. The page shows the heading in English in every locale, so quote it exactly as it appears.',
  },
  splitClassificationMetrics: {
    id: 'testStudio.results.omittedDetail.splitClassificationMetrics',
    defaultMessage: 'split metrics',
    description:
      'Name of a group of results metrics in the notice about metrics that were not stored: page classification and document splitting accuracy.',
  },
  gradedPacketMetrics: {
    id: 'testStudio.results.omittedDetail.gradedPacketMetrics',
    defaultMessage: 'graded packet metrics',
    description: 'Name of a group of results metrics in the notice about metrics that were not stored: scores for multi-document packets.',
  },
  classificationErrors: {
    id: 'testStudio.results.omittedDetail.classificationErrors',
    defaultMessage: 'Classification errors',
    description:
      'Heading of the results panel listing misclassified sections, as listed in the notice about metrics that were not stored. The page shows the heading in English in every locale, so quote it exactly as it appears.',
  },
  costBreakdown: {
    id: 'testStudio.results.omittedDetail.costBreakdown',
    defaultMessage: 'Estimated Cost',
    description:
      'Heading of the results panel of cost per service and step, as listed in the notice about metrics that were not stored. The page shows the heading in English in every locale, so quote it exactly as it appears.',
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
    .filter((name): name is string => typeof name === 'string' && Object.prototype.hasOwnProperty.call(PART_LABELS, name))
    .map((name) => intl.formatMessage(PART_LABELS[name]));
  if (labels.length === 0) return null;
  return (
    <Alert type="info" header={intl.formatMessage(messages.header)}>
      <FormattedMessage {...messages.body} values={{ parts: intl.formatList(labels, { type: 'conjunction' }), count: labels.length }} />
    </Alert>
  );
};

export default OmittedDetailNotice;
