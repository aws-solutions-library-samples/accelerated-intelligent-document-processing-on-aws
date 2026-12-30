// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Single Document and Policy Discovery tab's messages in English, read from the extracted catalog (`en.json`) so the test sees what the screen ships: each
 * plural reads right at 0, 1 and 2, and each message that holds an apostrophe, a pair of tags or
 * a dash formats to the literal it replaced.
 */

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { DEFAULT_TIME_RANGE, timeRangeOptions } from '../timeRanges';
import { replaceGuardMessages } from '../replaceGuard';

const catalog = en as Record<string, { defaultMessage: string }>;
const english = createIntl({
  locale: 'en',
  defaultLocale: 'en',
  messages: Object.fromEntries(Object.entries(catalog).map(([id, { defaultMessage }]) => [id, defaultMessage])),
});
const say = (id: string, values: Record<string, unknown> = {}) => english.formatMessage({ id }, values as never) as string;
const plain = { strong: (chunks: unknown[]) => chunks.join('') };
const sayRich = (id: string, values: Record<string, unknown> = {}) => english.formatMessage({ id }, { ...values, ...plain } as never);
const marked = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: markedCatalog() as never });

describe('Discovery panel plurals in English', () => {
  const cases: Array<[string, string, string, string]> = [
    ['discovery.panel.recordsInSample', '0 records in sample', '1 record in sample', '2 records in sample'],
    ['discovery.panel.creatingJobs', 'Creating 0 discovery jobs...', 'Creating 1 discovery job...', 'Creating 2 discovery jobs...'],
    [
      'discovery.panel.startDiscoverySections',
      'Start Discovery (0 sections)',
      'Start Discovery (1 section)',
      'Start Discovery (2 sections)',
    ],
    ['discovery.panel.pageSizeOption', '0 jobs', '1 job', '2 jobs'],
    ['discovery.pdfPageSelector.rangeSize', '(0 pages)', '(1 page)', '(2 pages)'],
    [
      'discovery.pdfPageSelector.previewHeading',
      '📄 Document Preview (0 pages)',
      '📄 Document Preview (1 page)',
      '📄 Document Preview (2 pages)',
    ],
  ];
  it.each(cases)('%s reads at 0, 1 and 2', (id, zero, one, two) => {
    expect([0, 1, 2].map((count) => say(id, { count }))).toEqual([zero, one, two]);
  });
});

describe('Discovery panel messages with an apostrophe, a tag or a dash, in English', () => {
  it('keeps the apostrophe of the replace-on-active message and the one of the save mode help', () => {
    expect(english.formatMessage(replaceGuardMessages.replaceOnActive)).toBe(
      "Replace can't be used on the active configuration profile, because documents being processed would be classified against an empty class list while discovery runs. Choose Add to existing schema, or discover into another profile and activate it afterwards.",
    );
    expect(say('discovery.panel.saveModeDescription')).toBe(
      "Choose whether discovered classes are added to the profile's existing schema or replace it",
    );
  });

  it('keeps the text around the bold parts, as the JSX had it', () => {
    expect(sayRich('discovery.panel.defaultProfileReadOnly')).toBe(
      'The default configuration profile is read-only and cannot be overwritten by discovery. Click Create profile to save the discovered schema to a new configuration profile (it will be seeded from default).',
    );
    expect(sayRich('discovery.panel.replaceWarning', { profile: 'staging' })).toBe(
      'Replace mode removes all existing document classes in profile staging immediately, before discovery runs, then saves the newly discovered schema. If discovery fails, the profile is left with no classes. This cannot be undone — consider creating a new profile instead.',
    );
  });

  it('words upload lines and badges as before', () => {
    expect(say('discovery.panel.uploadSucceeded', { type: 'document', file: 'a.pdf' })).toBe('document: a.pdf Uploaded successfully');
    expect(say('discovery.panel.uploadFailed', { type: 'ground truth', file: 'a.json', error: 'HTTP error! status: 500' })).toBe(
      'ground truth: a.json Failed - HTTP error! status: 500',
    );
    expect(say('discovery.panel.pageRangeBadge', { range: '1-3' })).toBe('pp 1-3');
    expect(say('discovery.panel.uploadingDocument', { size: '1.5' })).toBe('Uploading document to S3 (1.5 MB)...');
  });
});

describe('the time range options', () => {
  it('keep their values and say their labels in English and in the catalog', () => {
    const options = timeRangeOptions(english);
    expect(options.map((o) => o.value)).toEqual(['1', '24', '48', '168', 'all']);
    expect(options.map((o) => o.label)).toEqual(['Last hour', 'Last 24 hours', 'Last 2 days', 'Last 7 days', 'All time']);
    expect(options.find((o) => o.value === DEFAULT_TIME_RANGE)?.label).toBe('Last 2 days');
    expect(timeRangeOptions(marked).map((o) => o.label)).toEqual([
      '⟦Last hour⟧',
      '⟦Last 24 hours⟧',
      '⟦Last 2 days⟧',
      '⟦Last 7 days⟧',
      '⟦All time⟧',
    ]);
  });
});
