// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * How Test Studio shows an accuracy-style metric that a run has no value for.
 *
 * The backend stores such a metric as null: a run with no ground truth to score
 * against (or one whose evaluation found nothing to compare) has no page-level
 * accuracy, no precision and no F1, and the aggregation keeps that distinct from
 * a measured 0. The results and comparison tables used to print the null as 0,
 * so "No Accuracy Data" sat above a table reading "Page Level Accuracy 0", which
 * a reader takes for 0%. A missing value is shown as "Not scored" instead, the
 * wording the document page's Evaluation Report already uses, and a block of
 * metrics none of which was measured is not shown at all.
 */

import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

export const metricValueMessages = defineMessages<{ notScored: NoMessageValues }>({
  notScored: {
    id: 'testStudio.metrics.notScored',
    defaultMessage: 'Not scored',
    description:
      'Value, in a metrics table of a Test Studio test run or comparison, of an accuracy metric the run has no value for, because nothing was scored against ground truth (for example a test set with no published ground truth).',
  },
});

/** True for a metric value that was measured: a finite number. */
export const isMeasured = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);

/**
 * The record when at least one of its values is a measured number, else null.
 *
 * `keys` limits the test to the rates in the record: the split metrics also carry
 * page and split counts, which are 0 on a run that scored nothing and so are not
 * evidence that anything was measured.
 */
export const withMeasuredValues = <T extends Record<string, unknown>>(
  record: T | null | undefined,
  keys?: (key: string) => boolean,
): T | null => {
  if (!record) return null;
  const measured = Object.entries(record).some(([key, value]) => (keys ? keys(key) : true) && isMeasured(value));
  return measured ? record : null;
};

/** The split metrics' rates, as opposed to their counts. */
export const isSplitRateKey = (key: string): boolean => key.includes('accuracy');

/** A metric value for a table cell: `format` of a measured value, "Not scored" otherwise. */
export const metricText = (value: unknown, format: (value: number) => string, intl: IntlShape): string =>
  isMeasured(value) ? format(value) : intl.formatMessage(metricValueMessages.notScored);
