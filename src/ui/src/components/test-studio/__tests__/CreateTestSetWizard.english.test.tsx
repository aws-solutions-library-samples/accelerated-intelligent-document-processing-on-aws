// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Create test set wizard's English where the conversion changed how a text is built:
 * the "created from N matching files" plural at 0, 1 and 2 (the old code printed
 * "N matching file(s)" for every count), and the zip folder tree, now drawn from file
 * names around a translated note, which must read exactly as the old block did.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { act, fireEvent, render } from '@testing-library/react';
import React from 'react';
import { createIntl, IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import en from '../../../i18n/en.json';

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../graphql/generated', () => ({
  addTestSet: 'addTestSet',
  addTestSetFromUpload: 'addTestSetFromUpload',
  createEmptyTestSet: 'createEmptyTestSet',
  listBucketFiles: 'listBucketFiles',
  validateTestFileName: 'validateTestFileName',
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: true, canWrite: true }) }));
vi.mock('../../../hooks/use-quick-start-available', () => ({ default: () => false }));
vi.mock('../useGenerateSyntheticForm', () => ({
  default: () => ({ fields: null, summary: [], error: '', canSubmit: false, submitting: false, submit: async () => null }),
}));

// Imported after the mocks, which vitest hoists.
import CreateTestSetWizard from '../CreateTestSetWizard';

const english = createIntl({ locale: 'en', defaultLocale: 'en', messages: {} });
const EN = en as Record<string, { defaultMessage: string }>;
const format = (id: string, values: Record<string, string | number>): string =>
  english.formatMessage({ id, defaultMessage: EN[id].defaultMessage }, values);

/** The tree the wizard showed before the conversion, with the note moved onto its own line under baseline/. */
const OLD_TREE = `my-test-set.zip
├── input/
│   ├── document1.pdf
│   └── document2.pdf
└── baseline/
    (omit for "documents only")
    ├── document1.pdf/
    │   └── sections/1/result.json
    └── document2.pdf/
        └── sections/1/result.json`;

describe('the Create test set wizard in English', () => {
  it('names the matching files a set was created from', () => {
    const id = 'testStudio.createTestSetWizard.createdFromPattern';
    expect(format(id, { name: 'inv', count: 0 })).toBe('Test set "inv" created from 0 matching files.');
    expect(format(id, { name: 'inv', count: 1 })).toBe('Test set "inv" created from 1 matching file.');
    expect(format(id, { name: 'inv', count: 2 })).toBe('Test set "inv" created from 2 matching files.');
  });

  it('draws the required zip structure as it always read', () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <CreateTestSetWizard visible onDismiss={vi.fn()} onCreated={vi.fn()} generatorAvailable onGenerationStarted={vi.fn()} />
      </IntlProvider>,
    );
    const wrapper = createWrapper(document.body);
    act(() => wrapper.findWizard()!.findPrimaryButton().click());
    act(() => wrapper.findExpandableSection()!.findExpandButton().click());
    expect(document.querySelector('pre')?.textContent).toBe(OLD_TREE);
  });

  it("shows the chosen zip's size as before", () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <CreateTestSetWizard visible onDismiss={vi.fn()} onCreated={vi.fn()} generatorAvailable onGenerationStarted={vi.fn()} />
      </IntlProvider>,
    );
    const wrapper = createWrapper(document.body);
    act(() => wrapper.findWizard()!.findPrimaryButton().click());
    const input = wrapper.findFileUpload()!.findNativeInput().getElement();
    const zip = new File([new Uint8Array(1_500_000)], 'set.zip', { type: 'application/zip' });
    fireEvent.change(input, { target: { files: [zip] } });
    expect(wrapper.findFileUpload()!.findFileToken(1)!.getElement().textContent).toContain('1.50 MB');
  });
});
