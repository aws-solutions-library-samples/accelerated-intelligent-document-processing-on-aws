// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * User Management's Delete user and Edit scope dialogs keep their text while they close, under
 * `fr-CA`: the user and the scope they show stay until the next open, as the Custom Models and
 * Prefix Mappings delete dialogs do. Emptied on close, the delete question vanished and the Edit
 * scope title lost the user's address for as long as the dialog faded.
 */
import React from 'react';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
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
  versions: { versions: [{ versionName: 'acme-invoices' }], fetchVersions: () => {} },
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => stable.role }));
vi.mock('../../../contexts/app', () => ({ default: () => stable.app }));
vi.mock('../../../contexts/settings', () => ({ default: () => stable.settings }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => stable.versions }));

import UserManagementLayout from '../UserManagementLayout';

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const EMAIL = 'viewer@example.com';

beforeEach(() => {
  mockGraphql.mockReset();
  mockGraphql.mockImplementation(({ query }: { query: string }) => {
    if (query.includes('listUsers')) {
      return Promise.resolve({
        data: { listUsers: { users: [{ userId: 'u1', email: EMAIL, persona: 'Viewer', allowedConfigVersions: ['acme-invoices'] }] } },
      });
    }
    if (query.includes('listTenants')) {
      return Promise.resolve({ data: { listTenants: { success: true, isolationMode: 'Off', grantSource: 'Manual', tenants: [] } } });
    }
    return Promise.resolve({ data: {} });
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

/** The Cloudscape modal whose header reads `header`. */
const modalHeaded = (header: RegExp) => {
  const modal = createWrapper(document.body)
    .findAllModals()
    .find((m) => header.test(m.findHeader().getElement().textContent ?? ''));
  if (!modal) throw new Error(`no modal headed ${header}`);
  return modal;
};

/**
 * Clicks the row button `name` until the dialog headed `header` shows. Once the catalog is in, the
 * page loads its users again and draws the rows anew, so a click can land on a row that is gone.
 */
const openDialog = (name: string, header: RegExp) =>
  waitFor(
    () => {
      if (!modalHeaded(header).isVisible()) fireEvent.click(screen.getByRole('button', { name }));
      expect(modalHeaded(header).isVisible()).toBe(true);
    },
    { timeout: 5000 },
  );

/** The modal headed `header`, once it has started closing. */
const closedModal = async (header: RegExp) => {
  await waitFor(() => expect(modalHeaded(header).isVisible()).toBe(false));
  return modalHeaded(header);
};

describe("User Management's dialogs under fr-CA, while they close", () => {
  it('keeps the question and the address in the Delete user dialog once the delete is done', async () => {
    renderWithIntl(<UserManagementLayout />, FR);
    await openDialog(`⟦Delete ⟧${EMAIL}`, /⟦Delete user⟧/);
    const question = await screen.findByText(`⟦Delete the user ⟧${EMAIL}⟦? They can no longer sign in. This cannot be undone.⟧`);
    fireEvent.click(within(question.closest('[role="dialog"]') as HTMLElement).getByRole('button', { name: '⟦Delete⟧' }));
    const modal = await closedModal(/⟦Delete user⟧/);
    // Emptied on close, the dialog faded out with no question in it.
    expect(modal.findContent().getElement().textContent).toBe(
      `⟦Delete the user ⟧${EMAIL}⟦? They can no longer sign in. This cannot be undone.⟧`,
    );
  });

  it("keeps the user's address in the Edit scope title and the profile chosen once Cancel closes it", async () => {
    renderWithIntl(<UserManagementLayout />, FR);
    await openDialog('⟦Edit scope⟧', /⟦Edit access scope — ⟧/);
    const title = await screen.findByText(`⟦Edit access scope — ⟧${EMAIL}`);
    const dialog = title.closest('[role="dialog"]') as HTMLElement;
    await within(dialog).findByText('acme-invoices');
    fireEvent.click(within(dialog).getByRole('button', { name: '⟦Cancel⟧' }));
    const modal = await closedModal(/⟦Edit access scope — ⟧/);
    // Emptied on close, the title read « … — » with no address, and the profile token went.
    expect(modal.findHeader().getElement().textContent).toBe(`⟦Edit access scope — ⟧${EMAIL}`);
    expect(modal.findContent().getElement().textContent).toContain('acme-invoices');
  });
});
