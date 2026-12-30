// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Multiple Documents tab's messages in English, read from the extracted catalog (`en.json`) so the test sees what the screen ships: each
 * plural reads right at 0, 1 and 2, and each message that holds an apostrophe, a pair of tags or
 * a dash formats to the literal it replaced.
 */

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { pipelineStepLabel, PIPELINE_STEP_KEYS } from '../pipelineSteps';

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

describe('Multiple Documents plurals in English', () => {
  const cases: Array<[string, string, string, string]> = [
    ['discovery.multiDoc.pageSizeOption', '0 jobs', '1 job', '2 jobs'],
    ['discovery.multiDoc.sourceDocuments', '0 documents', '1 document', '2 documents'],
    ['discovery.multiDoc.clustersFailed', '0 clusters failed', '1 cluster failed', '2 clusters failed'],
  ];
  it.each(cases)('%s reads at 0, 1 and 2', (id, zero, one, two) => {
    expect([0, 1, 2].map((count) => say(id, { count }))).toEqual([zero, one, two]);
  });
});

describe('Multiple Documents messages with an apostrophe, a tag or a dash, in English', () => {
  it('keeps the apostrophe of the save mode help', () => {
    expect(say('discovery.multiDoc.saveModeDescription')).toBe(
      "Choose whether discovered classes are added to the profile's existing schema or replace it",
    );
  });

  it('keeps the text around the bold parts, as the JSX had it', () => {
    expect(sayRich('discovery.multiDoc.defaultProfileReadOnly')).toBe(
      'The default configuration profile is read-only and cannot be overwritten by discovery. Click Create profile to save the discovered schema to a new configuration profile (it will be seeded from default).',
    );
    expect(sayRich('discovery.multiDoc.replaceWarning', { profile: 'staging' })).toBe(
      'Replace mode removes all existing document classes in profile staging immediately, before discovery runs, then saves the newly discovered schema. If discovery fails, the profile is left with no classes. This cannot be undone — consider creating a new profile instead.',
    );
    expect(sayRich('discovery.multiDoc.intro')).toBe(
      'Upload a collection of single-class documents (PDF, PNG, JPG, TIFF) — each document should contain only one document type (not multi-section packets). The system will use AI to automatically identify document types by clustering similar documents together, then generate a JSON Schema for each discovered class. You can provide documents via an S3 path or upload a zip file. Requires at least 2 documents per expected class — clusters with fewer than 2 documents are filtered as noise.',
    );
  });

  it('words durations and badges as before', () => {
    expect(say('discovery.multiDoc.durationSeconds', { seconds: 45 })).toBe('45s');
    expect(say('discovery.multiDoc.durationMinutes', { minutes: 2, seconds: 15 })).toBe('2m 15s');
    expect(say('discovery.multiDoc.moreClasses', { count: 2 })).toBe('+2 more');
    expect(say('discovery.multiDoc.zipBadge', { name: 'docs.zip', size: '1.5' })).toBe('docs.zip (1.5 MB)');
  });
});

describe('the pipeline step labels', () => {
  it('say each step in English and in the catalog, and give nothing for another key', () => {
    expect(PIPELINE_STEP_KEYS.map((key) => pipelineStepLabel(english, key))).toEqual([
      'Queued',
      'Listing Documents',
      'Generating Embeddings',
      'Clustering Documents',
      'Analyzing Clusters',
      'Complete',
    ]);
    expect(PIPELINE_STEP_KEYS.map((key) => pipelineStepLabel(marked, key))).toEqual([
      '⟦Queued⟧',
      '⟦Listing Documents⟧',
      '⟦Generating Embeddings⟧',
      '⟦Clustering Documents⟧',
      '⟦Analyzing Clusters⟧',
      '⟦Complete⟧',
    ]);
    expect(pipelineStepLabel(english, 'SOMETHING_ELSE')).toBeUndefined();
    expect(pipelineStepLabel(english, 'toString')).toBeUndefined();
    expect(pipelineStepLabel(english, undefined)).toBeUndefined();
  });
});
