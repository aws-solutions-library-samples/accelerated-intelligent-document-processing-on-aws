// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The test-set option lists take their labels from the catalog in the UI's language, and
 * follow a change of language; the values the API takes stay as they are. A picked option is
 * shown in the current language.
 */

import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { markedCatalog } from '../../../test-utils/markedCatalog';
import {
  CREATE_SOURCES,
  bucketOptions,
  documentClassTypeLabel,
  documentClassTypeOptions,
  inUiLanguage,
  timeFilterOptions,
} from '../testSetOptions';

const french = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: markedCatalog() as Record<string, MessageFormatElement[]> });
const english = createIntl({ locale: 'en', defaultLocale: 'en', messages: {} });

describe('the test-set option lists', () => {
  it('are labeled from the catalog, and follow the language', () => {
    expect(bucketOptions(french)).toEqual([
      { label: '⟦Input Bucket⟧', value: 'input' },
      { label: '⟦Test Set Bucket⟧', value: 'testset' },
    ]);
    expect(bucketOptions(english).map((o) => o.label)).toEqual(['Input Bucket', 'Test Set Bucket']);
    expect(timeFilterOptions(french).map((o) => o.value)).toEqual(['', '1', '4', '24', '168', '720', 'custom']);
    expect(timeFilterOptions(french).every((o) => /^⟦.*⟧$/.test(o.label ?? ''))).toBe(true);
    expect(timeFilterOptions(english).map((o) => o.label)).toEqual([
      'No filter',
      'Last 1 hour',
      'Last 4 hours',
      'Last 24 hours',
      'Last 7 days',
      'Last 30 days',
      'Custom date/time',
    ]);
    expect(documentClassTypeOptions(french).map((o) => o.label)).toEqual([
      '⟦Unspecified⟧',
      '⟦Single Class⟧',
      '⟦Multi Class⟧',
      '⟦Packet Splitting⟧',
    ]);
    expect(documentClassTypeOptions(english).map((o) => o.value)).toEqual(['', 'SINGLE_CLASS', 'MULTI_CLASS', 'PACKET_SPLITTING']);
  });

  it('labels a known stored class type and shows an unknown one as stored', () => {
    expect(documentClassTypeLabel(french, 'MULTI_CLASS')).toBe('⟦Multi Class⟧');
    expect(documentClassTypeLabel(english, 'MULTI_CLASS')).toBe('Multi Class');
    expect(documentClassTypeLabel(french, 'SOMETHING_NEW')).toBe('SOMETHING_NEW');
  });

  it('words every create source from the catalog', () => {
    for (const source of CREATE_SOURCES) {
      for (const text of [source.label, source.description, source.outcome]) {
        expect(french.formatMessage(text)).toMatch(/^⟦.*⟧$/);
      }
    }
  });

  it('shows an option picked in English in the current language, and one it does not list as picked', () => {
    const picked = bucketOptions(english)[1];
    expect(inUiLanguage(bucketOptions(french), picked)).toEqual({ label: '⟦Test Set Bucket⟧', value: 'testset' });
    expect(inUiLanguage(bucketOptions(french), { label: 'Elsewhere', value: 'other' })).toEqual({ label: 'Elsewhere', value: 'other' });
  });
});
