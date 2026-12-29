// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Classification errors table, whose lines do not wrap, in English and then in French (Canada) after a language
 * switch: Pages is as wide as its header on one line (« Pages (attendues / prédites) », like the English, did not fit
 * its share of the box) and Issue as its widest badge (« Aucune section correspondante » had 7 px left in its share),
 * in the language shown; the data columns share the rest of the box, so the table does not scroll sideways (review
 * round 3, S8). The French catalog arrives after the switch, as in the browser, so the widths must follow the
 * language shown; the widths are the ones the table holds (`style.width`).
 */

import { screen, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ClassificationErrors } from '../../../graphql/awsjson-types';
import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import ClassificationErrorsPanel from '../ClassificationErrorsPanel';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const EN = Object.fromEntries(Object.entries(en as Record<string, { defaultMessage: string }>).map(([id, e]) => [id, e.defaultMessage]));
const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, e]) => [id, e.message]));
const PANEL = 'testStudio.classificationErrors';

const ERRORS: ClassificationErrors = {
  errors: [
    { doc_key: 'a.pdf', kind: 'unmatched', expected_class: 'Invoice', expected_pages: [0], predicted_pages: [0] },
    { doc_key: 'b.pdf', kind: 'class', expected_class: 'Invoice', predicted_class: 'Receipt', expected_pages: [0], predicted_pages: [0] },
  ],
  total: 2,
  documents_affected: 2,
};

/** A one-line header's width as the table estimates it: 8 px a character, plus the header cell's 72 px. */
const oneLine = (text: string): number => text.length * 8 + 72;

/** A one-line cell's width as the table estimates it: 8 px a character, plus the cell's 40 px of padding. */
const oneLineCell = (text: string): number => text.length * 8 + 40;

/** The width the table holds for the header `text`: its width, or, for the last column, its least width. */
const widthOf = (text: string): number => {
  const th = [...document.querySelectorAll<HTMLElement>('thead th')].find((cell) => (cell.textContent ?? '').trim().startsWith(text));
  if (!th) throw new Error(`no header ${text}`);
  return parseFloat(th.style.width) || parseFloat(th.style.minWidth);
};

const expectColumnsToFit = (messages: Record<string, string>): void => {
  const pages = messages[`${PANEL}.column.pages`];
  expect(widthOf(pages), pages).toBeGreaterThanOrEqual(oneLine(pages));
  const issue = messages[`${PANEL}.column.issue`];
  for (const kind of ['class', 'unmatched', 'order']) {
    const badge = messages[`${PANEL}.kind.${kind}`];
    expect(widthOf(issue), badge).toBeGreaterThanOrEqual(oneLineCell(badge));
  }
};

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Classification errors table across a language switch', () => {
  it('fits Pages to its header and Issue to its badges in English, and in French after a switch', async () => {
    const view = renderWithIntl(
      <MemoryRouter>
        <ClassificationErrorsPanel classificationErrors={ERRORS} testSetId="ts1" />
      </MemoryRouter>,
      { locale: 'en', enabledLocales: ['en', 'fr-CA'] },
    );
    await waitFor(() => expect(widthOf(EN[`${PANEL}.column.pages`])).toBeGreaterThan(0));
    expectColumnsToFit(EN);

    // The French catalog loads once the language changes, after the first render in French.
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
    await screen.findByText(FR[`${PANEL}.column.pages`]);
    await waitFor(() => expect(widthOf(FR[`${PANEL}.column.issue`])).toBeGreaterThanOrEqual(oneLineCell(FR[`${PANEL}.kind.unmatched`])));
    expectColumnsToFit(FR);
  });
});
