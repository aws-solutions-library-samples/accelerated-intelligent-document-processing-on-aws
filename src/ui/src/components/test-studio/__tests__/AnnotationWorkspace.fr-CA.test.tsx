// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * A test set's queue page (AnnotationWorkspace) under `fr-CA`, rendered from the marked
 * catalog: every text it shows comes from the catalog, apart from fixture data (the set's
 * name, document names, email addresses, a server's error text), numbers `Intl` formats, and
 * Cloudscape's own French built-ins. Checked for the page in each state (loading, the three
 * load errors, empty, filtered-empty, the reviewed-hidden hint, a stale `?v=` link, an open
 * draft with its `vN → vM` badge, draft labeling and summaries in progress, no access, no
 * bucket), the row actions menu, the delete dialog, and each bulk action with its notice and
 * its error.
 *
 * TestSetDetail's cell renderers belong to another screen and are mocked to fixture text;
 * the Assign and queue-settings dialogs are other files and are stubbed.
 */
import React from 'react';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  getAnnotationQueue: 'getAnnotationQueue',
  estimateReviewEffort: 'estimateReviewEffort',
  removeDocumentsFromTestSet: 'removeDocumentsFromTestSet',
}));

const notices = vi.hoisted(() => ({ setErrorMessage: vi.fn(), setSuccessMessage: vi.fn() }));
vi.mock('../../../contexts/app', () => ({ default: () => notices }));

const settingsState = vi.hoisted(() => ({ settings: { TestSetBucket: 'test-set-bucket' } as Record<string, unknown> }));
vi.mock('../../../contexts/settings', () => ({ default: () => settingsState }));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));

const roleState = vi.hoisted(() => ({
  canAnnotate: true,
  isAdmin: true,
  isAnnotatorOnly: false,
  canWorkTestSetQueues: true,
  loading: false,
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => roleState }));

const assignment = vi.hoisted(() => ({
  assignTestSetDocuments: vi.fn(),
  claimTestSetDocument: vi.fn(),
  listAnnotatorEmails: vi.fn(),
  listTestSetQueues: vi.fn(),
  unassignTestSetDocuments: vi.fn(),
}));
vi.mock('../../review-queues/reviewer-assignment', () => assignment);

// Another screen's renderers, shown here as fixture text.
vi.mock('../TestSetDetail', () => ({
  renderLabelSource: (source?: string | null) => <span>{source ?? 'unlabeled-fixture'}</span>,
  renderAlertCount: (count?: number | null) => String(count ?? 0),
}));
// Other files' dialogs: the Assign dialog confirms with a fixed address.
vi.mock('../../review-queues/AssignModal', () => ({
  default: ({ visible, onConfirm }: { visible: boolean; onConfirm: (email: string) => void }) =>
    visible ? (
      <button type="button" onClick={() => onConfirm('ann@example.com')}>
        assign-stub
      </button>
    ) : null,
}));
vi.mock('../../review-queues/QueueDefinitionModal', () => ({ default: () => null }));

import AnnotationWorkspace from '../AnnotationWorkspace';

const DOC = (objectKey: string, extra: Record<string, unknown> = {}) => ({
  objectKey,
  inputKey: `input/${objectKey}`,
  reviewObjectKey: `review/${objectKey}`,
  minConfidence: 0.5,
  confidenceThreshold: 0.8,
  alertCount: 3,
  documentClasses: ['Invoice'],
  fieldCount: 10,
  labelSource: 'draft-machine',
  sectionCount: 1,
  sections: [],
  assignedTo: null,
  assignedAt: null,
  reviewedSections: [],
  skipped: false,
  claimedBy: null,
  claimedByMe: false,
  leaseExpiresAt: null,
  reviewStatus: null,
  reviewed: false,
  available: true,
  ...extra,
});

const OPEN = DOC('open.pdf');
const HELD = DOC('held.pdf', { assignedTo: 'ann@example.com' });
const DONE = DOC('done.pdf', { reviewed: true });

const queueOf = (extra: Record<string, unknown> = {}) => ({
  testSetId: 'ts1',
  name: 'Invoices set',
  claimLeaseMinutes: 60,
  releaseReasons: [],
  summaryStatus: 'READY',
  summaryCount: 3,
  totalDocs: 3,
  inspectedDocs: 2,
  reviewedDocs: 1,
  completedDocs: 1,
  remainingDocs: 2,
  claimedByOthers: 0,
  nextObjectKey: null,
  labelJobStatus: null,
  labelJobLabeled: null,
  labelJobTotal: null,
  draftVersion: 2,
  baseVersion: 1,
  documents: [OPEN, HELD, DONE],
  ...extra,
});

const IMPACT = {
  baselineError: 0.2,
  residualError: 0.05,
  estimateConfidence: 'partially-measured',
  qualityTier: null,
  qualityTierReason: null,
  calibration: { totalObservations: 1234 },
};

let queueReply: () => Promise<unknown>;
let impactReply: () => Promise<unknown>;

const route = ({ query }: { query: string }) => {
  if (query === 'getAnnotationQueue') return queueReply();
  if (query === 'estimateReviewEffort') return impactReply();
  return Promise.resolve({ data: {} });
};

/** Fixture data and `Intl` output the page shows as they are, and Cloudscape's own French. */
const ALLOWED = [
  'Invoices set',
  // The set's id, the title until its name has loaded.
  'ts1',
  'open.pdf',
  'held.pdf',
  'done.pdf',
  'ann@example.com',
  'draft-machine',
  'assign-stub',
  // Cloudscape's own French built-ins: the Alert status icons' labels, the Modal close
  // button and the table's selection and loading announcements.
  'Informations',
  'Avertissement',
  'Erreur',
  'Réussi',
  'Succès',
  'Fermer le modal',
  'Chargement',
  // The search box's clear button.
  'Effacer',
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const renderPage = (search = '') =>
  renderWithIntl(
    <MemoryRouter initialEntries={[`/review-queues/test-sets/ts1${search}`]}>
      <Routes>
        <Route path="/review-queues/test-sets/:testSetId" element={<AnnotationWorkspace />} />
      </Routes>
    </MemoryRouter>,
    FR_CA,
  );

const outside = (root: Element, extra: string[] = []) =>
  textOutsideCatalog(root, { allowed: [...ALLOWED, ...extra], attributes: ['aria-label'] });

/** A notice text with the catalog's marked runs and the given fixture values removed still holds no letter. */
const noticeOutsideCatalog = (text: string, values: string[] = []): string => {
  let rest = text.replace(/⟦[^⟦⟧]*⟧/g, ' ');
  for (const value of values) rest = rest.split(value).join(' ');
  return /\p{L}/u.test(rest) ? text : '';
};

const lastCall = (fn: ReturnType<typeof vi.fn>): string => String(fn.mock.calls.at(-1)?.[0] ?? '');

beforeEach(() => {
  Object.assign(roleState, { canAnnotate: true, isAdmin: true, isAnnotatorOnly: false, canWorkTestSetQueues: true, loading: false });
  settingsState.settings = { TestSetBucket: 'test-set-bucket' };
  queueReply = () => Promise.resolve({ data: { getAnnotationQueue: queueOf() } });
  impactReply = () => Promise.resolve({ data: { estimateReviewEffort: IMPACT } });
  graphql.mockReset();
  graphql.mockImplementation(route);
  notices.setErrorMessage.mockReset();
  notices.setSuccessMessage.mockReset();
  for (const fn of Object.values(assignment)) fn.mockReset();
  assignment.listTestSetQueues.mockResolvedValue([{ id: 'ts1', name: 'Invoices set', eligibleAnnotators: ['ann@example.com'] }]);
  assignment.listAnnotatorEmails.mockResolvedValue(['ann@example.com']);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the test set queue page under fr-CA', () => {
  it('takes the page, its key metrics, its stale-link warning and its draft badge from the catalog', async () => {
    const { container } = renderPage('?v=1');
    await screen.findByText(/⟦Test set: ⟧Invoices set/);
    await screen.findByText(/⟦measurements — partially measured on this set⟧/);
    expect(screen.getByText(/⟦This link refers to version ⟧1⟦, which is closed⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Ordering covers the ⟧2⟦ documents examined so far/)).toBeInTheDocument();
    expect(screen.getByText(/⟦ after the recommended review⟧/)).toBeInTheDocument();
    expect(screen.getByText('⟦v⟧1⟦ → v⟧2')).toBeInTheDocument();
    expect(outside(container)).toEqual([]);

    // The badge's hover text.
    fireEvent.click(screen.getByText('⟦v⟧1⟦ → v⟧2'));
    await screen.findByText(/⟦Corrections go into version v⟧2/);
    expect(outside(container)).toEqual([]);
  });

  it('takes the stale-link warning without the copy hint from the catalog, for an Annotator', async () => {
    Object.assign(roleState, { isAdmin: false, isAnnotatorOnly: true });
    const { container } = renderPage('?v=1');
    await screen.findByText(/⟦That version has been published/);
    expect(screen.queryByText(/Use Copy queue link/)).toBeNull();
    expect(outside(container)).toEqual([]);
  });

  it('takes the loading state from the catalog', async () => {
    queueReply = () => new Promise(() => {});
    const { container } = renderPage();
    await screen.findByText('⟦Loading the queue…⟧');
    expect(outside(container)).toEqual([]);
  });

  it('takes each load error from the catalog, with the server text as it was sent', async () => {
    queueReply = () => Promise.resolve({ data: { getAnnotationQueue: null } });
    const missing = renderPage();
    await screen.findByText('⟦The annotation queue could not be loaded.⟧');
    expect(outside(missing.container)).toEqual([]);
    missing.unmount();

    queueReply = () => Promise.reject({ errors: [{ errorType: 'Unauthorized', message: 'nope' }] });
    const denied = renderPage();
    await screen.findByText(/⟦You do not have access to this test set/);
    expect(outside(denied.container)).toEqual([]);
    denied.unmount();

    queueReply = () => Promise.reject(new Error('Server exploded'));
    const failed = renderPage();
    await screen.findByText(/⟦load the annotation queue⟧/);
    expect(screen.getByText(/Server exploded/)).toBeInTheDocument();
    expect(outside(failed.container, ['Server exploded'])).toEqual([]);
  });

  it('takes the queue-complete state from the catalog', async () => {
    queueReply = () => Promise.resolve({ data: { getAnnotationQueue: queueOf({ documents: [] }) } });
    const { container } = renderPage();
    await screen.findByText('⟦Queue complete⟧');
    expect(screen.getByRole('button', { name: '⟦Show reviewed documents⟧' })).toBeInTheDocument();
    expect(outside(container)).toEqual([]);
  });

  it('takes the filtered-empty state, the search count and the reviewed-hidden hint from the catalog', async () => {
    queueReply = () => Promise.resolve({ data: { getAnnotationQueue: queueOf({ documents: [DONE, HELD] }) } });
    const { container } = renderPage();
    await screen.findByText(/⟦No documents match this filter/);
    expect(outside(container)).toEqual([]);

    fireEvent.change(screen.getByPlaceholderText('⟦Find a document⟧'), { target: { value: 'zzz' } });
    await screen.findByText(/⟦No document matches "⟧zzz/);
    expect(screen.getByText('⟦Reviewed documents are hidden — show them to search those too.⟧')).toBeInTheDocument();
    // French puts 0 in `one`, so the marked English shows its `one` branch here.
    expect(container.textContent).toContain('0⟦ match⟧');
    expect(outside(container, ['zzz'])).toEqual([]);
  });

  it('takes the no-documents state from the catalog', async () => {
    queueReply = () => Promise.resolve({ data: { getAnnotationQueue: queueOf({ totalDocs: 0, documents: [DONE] }) } });
    const { container } = renderPage();
    await screen.findByText('⟦This test set has no documents yet.⟧');
    expect(outside(container)).toEqual([]);
  });

  it('takes the draft labeling and summary notices from the catalog', async () => {
    queueReply = () =>
      Promise.resolve({
        data: {
          getAnnotationQueue: queueOf({
            labelJobStatus: 'RUNNING',
            labelJobLabeled: 1,
            labelJobTotal: 4,
            summaryStatus: 'BUILDING',
            documents: [],
          }),
        },
      });
    const { container } = renderPage();
    await screen.findByText('⟦Draft labeling in progress⟧');
    expect(screen.getByText(/⟦ of ⟧4⟦ documents⟧⟦ labeled/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Nothing to annotate yet/)).toBeInTheDocument();
    expect(screen.getByText('⟦Preparing this queue⟧')).toBeInTheDocument();
    expect(outside(container)).toEqual([]);
  });

  it('takes the no-access page and the missing-bucket error from the catalog', async () => {
    roleState.canAnnotate = false;
    const denied = renderPage();
    await screen.findByText('⟦Not available for your account⟧');
    expect(outside(denied.container)).toEqual([]);
    denied.unmount();

    roleState.canAnnotate = true;
    settingsState.settings = {};
    const noBucket = renderPage();
    await screen.findByText('⟦TestSetBucket is not configured in settings.⟧');
    expect(outside(noBucket.container)).toEqual([]);
  });

  it('takes the table, the row menu and the delete dialog, its notice and its error from the catalog', async () => {
    const { container } = renderPage('?show=reviewed');
    await screen.findByText('held.pdf');
    expect(outside(container)).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: '⟦Actions for ⟧held.pdf' }));
    await screen.findByText('⟦Reassign⟧');
    expect(screen.getByText('⟦View⟧')).toBeInTheDocument();
    expect(outside(document.body)).toEqual([]);
    fireEvent.click(screen.getByText('⟦Delete⟧', { selector: '[role="menuitem"] *' }));

    const dialog = (await screen.findByText(/⟦Remove ⟧held.pdf/)).closest('[role="dialog"]') as HTMLElement;
    expect(within(dialog).getByText('⟦Delete document⟧')).toBeInTheDocument();
    expect(outside(dialog)).toEqual([]);
    fireEvent.click(within(dialog).getByRole('button', { name: '⟦Delete⟧' }));
    await waitFor(() => expect(notices.setSuccessMessage).toHaveBeenCalled());
    expect(lastCall(notices.setSuccessMessage)).toBe('⟦Removed ⟧held.pdf⟦ from the test set.⟧');

    graphql.mockImplementation((args: { query: string }) =>
      args.query === 'removeDocumentsFromTestSet' ? Promise.reject(new Error('Denied by bucket')) : route(args),
    );
    fireEvent.click(screen.getByRole('button', { name: '⟦Actions for ⟧open.pdf' }));
    fireEvent.click(await screen.findByText('⟦Delete⟧', { selector: '[role="menuitem"] *' }));
    const again = (await screen.findByText(/⟦Remove ⟧open.pdf/)).closest('[role="dialog"]') as HTMLElement;
    fireEvent.click(within(again).getByRole('button', { name: '⟦Delete⟧' }));
    await waitFor(() => expect(notices.setErrorMessage).toHaveBeenCalled());
    expect(noticeOutsideCatalog(lastCall(notices.setErrorMessage), ['Denied by bucket'])).toBe('');
    expect(lastCall(notices.setErrorMessage)).toContain('⟦remove the document⟧');
  });

  it("takes an Admin's bulk assign and unassign, their notices and their errors from the catalog", async () => {
    const { container } = renderPage('?show=reviewed');
    await screen.findByText('held.pdf');
    fireEvent.click(screen.getByRole('checkbox', { name: '⟦Select ⟧held.pdf' }));
    await screen.findByRole('button', { name: '⟦Unassign (⟧1⟦)⟧' });
    expect(screen.getByRole('button', { name: '⟦Assign to… (⟧1⟦)⟧' })).toBeInTheDocument();
    expect(outside(container)).toEqual([]);

    assignment.unassignTestSetDocuments.mockResolvedValueOnce([{}]);
    fireEvent.click(screen.getByRole('button', { name: '⟦Unassign (⟧1⟦)⟧' }));
    await waitFor(() => expect(notices.setSuccessMessage).toHaveBeenCalled());
    expect(lastCall(notices.setSuccessMessage)).toBe('⟦Unassigned ⟧1⟦ document⟧⟦.⟧');

    fireEvent.click(await screen.findByRole('checkbox', { name: '⟦Select ⟧held.pdf' }));
    assignment.unassignTestSetDocuments.mockRejectedValueOnce(new Error('Lease held'));
    fireEvent.click(await screen.findByRole('button', { name: '⟦Unassign (⟧1⟦)⟧' }));
    await waitFor(() => expect(notices.setErrorMessage).toHaveBeenCalled());
    expect(lastCall(notices.setErrorMessage)).toContain('⟦unassign the documents⟧');
    expect(noticeOutsideCatalog(lastCall(notices.setErrorMessage), ['Lease held'])).toBe('');

    // A failed unassign keeps the selection: clear it, then pick another document.
    fireEvent.click(screen.getByRole('checkbox', { name: '⟦Select ⟧held.pdf' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: '⟦Select ⟧open.pdf' }));
    fireEvent.click(await screen.findByRole('button', { name: '⟦Assign to… (⟧1⟦)⟧' }));
    assignment.assignTestSetDocuments.mockResolvedValueOnce([{}, {}]);
    fireEvent.click(await screen.findByText('assign-stub'));
    await waitFor(() => expect(lastCall(notices.setSuccessMessage)).toBe('⟦Assigned ⟧2⟦ documents⟧⟦ to ⟧ann@example.com⟦.⟧'));

    fireEvent.click(await screen.findByRole('checkbox', { name: '⟦Select ⟧open.pdf' }));
    fireEvent.click(await screen.findByRole('button', { name: '⟦Assign to… (⟧1⟦)⟧' }));
    assignment.assignTestSetDocuments.mockRejectedValueOnce(new Error('No such user'));
    fireEvent.click(await screen.findByText('assign-stub'));
    await waitFor(() => expect(lastCall(notices.setErrorMessage)).toContain('⟦assign the documents⟧'));
    expect(noticeOutsideCatalog(lastCall(notices.setErrorMessage), ['No such user'])).toBe('');

    // Listing the Annotators for the dialog can fail too.
    // (a failed assign keeps the dialog and the selection).
    assignment.listAnnotatorEmails.mockRejectedValueOnce(new Error('Directory down'));
    fireEvent.click(screen.getByRole('button', { name: '⟦Assign to… (⟧1⟦)⟧' }));
    await waitFor(() => expect(lastCall(notices.setErrorMessage)).toContain('⟦list the Annotators⟧'));

    // And the queue settings.
    assignment.listTestSetQueues.mockRejectedValueOnce(new Error('Settings down'));
    fireEvent.click(screen.getByRole('button', { name: '⟦Settings⟧' }));
    await waitFor(() => expect(lastCall(notices.setErrorMessage)).toContain('⟦load the queue settings⟧'));
  });

  it("takes an Annotator's claims, their notices and the partial failure from the catalog", async () => {
    Object.assign(roleState, { isAdmin: false, isAnnotatorOnly: true });
    const second = DOC('second.pdf');
    queueReply = () => Promise.resolve({ data: { getAnnotationQueue: queueOf({ documents: [OPEN, second, HELD] }) } });
    const { container } = renderPage();
    await screen.findByText('open.pdf');
    expect(screen.getByRole('button', { name: '⟦Claim⟧' })).toBeInTheDocument();
    expect(outside(container, ['second.pdf'])).toEqual([]);

    // One from the row's menu.
    assignment.claimTestSetDocument.mockResolvedValueOnce({});
    fireEvent.click(screen.getByRole('button', { name: '⟦Actions for ⟧open.pdf' }));
    fireEvent.click(await screen.findByText('⟦Claim⟧', { selector: '[role="menuitem"] *' }));
    await waitFor(() => expect(lastCall(notices.setSuccessMessage)).toBe('⟦Claimed ⟧open.pdf⟦. Work it in Home › Tasks.⟧'));

    assignment.claimTestSetDocument.mockRejectedValueOnce(new Error('Taken'));
    fireEvent.click(screen.getByRole('button', { name: '⟦Actions for ⟧open.pdf' }));
    fireEvent.click(await screen.findByText('⟦Claim⟧', { selector: '[role="menuitem"] *' }));
    await waitFor(() => expect(lastCall(notices.setErrorMessage)).toContain('⟦claim the document⟧'));

    // Two at once, one of which someone else took.
    fireEvent.click(await screen.findByRole('checkbox', { name: '⟦Select ⟧open.pdf' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '⟦Select ⟧second.pdf' }));
    assignment.claimTestSetDocument.mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('Taken'));
    fireEvent.click(await screen.findByRole('button', { name: '⟦Claim (⟧2⟦)⟧' }));
    await waitFor(() => expect(lastCall(notices.setSuccessMessage)).toBe('⟦Claimed ⟧1⟦ document⟧⟦. Work them in Home › Tasks.⟧'));
    expect(lastCall(notices.setErrorMessage)).toBe(
      '1⟦ document was not claimed, usually because another Annotator took it first: ⟧second.pdf',
    );
  });

  it('takes the pagination labels from the catalog', async () => {
    const many = Array.from({ length: 25 }, (_, i) => DOC(`doc-${i}.pdf`));
    queueReply = () => Promise.resolve({ data: { getAnnotationQueue: queueOf({ totalDocs: 25, documents: many }) } });
    const { container } = renderPage();
    await screen.findByText('doc-0.pdf');
    expect(screen.getAllByRole('button', { name: '⟦Next page⟧' }).length).toBeGreaterThan(0);
    expect(
      outside(
        container,
        many.map((d) => d.objectKey),
      ),
    ).toEqual([]);
  });
});
