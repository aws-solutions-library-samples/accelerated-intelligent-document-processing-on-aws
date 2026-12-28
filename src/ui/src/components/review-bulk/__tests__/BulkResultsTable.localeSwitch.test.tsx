// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The outcome filter keeps the chosen outcome's value, not its option, so after a language
 * switch the filter shows the outcome's label in the new language (ruling 25).
 */
import React from 'react';
import { act, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../common/download-func', () => ({ exportToExcel: vi.fn() }));

import BulkResultsTable from '../BulkResultsTable';

const ROWS = [
  { objectKey: 'a.pdf', outcome: 'SKIPPED', kind: 'legacy', detail: null },
  { objectKey: 'b.pdf', outcome: 'HELD_BY_OTHER', kind: 'queue', detail: null },
];

const filter = () => createWrapper().findSelect()!;

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the bulk results outcome filter across a language switch', () => {
  it('shows the chosen outcome in the new language', async () => {
    const view = renderWithIntl(<BulkResultsTable results={ROWS as never} exportName="results" />, { enabledLocales: ['en', 'fr-CA'] });
    act(() => filter().openDropdown());
    act(() => filter().selectOptionByValue('SKIPPED'));
    expect(filter().findTrigger().getElement().textContent).toBe('Skipped');

    setFixtureCatalog('fr-CA', { 'reviewBulk.outcomes.outcome.skipped': 'Ignorée' });
    view.setLocale('fr-CA');
    await screen.findAllByText('Ignorée');
    expect(filter().findTrigger().getElement().textContent).toBe('Ignorée');
  });
});
