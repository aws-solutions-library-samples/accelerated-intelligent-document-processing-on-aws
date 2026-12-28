// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Run Test Set form under `fr-CA`, rendered from the marked catalog: every text it shows
 * comes from the catalog, its Test set version options, the default context and the error of a
 * start that returned no run included, apart from the sets', versions' and profiles' own names.
 */

import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  startTestRun: 'startTestRun',
  getTestSets: 'getTestSets',
  getTestSetVersions: 'getTestSetVersions',
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'lending', isActive: true }],
    loading: false,
    getVersionOptions: () => [{ label: 'lending', value: 'lending' }],
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: true }) }));
// The revision picker is components/common's, with tests of its own.
vi.mock('../../common/ConfigRevisionSelector', () => ({ default: () => null }));

import TestRunner from '../TestRunner';

const SET = { id: 'set-1', name: 'invoices', filePattern: '*.pdf', fileCount: 4, status: 'COMPLETED' };

const routeGraphql = ({ query }: { query: string }) => {
  if (query === 'getTestSets') return Promise.resolve({ data: { getTestSets: [SET] } });
  if (query === 'getTestSetVersions') {
    return Promise.resolve({
      data: {
        getTestSetVersions: [
          { version: 3, label: 'first pass', hasStoredLabels: false },
          { version: 2, label: 'reviewed', hasStoredLabels: true },
        ],
      },
    });
  }
  // A start the server answered with no run.
  return Promise.resolve({ data: { startTestRun: null } });
};

/** The sets', versions' and profile's names. */
const ALLOWED = [
  'invoices',
  '*.pdf',
  'first pass',
  'reviewed',
  'lending',
  // Cloudscape's own French built-ins: a select's selected-option label, the error alert's icon
  // and its dismiss button.
  'Sélectionné',
  'Erreur',
  "Ignorer l'alerte",
];

describe('the Run Test Set form under fr-CA', () => {
  it('takes every text from the catalog, the version options and a failed start included', async () => {
    graphql.mockImplementation(routeGraphql);
    const { container } = renderWithIntl(<TestRunner onTestStart={vi.fn()} onTestComplete={vi.fn()} activeTestRuns={[]} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await waitFor(() => expect(graphql).toHaveBeenCalledWith({ query: 'getTestSets' }));

    // Pick the set, then open the Test set version field.
    const wrapper = createWrapper(container);
    const [setSelect] = wrapper.findAllSelects();
    act(() => setSelect.openDropdown());
    act(() => setSelect.selectOptionByValue('set-1'));
    await waitFor(() => expect(graphql).toHaveBeenCalledWith({ query: 'getTestSetVersions', variables: { testSetId: 'set-1' } }));
    const versionSelect = wrapper.findAllSelects().find((s) => s.getElement().textContent?.includes('⟦Current labels⟧'));
    if (!versionSelect) throw new Error('no Test set version field');
    act(() => versionSelect.openDropdown());
    expect(container.textContent).toContain('⟦No stored labels — a run pinned here scores the current labels⟧');
    expect(container.textContent).toContain('⟦v⟧3');
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
    act(() => versionSelect.closeDropdown());

    // The default context is the catalog's, with the set, its pattern, the version and the count filled in.
    expect(wrapper.findTextarea()?.getTextareaValue()).toBe('⟦Test set: ⟧invoices (*.pdf)⟦ using version (⟧lending⟦) with ⟧4⟦ files⟧');

    // Start the run: the server answers with no run.
    const run = wrapper.findAllButtons().find((b) => b.getElement().textContent?.includes('⟦Run Test⟧'));
    if (!run) throw new Error('no Run Test button');
    fireEvent.click(run.getElement());
    expect(await screen.findByText('⟦No response data from startTestRun mutation⟧')).toBeTruthy();
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });
});
