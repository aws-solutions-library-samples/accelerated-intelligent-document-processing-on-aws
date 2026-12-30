// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Sets table's headers under `fr-CA`, from the real `fr-CA.json`: every column is at least as wide as its
 * longest header word, so a header breaks only between words (« Identifia / nt » before the fix).
 */

import { render, screen } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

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
// The legend's trigger is the label-quality column's header: stand in with its French text.
vi.mock('../TestSetDetail', async () => {
  const fr = (await import('../../../i18n/fr-CA.json')).default as Record<string, { message: string }>;
  return {
    LabelAccuracyLegend: () => <span>{fr['testStudio.testSetDetail.legendTrigger'].message}</span>,
    labelAccuracyLegendTrigger: { id: 'testStudio.testSetDetail.legendTrigger', defaultMessage: 'Est. label accuracy' },
    renderLabelAccuracy: () => null,
  };
});

import TestSets from '../TestSets';

const CHARACTER_PX = 8;
const HEADER_CELL_PX = 72;
const longestWord = (text: string): number => Math.max(...text.split(/\s+/).map((word) => word.length));

describe('the Test Sets table headers under fr-CA', () => {
  beforeEach(() => {
    graphql.mockReset();
    graphql.mockResolvedValue({ data: { getTestSets: [] } });
  });

  it('gives every column the width of its longest header word', async () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR}>
        <MemoryRouter>
          <TestSets />
        </MemoryRouter>
      </IntlProvider>,
    );
    await screen.findByText(FR['testStudio.testSets.columnId']);
    const headers = [...document.querySelectorAll<HTMLElement>('th')].filter((th) => (th.textContent ?? '').trim() !== '');
    expect(headers.length).toBeGreaterThanOrEqual(11);
    for (const th of headers) {
      const text = (th.textContent ?? '').trim();
      const minWidth = parseFloat(th.style.minWidth);
      expect(minWidth, `min-width of « ${text} »`).toBeGreaterThanOrEqual(longestWord(text) * CHARACTER_PX + HEADER_CELL_PX);
    }
    const description = headers.find((th) => th.textContent?.trim() === FR['testStudio.testSets.columnDescription'])!;
    expect(parseFloat(description.style.minWidth)).toBeGreaterThanOrEqual(120);
  });
});
