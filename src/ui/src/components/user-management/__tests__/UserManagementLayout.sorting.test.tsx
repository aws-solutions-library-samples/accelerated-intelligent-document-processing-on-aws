// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Users table's headers sort it. They were drawn as sortable, but the table wired no
 * sorting, so a click changed nothing. The Role column sorts by the role as it is shown: in
 * French (Canada), with the real catalog, a Viewer ("Lecteur") comes before a Reviewer
 * ("Réviseur"), where the stored group names put them the other way round.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, render, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));
// Every hook returns the SAME object on every call, or the page's load effect loops.
const stable = vi.hoisted(() => ({
  role: { isAdmin: true, loading: false },
  app: { awsConfig: { region: 'us-east-1' } },
  settings: { settings: {} },
  versions: { versions: [], fetchVersions: () => {} },
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => stable.role }));
vi.mock('../../../contexts/app', () => ({ default: () => stable.app }));
vi.mock('../../../contexts/settings', () => ({ default: () => stable.settings }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => stable.versions }));

import UserManagementLayout from '../UserManagementLayout';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

// Listed in the order neither column wants, so an unsorted table fails every expectation.
const USERS = [
  { userId: 'u1', email: 'reviewer@example.com', persona: 'Reviewer', status: 'active', createdAt: '2026-01-02T00:00:00.000Z' },
  { userId: 'u2', email: 'viewer@example.com', persona: 'Viewer', status: 'active', createdAt: '2026-01-01T00:00:00.000Z' },
  { userId: 'u3', email: 'author@example.com', persona: 'Author', status: 'active', createdAt: '2026-01-03T00:00:00.000Z' },
];

// Columns: Email, Role, ...
const EMAIL = 1;
const ROLE = 2;

beforeEach(() => {
  mockGraphql.mockReset();
  mockGraphql.mockImplementation(({ query }: { query: string }) => {
    if (query.includes('listUsers')) return Promise.resolve({ data: { listUsers: { users: USERS } } });
    if (query.includes('listTenants')) {
      return Promise.resolve({ data: { listTenants: { success: true, isolationMode: 'Off', grantSource: 'Manual', tenants: [] } } });
    }
    return Promise.resolve({ data: {} });
  });
});

const renderUsers = async (locale: string, messages?: Record<string, string>) => {
  render(
    <IntlProvider locale={locale} defaultLocale="en" messages={messages}>
      <UserManagementLayout />
    </IntlProvider>,
  );
  await screen.findByText('viewer@example.com');
  return createWrapper().findTable()!;
};

const emails = (table: NonNullable<ReturnType<ReturnType<typeof createWrapper>['findTable']>>) =>
  table.findRows().map((row) => row.getElement().querySelector('td')?.textContent);

describe('UserManagementLayout table sorting', () => {
  it('keeps the order listUsers returns until a header is clicked', async () => {
    const table = await renderUsers('en');
    expect(emails(table)).toEqual(['reviewer@example.com', 'viewer@example.com', 'author@example.com']);
  });

  it('sorts by email when the Email header is clicked, both ways', async () => {
    const table = await renderUsers('en');
    act(() => table.findColumnSortingArea(EMAIL)!.click());
    expect(emails(table)).toEqual(['author@example.com', 'reviewer@example.com', 'viewer@example.com']);
    act(() => table.findColumnSortingArea(EMAIL)!.click());
    expect(emails(table)).toEqual(['viewer@example.com', 'reviewer@example.com', 'author@example.com']);
  });

  it('sorts the Role column by the role shown, in French (Canada)', async () => {
    const table = await renderUsers('fr-CA', FR_CA);
    act(() => table.findColumnSortingArea(ROLE)!.click());
    // Auteur, Lecteur, Réviseur; by group name it would be Author, Reviewer, Viewer.
    expect(emails(table)).toEqual(['author@example.com', 'viewer@example.com', 'reviewer@example.com']);
  });
});
