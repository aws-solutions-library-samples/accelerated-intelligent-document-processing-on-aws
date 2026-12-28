// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Discovery job page's messages in English, read from the extracted catalog (`en.json`) so the test sees what the screen ships: each
 * plural reads right at 0, 1 and 2, and each message that holds an apostrophe, a pair of tags or
 * a dash formats to the literal it replaced.
 */

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';

const catalog = en as Record<string, { defaultMessage: string }>;
const english = createIntl({
  locale: 'en',
  defaultLocale: 'en',
  messages: Object.fromEntries(Object.entries(catalog).map(([id, { defaultMessage }]) => [id, defaultMessage])),
});
const say = (id: string, values: Record<string, unknown> = {}) => english.formatMessage({ id }, values as never) as string;
const plain = { strong: (chunks: unknown[]) => chunks.join('') };
const sayRich = (id: string, values: Record<string, unknown> = {}) => english.formatMessage({ id }, { ...values, ...plain } as never);

describe('Discovery job page plurals in English', () => {
  it('words the source of a job at 0, 1 and 2 documents', () => {
    expect([0, 1, 2].map((count) => say('discovery.job.sourceDocuments', { count }))).toEqual(['0 documents', '1 document', '2 documents']);
  });

  it('words a cluster of 0, 1 or 2 documents', () => {
    expect(say('discovery.job.clusterDescription', { clusterId: 4, count: 0 })).toBe('Cluster 4 — 0 documents');
    expect(say('discovery.job.clusterDescription', { clusterId: 4, count: 1 })).toBe('Cluster 4 — 1 document');
    expect(say('discovery.job.clusterDescription', { clusterId: 4, count: 2 })).toBe('Cluster 4 — 2 documents');
  });

  it('words the several-records header at 1 and 3 records, with the class name between quotation marks', () => {
    expect(say('discovery.job.hintHeader', { count: 3, className: 'invoice_class' })).toBe(
      "This sample appears to contain 3 'invoice_class' records",
    );
    expect(say('discovery.job.hintHeader', { count: 1, className: 'invoice_class' })).toBe(
      "This sample appears to contain 1 'invoice_class' record",
    );
  });
});

describe('Discovery job page messages with an apostrophe, a tag or a dash, in English', () => {
  it('keeps the apostrophes of the several-records messages', () => {
    expect(say('discovery.job.hintApplied', { className: 'invoice_class', version: 'staging' })).toBe(
      "Enabled on 'invoice_class' in version 'staging'. Existing evaluation baselines for this class need migrating (scripts/migrate_multi_instance_baselines.py).",
    );
    expect(say('discovery.job.hintClassNotFound', { className: 'invoice_class', version: 'staging' })).toBe(
      "Class 'invoice_class' was not found in version 'staging'",
    );
  });

  it('keeps the apostrophes of the revision description', () => {
    expect(say('discovery.job.revisionDescription', { className: 'invoice_class' })).toBe(
      "Discovery suggestion: several records per section on 'invoice_class'",
    );
  });

  it('keeps the text around the bold part, as the JSX had it', () => {
    expect(sayRich('discovery.job.hintBody')).toBe(
      'If sections of this class can hold several records, enable Records per section → Several on the class. If instead each record should be its own section, configure section splitting in classification. Discovery only suggests this; it did not change the class.',
    );
  });

  it('words durations and the unknown source as before', () => {
    expect(say('discovery.job.durationSeconds', { seconds: 0 })).toBe('0s');
    expect(say('discovery.job.durationMinutes', { minutes: 1000, seconds: 5 })).toBe('1000m 5s');
    expect(say('discovery.job.sourceDocumentsUnknown')).toBe('— documents');
  });
});
