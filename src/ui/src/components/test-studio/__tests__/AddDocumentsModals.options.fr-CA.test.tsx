// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Add documents dialog's Source Bucket and Modified after lists under French (Canada), with
 * the real catalog: their options come from testSetOptions.ts's messages (they were English in
 * every language before this change, #2267), the picked option is shown in French, and the values the API takes
 * stay as they are.
 */

import { render, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import { act } from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../graphql/generated', () => ({
  addDocumentsToTestSet: 'addDocumentsToTestSet',
  addDocumentsToTestSetFromUpload: 'addDocumentsToTestSetFromUpload',
  listBucketFiles: 'listBucketFiles',
}));

import AddDocumentsModals from '../AddDocumentsModals';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const O = 'testStudio.testSetOptions';

const renderInFrench = () =>
  render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR}>
      <AddDocumentsModals testSet={{ id: 'invoices', name: 'Invoices' }} mode="pattern" onDismiss={vi.fn()} onSubmitted={vi.fn()} />
    </IntlProvider>,
  );

const optionTexts = (index: number): string[] => {
  const select = createWrapper(document.body).findAllSelects()[index];
  act(() => select.openDropdown());
  const texts = select
    .findDropdown()
    .findOptions()
    .map((option) => option.findLabel().getElement().textContent ?? '');
  act(() => select.closeDropdown());
  return texts;
};

describe("the Add documents dialog's lists under fr-CA", () => {
  it('reads the Source Bucket options and the picked one from the catalog', async () => {
    renderInFrench();
    expect(await screen.findByText(FR['testStudio.addDocuments.sourceBucketLabel'])).toBeInTheDocument();
    const [bucket] = createWrapper(document.body).findAllSelects();
    expect(bucket.findTrigger().getElement().textContent).toBe(FR[`${O}.bucketInput`]);
    expect(optionTexts(0)).toEqual([FR[`${O}.bucketInput`], FR[`${O}.bucketTestSet`]]);
    expect(FR[`${O}.bucketInput`]).not.toBe('Input Bucket');
  });

  it('reads every Modified after option from the catalog', async () => {
    renderInFrench();
    await screen.findByText(FR['testStudio.addDocuments.sourceBucketLabel']);
    const [, timeFilter] = createWrapper(document.body).findAllSelects();
    expect(timeFilter.findTrigger().getElement().textContent).toBe(FR[`${O}.timeNoFilter`]);
    expect(optionTexts(1)).toEqual(
      ['timeNoFilter', 'timeLastHour', 'timeLast4Hours', 'timeLast24Hours', 'timeLast7Days', 'timeLast30Days', 'timeCustom'].map(
        (key) => FR[`${O}.${key}`],
      ),
    );
    expect(document.body.textContent).not.toContain('Last 24 hours');
  });
});
