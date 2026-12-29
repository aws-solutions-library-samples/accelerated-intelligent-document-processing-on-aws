// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Sets page's plurals in English at 0, 1 and 2; the page never shows 0 for the delete
 * notices, because Delete needs a selection.
 */

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const english = createIntl({ locale: 'en', defaultLocale: 'en', messages: {} });
const EN = en as Record<string, { defaultMessage: string }>;
const format = (id: string, values: Record<string, string | number>): string =>
  english.formatMessage({ id, defaultMessage: EN[`testStudio.testSets.${id}`].defaultMessage }, values);

describe('the Test Sets page plurals in English', () => {
  it('counts the documents of an updated set', () => {
    expect(format('updatedNotice', { name: 'inv', count: 0 })).toBe('Test set "inv" updated — now 0 documents.');
    expect(format('updatedNotice', { name: 'inv', count: 1 })).toBe('Test set "inv" updated — now 1 document.');
    expect(format('updatedNotice', { name: 'inv', count: 2 })).toBe('Test set "inv" updated — now 2 documents.');
  });

  it('counts the deleted sets', () => {
    expect(format('deleted', { count: 0 })).toBe('Successfully deleted 0 test sets');
    expect(format('deleted', { count: 1 })).toBe('Successfully deleted 1 test set');
    expect(format('deleted', { count: 2 })).toBe('Successfully deleted 2 test sets');
  });

  it('asks about one set or several', () => {
    expect(format('deleteQuestion', { count: 0 })).toBe('Are you sure you want to delete the following test sets?');
    expect(format('deleteQuestion', { count: 1 })).toBe('Are you sure you want to delete the following test set?');
    expect(format('deleteQuestion', { count: 2 })).toBe('Are you sure you want to delete the following test sets?');
  });
});
