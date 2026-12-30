// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The page's select message `capacityPlanning.latency.measuredFrom` for each source: the English from the
 * extracted catalog, and the French (Canada) from the committed `fr-CA.json`, so the French is the text that
 * ships. The page passes `documentTimestamps` or `lambdaDurations`; any value other than `documentTimestamps`
 * takes the `other` branch.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';

const ID = 'capacityPlanning.latency.measuredFrom';
const defaultMessage = (en as Record<string, { defaultMessage: string }>)[ID].defaultMessage;
const frenchMessages = Object.fromEntries(
  Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]),
);
// A missing or broken entry fails the test instead of falling back to English.
const strict = {
  onError: (error: Error) => {
    throw error;
  },
};
const english = createIntl({ locale: 'en', ...strict });
const french = createIntl({ locale: 'fr-CA', messages: frenchMessages, ...strict });

const say = (intl: typeof english, source: string): string => intl.formatMessage({ id: ID, defaultMessage }, { source });

describe('the latency source line, by source', () => {
  it.each([
    ['documentTimestamps', 'Measured from document timestamps'],
    ['lambdaDurations', 'Measured from Lambda durations'],
  ])('reads %s in English', (source, expected) => {
    expect(say(english, source)).toBe(expected);
  });

  it.each([
    ['documentTimestamps', 'Mesuré à partir des horodatages des documents'],
    ['lambdaDurations', 'Mesuré à partir des durées Lambda'],
  ])('reads %s in French (Canada)', (source, expected) => {
    expect(say(french, source)).toBe(expected);
  });
});
