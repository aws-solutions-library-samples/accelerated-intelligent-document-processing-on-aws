// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The English of the Remove documents dialog's plurals at 0, 1 and 2, against what the dialog
 * printed when it chose the words in code (`count === 1 ? 'document' : 'documents'`,
 * `'this document'` / `these ${count} documents`, `'carries'` / `'carry'`).
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const catalog = en as Record<string, { defaultMessage: string }>;
const format = (name: string, values: Record<string, number>): string => {
  const id = `testStudio.removeDocuments.${name}`;
  return intl.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values);
};

const BODY_REST =
  ' from the test set: the file and every label it carries are deleted. Versions you have already published are not affected.';

describe("the Remove documents dialog's plurals in English", () => {
  it('words the header, the button and the body as the dialog did', () => {
    for (const name of ['header', 'confirm']) {
      expect(format(name, { count: 0 })).toBe('Remove 0 documents');
      expect(format(name, { count: 1 })).toBe('Remove 1 document');
      expect(format(name, { count: 2 })).toBe('Remove 2 documents');
    }
    expect(format('body', { count: 0 })).toBe(`Removes these 0 documents${BODY_REST}`);
    expect(format('body', { count: 1 })).toBe(`Removes this document${BODY_REST}`);
    expect(format('body', { count: 2 })).toBe(`Removes these 2 documents${BODY_REST}`);
  });

  it('words the reviewed-labels warning and the list tail as the dialog did', () => {
    const rest = ' That review work cannot be recovered.';
    expect(format('reviewedWarning', { reviewed: 0 })).toBe(`0 of these carry reviewed labels.${rest}`);
    expect(format('reviewedWarning', { reviewed: 1 })).toBe(`1 of these carries reviewed labels.${rest}`);
    expect(format('reviewedWarning', { reviewed: 2 })).toBe(`2 of these carry reviewed labels.${rest}`);
    expect(format('more', { count: 3 })).toBe('+ 3 more');
  });
});
