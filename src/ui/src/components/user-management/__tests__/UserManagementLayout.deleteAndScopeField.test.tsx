// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Deleting a user asks in a dialog of the page, not in the browser's confirm(), and
 * each row's Delete button is named for its user. The configuration profile scope
 * field's placeholder says what an empty scope means only while it is empty: once a
 * profile is chosen it no longer reads "All profiles (unrestricted)" over the
 * profiles chosen beneath it.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));
// Every hook returns the SAME object on every call (see the scope refusal test).
const stable = vi.hoisted(() => ({
  role: { isAdmin: true, loading: false },
  app: { awsConfig: { region: 'us-east-1' } },
  settings: { settings: {} },
  versions: { versions: [{ versionName: 'acme-invoices' }, { versionName: 'globex_w2' }], fetchVersions: () => {} },
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => stable.role }));
vi.mock('../../../contexts/app', () => ({ default: () => stable.app }));
vi.mock('../../../contexts/settings', () => ({ default: () => stable.settings }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => stable.versions }));

import UserManagementLayout from '../UserManagementLayout';

const intl = { wrapper: ({ children }: { children: React.ReactNode }) => <IntlProvider locale="en">{children}</IntlProvider> };

const deleteCalls = () => mockGraphql.mock.calls.filter(([args]) => (args as { query: string }).query.includes('deleteUser'));

describe('UserManagementLayout delete and scope field', () => {
  beforeEach(() => {
    mockGraphql.mockReset();
    mockGraphql.mockImplementation(({ query }: { query: string }) => {
      if (query.includes('listUsers')) {
        return Promise.resolve({
          data: {
            listUsers: {
              users: [{ userId: 'u1', email: 'viewer@example.com', persona: 'Viewer', allowedConfigVersions: ['acme-invoices'] }],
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
    vi.restoreAllMocks();
  });

  it('asks in a dialog, deletes only on its Delete button, and never uses confirm()', async () => {
    const confirm = vi.spyOn(window, 'confirm');
    render(<UserManagementLayout />, intl);

    fireEvent.click(await screen.findByRole('button', { name: 'Delete viewer@example.com' }));
    const dialog = (await screen.findByText(/Delete the user viewer@example.com\?/)).closest('[role="dialog"]') as HTMLElement;
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(deleteCalls()).toHaveLength(0);

    fireEvent.click(await screen.findByRole('button', { name: 'Delete viewer@example.com' }));
    const again = (await screen.findByText(/Delete the user viewer@example.com\?/)).closest('[role="dialog"]') as HTMLElement;
    fireEvent.click(within(again).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(deleteCalls()).toHaveLength(1));
    expect((deleteCalls()[0][0] as { variables: unknown }).variables).toEqual({ userId: 'u1' });
    expect(confirm).not.toHaveBeenCalled();
  });

  it('keeps the dialog open, its Delete button loading, until the delete settles', async () => {
    const base = mockGraphql.getMockImplementation() as (args: { query: string }) => Promise<unknown>;
    let settle: (value: unknown) => void = () => undefined;
    mockGraphql.mockImplementation((args: { query: string }) =>
      args.query.includes('deleteUser') ? new Promise((resolve) => (settle = resolve)) : base(args),
    );
    render(<UserManagementLayout />, intl);
    fireEvent.click(await screen.findByRole('button', { name: 'Delete viewer@example.com' }));
    const text = await screen.findByText(/Delete the user viewer@example.com\?/);
    const dialog = text.closest('[role="dialog"]') as HTMLElement;
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(deleteCalls()).toHaveLength(1));
    const modal = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    expect(modal.findHeader().getElement().textContent).toBe('Delete user');
    expect(modal.findFooter()!.findAllButtons().at(-1)!.findLoadingIndicator()).not.toBeNull();
    // Cancel is off while the delete runs, so the dialog cannot be closed over it.
    expect(modal.findFooter()!.findAllButtons()[0].isDisabled()).toBe(true);

    settle({ data: {} });
    // Closed, it keeps its text while it fades (UserManagementLayout.dialogsClose.fr-CA.test.tsx).
    await waitFor(() => expect(modal.isVisible()).toBe(false));
  });

  it('does not show the empty-scope placeholder over the profiles chosen', async () => {
    render(<UserManagementLayout />, intl);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit scope' }));

    const scope = await waitFor(() => {
      const found = createWrapper(document.body)
        .findAllFormFields()
        .find((f) => f.findLabel()?.getElement().textContent === 'Configuration Profile Scope');
      expect(found).toBeTruthy();
      return found!;
    });
    const multiselect = scope.findControl()!.findMultiselect()!;
    await waitFor(() => expect(multiselect.findTokens()).toHaveLength(1));
    expect(multiselect.findTrigger().getElement().textContent).toBe('Choose more profiles');
    expect(multiselect.findToken(1)!.findDismiss().getElement().getAttribute('aria-label')).toBe('Remove acme-invoices');
  });
});
