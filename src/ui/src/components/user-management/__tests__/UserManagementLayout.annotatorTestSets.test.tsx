// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * An Annotator's test sets are optional (#2863).
 *
 * An Annotator works the Production review queues that list them in Eligible
 * Annotators, which depends only on the Cognito group and the queue's list, not on
 * `allowedTestSets`. So the page must create an Annotator with no test set, and save
 * an Annotator's scope once every set is cleared, showing a note instead of an error.
 * The server denies an Annotator with no test set every set, so neither path widens
 * access.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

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

const NOTE = /With no test set, this annotator can open no test set and works only the Production review queues/;
const OLD_REFUSAL = /Assign at least one test set/;

const ANNOTATOR = { userId: 'u1', email: 'annotator@example.com', persona: 'Annotator', allowedTestSets: ['set-a'] };

let users: (typeof ANNOTATOR)[] = [ANNOTATOR];

const callsFor = (field: string) => mockGraphql.mock.calls.filter(([args]) => String(args.query).includes(field));

describe('UserManagementLayout Annotator test sets', () => {
  beforeEach(() => {
    users = [ANNOTATOR];
    mockGraphql.mockReset();
    mockGraphql.mockImplementation(({ query }: { query: string }) => {
      if (query.includes('listUsers')) return Promise.resolve({ data: { listUsers: { users } } });
      if (query.includes('listTenants')) {
        return Promise.resolve({ data: { listTenants: { success: true, isolationMode: 'Off', grantSource: 'Manual', tenants: [] } } });
      }
      // A deployment with no test sets: the selector has nothing to offer.
      if (query.includes('getTestSets')) return Promise.resolve({ data: { getTestSets: [] } });
      if (query.includes('createUser')) return Promise.resolve({ data: { createUser: { userId: 'u2' } } });
      if (query.includes('updateUser')) return Promise.resolve({ data: { updateUser: ANNOTATOR } });
      return Promise.resolve({ data: {} });
    });
  });

  it('creates an Annotator with no test set', async () => {
    render(<UserManagementLayout />, intl);
    await screen.findByText('annotator@example.com');
    fireEvent.click(screen.getAllByRole('button', { name: 'Create User' })[0]);

    // The modal renders in a portal, so the wrapper starts at the document body.
    const page = createWrapper(document.body);
    page.findInput()!.setInputValue('new.annotator@example.com');
    const role = page.findSelect()!;
    role.openDropdown();
    role.selectOptionByValue('Annotator');

    expect(await screen.findByText(NOTE)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Create User' }).at(-1)!);

    await waitFor(() => expect(callsFor('createUser')).toHaveLength(1));
    const { variables } = callsFor('createUser')[0][0];
    expect(variables).toMatchObject({ email: 'new.annotator@example.com', persona: 'Annotator' });
    expect(variables.allowedTestSets).toBeUndefined();
    expect(screen.queryByText(OLD_REFUSAL)).not.toBeInTheDocument();
  });

  it('saves the scope of an Annotator with no test set, sending the cleared axis', async () => {
    users = [{ ...ANNOTATOR, allowedTestSets: [] }];
    render(<UserManagementLayout />, intl);
    await screen.findByText('annotator@example.com');
    await waitFor(() => expect(callsFor('listTenants').length).toBeGreaterThan(0));
    fireEvent.click(await screen.findByRole('button', { name: 'Edit scope' }));

    expect(await screen.findByText(NOTE)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Save Scope' }));

    await waitFor(() => expect(callsFor('updateUser')).toHaveLength(1));
    // null on the test-set axis removes allowedTestSets; the server then denies every set.
    expect(callsFor('updateUser')[0][0].variables).toMatchObject({ userId: 'u1', allowedTestSets: null });
    expect(screen.queryByText(OLD_REFUSAL)).not.toBeInTheDocument();
  });

  it('shows no note once a test set is assigned', async () => {
    render(<UserManagementLayout />, intl);
    await screen.findByText('annotator@example.com');
    fireEvent.click(await screen.findByRole('button', { name: 'Edit scope' }));
    expect(await screen.findByText('Assigned test sets')).toBeInTheDocument();
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  });
});
