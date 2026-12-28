// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Custom Models page under `fr-CA` with a marked catalog, on the branches the main fr-CA test
 * does not reach: a job that is created and one the server rejects, a delete that succeeds, the
 * test sets failing to load, coming back empty and still loading, and the jobs table while it loads.
 */

import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { formatDateTime } from '../../../i18n/format';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));

import CustomModelsLayout from '../CustomModelsLayout';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const DATA = [
  'invoice-extraction-v1',
  'Invoices 2026',
  'Amazon Nova 2 Lite',
  'Amazon Nova 2 Pro',
  // Cloudscape's own French built-ins.
  'Informations',
  'S’ouvre dans un nouvel onglet',
];
const JOB = {
  jobId: 'j1',
  jobName: 'invoice-extraction-v1',
  status: 'FAILED',
  baseModelId: 'us.amazon.nova-2-lite-v1:0',
  testSetId: 'ts-1',
  testSetName: 'Invoices 2026',
  createdAt: '2026-12-01T00:00:00.000Z',
};

type Handlers = Record<string, () => unknown>;
const respond = (handlers: Handlers = {}) => {
  mockGraphql.mockImplementation(async ({ query }: { query: string }) => {
    const key = Object.keys(handlers).find((k) => query.includes(k));
    if (key) return handlers[key]();
    if (query.includes('ListFinetuningJobs')) return { data: { listFinetuningJobs: { items: [JOB], nextToken: null, complete: true } } };
    if (query.includes('GetTestSets')) return { data: { getTestSets: [{ id: 'ts-1', name: 'Invoices 2026', fileCount: 3 }] } };
    return { data: {} };
  });
};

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

const modalWith = (header: RegExp) =>
  waitFor(() => {
    const found = createWrapper(document.body)
      .findAllModals()
      .find((m) => header.test(m.findHeader().getElement().textContent ?? ''));
    if (!found) throw new Error('no such dialog');
    return found;
  });

const openCreateDialog = async () => {
  await screen.findByText('invoice-extraction-v1');
  act(() =>
    createWrapper(document.body)
      .findAllButtons()
      .find((b) => /Create Fine-tuning Job/.test(b.getElement().textContent ?? ''))!
      .click(),
  );
  return modalWith(/Create Fine-tuning Job/);
};

const fillAndSubmit = async () => {
  const dialog = await openCreateDialog();
  const [base, testSet] = createWrapper(dialog.getElement()).findAllSelects();
  act(() => createWrapper(dialog.getElement()).findInput()!.setInputValue('new-job'));
  act(() => base.openDropdown());
  act(() => base.selectOption(1));
  act(() => testSet.openDropdown());
  await waitFor(() => expect(testSet.findDropdown().findOptions()).toHaveLength(1));
  act(() => testSet.selectOption(1));
  act(() => dialog.findFooter()!.findButton('[class*="variant-primary"]')!.click());
  return dialog;
};

const flash = () => createWrapper(document.body).findFlashbar()!.getElement();

describe('Custom Models page under fr-CA, notifications and states the main test does not reach', () => {
  it('shows a created job as a catalog notification with the job name as typed', async () => {
    respond();
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await fillAndSubmit();
    expect(await screen.findByText('⟦Job Created⟧')).toBeInTheDocument();
    expect(flash().textContent).toContain('⟦Fine-tuning job "⟧new-job⟦" created successfully.⟧');
    expect(textOutsideCatalog(flash(), { allowed: [...DATA, 'new-job'] })).toEqual([]);
  });

  it('shows the catalog sentence when the server rejects the creation of a job', async () => {
    respond({
      CreateFinetuningJob: () => {
        throw new Error('rejected by the server');
      },
    });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await fillAndSubmit();
    expect(await screen.findByText('⟦Failed to create fine-tuning job. Please try again.⟧')).toBeInTheDocument();
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
    expect(textOutsideCatalog(flash(), { allowed: DATA })).toEqual([]);
  });

  it('shows a deleted job as a catalog notification', async () => {
    respond();
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('invoice-extraction-v1');
    const table = createWrapper(document.body).findTable()!;
    act(() => table.findRows()[0].find('button[aria-label="⟦Delete job⟧"]')!.click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    expect(await screen.findByText('⟦Job Deleted⟧')).toBeInTheDocument();
    expect(screen.getByText('⟦Fine-tuning job deleted successfully.⟧')).toBeInTheDocument();
    expect(textOutsideCatalog(flash(), { allowed: DATA })).toEqual([]);
  });

  it("shows the server's reason for a refused delete as it is, under the catalog's error title", async () => {
    respond({
      DeleteFinetuningJob: () => {
        throw new Error('Job is being deleted');
      },
    });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('invoice-extraction-v1');
    const table = createWrapper(document.body).findTable()!;
    act(() => table.findRows()[0].find('button[aria-label="⟦Delete job⟧"]')!.click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    expect(await screen.findByText('Job is being deleted')).toBeInTheDocument();
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
    expect(screen.queryByText('⟦Failed to delete fine-tuning job.⟧')).not.toBeInTheDocument();
  });

  it("words the server's generic error from the catalog when a delete is refused with it", async () => {
    const sent = 'An unexpected server error occurred. Request ID: r-1';
    respond({
      DeleteFinetuningJob: () => {
        throw new Error(sent);
      },
    });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('invoice-extraction-v1');
    const table = createWrapper(document.body).findTable()!;
    act(() => table.findRows()[0].find('button[aria-label="⟦Delete job⟧"]')!.click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    // PR 1's describeServerText words it from the catalog; the request id is a value, kept as sent.
    expect(await screen.findByText('⟦An unexpected server error occurred. Request ID: ⟧r-1')).toBeInTheDocument();
  });

  it('shows the catalog badge for a completed job that is not deployed yet, in the deployment column', async () => {
    respond({
      ListFinetuningJobs: () => ({
        data: { listFinetuningJobs: { items: [{ ...JOB, status: 'COMPLETED' }], nextToken: null, complete: true } },
      }),
    });
    const { container } = renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('invoice-extraction-v1');
    const badge = createWrapper(document.body).findTable()!.findRows()[0].findAllBadges();
    expect(badge.map((b) => b.getElement().textContent)).toContain('⟦Pending⟧');
    expect(
      textOutsideCatalog(container, { allowed: [...DATA, formatDateTime(new Date(JOB.createdAt), 'fr-CA')], attributes: ['aria-label'] }),
    ).toEqual([]);
  });

  it('shows the catalog sentence when the test sets cannot be loaded', async () => {
    respond({
      GetTestSets: () => {
        throw new Error('boom');
      },
    });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await openCreateDialog();
    expect(await screen.findByText('⟦Failed to fetch test sets.⟧')).toBeInTheDocument();
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
    expect(textOutsideCatalog(flash(), { allowed: DATA })).toEqual([]);
  });

  it('shows the catalog text in the test set list when the server returns no test sets', async () => {
    respond({ GetTestSets: () => ({ data: { getTestSets: [] } }) });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    const dialog = await openCreateDialog();
    const testSet = createWrapper(dialog.getElement()).findAllSelects()[1];
    await waitFor(() => expect(mockGraphql.mock.calls.some(([arg]) => String(arg.query).includes('GetTestSets'))).toBe(true));
    act(() => testSet.openDropdown());
    await waitFor(() => expect(testSet.findDropdown().getElement().textContent).toContain('⟦No test sets available⟧'));
    expect(textOutsideCatalog(testSet.findDropdown().getElement()!, { allowed: DATA })).toEqual([]);
  });

  it('shows the catalog text in the test set list while the test sets load', async () => {
    respond({ GetTestSets: () => new Promise(() => undefined) });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    const dialog = await openCreateDialog();
    const testSet = createWrapper(dialog.getElement()).findAllSelects()[1];
    act(() => testSet.openDropdown());
    await waitFor(() => expect(testSet.findDropdown().getElement().textContent).toContain('⟦Loading test sets...⟧'));
    expect(textOutsideCatalog(testSet.findDropdown().getElement()!, { allowed: DATA })).toEqual([]);
  });

  it('shows the catalog text in the jobs table while the jobs load', async () => {
    respond({ ListFinetuningJobs: () => new Promise(() => undefined) });
    const { container } = renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('⟦Loading fine-tuning jobs...⟧');
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });
});
