// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The time-range drop-down above the Discovery job tables. The single-document and
// multi-document lists both show it, so the options are declared once here.

import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';
import type { SelectProps } from '@cloudscape-design/components';

/** The option chosen when the page opens: the last 2 days. */
export const DEFAULT_TIME_RANGE = '48';

const messages = defineMessages<{
  hour: NoMessageValues;
  day: NoMessageValues;
  twoDays: NoMessageValues;
  week: NoMessageValues;
  all: NoMessageValues;
}>({
  hour: {
    id: 'discovery.timeRange.lastHour',
    defaultMessage: 'Last hour',
    description: 'Option of the time-range drop-down above the Discovery jobs table: only jobs created in the last hour.',
  },
  day: {
    id: 'discovery.timeRange.last24Hours',
    defaultMessage: 'Last 24 hours',
    description: 'Option of the time-range drop-down above the Discovery jobs table: only jobs created in the last 24 hours.',
  },
  twoDays: {
    id: 'discovery.timeRange.last2Days',
    defaultMessage: 'Last 2 days',
    description:
      'Option of the time-range drop-down above the Discovery jobs table: only jobs created in the last 2 days. Selected when the page opens.',
  },
  week: {
    id: 'discovery.timeRange.last7Days',
    defaultMessage: 'Last 7 days',
    description: 'Option of the time-range drop-down above the Discovery jobs table: only jobs created in the last 7 days.',
  },
  all: {
    id: 'discovery.timeRange.allTime',
    defaultMessage: 'All time',
    description: 'Option of the time-range drop-down above the Discovery jobs table: every job, whatever its age.',
  },
});

/** The drop-down's options, labelled in the UI's language. `value` is the number of hours, or 'all'. */
export const timeRangeOptions = (intl: IntlShape): SelectProps.Option[] => [
  { value: '1', label: intl.formatMessage(messages.hour) },
  { value: '24', label: intl.formatMessage(messages.day) },
  { value: DEFAULT_TIME_RANGE, label: intl.formatMessage(messages.twoDays) },
  { value: '168', label: intl.formatMessage(messages.week) },
  { value: 'all', label: intl.formatMessage(messages.all) },
];
