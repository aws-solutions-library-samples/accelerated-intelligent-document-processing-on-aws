// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Test Sets table across a language switch (review-pr2-r2.md R1). A resizable Cloudscape table reads its
 * columns' widths once, when it mounts, so the table is keyed by them. Loaded in English and then switched to
 * French (Canada), whose catalog arrives after the switch as it does in the browser, every column is at least as
 * wide as its longest header word, so a header breaks only between words (« Identifia / nt » before the fix). The
 * widths are the ones the table holds (`style.width`), which win over the `min-width` it also sets.
 */

import { screen, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  deleteTestSets: 'deleteTestSets',
  getTestSets: 'getTestSets',
  estimateReviewEffort: 'estimateReviewEffort',
  getDraftLabelJob: 'getDraftLabelJob',
  updateTestSet: 'updateTestSet',
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: false, canWrite: true, loading: false }) }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => ({
  default: () => ({ available: false, getJobStatus: async () => null, listActiveJobs: async () => [] }),
}));
vi.mock('../GenerateSyntheticDataModal', () => ({ default: () => null }));
vi.mock('../CreateTestSetWizard', () => ({ default: () => null }));
vi.mock('../AddDocumentsModals', () => ({ default: () => null }));
vi.mock('../ReviewEffortModal', () => ({ default: () => null }));
// The legend's trigger is the label-quality column's header: the real message, in the language shown.
vi.mock('../TestSetDetail', async () => {
  const { useIntl } = await import('react-intl');
  const trigger = { id: 'testStudio.testSetDetail.legendTrigger', defaultMessage: 'Est. label accuracy' };
  const LabelAccuracyLegend = (): React.JSX.Element => <span>{useIntl().formatMessage(trigger)}</span>;
  return { LabelAccuracyLegend, labelAccuracyLegendTrigger: trigger, renderLabelAccuracy: () => null };
});

import TestSets from '../TestSets';

const EN = en as Record<string, { defaultMessage: string }>;
const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const ID_COLUMN = 'testStudio.testSets.columnId';

/** Each header cell with text: its text and the width the table holds for it. */
const headerCells = (): Array<[string, number]> =>
  [...document.querySelectorAll<HTMLElement>('th')]
    .filter((th) => (th.textContent ?? '').trim() !== '')
    .map((th) => [(th.textContent ?? '').trim(), parseFloat(th.style.width)]);

/** The narrowest width at which a header breaks only between words: its longest word at 8 px a character, plus 72 px. */
const wordFits = (text: string): number => Math.max(...text.split(/\s+/).map((word) => word.length)) * 8 + 72;

const expectHeadersToFit = (): void => {
  const cells = headerCells();
  expect(cells.length).toBeGreaterThanOrEqual(11);
  for (const [text, width] of cells) {
    expect(width, `« ${text} » (${width}px)`).toBeGreaterThanOrEqual(wordFits(text));
  }
};

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Test Sets table across a language switch', () => {
  it('gives every column the width of its longest header word in English, and in French after a switch', async () => {
    graphql.mockResolvedValue({ data: { getTestSets: [] } });
    const view = renderWithIntl(
      <MemoryRouter>
        <TestSets />
      </MemoryRouter>,
      { locale: 'en', enabledLocales: ['en', 'fr-CA'] },
    );
    await screen.findByText(EN[ID_COLUMN].defaultMessage);
    expectHeadersToFit();

    // The French catalog loads once the language changes, after the first render in French.
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
    await waitFor(() => expect(headerCells().map(([text]) => text)).toContain(FR[ID_COLUMN]));
    expectHeadersToFit();
  });
});
