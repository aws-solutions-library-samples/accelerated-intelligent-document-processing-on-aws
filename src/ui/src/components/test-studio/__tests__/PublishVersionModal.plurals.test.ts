// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The English of the Publish version dialog's body at 0, 1 and 2 documents, against what the
 * dialog printed before: "this test set's N document(s)" now reads "document" or "documents".
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const id = 'testStudio.publishVersion.body';
const body = (count: number): string =>
  intl.formatMessage({ id, defaultMessage: (en as Record<string, { defaultMessage: string }>)[id].defaultMessage }, { count });
const REST =
  ' and copies the ground truth they currently carry, so a test run can name the state of the labels it was scored against. Later annotation and later draft-labelling runs do not change what this version holds. Publishing a large set takes a moment while the labels are copied.';

describe("the Publish version dialog's plural in English", () => {
  it('counts the documents the version covers', () => {
    expect(body(0)).toBe(`Records a numbered version of this test set's 0 documents${REST}`);
    expect(body(1)).toBe(`Records a numbered version of this test set's 1 document${REST}`);
    expect(body(2)).toBe(`Records a numbered version of this test set's 2 documents${REST}`);
  });
});
