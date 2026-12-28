// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * User Management's error sentences carry the server's text as `{error}`. Since PR 1's helpers came
 * in, that text goes through `getErrorMessage(err, intl)`: the generic error the server sends for an
 * unexpected failure is worded from the catalog, and any other text shows as it was sent.
 */
import React from 'react';
import { screen } from '@testing-library/react';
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
  versions: { versions: [{ versionName: 'default', isActive: true }], fetchVersions: () => {} },
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => stable.role }));
vi.mock('../../../contexts/app', () => ({ default: () => stable.app }));
vi.mock('../../../contexts/settings', () => ({ default: () => stable.settings }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => stable.versions }));

import UserManagementLayout from '../UserManagementLayout';

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const loadFailsWith = (sent: string) =>
  mockGraphql.mockImplementation(({ query }: { query: string }) => {
    if (query.includes('listUsers')) return Promise.reject(new Error(sent));
    if (query.includes('listTenants')) {
      return Promise.resolve({ data: { listTenants: { success: true, isolationMode: 'Off', grantSource: 'Manual', tenants: [] } } });
    }
    return Promise.resolve({ data: {} });
  });

beforeEach(() => {
  mockGraphql.mockReset();
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
});
afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe("User Management's error sentences in French (Canada)", () => {
  it("words the server's generic error from the catalog when the users cannot be loaded", async () => {
    const sent = 'An unexpected server error occurred. Request ID: r-3';
    loadFailsWith(sent);
    renderWithIntl(<UserManagementLayout />, FR);
    // The sentence and, inside it, the generic error, both from the catalog (the marked catalog marks a
    // message's own text, not its values); the request id as sent.
    const shown = await screen.findAllByText('⟦Failed to load users: ⟧⟦An unexpected server error occurred. Request ID: ⟧r-3', undefined, {
      timeout: 5000,
    });
    expect(shown.length).toBeGreaterThan(0);
  });

  it("shows any other server text as it was sent, inside the catalog's sentence", async () => {
    loadFailsWith('Throttled, try later.');
    renderWithIntl(<UserManagementLayout />, FR);
    const shown = await screen.findAllByText('⟦Failed to load users: ⟧Throttled, try later.', undefined, { timeout: 5000 });
    expect(shown.length).toBeGreaterThan(0);
  });
});
