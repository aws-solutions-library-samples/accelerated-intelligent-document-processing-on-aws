// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Document List's attribute filter (#1851). What has to hold: it is offered
 * only to the groups `lookupDocumentsByAttribute` accepts and only when the stack
 * indexes a key; it sends the value typed as chosen (text "42" and the number 42
 * are different values); it narrows the loaded list to exactly the documents the
 * API returned, never adding one; it reads every page up to its bound; and its
 * loading, empty and error states show. The contexts and the API client are
 * mocked; the table, the filter and the hook are real.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { graphqlMock, documentsRef, roleRef } = vi.hoisted(() => ({
  graphqlMock: vi.fn(),
  documentsRef: { current: [] as Record<string, unknown>[] },
  roleRef: { current: {} as Record<string, boolean> },
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: graphqlMock }) }));
vi.mock('../../../api/auth-session', () => ({
  fetchSharedAuthSession: () => Promise.resolve({ tokens: { idToken: { payload: { 'cognito:username': 'admin' } } } }),
}));
vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  useNavigate: () => vi.fn(),
}));
vi.mock('../../../graphql/generated', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../graphql/generated')>()),
  listIndexedAttributeKeys: 'listIndexedAttributeKeys',
  lookupDocumentsByAttribute: 'lookupDocumentsByAttribute',
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: {} }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ currentCredentials: null }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => roleRef.current }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../CircuitBreakerBadge', () => ({ default: () => <span /> }));
vi.mock('../../common/ReprocessDocumentModal', () => ({ default: () => null }));
vi.mock('../../../contexts/documents', () => ({
  default: () => ({
    documents: documentsRef.current,
    isDocumentsListLoading: false,
    hasListBeenLoaded: true,
    setIsDocumentsListLoading: vi.fn(),
    setPeriodsToLoad: vi.fn(),
    setSelectedItems: vi.fn(),
    setToolsOpen: vi.fn(),
    periodsToLoad: 1,
    customDateRange: null,
    setCustomDateRange: vi.fn(),
    documentView: 'PRODUCTION',
    setDocumentView: vi.fn(),
    latestTruncated: false,
    getDocumentDetailsFromIds: vi.fn(),
    deleteDocuments: vi.fn(),
    reprocessDocuments: vi.fn(),
    abortWorkflows: vi.fn(),
  }),
}));

import DocumentList from '../DocumentList';
import { MAX_LOOKUP_PAGES } from '../../../hooks/use-attribute-lookup';

const VIEWER = { isViewer: true, isReviewerOnly: false, canWrite: false, canReview: false, canWorkReviewQueues: false };
const REVIEWER_ONLY = { isReviewer: true, isReviewerOnly: true, canWrite: false, canReview: true, canWorkReviewQueues: true };

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const doc = (ObjectKey: string) => ({
  ObjectKey,
  ObjectStatus: 'COMPLETED',
  InitialEventTime: '2026-10-01T00:00:00Z',
  ConfigVersion: 'lending',
});

type Call = { query: string; variables?: Record<string, unknown> };
let keys: string[];
let pages: { documents: { ObjectKey: string }[]; nextToken: string | null }[];
let lookupFails: boolean;

const calls = (query: string): Call[] => graphqlMock.mock.calls.map(([c]) => c as Call).filter((c) => c.query === query);

const rowKeys = () =>
  createWrapper()
    .findTable()!
    .findRows()
    .map((r) => r.getElement().textContent ?? '');

// The filter's key and type selectors, in that order.
const filterSelects = () => createWrapper().findAllSelects();
const valueInput = () =>
  createWrapper()
    .findAllInputs()
    .find((i) => i.findNativeInput().getElement().placeholder === 'Value')!;

const applyFilter = async (key: string, value: string, type?: 'number' | 'boolean') => {
  await waitFor(() => expect(filterSelects().length).toBeGreaterThanOrEqual(2));
  const [keySelect, typeSelect] = filterSelects();
  act(() => keySelect.openDropdown());
  act(() => keySelect.selectOptionByValue(key));
  if (type) {
    act(() => typeSelect.openDropdown());
    act(() => typeSelect.selectOptionByValue(type));
  }
  act(() => valueInput().setInputValue(value));
  fireEvent.click(screen.getByRole('button', { name: 'Filter' }));
};

beforeEach(() => {
  graphqlMock.mockReset();
  localStorage.clear();
  roleRef.current = VIEWER;
  documentsRef.current = [doc('acme-1.pdf'), doc('acme-2.pdf'), doc('other.pdf')];
  keys = ['account_id'];
  lookupFails = false;
  pages = [{ documents: [{ ObjectKey: 'acme-1.pdf' }, { ObjectKey: 'acme-2.pdf' }, { ObjectKey: 'old.pdf' }], nextToken: null }];
  graphqlMock.mockImplementation(async ({ query, variables }: Call) => {
    if (query === 'listIndexedAttributeKeys') return { data: { listIndexedAttributeKeys: { keys } } };
    if (query === 'lookupDocumentsByAttribute') {
      if (lookupFails) throw new Error('Unauthorized');
      const index = variables?.nextToken ? Number(variables.nextToken) : 0;
      return { data: { lookupDocumentsByAttribute: pages[index] } };
    }
    throw new Error(`unexpected ${query}`);
  });
});

describe('DocumentList attribute filter', () => {
  it('narrows the list to the documents the lookup returned, and counts the ones not loaded', async () => {
    render(<DocumentList />, { wrapper: English });
    await applyFilter('account_id', 'ACME');

    await waitFor(() => expect(rowKeys()).toHaveLength(2));
    expect(rowKeys().join(' ')).toContain('acme-1.pdf');
    expect(rowKeys().join(' ')).not.toContain('other.pdf');
    // A returned key the loaded period does not hold is counted, never shown.
    expect(rowKeys().join(' ')).not.toContain('old.pdf');
    expect(screen.getByText(/1 matching document is outside the loaded time period/)).toBeInTheDocument();
    expect(screen.getByText('Showing documents whose attribute account_id is ACME.')).toBeInTheDocument();

    const [lookup] = calls('lookupDocumentsByAttribute');
    expect(lookup.variables).toMatchObject({ key: 'account_id', value: '"ACME"', limit: 100 });
  });

  it('sends a number typed as a number, not as text', async () => {
    render(<DocumentList />, { wrapper: English });
    await applyFilter('account_id', '42', 'number');
    await waitFor(() => expect(calls('lookupDocumentsByAttribute')).toHaveLength(1));
    expect(calls('lookupDocumentsByAttribute')[0].variables?.value).toBe('42');
  });

  it('reads every page, and stops at its bound with a note', async () => {
    pages = Array.from({ length: MAX_LOOKUP_PAGES + 2 }, (_, i) => ({
      documents: i === 1 ? [{ ObjectKey: 'acme-2.pdf' }] : [],
      nextToken: String(i + 1),
    }));
    render(<DocumentList />, { wrapper: English });
    await applyFilter('account_id', 'ACME');

    await waitFor(() => expect(rowKeys()).toHaveLength(1));
    expect(rowKeys()[0]).toContain('acme-2.pdf');
    expect(calls('lookupDocumentsByAttribute')).toHaveLength(MAX_LOOKUP_PAGES);
    expect(calls('lookupDocumentsByAttribute')[1].variables?.nextToken).toBe('1');
    expect(screen.getByText(/Only the first 1,000 matches were read/)).toBeInTheDocument();
  });

  it('shows an empty state with a way back when nothing loaded matches', async () => {
    pages = [{ documents: [], nextToken: null }];
    render(<DocumentList />, { wrapper: English });
    await applyFilter('account_id', 'nobody');

    await waitFor(() => expect(screen.getByText('No matching documents')).toBeInTheDocument());
    const clears = screen.getAllByRole('button', { name: 'Clear attribute filter' });
    fireEvent.click(clears[clears.length - 1]);
    await waitFor(() => expect(rowKeys()).toHaveLength(3));
  });

  it('shows an error and leaves the list as it was when the lookup fails', async () => {
    lookupFails = true;
    render(<DocumentList />, { wrapper: English });
    await applyFilter('account_id', 'ACME');

    await waitFor(() => expect(screen.getByText('The attribute lookup failed. Try again.')).toBeInTheDocument());
    expect(rowKeys()).toHaveLength(3);
  });

  it('is not offered when the stack indexes no key', async () => {
    keys = [];
    render(<DocumentList />, { wrapper: English });
    await waitFor(() => expect(calls('listIndexedAttributeKeys')).toHaveLength(1));
    expect(screen.queryByPlaceholderText('Value')).toBeNull();
  });

  it('is not offered, and nothing is asked for, for a group the lookup API refuses', async () => {
    roleRef.current = REVIEWER_ONLY;
    render(<DocumentList />, { wrapper: English });
    await waitFor(() => expect(createWrapper().findTable()).not.toBeNull());
    expect(screen.queryByPlaceholderText('Value')).toBeNull();
    expect(calls('listIndexedAttributeKeys')).toHaveLength(0);
    expect(calls('lookupDocumentsByAttribute')).toHaveLength(0);
  });
});
