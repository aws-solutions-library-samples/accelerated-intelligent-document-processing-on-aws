// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Test sets of a user who holds Annotator alongside a higher role (#2896).
 *
 * `persona` is the highest role a user holds, so a Reviewer who is also in the
 * Annotator group reads as a Reviewer, while the server scopes their test-set access
 * by `allowedTestSets`. The page showed and edited that axis only for the exact
 * persona `Annotator`, so those grants were invisible. `listUsers` now reports
 * `isAnnotator`, and the page shows the axis whenever the user holds the role.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';

import { testSetScopeApplies } from '../testSetScope';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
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

const intl = { wrapper: ({ children }: { children: React.ReactNode }) => <IntlProvider locale="en">{children}</IntlProvider> };

interface ListedUser {
  userId: string;
  email: string;
  persona: string;
  allowedTestSets?: string[] | null;
  isAnnotator?: boolean | null;
}

const REVIEWER_ANNOTATOR: ListedUser = {
  userId: 'u1',
  email: 'both@example.com',
  persona: 'Reviewer',
  allowedTestSets: ['set-a'],
  isAnnotator: true,
};

let users: ListedUser[] = [REVIEWER_ANNOTATOR];

const callsFor = (field: string) => mockGraphql.mock.calls.filter(([args]) => String(args.query).includes(field));

const rowOf = async (email: string) => {
  const cell = await screen.findByText(email);
  return cell.closest('tr') as HTMLElement;
};

describe('testSetScopeApplies', () => {
  it.each([
    ['an Annotator', { persona: 'Annotator' }, true],
    ['a Reviewer who is also an Annotator', { persona: 'Reviewer', isAnnotator: true }, true],
    ['a Reviewer who is not', { persona: 'Reviewer', isAnnotator: false, allowedTestSets: ['set-a'] }, false],
    ['a Reviewer of unknown membership with a granted set', { persona: 'Reviewer', allowedTestSets: ['set-a'] }, true],
    ['a Reviewer of unknown membership with none', { persona: 'Reviewer', isAnnotator: null }, false],
    ['an Author who is also an Annotator (never test-set scoped)', { persona: 'Author', isAnnotator: true }, false],
    ['an Admin who is also an Annotator (never test-set scoped)', { persona: 'Admin', isAnnotator: true }, false],
  ])('%s -> %s', (_label, user, expected) => {
    expect(testSetScopeApplies(user)).toBe(expected);
  });
});

describe('UserManagementLayout, Annotator held alongside a higher role', () => {
  beforeEach(() => {
    users = [REVIEWER_ANNOTATOR];
    mockGraphql.mockReset();
    mockGraphql.mockImplementation(({ query }: { query: string }) => {
      if (query.includes('listUsers')) return Promise.resolve({ data: { listUsers: { users } } });
      if (query.includes('listTenants')) {
        return Promise.resolve({ data: { listTenants: { success: true, isolationMode: 'Off', grantSource: 'Manual', tenants: [] } } });
      }
      if (query.includes('getTestSets')) return Promise.resolve({ data: { getTestSets: [{ id: 'set-a', name: 'set-a' }] } });
      if (query.includes('updateUser')) return Promise.resolve({ data: { updateUser: REVIEWER_ANNOTATOR } });
      return Promise.resolve({ data: {} });
    });
  });

  it('shows the test sets granted to a Reviewer who is also an Annotator', async () => {
    render(<UserManagementLayout />, intl);
    const row = await rowOf('both@example.com');
    expect(within(row).getByText('set-a')).toBeInTheDocument();
  });

  it('edits them, sending the test-set axis', async () => {
    render(<UserManagementLayout />, intl);
    await screen.findByText('both@example.com');
    await waitFor(() => expect(callsFor('listTenants').length).toBeGreaterThan(0));
    fireEvent.click(await screen.findByRole('button', { name: 'Edit scope' }));

    expect(await screen.findByText('Assigned test sets')).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Save Scope' }));

    await waitFor(() => expect(callsFor('updateUser')).toHaveLength(1));
    expect(callsFor('updateUser')[0][0].variables).toMatchObject({ userId: 'u1', allowedTestSets: ['set-a'] });
  });

  it('leaves the axis out for a Reviewer who is not an Annotator', async () => {
    users = [{ ...REVIEWER_ANNOTATOR, isAnnotator: false }];
    render(<UserManagementLayout />, intl);
    await screen.findByText('both@example.com');
    await waitFor(() => expect(callsFor('listTenants').length).toBeGreaterThan(0));
    fireEvent.click(await screen.findByRole('button', { name: 'Edit scope' }));
    const save = await screen.findByRole('button', { name: 'Save Scope' });
    expect(screen.queryByText('Assigned test sets')).not.toBeInTheDocument();
    fireEvent.click(save);

    await waitFor(() => expect(callsFor('updateUser')).toHaveLength(1));
    expect(callsFor('updateUser')[0][0].variables).not.toHaveProperty('allowedTestSets');
  });
});
