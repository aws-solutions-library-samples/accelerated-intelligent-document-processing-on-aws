// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * A test set's page under `fr-CA`, rendered from the marked catalog: every text it shows comes
 * from the catalog, apart from fixture data, the numbers, dates and percentages `Intl` formats,
 * Cloudscape's own French built-ins. Checked for the page loading, failing, empty
 * and with documents; a set in each status the publish guard words; the search, its count and
 * its empty state; the Add documents menu with and without the Test Set Generator extension
 * (the review stack does not have it), and the notices of an add, a generation, a removal, a
 * publish, a draft labeling job and a clear or reset; the Clear draft labels dialog with its
 * Advanced section; the confidence alerts popover; and the label-quality renderers the Test
 * Sets list uses.
 *
 * The three dialogs of this page (Generate draft labels, Publish version, Remove documents)
 * have their own fr-CA tests; here they are stand-ins that hand the page their callbacks. The
 * other screens it opens belong to other files and are stand-ins too: Review effort
 * (ReviewEffortModal.tsx), Generate synthetic data (GenerateSyntheticDataModal.tsx) and Add
 * documents (AddDocumentsModals.tsx).
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { formatDateTime } from '../../../i18n/format';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  role: { isAdmin: true, canWrite: true },
  generator: { available: false, getJobStatus: vi.fn() },
  settings: { settings: { TestSetBucket: '' } as Record<string, unknown> },
  /** The callbacks the page last handed each stand-in dialog. */
  dialogs: {} as Record<string, Record<string, unknown>>,
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => state.graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  getTestSetDocuments: 'getTestSetDocuments',
  getTestSetVersions: 'getTestSetVersions',
  generateDraftLabels: 'generateDraftLabels',
  getDraftLabelJob: 'getDraftLabelJob',
  clearDraftLabels: 'clearDraftLabels',
  publishTestSetVersion: 'publishTestSetVersion',
  resetTestSetLabels: 'resetTestSetLabels',
  removeDocumentsFromTestSet: 'removeDocumentsFromTestSet',
  getFilePresignedUrl: 'getFilePresignedUrl',
}));
vi.mock('../../../contexts/app', () => ({ default: () => ({ navigationOpen: false, setNavigationOpen: vi.fn() }) }));
vi.mock('../../../contexts/settings', () => ({ default: () => state.settings }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => state.role }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => state.generator }));
vi.mock('../../genaiidp-layout/navigation', () => ({ default: () => null }));

const { standIn } = vi.hoisted(() => ({
  standIn:
    (name: string) =>
    (props: Record<string, unknown>): null => {
      state.dialogs[name] = props;
      return null;
    },
}));
vi.mock('../GenerateDraftLabelsModal', () => ({ default: standIn('generateDraftLabels') }));
vi.mock('../PublishVersionModal', () => ({ default: standIn('publish') }));
vi.mock('../RemoveDocumentsModal', () => ({ default: standIn('remove') }));
vi.mock('../ReviewEffortModal', () => ({ default: standIn('reviewEffort') }));
vi.mock('../GenerateSyntheticDataModal', () => ({ default: standIn('generateSynthetic') }));
vi.mock('../AddDocumentsModals', () => ({ default: standIn('addDocuments') }));

import TestSetDetail, { LabelAccuracyLegend, renderAlertCount, renderLabelAccuracy, renderQualityTier } from '../TestSetDetail';

const SET_ID = 'invoices-2026';
const MODIFIED = '2026-09-01T12:00:00Z';
const DOCS = [
  {
    objectKey: 'alpha.pdf',
    inputKey: `${SET_ID}/input/alpha.pdf`,
    size: 512,
    lastModified: MODIFIED,
    sections: [{ sectionId: '1' }],
    labelSource: 'draft-machine',
    minConfidence: 0.42,
    confidenceThreshold: 0.8,
    alertCount: 3,
    fieldCount: 12,
  },
  {
    objectKey: 'beta.pdf',
    inputKey: `${SET_ID}/input/beta.pdf`,
    size: 4096,
    lastModified: MODIFIED,
    sections: [],
    labelSource: 'reviewed-human',
    minConfidence: 0.97,
    confidenceThreshold: null,
    alertCount: 0,
    fieldCount: 1,
  },
  {
    objectKey: 'gamma.png',
    inputKey: `${SET_ID}/input/gamma.png`,
    size: 3 * 1024 * 1024,
    lastModified: null,
    sections: [],
    labelSource: null,
    minConfidence: null,
    alertCount: null,
  },
  {
    objectKey: 'delta.pdf',
    inputKey: `${SET_ID}/input/delta.pdf`,
    size: null,
    lastModified: MODIFIED,
    sections: [],
    labelSource: 'uploaded',
    minConfidence: 0.85,
    alertCount: 1,
    fieldCount: 4,
  },
];

/** What the server answers for the documents read and for each mutation. */
const server = {
  documents: DOCS as unknown[],
  totalCount: 120 as number | null,
  status: 'COMPLETED' as string | null,
  matchCount: null as number | null,
  searchTruncated: false,
  nextToken: 'token-1' as string | null,
  activeLabelJobId: null as string | null,
  fail: new Set<string>(),
  pending: false,
  replies: {} as Record<string, unknown>,
};

const routeGraphql = ({ query, variables }: { query: string; variables?: Record<string, unknown> }) => {
  if (server.pending && query === 'getTestSetDocuments') return new Promise(() => undefined);
  if (server.fail.has(query) && server.replies[`${query}:reject`]) return Promise.reject(server.replies[`${query}:reject`]);
  if (server.fail.has(query)) return Promise.reject({ errors: [{ message: server.replies[`${query}:error`] ?? '' }] });
  if (query === 'getTestSetDocuments') {
    if (variables?.limit === 1)
      return Promise.resolve({ data: { getTestSetDocuments: { totalCount: server.replies.arrivedSize ?? server.totalCount } } });
    return Promise.resolve({
      data: {
        getTestSetDocuments: {
          documents: server.documents,
          totalCount: server.totalCount,
          status: server.status,
          matchCount: variables?.search ? server.matchCount : null,
          searchTruncated: variables?.search ? server.searchTruncated : false,
          nextToken: server.nextToken,
          activeLabelJobId: server.activeLabelJobId,
        },
      },
    });
  }
  return Promise.resolve({ data: { [query]: server.replies[query] ?? null } });
};

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

/** Fixture data and `Intl` output the page shows as they are. */
const ALLOWED = [
  SET_ID,
  ...DOCS.map((d) => d.objectKey),
  formatDateTime(new Date(MODIFIED), 'fr-CA'),
  // Cloudscape's own French built-ins: the Alert status icons and dismiss button, the
  // breadcrumb's path button, and the pagination controls.
  'Afficher le chemin',
  'Page précédente',
  'Page suivante',
  // (Cloudscape puts a no-break space after "Page".)
  'Page\u00a01 de toutes les pages',
  'Page\u00a02 de toutes les pages',
  // The search box's clear button.
  'Effacer',
  'Informations',
  'Avertissement',
  'Erreur',
  'Réussi',
  "Ignorer l'alerte",
];

const renderPage = async () => {
  const view = renderWithIntl(
    <MemoryRouter initialEntries={[`/test-studio/sets/${SET_ID}`]}>
      <Routes>
        <Route path="/test-studio/sets/:testSetId" element={<TestSetDetail />} />
      </Routes>
    </MemoryRouter>,
    FR_CA,
  );
  // Cloudscape's French built-ins load after the first render, apart from the catalog, and in a loaded run (two
  // workers, every file) they can take longer than waitFor's default second: wait for the breadcrumb's French path
  // button, which the page draws in every state, before any check.
  await waitFor(() => expect(document.body.innerHTML).toContain('Afficher le chemin'), { timeout: 5000 });
  return view;
};

const outside = (allowed: readonly string[] = []) =>
  textOutsideCatalog(document.body, { allowed: [...ALLOWED, ...allowed], attributes: ['aria-label', 'title'] });

const waitForRows = async () => {
  await screen.findByText('alpha.pdf');
  await screen.findByText(/⟦Documents⟧/);
};

const button = (name: RegExp) => screen.getByRole('button', { name });

beforeEach(() => {
  state.graphql.mockReset();
  state.graphql.mockImplementation(routeGraphql);
  state.role = { isAdmin: true, canWrite: true };
  state.generator = { available: false, getJobStatus: vi.fn() };
  state.settings = { settings: { TestSetBucket: '' } };
  state.dialogs = {};
  Object.assign(server, {
    documents: DOCS,
    totalCount: 120,
    status: 'COMPLETED',
    matchCount: null,
    searchTruncated: false,
    nextToken: 'token-1',
    activeLabelJobId: null,
    fail: new Set<string>(),
    pending: false,
    replies: {},
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe("a test set's page under fr-CA", () => {
  it('takes the page, its table and its notes from the catalog while loading', async () => {
    server.pending = true;
    await renderPage();
    // Found once in the table and, once Cloudscape's live region has caught up, once more in that region.
    expect((await screen.findAllByText(/⟦Loading documents⟧/)).length).toBeGreaterThan(0);
    expect(screen.getByText(/⟦Test Set: ⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the load error from the catalog', async () => {
    server.fail.add('getTestSetDocuments');
    await renderPage();
    await screen.findByText(/⟦Failed to load test set documents/);
    expect(outside()).toEqual([]);
  });

  it('takes the empty state of an empty set from the catalog', async () => {
    server.documents = [];
    server.totalCount = 0;
    server.nextToken = null;
    await renderPage();
    await screen.findByText(/⟦This test set has no documents\. Use Add documents/);
    expect(screen.getByText(/⟦No documents⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the documents table, its columns, counts and notes from the catalog', async () => {
    await renderPage();
    await waitForRows();
    // A page of a larger set: the "of" count and the sorting note; confidence scores: the alerts note.
    expect(screen.getByText(/⟦\(⟧4⟦ of ⟧120⟦\)⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Sorting orders this page, not the whole set\.⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦ of ⟧12⟦ fields⟧/)).toBeInTheDocument();
    expect(outside(['42,0\u00a0%', '97,0\u00a0%', '85,0\u00a0%'].concat(percentages()))).toEqual([]);
  });

  it('takes the count of a set shown whole from the catalog', async () => {
    server.totalCount = 4;
    server.nextToken = null;
    await renderPage();
    await waitForRows();
    expect(screen.getByText(/⟦\(⟧4⟦\)⟧/)).toBeInTheDocument();
    expect(outside(percentages())).toEqual([]);
  });

  it('takes the confidence alerts popover from the catalog, for a configured and the default threshold', async () => {
    await renderPage();
    await waitForRows();
    fireEvent.click(screen.getByText(/⟦ of ⟧12⟦ fields⟧/));
    await screen.findByText(/⟦Lowest field confidence: ⟧/);
    await screen.findByText(/⟦Alerts count fields below their configured threshold \(⟧/);
    expect(outside(percentages())).toEqual([]);
    fireEvent.click(screen.getByText(/⟦None of ⟧/));
    await screen.findByText(/⟦Alerts count fields below the default 80% threshold\.⟧/);
    expect(outside(percentages())).toEqual([]);
  });

  it('takes the search, its counts, its notes and its empty state from the catalog', async () => {
    await renderPage();
    await waitForRows();
    server.matchCount = 73;
    server.searchTruncated = false;
    const filter = createWrapper(document.body).findTable()!.findTextFilter()!.findInput();
    act(() => filter.setInputValue('alp'));
    await screen.findByText(/⟦\(⟧4⟦ of ⟧73⟦ matching⟧⟦\)⟧/);
    expect(screen.getByText(/⟦Sorting orders this page of matches, not all of them\.⟧/)).toBeInTheDocument();
    expect(outside(percentages().concat('alp'))).toEqual([]);

    server.searchTruncated = true;
    act(() => filter.setInputValue('alph'));
    await screen.findByText(/⟦\(⟧4⟦ of ⟧73⟦\+ matching\)⟧/);
    expect(screen.getByText(/⟦This set is too large to search in full/)).toBeInTheDocument();
    expect(outside(percentages().concat('alph'))).toEqual([]);

    server.matchCount = 4;
    act(() => filter.setInputValue('alpha'));
    await screen.findByText(/⟦\(⟧4⟦\+ matching\)⟧/);
    server.searchTruncated = false;
    act(() => filter.setInputValue('alpha.'));
    await screen.findByText(/⟦\(⟧4⟦ matching⟧⟦\)⟧/);

    server.documents = [];
    server.matchCount = 0;
    act(() => filter.setInputValue('zzz'));
    await screen.findByText(/⟦No document in this test set matches "⟧zzz/);
    expect(outside(['zzz'])).toEqual([]);
  });

  it('takes the Add documents menu from the catalog, without the generator extension and for a non-admin', async () => {
    state.role = { isAdmin: false, canWrite: true };
    await renderPage();
    await waitForRows();
    const menu = createWrapper(document.body).findTable()!.findHeaderSlot()!.findButtonDropdown()!;
    act(() => menu.findNativeButton().click());
    expect(await screen.findByText(/⟦From processed documents⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Generate synthetic documents⟧/)).toBeInTheDocument();
    // The disabled items say why on hover.
    const pattern = menu.findItemById('add-pattern')!.getElement();
    fireEvent.mouseEnter(pattern);
    fireEvent.focus(pattern);
    await waitFor(() => expect(document.body.textContent).toMatch(/⟦Administrators only⟧/));
    expect(outside(percentages())).toEqual([]);
    const generate = menu.findItemById('add-generate')!.getElement();
    fireEvent.mouseEnter(generate);
    fireEvent.focus(generate);
    await waitFor(() => expect(document.body.textContent).toMatch(/⟦Install the Test Set Generator extension/));
    expect(outside(percentages())).toEqual([]);
  });

  it('says from the catalog why a user who cannot write may not generate, with the generator extension', async () => {
    state.generator = { available: true, getJobStatus: vi.fn() };
    state.role = { isAdmin: true, canWrite: false };
    await renderPage();
    await waitForRows();
    const menu = createWrapper(document.body).findTable()!.findHeaderSlot()!.findButtonDropdown()!;
    act(() => menu.findNativeButton().click());
    const item = menu.findItemById('add-generate')!.getElement();
    fireEvent.mouseEnter(item);
    fireEvent.focus(item);
    await waitFor(() => expect(document.body.textContent).toMatch(/⟦Admins and Authors only⟧/));
    expect(outside(percentages())).toEqual([]);
  });

  it('takes the generator path from the catalog: the menu item, and the notices of a generation', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    state.generator = { available: true, getJobStatus: vi.fn() };
    await renderPage();
    await waitForRows();
    const menu = createWrapper(document.body).findTable()!.findHeaderSlot()!.findButtonDropdown()!;
    act(() => menu.findNativeButton().click());
    expect(await screen.findByText(/⟦Generate synthetic documents⟧/)).toBeInTheDocument();
    expect(outside(percentages())).toEqual([]);
    act(() => menu.findItemById('add-generate')!.click());
    expect(state.dialogs.generateSynthetic?.visible).toBe(true);

    const started = state.dialogs.generateSynthetic.onStarted as (jobId: string) => void;
    act(() => started('job-1'));
    await screen.findByText(/⟦Generating documents into this set\. They appear here/);
    expect(outside(percentages())).toEqual([]);

    state.generator.getJobStatus.mockResolvedValue({ status: 'RUNNING', statusMessage: 'Rendering page 3' });
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await screen.findByText(/⟦Generating documents into this set: ⟧Rendering page 3/);
    expect(outside(percentages().concat('Rendering page 3'))).toEqual([]);

    state.generator.getJobStatus.mockResolvedValue({ status: 'FAILED', errorMessage: '' });
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await screen.findByText(/⟦Generation failed: ⟧⟦unknown error⟧/);
    expect(outside(percentages())).toEqual([]);

    act(() => started('job-2'));
    state.generator.getJobStatus.mockResolvedValue({ status: 'COMPLETED' });
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await screen.findByText(/⟦Generation complete/);
    expect(outside(percentages())).toEqual([]);
  });

  it('takes the notices of an add from the catalog: submitted, arriving and still adding', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderPage();
    await waitForRows();
    const menu = createWrapper(document.body).findTable()!.findHeaderSlot()!.findButtonDropdown()!;
    act(() => menu.findNativeButton().click());
    act(() => menu.findItemById('add-upload')!.click());
    expect(state.dialogs.addDocuments?.mode).toBe('upload');
    const submitted = state.dialogs.addDocuments.onSubmitted as (r: { message: string }) => void;
    // The dialog's own summary sentence is AddDocumentsModals' text (PR 1), passed through.
    act(() => submitted({ message: 'Adding 2 documents.' }));
    await screen.findByText(/⟦ This list refreshes when they arrive\.⟧/);
    expect(outside(percentages().concat('Adding 2 documents.'))).toEqual([]);

    server.replies.arrivedSize = 122;
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await screen.findByText(/⟦Documents are arriving — this set now has ⟧122⟦ documents⟧/);
    expect(outside(percentages())).toEqual([]);

    server.replies.arrivedSize = 120;
    act(() => submitted({ message: 'Adding 2 documents.' }));
    await act(() => vi.advanceTimersByTimeAsync(2 * 60 * 1000 + 5000));
    await screen.findByText(/⟦Still adding documents/);
    expect(outside(percentages())).toEqual([]);
  });

  it('takes the removal notices and error from the catalog, and the Remove tooltip', async () => {
    await renderPage();
    await waitForRows();
    expect(screen.getByTitle(/⟦Select documents to remove⟧/)).toBeInTheDocument();
    const table = createWrapper(document.body).findTable()!;
    act(() => table.findRowSelectionArea(1)!.click());
    act(() => table.findRowSelectionArea(2)!.click());
    fireEvent.click(button(/⟦Remove⟧/));
    expect(state.dialogs.remove?.visible).toBe(true);
    await act(async () => (state.dialogs.remove.onConfirm as () => Promise<void>)());
    await screen.findByText(/⟦Removed ⟧2⟦ documents⟧/);
    expect(outside(percentages())).toEqual([]);

    await waitForRows();
    act(() => table.findRowSelectionArea(1)!.click());
    server.fail.add('removeDocumentsFromTestSet');
    server.replies['removeDocumentsFromTestSet:error'] = 'Access denied';
    await act(async () => (state.dialogs.remove.onConfirm as () => Promise<void>)());
    await screen.findByText(/⟦Could not remove the documents: ⟧/);
    expect(outside(percentages().concat('Access denied'))).toEqual([]);
  });

  it('takes the publish notices and every reason the Publish button gives from the catalog', async () => {
    await renderPage();
    await waitForRows();
    server.replies.getTestSetVersions = [{ version: 2 }];
    fireEvent.click(button(/⟦Publish version⟧/));
    await waitFor(() => expect(state.dialogs.publish?.latestVersion).toBe(2));
    server.replies.publishTestSetVersion = { version: 3, activeReference: 3 };
    await act(async () => (state.dialogs.publish.onConfirm as (i: unknown) => Promise<void>)({ setAsActiveReference: true }));
    await screen.findByText(/⟦Published version ⟧3⟦ and made it this set's active reference\.⟧/);
    server.replies.publishTestSetVersion = { version: 4, activeReference: 3 };
    await act(async () => (state.dialogs.publish.onConfirm as (i: unknown) => Promise<void>)({ setAsActiveReference: false }));
    await screen.findByText(/⟦Published version ⟧4⟦\. The set's active reference is unchanged\.⟧/);
    expect(outside(percentages())).toEqual([]);
  });

  it.each([
    ['QUEUED', /⟦This test set is ⟧⟦queued⟧⟦\. Wait for it/],
    ['COPYING', /⟦This test set is ⟧⟦copying⟧/],
    ['GENERATING', /⟦This test set is ⟧⟦generating⟧/],
    ['UPDATING', /⟦This test set is ⟧⟦updating⟧/],
    ['READY', /⟦This test set is ⟧ready⟦\. Wait for it/],
    ['FAILED', /⟦This test set failed to build/],
  ])('says why a set in status %s cannot be published, from the catalog', async (status, reason) => {
    server.status = status;
    await renderPage();
    await waitForRows();
    const publish = button(/⟦Publish version⟧/);
    fireEvent.mouseEnter(publish);
    fireEvent.focus(publish);
    await waitFor(() => expect(document.body.textContent).toMatch(reason));
    // A stored status this page does not know is shown as stored, lowercased.
    expect(outside(percentages().concat('ready'))).toEqual([]);
  });

  it('takes the draft labeling banners and errors from the catalog', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderPage();
    await waitForRows();
    fireEvent.click(button(/⟦Generate draft labels⟧/));
    expect(state.dialogs.generateDraftLabels?.visible).toBe(true);
    const submit = () => act(async () => (state.dialogs.generateDraftLabels.onSubmit as () => Promise<void>)());

    server.fail.add('generateDraftLabels');
    await submit();
    await screen.findByText(/⟦Failed to start draft labeling/);
    expect(outside(percentages())).toEqual([]);
    server.fail.delete('generateDraftLabels');

    server.replies.generateDraftLabels = { jobId: 'j1', status: 'RUNNING', total: 10, labeled: 1, skippedAlreadyLabeled: 2 };
    await submit();
    await screen.findByText(/⟦Draft labeling in progress — ⟧1⟦ of ⟧10⟦ documents⟧⟦ labeled\./);
    expect(screen.getByText(/⟦Skipping ⟧2⟦ documents that already have ground truth⟧/)).toBeInTheDocument();
    act(() => createWrapper(document.body).findTable()!.findRowSelectionArea(1)!.click());
    expect(screen.getByTitle(/⟦Wait for draft labeling to finish⟧/)).toBeInTheDocument();
    fireEvent.mouseEnter(button(/⟦Publish version⟧/));
    expect(outside(percentages())).toEqual([]);

    server.replies.getDraftLabelJob = { jobId: 'j1', status: 'COMPLETED', total: 10, labeled: 8, skippedAlreadyLabeled: 2 };
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await screen.findByText(/⟦Draft labeling complete — ⟧8⟦ documents⟧⟦ labeled, ⟧2⟦ skipped/);
    expect(outside(percentages())).toEqual([]);

    server.replies.generateDraftLabels = { jobId: 'j2', status: 'RUNNING', total: 1, labeled: 0, skippedAlreadyLabeled: 0 };
    await submit();
    server.replies.getDraftLabelJob = { jobId: 'j2', status: 'COMPLETED', total: 1, labeled: 1, skippedAlreadyLabeled: 0 };
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await screen.findByText(/⟦Draft labeling complete — ⟧1⟦ document⟧⟦ labeled\. Review/);
    expect(outside(percentages())).toEqual([]);

    // A failed job's error ("Draft labeling failed: …" / "Draft labeling failed.") is not checked
    // here: the poll that reports the failure also refetches the documents, and the refetch clears
    // the page's error at once, so the page never shows it (an existing behaviour of the page).
  });

  it('shows the server text of a failed draft labeling start, and only that text', async () => {
    await renderPage();
    await waitForRows();
    fireEvent.click(button(/⟦Generate draft labels⟧/));
    const submit = () => act(async () => (state.dialogs.generateDraftLabels.onSubmit as () => Promise<void>)());
    server.fail.add('generateDraftLabels');

    // An Amplify rejection: the server's message.
    server.replies['generateDraftLabels:error'] = 'Model access denied';
    await submit();
    expect(await screen.findByText('Model access denied')).toBeInTheDocument();

    // An Error that also carries `errors`: the alert shows the server's message, not the Error's own.
    server.replies['generateDraftLabels:reject'] = Object.assign(new Error('Network error'), {
      errors: [{ message: 'No documents to label' }],
    });
    await submit();
    expect(await screen.findByText('No documents to label')).toBeInTheDocument();
    expect(screen.queryByText('Network error')).toBeNull();

    // A coded message is worded through the catalog.
    server.replies['generateDraftLabels:reject'] = { errors: [{ message: 'ALREADY_REVIEWED: nothing to do' }] };
    await submit();
    expect(await screen.findByText(/⟦ALREADY_REVIEWED: ⟧nothing to do/)).toBeInTheDocument();

    // No message: the page's own sentence.
    delete server.replies['generateDraftLabels:reject'];
    server.replies['generateDraftLabels:error'] = '';
    await submit();
    await screen.findByText(/⟦Failed to start draft labeling/);
    expect(screen.queryByText(/ALREADY_REVIEWED/)).toBeNull();
  });

  it('takes the Clear draft labels dialog, its Advanced section and its outcomes from the catalog', async () => {
    await renderPage();
    await waitForRows();
    fireEvent.click(button(/⟦Clear draft labels⟧/));
    const dialog = (await screen.findByText(/⟦Deletes every machine-generated draft label/)).closest('[role="dialog"]') as HTMLElement;
    expect(within(dialog).getByText(/Draft \(machine\)/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByText(/⟦Advanced⟧/));
    await within(dialog).findByText(/⟦Reset all labels, including reviewed ones⟧/);
    expect(within(dialog).getByText(/⟦There is no undo/)).toBeInTheDocument();
    expect(textOutsideCatalog(dialog, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);

    // Each failure, then each outcome with the page's own sentence (the server sent none).
    server.fail.add('clearDraftLabels');
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Delete draft labels⟧/ }));
    await screen.findByText(/⟦Failed to clear draft labels/);
    server.fail.add('resetTestSetLabels');
    fireEvent.click(button(/⟦Clear draft labels⟧/));
    fireEvent.change(within(dialog).getByPlaceholderText(SET_ID), { target: { value: SET_ID } });
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Reset all labels⟧/ }));
    await screen.findByText(/⟦Failed to reset labels/);
    expect(outside(percentages())).toEqual([]);

    server.fail.clear();
    fireEvent.click(button(/⟦Clear draft labels⟧/));
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Delete draft labels⟧/ }));
    await screen.findByText(/⟦Draft labels cleared\.⟧⟦ Generate draft labels again/);
    expect(outside(percentages())).toEqual([]);

    fireEvent.click(button(/⟦Clear draft labels⟧/));
    fireEvent.change(within(dialog).getByPlaceholderText(SET_ID), { target: { value: SET_ID } });
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Reset all labels⟧/ }));
    await screen.findByText(/⟦All labels reset\.⟧/);
    expect(outside(percentages())).toEqual([]);
  });

  it('keeps the server summary of a clear as the server sent it, inside the catalog sentence', async () => {
    await renderPage();
    await waitForRows();
    server.replies.clearDraftLabels = { lastAddResult: 'Cleared 3 draft labels.' };
    fireEvent.click(button(/⟦Clear draft labels⟧/));
    const dialog = (await screen.findByText(/⟦Deletes every machine-generated/)).closest('[role="dialog"]') as HTMLElement;
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Delete draft labels⟧/ }));
    await screen.findByText(/Cleared 3 draft labels\.⟦ Generate draft labels again/);
    expect(outside(percentages().concat('Cleared 3 draft labels.'))).toEqual([]);
  });

  it('takes the thumbnail column from the catalog when the set bucket is known', async () => {
    state.settings = { settings: { TestSetBucket: 'test-set-bucket' } };
    // jsdom has no IntersectionObserver; the thumbnails wait for one before they load.
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        observe() {}
        disconnect() {}
      },
    );
    await renderPage();
    await waitForRows();
    expect(screen.getByText(/⟦Preview⟧/)).toBeInTheDocument();
    expect(outside(percentages())).toEqual([]);
  });
});

describe('the label-quality renderers under fr-CA', () => {
  it('take the tiers, the figure and the legend from the catalog', async () => {
    const view = renderWithIntl(
      <>
        {renderQualityTier('gold', 'measured on this set', 0.982)}
        {renderQualityTier('silver', null, null)}
        {renderQualityTier('bronze', null, 0.761)}
        {renderQualityTier('unrated', 'no ranking', 0.5)}
        {renderLabelAccuracy(null, 'labeled')}
        {renderLabelAccuracy(null, 'draft')}
        {renderLabelAccuracy(null, 'labeled', true)}
        <LabelAccuracyLegend />
      </>,
      FR_CA,
    );
    await screen.findByText(/⟦Gold⟧/);
    expect(screen.getAllByText(/⟦Not rated⟧/)).toHaveLength(2);
    expect(screen.getByText(/⟦Not assessed yet⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Estimating⟧/)).toBeInTheDocument();
    const allowed = ['98,2\u00a0%', '76,1\u00a0%', '98,2\u202f%', '76,1\u202f%'];
    expect(textOutsideCatalog(view.container, { allowed, attributes: ['aria-label'] })).toEqual([]);

    fireEvent.click(screen.getByText(/⟦Est\. label accuracy⟧/));
    await screen.findByText(/⟦Estimated label accuracy⟧/);
    fireEvent.click(screen.getByText(/⟦Ground truth⟧/));
    await screen.findByText(/⟦No accuracy estimate was returned/);
    // The second Not rated is the unrated tier, whose popover holds the reason.
    fireEvent.click(screen.getAllByText(/⟦Not rated⟧/)[1]);
    await screen.findByText('no ranking');
    expect(
      textOutsideCatalog(document.body, { allowed: [...allowed, 'no ranking', 'measured on this set'], attributes: ['aria-label'] }),
    ).toEqual([]);
  });

  it('shows a tier the estimator does not name as stored, capitalised', async () => {
    renderWithIntl(<>{renderQualityTier('platinum', null, null)}</>, FR_CA);
    await screen.findByText('Platinum');
  });

  it('formats the alert count in the locale for the annotation screen too', async () => {
    renderWithIntl(<>{renderAlertCount(1234, 2000, 0.5, 0.8, 'fr-CA')}</>, FR_CA);
    await screen.findByText(/⟦ of ⟧/);
    expect(document.body.textContent).toMatch(/1\s234⟦ of ⟧2\s000⟦ fields⟧⟦ flagged⟧/);
  });
});

/** Percentages as `Intl` formats them for fr-CA, for the confidence cells and their popovers. */
function percentages(): string[] {
  const fr = new Intl.NumberFormat('fr-CA', { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const whole = new Intl.NumberFormat('fr-CA', { style: 'percent', maximumFractionDigits: 0 });
  return [0.42, 0.97, 0.85, 0.5].map((v) => fr.format(v)).concat([0.8].map((v) => whole.format(v)));
}
