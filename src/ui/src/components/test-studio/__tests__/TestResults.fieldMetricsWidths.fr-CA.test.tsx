// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The results page's field metrics table, whose headers do not wrap, in English and then in French (Canada) after a
 * language switch: Accuracy, with its information icon, Observations and 95% margin are as wide as their headers on
 * one line in the language shown (« Exactitude » with its icon did not fit 150 px, and « Observations » and « Marge à
 * 95 % » did not fit theirs; review round 3, S2). The French catalog arrives after the switch, as in the browser, so
 * the widths must follow the language shown; the widths are the ones the table holds (`style.width`).
 */

import { fireEvent, screen, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun: () => {} }) }));

import { getTestRun } from '../../../graphql/generated';
import TestResults from '../TestResults';

const EN = Object.fromEntries(Object.entries(en as Record<string, { defaultMessage: string }>).map(([id, e]) => [id, e.defaultMessage]));
const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, e]) => [id, e.message]));
const COLUMN = 'testStudio.results.fieldMetrics.column';

const RUN = {
  testRunId: 'invoices-20260101-120000',
  testSetName: 'invoices',
  testSetId: 'set-1',
  status: 'COMPLETE',
  completedFiles: 2,
  filesCount: 2,
  overallAccuracy: 0.9,
  weightedOverallScores: JSON.stringify({ 'a.pdf': 0.9, 'b.pdf': 0.5 }),
  fieldMetrics: JSON.stringify({ invoice_number: { tp: 8, fp: 1, tn: 0, fn: 1 }, vendor_name: { tp: 7, fp: 2, tn: 0, fn: 1 } }),
};

/** A one-line header's width as the table estimates it: 8 px a character, plus the header cell's 72 px. */
const oneLine = (text: string): number => text.length * 8 + 72;

/** The width the table holds for the header that starts with `text`. */
const widthOf = (text: string): number => {
  const th = [...document.querySelectorAll<HTMLElement>('thead th')].find((cell) => (cell.textContent ?? '').trim().startsWith(text));
  if (!th) throw new Error(`no header ${text}`);
  return parseFloat(th.style.width);
};

const expectHeadersToFit = (messages: Record<string, string>): void => {
  // Accuracy carries its information icon after the text: 24 px more.
  expect(widthOf(messages[`${COLUMN}.accuracy`]), messages[`${COLUMN}.accuracy`]).toBeGreaterThanOrEqual(
    oneLine(messages[`${COLUMN}.accuracy`]) + 24,
  );
  for (const id of ['observations', 'margin']) {
    const header = messages[`${COLUMN}.${id}`];
    expect(widthOf(header), header).toBeGreaterThanOrEqual(oneLine(header));
  }
};

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the field metrics table across a language switch', () => {
  it('fits Accuracy, Observations and 95% margin in English, and in French after a switch', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === getTestRun ? { data: { getTestRun: RUN } } : { data: { getTestSets: [] } },
    );
    const view = renderWithIntl(<TestResults testRunId={RUN.testRunId} />, { locale: 'en', enabledLocales: ['en', 'fr-CA'] });
    fireEvent.click(await screen.findByText(EN['testStudio.results.fieldMetrics.viewDetails']));
    await waitFor(() => expect(widthOf(EN[`${COLUMN}.observations`])).toBeGreaterThan(0));
    expectHeadersToFit(EN);

    // The French catalog loads once the language changes, after the first render in French.
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
    const details = await screen.findByText(FR['testStudio.results.fieldMetrics.viewDetails']);
    // The section stays open across the switch; should it close, it is opened again.
    if (!document.body.textContent?.includes(FR[`${COLUMN}.margin`])) fireEvent.click(details);
    await waitFor(() => expect(widthOf(FR[`${COLUMN}.margin`])).toBeGreaterThan(0));
    expectHeadersToFit(FR);
  });
});
