// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { Alert, Box, Link, SpaceBetween } from '@cloudscape-design/components';
import React from 'react';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageDescriptor,
  type MessageTag,
  type NoMessageValues,
} from 'react-intl';

import { testRunResultsHref } from '../../routes/constants';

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

/** The labels of the names in ``omittedDetail`` this notice knows, in the order given. */
const partLabels = (intl: IntlShape, omittedDetail: unknown): string[] =>
  Array.isArray(omittedDetail)
    ? omittedDetail
        .filter((name): name is string => typeof name === 'string' && Object.prototype.hasOwnProperty.call(PART_LABELS, name))
        .map((name) => intl.formatMessage(PART_LABELS[name]))
    : [];

interface OmittedDetailNoticeProps {
  omittedDetail: unknown;
}

const OmittedDetailNotice = ({ omittedDetail }: OmittedDetailNoticeProps): React.JSX.Element | null => {
  const intl = useIntl();
  const labels = partLabels(intl, omittedDetail);
  if (labels.length === 0) return null;
  return (
    <Alert type="info" header={intl.formatMessage(messages.header)}>
      <FormattedMessage {...messages.body} values={{ parts: intl.formatList(labels, { type: 'conjunction' }), count: labels.length }} />
    </Alert>
  );
};

// The comparison returns every run in one Lambda response and, when they do not fit
// together, leaves out the largest per-field and per-document parts run by run
// (#2663, #2687). The resolver names in ``comparisonOmittedDetail`` the ones the run's own
// ``getTestRun`` reply still carries, so its results page shows them. A run's
// ``omittedDetail`` names those too, together with the parts its record never
// stored and the parts too large for its results page's reply as well, which that
// page does not show either. Without this notice a part left out reads as N/A in
// the comparison, the same as a run that produced none (#2713).
const comparisonMessages = defineMessages<{
  header: NoMessageValues;
  leftOut: { readonly run: string; readonly link: MessageTag; readonly parts: string; readonly count: number };
  notOnResultsPage: { readonly run: string; readonly link: MessageTag; readonly parts: string; readonly count: number };
  headlineComplete: NoMessageValues;
}>({
  header: {
    id: 'testStudio.comparison.omittedDetail.header',
    defaultMessage: 'Some detailed metrics are not in this comparison',
    description:
      'Header of a notice on the page comparing test runs, shown when parts of one or more runs’ metrics are not in the comparison because of their size.',
  },
  leftOut: {
    id: 'testStudio.comparison.omittedDetail.leftOut',
    defaultMessage:
      '<link>{run}</link>: {count, plural, one {{parts} is left out of this comparison because of its size. The run’s results page shows it.} other {{parts} are left out of this comparison because of their size. The run’s results page shows them.}}',
    description:
      'One line of the notice on the page comparing test runs. {run} is the test run identifier, and <link> makes it a link to that run’s results page; {parts} is a list of the names of results panels and metrics joined with "and"; {count} is how many there are. These parts did not fit the comparison with the other runs, and are still shown on the run’s own results page.',
  },
  notOnResultsPage: {
    id: 'testStudio.comparison.omittedDetail.notOnResultsPage',
    defaultMessage:
      '<link>{run}</link>: {count, plural, one {{parts} is too large to store with the run or to return with its results, so its results page does not show it either.} other {{parts} are too large to store with the run or to return with its results, so its results page does not show them either.}}',
    description:
      'One line of the notice on the page comparing test runs. {run} is the test run identifier, and <link> makes it a link to that run’s results page; {parts} is a list of the names of results panels and metrics joined with "and"; {count} is how many there are. These parts were too large either to be stored with the run or to be returned with the rest of its results, so the run’s own results page does not show them.',
  },
  headlineComplete: {
    id: 'testStudio.comparison.omittedDetail.headlineComplete',
    defaultMessage: 'Accuracy, average confidence, average weighted score and total cost are complete for every run.',
    description:
      'Closing sentence of the notice on the page comparing test runs about metrics that are not in the comparison because of their size.',
  },
});

interface ComparedRunDetail {
  readonly testRunId: string;
  readonly omittedDetail?: unknown;
  readonly comparisonOmittedDetail?: unknown;
}

interface ComparisonOmittedDetailNoticeProps {
  runs: readonly ComparedRunDetail[];
}

export const ComparisonOmittedDetailNotice = ({ runs }: ComparisonOmittedDetailNoticeProps): React.JSX.Element | null => {
  const intl = useIntl();
  const lines: React.JSX.Element[] = [];
  for (const { testRunId, omittedDetail, comparisonOmittedDetail } of runs) {
    const leftOutNames = Array.isArray(comparisonOmittedDetail) ? comparisonOmittedDetail : [];
    const notOnResultsPageNames = Array.isArray(omittedDetail) ? omittedDetail.filter((name) => !leftOutNames.includes(name)) : [];
    const link = (chunks: React.ReactNode[]): React.JSX.Element => <Link href={testRunResultsHref(testRunId)}>{chunks}</Link>;
    for (const [kind, names] of [
      ['leftOut', leftOutNames],
      ['notOnResultsPage', notOnResultsPageNames],
    ] as const) {
      const labels = partLabels(intl, names);
      if (labels.length === 0) continue;
      lines.push(
        <Box key={`${testRunId}-${kind}`} variant="p">
          <FormattedMessage
            {...comparisonMessages[kind]}
            values={{ run: testRunId, link, parts: intl.formatList(labels, { type: 'conjunction' }), count: labels.length }}
          />
        </Box>,
      );
    }
  }
  if (lines.length === 0) return null;
  return (
    <Alert type="info" header={intl.formatMessage(comparisonMessages.header)}>
      <SpaceBetween direction="vertical" size="xxs">
        {lines}
        <Box variant="p">
          <FormattedMessage {...comparisonMessages.headlineComplete} />
        </Box>
      </SpaceBetween>
    </Alert>
  );
};

export default OmittedDetailNotice;
