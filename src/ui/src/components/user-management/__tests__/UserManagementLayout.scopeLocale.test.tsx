// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The configuration profile scope fields of the Create User and Edit scope dialogs after a
 * language switch: the profiles chosen stay chosen, and their tokens read as the list words them
 * now. The active profile's label (« {name} (actif) ») and the no-tenant marker's label are
 * catalog text, so tokens that kept the options they were chosen with would keep the old language.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper, { type MultiselectWrapper } from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog } from '../../../test-utils/markedCatalog';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));
// Every hook returns the SAME object on every call, or the page's load effect loops.
const stable = vi.hoisted(() => ({
  role: { isAdmin: true, loading: false },
  app: { awsConfig: { region: 'us-east-1' } },
  settings: { settings: {} },
  versions: {
    versions: [{ versionName: 'default', isActive: true }, { versionName: 'invoices' }],
    fetchVersions: () => {},
  },
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => stable.role }));
vi.mock('../../../contexts/app', () => ({ default: () => stable.app }));
vi.mock('../../../contexts/settings', () => ({ default: () => stable.settings }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => stable.versions }));

import UserManagementLayout from '../UserManagementLayout';
import { NO_TENANT_GRANTED } from '../../../hooks/use-tenants';

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

beforeEach(() => {
  mockGraphql.mockReset();
  mockGraphql.mockImplementation(({ query }: { query: string }) => {
    if (query.includes('listUsers')) {
      return Promise.resolve({
        data: {
          listUsers: {
            users: [
              { userId: 'u1', email: 'viewer@example.com', persona: 'Viewer', allowedConfigVersions: ['default', NO_TENANT_GRANTED] },
            ],
          },
        },
      });
    }
    if (query.includes('listTenants')) {
      return Promise.resolve({ data: { listTenants: { success: true, isolationMode: 'Off', grantSource: 'Manual', tenants: [] } } });
    }
    return Promise.resolve({ data: {} });
  });
});
afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const visibleModal = () =>
  createWrapper(document.body)
    .findAllModals()
    .find((modal) => modal.isVisible());
/** The page in French with its users listed and its buttons on (they are off while it loads). */
const loaded = async () => {
  await screen.findByText('viewer@example.com');
  await waitFor(() => expect(screen.getByRole('button', { name: '⟦Edit scope⟧' })).toBeEnabled(), { timeout: 5000 });
};
/**
 * Clicks the button `name` until a dialog shows. Once the catalog is in, the page loads its users
 * again and turns its buttons off meanwhile, so a click made just after the first load can be lost.
 */
const openWith = (name: string) =>
  waitFor(
    () => {
      if (!visibleModal()) fireEvent.click(screen.getAllByRole('button', { name })[0]);
      expect(visibleModal()).toBeDefined();
    },
    { timeout: 5000 },
  );
/** The scope Multiselect of the dialog just opened. */
const openMultiselect = () =>
  waitFor(
    () => {
      const modal = visibleModal();
      expect(modal).toBeDefined();
      return createWrapper(modal!.getElement()).findMultiselect()!;
    },
    { timeout: 5000 },
  );
const tokens = (multiselect: MultiselectWrapper) => multiselect.findTokens().map((token) => token.findLabel().getElement().textContent);

describe('the configuration profile scope fields, across a language switch', () => {
  it('words the profiles chosen in Edit scope as the list words them now', async () => {
    const view = renderWithIntl(<UserManagementLayout />, FR);
    await loaded();
    await openWith('⟦Edit scope⟧');
    const multiselect = await openMultiselect();
    await waitFor(() => expect(tokens(multiselect)).toEqual(['default⟦ (active)⟧', '⟦No tenant granted⟧']));

    view.setLocale('en');
    await waitFor(() => expect(tokens(multiselect)).toEqual(['default (active)', 'No tenant granted']));
  });

  it('words a profile chosen in Create User as the list words it now', async () => {
    const view = renderWithIntl(<UserManagementLayout />, FR);
    await loaded();
    await openWith('⟦Create User⟧');
    const multiselect = await openMultiselect();
    act(() => multiselect.openDropdown());
    await waitFor(() => expect(multiselect.findDropdown().findOptions()).toHaveLength(2));
    // The list is sorted by name: the active profile, default, comes first.
    act(() => multiselect.selectOption(1));
    expect(tokens(multiselect)).toEqual(['default⟦ (active)⟧']);

    view.setLocale('en');
    await waitFor(() => expect(tokens(multiselect)).toEqual(['default (active)']));
  });
});
