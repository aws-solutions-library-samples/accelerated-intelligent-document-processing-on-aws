// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Sets page under `fr-CA`, rendered from the marked catalog: every text it shows
 * comes from the catalog, apart from fixture data (set names, ids, descriptions, patterns,
 * server reasons, a status or source this page does not know), the dates `Intl` formats
 * and Cloudscape's own French built-ins. Checked for the table with every badge,
 * status and version state, the Actions menu and its Add documents submenu, the failure
 * reason popover, the Edit Test Set and delete dialogs with their errors and outcomes, the
 * updated notice, the load error (which follows a switch to English), the loading state and
 * the empty table. The wizard, the generation dialog, the add-documents dialogs, the review
 * dialog and the label-accuracy column have their own files and tests and are stubbed here.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { formatDate } from '../../../i18n/format';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  deleteTestSets: 'deleteTestSets',
  getTestSets: 'getTestSets',
  estimateReviewEffort: 'estimateReviewEffort',
  getDraftLabelJob: 'getDraftLabelJob',
  updateTestSet: 'updateTestSet',
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: false, canWrite: true, loading: false }) }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => ({
  default: () => ({ available: false, getJobStatus: async () => null, listActiveJobs: async () => [] }),
}));
vi.mock('../GenerateSyntheticDataModal', () => ({ default: () => null }));
vi.mock('../CreateTestSetWizard', () => ({ default: () => null }));
vi.mock('../AddDocumentsModals', () => ({ default: () => null }));
vi.mock('../TestSetDetail', () => ({
  labelAccuracyLegendTrigger: { id: 'testStudio.testSetDetail.legendTrigger', defaultMessage: 'Est. label accuracy' },
  LabelAccuracyLegend: () => null,
  renderLabelAccuracy: () => null,
}));
vi.mock('../ReviewEffortModal', () => ({ default: () => null }));

// Imported after the mocks, which vitest hoists.
import TestSets from '../TestSets';

const CREATED = '2026-10-01T00:00:00+00:00';
const base = {
  description: '',
  filePattern: '',
  fileCount: 4,
  latestVersion: 1,
  activeReference: 1,
  labelState: 'labeled',
  status: 'COMPLETED',
  createdAt: CREATED,
};
const ROWS = [
  { ...base, id: 'invoices', name: 'Invoices', source: 'synthetic', documentClassType: 'SINGLE_CLASS', description: 'Q3 invoices' },
  {
    ...base,
    id: 'receipts',
    name: 'Receipts',
    source: 'uploaded',
    labelState: 'draft',
    documentClassType: 'MULTI_CLASS',
    latestVersion: 3,
  },
  {
    ...base,
    id: 'packets',
    name: 'Packets',
    source: 'mixed',
    labelState: 'unlabeled',
    documentClassType: 'PACKET_SPLITTING',
    activeReference: null,
  },
  {
    ...base,
    id: 'drafts',
    name: 'Drafts',
    source: 'bench',
    labelState: 'mystery',
    documentClassType: 'OTHER_TYPE',
    latestVersion: null,
    status: 'READY',
  },
  { ...base, id: 'running', name: 'Running', labelJobStatus: 'RUNNING', labelJobId: 'job-1', status: 'QUEUED', filePattern: 'inv-*.pdf' },
  {
    ...base,
    id: 'broken',
    name: 'Broken',
    labelJobStatus: 'FAILED',
    labelState: 'unlabeled',
    status: 'FAILED',
    error: 'No files in baseline/',
  },
  { ...base, id: 'plain-failed', name: 'Plain failed', status: 'FAILED' },
  { ...base, id: 'copying', name: 'Copying', status: 'COPYING' },
];
const SERVER_REASON = 'Denied by the server';

/** Fixture data, `Intl` output, the lead's label and Cloudscape's own French built-ins. */
const ALLOWED = [
  ...ROWS.flatMap((r) => [r.name, r.id, r.description, r.filePattern]).filter(Boolean),
  // A source, label state, class type and status this page does not know, shown as stored.
  'bench',
  'mystery',
  'OTHER_TYPE',
  'READY',
  'No files in baseline/',
  SERVER_REASON,
  formatDate(new Date(CREATED), 'fr-CA'),
  // Cloudscape's own French built-ins: Alert and status icons, the
  // table's selection labels and the "selected" label of a drop-down option.
  'Informations',
  'Avertissement',
  'Erreur',
  'Réussi',
  'En cours',
  "Ignorer l'alerte",
  'Sélectionné',
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const serve = (listings: (unknown[] | null | 'pending')[], replies: Record<string, unknown> = {}): void => {
  let call = 0;
  graphql.mockImplementation((args: { query: string }) => {
    if (args.query === 'getTestSets') {
      const listing = listings[Math.min(call, listings.length - 1)];
      call += 1;
      if (listing === 'pending') return new Promise(() => undefined);
      if (listing === null) return Promise.reject(new Error(SERVER_REASON));
      return Promise.resolve({ data: { getTestSets: listing } });
    }
    const reply = replies[args.query];
    if (reply instanceof Error) return Promise.reject(reply);
    return Promise.resolve({ data: { [args.query]: reply ?? null } });
  });
};

const renderPage = () =>
  renderWithIntl(
    <MemoryRouter>
      <TestSets />
    </MemoryRouter>,
    FR_CA,
  );

const outside = (root: Element = document.body, extra: string[] = []): string[] =>
  textOutsideCatalog(root, { allowed: [...ALLOWED, ...extra], attributes: ['aria-label'] });

const table = () => createWrapper(document.body).findTable()!;
const actions = () => createWrapper(document.body).findButtonDropdown()!;
const selectRow = (rowNumber: number): void => act(() => table().findRowSelectionArea(rowNumber)!.click());
const openDialog = (): HTMLElement =>
  [...document.querySelectorAll('[role="dialog"]')].find((d) => d.getAttribute('aria-modal') === 'true' || d.textContent) as HTMLElement;

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Test Sets page under fr-CA', () => {
  it('takes the table, every badge, status and version state, and the header from the catalog', async () => {
    serve([ROWS]);
    renderPage();
    await screen.findByText('Invoices');
    expect(screen.getByText(/⟦Synthetic⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Draft \(machine\)⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Multi Class⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦ \(no ref\)⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦· latest v⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦FAILED — why\?⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦COPYING⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);
  });

  it('takes the failure reason popover, the Actions menu and its Add documents submenu from the catalog', async () => {
    serve([ROWS]);
    renderPage();
    await screen.findByText('Invoices');
    fireEvent.click(screen.getByText(/⟦FAILED — why\?⟧/));
    await screen.findByText('No files in baseline/');
    expect(outside()).toEqual([]);

    selectRow(1);
    act(() => actions().openDropdown());
    act(() => actions().findExpandableCategoryById('add-docs')?.click());
    await screen.findByText(/⟦From a zip upload⟧/);
    expect(outside()).toEqual([]);
  });

  it('words a code that starts the failure reason, and leaves other reasons as sent', async () => {
    const coded = { ...ROWS[5], id: 'coded', name: 'Coded', error: 'INVALID_STATE: Set is copying' };
    serve([[coded]]);
    renderPage();
    await screen.findByText('Coded');
    fireEvent.click(screen.getByText(/⟦FAILED — why\?⟧/));
    await screen.findByText(/⟦INVALID_STATE: ⟧Set is copying/);
    expect(screen.queryByText('INVALID_STATE: Set is copying')).toBeNull();
  });

  it('leaves a coded failure reason as sent in English', async () => {
    serve([[{ ...ROWS[5], id: 'coded', name: 'Coded', error: 'INVALID_STATE: Set is copying' }]]);
    renderWithIntl(
      <MemoryRouter>
        <TestSets />
      </MemoryRouter>,
      { locale: 'en' },
    );
    await screen.findByText('Coded');
    fireEvent.click(screen.getByText('FAILED — why?'));
    await screen.findByText('INVALID_STATE: Set is copying');
  });

  it("shows the Files count with the language's digit grouping", async () => {
    serve([[{ ...ROWS[0], fileCount: 2000 }]]);
    const view = renderPage();
    await screen.findByText('Invoices');
    expect(screen.getByText(new Intl.NumberFormat('fr-CA').format(2000).replace(/\s/g, ' '))).toBeTruthy();
    expect(screen.queryByText('2000')).toBeNull();
    view.setLocale('en');
    await screen.findByText('2,000');
  });

  it('takes the Edit Test Set dialog, its errors and its outcome from the catalog', async () => {
    serve([ROWS], { updateTestSet: new Error(SERVER_REASON) });
    renderPage();
    await screen.findByText('Invoices');
    selectRow(1);
    act(() => actions().openDropdown());
    act(() => actions().findItemById('edit')!.click());
    await screen.findByText(/⟦Edit Test Set⟧/);
    const dialog = openDialog();
    const select = createWrapper(dialog).findSelect()!;
    act(() => select.openDropdown());
    expect(outside(dialog)).toEqual([]);
    act(() => select.selectOptionByValue('MULTI_CLASS'));
    fireEvent.change(within(dialog).getByPlaceholderText(/⟦Test set description⟧/), { target: { value: 'x'.repeat(501) } });
    await within(dialog).findByText(/⟦Description cannot exceed 500 characters⟧/);
    expect(outside(dialog, ['x'.repeat(501)])).toEqual([]);
    fireEvent.change(within(dialog).getByPlaceholderText(/⟦Test set description⟧/), { target: { value: 'New' } });
    await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: /⟦Save⟧/ })));
    await screen.findAllByText(/⟦Failed to update test set: ⟧/);
    expect(outside(document.body, ['New'])).toEqual([]);

    serve([ROWS], { updateTestSet: { ...ROWS[0], description: 'New' } });
    await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: /⟦Save⟧/ })));
    await screen.findByText(/⟦Successfully updated test set "⟧/);
    expect(outside(document.body, ['New'])).toEqual([]);
  });

  it('takes the delete dialog and its outcome from the catalog', async () => {
    serve([ROWS], { deleteTestSets: true });
    renderPage();
    await screen.findByText('Invoices');
    selectRow(1);
    selectRow(2);
    act(() => actions().openDropdown());
    act(() => actions().findItemById('delete')!.click());
    await screen.findByText(/⟦Are you sure you want to delete the following test sets\?⟧/);
    expect(outside()).toEqual([]);
    const confirm = screen.getAllByRole('button', { name: /⟦Delete⟧/ }).at(-1)!;
    await act(async () => confirm.click());
    await screen.findByText(/⟦Successfully deleted ⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the updated notice from the catalog when an update lands', async () => {
    const updating = { ...ROWS[0], status: 'UPDATING' };
    serve([[updating], [{ ...updating, status: 'COMPLETED', fileCount: 6 }]]);
    renderPage();
    await screen.findByText(/⟦Updating\.\.\.⟧/);
    expect(outside()).toEqual([]);
    // The page polls every 3 s while a set is in progress.
    await screen.findByText(/⟦" updated — now ⟧/, undefined, { timeout: 6000 });
    expect(outside()).toEqual([]);
  });

  it('takes the load error from the catalog, and follows a switch to English', async () => {
    serve([null]);
    const view = renderPage();
    await screen.findAllByText(/⟦Failed to load test sets: ⟧/);
    await screen.findByText(/⟦No test sets to display\.⟧/);
    expect(outside()).toEqual([]);
    view.setLocale('en');
    await screen.findAllByText(`Failed to load test sets: ${SERVER_REASON}`);
  });

  it('takes the loading state from the catalog', async () => {
    serve(['pending']);
    renderPage();
    await screen.findByText(/⟦Loading test sets\.\.\.⟧/);
    await waitFor(() => expect(outside()).toEqual([]));
  });
});
