// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Custom Models page under `fr-CA` with a marked catalog: every text the page, its
 * Create Fine-tuning Job dialog (and the drop-downs it opens), its delete dialog and its
 * notifications show comes from the catalog. Job names, ARNs, test set names and model names
 * are data and stay as stored. The plurals read at 0, 1 and 2 in English and in French, the
 * Status column sorts by the label it shows, and a notification raised by the mount-time
 * fetch follows a language switch.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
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

const ARN = 'arn:aws:bedrock:us-east-1:123456789012:custom-model-deployment/abc123';
const CREATED_AT = '2026-12-01T00:00:00.000Z';

const job = (jobId: string, jobName: string, status: string, over: Record<string, unknown> = {}) => ({
  jobId,
  jobName,
  status,
  baseModelId: 'us.amazon.nova-2-lite-v1:0',
  testSetId: 'ts-1',
  testSetName: 'Invoices 2026',
  createdAt: CREATED_AT,
  ...over,
});

const respond = (items: unknown[], testSets: unknown[] = [{ id: 'ts-1', name: 'Invoices 2026', fileCount: 120 }]) => {
  mockGraphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query.includes('ListFinetuningJobs')) return { data: { listFinetuningJobs: { items, nextToken: null, complete: true } } };
    if (query.includes('GetTestSets')) return { data: { getTestSets: testSets } };
    return { data: {} };
  });
};

beforeEach(() => {
  mockGraphql.mockReset();
  respond([job('j1', 'invoice-extraction-v1', 'COMPLETED', { customModelDeploymentArn: ARN }), job('j2', 'receipts-v2', 'DEPLOYING')]);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const FIXTURE_DATA = [
  'invoice-extraction-v1',
  'receipts-v2',
  'Invoices 2026',
  ARN,
  // Today's date as the French formatter writes it (digits and the h/min/s units).
  formatDateTime(new Date(CREATED_AT), 'fr-CA'),
  // Cloudscape's own French built-ins: the information alert's icon label and the external link's note.
  'Informations',
  'S’ouvre dans un nouvel onglet',
];

const table = () => createWrapper(document.body).findTable()!;
const modalWith = (header: RegExp) =>
  waitFor(() => {
    const found = createWrapper(document.body)
      .findAllModals()
      .find((m) => header.test(m.findHeader().getElement().textContent ?? ''));
    if (!found) throw new Error('no such dialog');
    return found;
  });

describe('Custom Models page under fr-CA', () => {
  it('shows only catalog text on the page', async () => {
    const { container } = renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText(/⟦Custom Models⟧/);
    await screen.findByText('receipts-v2');
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows only catalog text when the table is empty', async () => {
    respond([]);
    const { container } = renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText(/⟦No fine-tuning jobs⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text in the Create Fine-tuning Job dialog and its drop-downs', async () => {
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('receipts-v2');
    act(() =>
      createWrapper(document.body)
        .findAllButtons()
        .find((b) => /Create Fine-tuning Job/.test(b.getElement().textContent ?? ''))!
        .click(),
    );
    const dialog = await modalWith(/Create Fine-tuning Job/);
    await waitFor(() => expect(mockGraphql.mock.calls.some(([arg]) => String(arg.query).includes('GetTestSets'))).toBe(true));
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA })).toEqual([]);

    const [base, testSet] = createWrapper(dialog.getElement()).findAllSelects();
    act(() => base.openDropdown());
    // The option descriptions are messages; the model names are product names.
    expect(
      base
        .findDropdown()
        .findOptions()
        .map((o) => o.getElement().textContent),
    ).toEqual([expect.stringContaining('Amazon Nova 2 Pro'), expect.stringContaining('Amazon Nova 2 Lite')]);
    expect(textOutsideCatalog(base.findDropdown().getElement()!, { allowed: FIXTURE_DATA })).toEqual([]);
    act(() => base.closeDropdown());
    act(() => testSet.openDropdown());
    await waitFor(() => expect(testSet.findDropdown().findOptions()).toHaveLength(1));
    expect(textOutsideCatalog(testSet.findDropdown().getElement()!, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text in the delete dialog, for two jobs', async () => {
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('receipts-v2');
    act(() => table().findRowSelectionArea(1)!.click());
    act(() => table().findRowSelectionArea(2)!.click());
    act(() =>
      createWrapper(document.body)
        .findAllButtons()
        .find((b) => /Delete Selected/.test(b.getElement().textContent ?? ''))!
        .click(),
    );
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    expect(dialog.getElement().textContent).toContain('⟦Are you sure you want to delete ');
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text in the delete dialog opened for one selected job', async () => {
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('receipts-v2');
    act(() => table().findRowSelectionArea(1)!.click());
    act(() =>
      createWrapper(document.body)
        .findAllButtons()
        .find((b) => /Delete Selected/.test(b.getElement().textContent ?? ''))!
        .click(),
    );
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    expect(dialog.findHeader().getElement().textContent).toBe('⟦Delete Fine-tuning Job⟧');
    expect(dialog.getElement().textContent).toContain(
      '⟦Are you sure you want to delete ⟧⟦the fine-tuning job "⟧invoice-extraction-v1⟦"⟧⟦?⟧',
    );
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text in the delete dialog opened from the row remove icon', async () => {
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('receipts-v2');
    // Columns: selection, Job Name, Status, ..., Actions: the last cell of the first row holds the icon.
    act(() => table().findRows()[0].find('button[aria-label="⟦Delete job⟧"]')!.click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    expect(dialog.findHeader().getElement().textContent).toBe('⟦Delete Fine-tuning Job⟧');
    expect(dialog.getElement().textContent).toContain(
      '⟦Are you sure you want to delete ⟧⟦the fine-tuning job "⟧invoice-extraction-v1⟦"⟧⟦?⟧',
    );
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('keeps the deleted job in the delete dialog while it closes', async () => {
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('receipts-v2');
    act(() => table().findRows()[0].find('button[aria-label="⟦Delete job⟧"]')!.click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    await waitFor(() => expect(dialog.isVisible()).toBe(false));
    // Emptied on close, the question would read a blank name (and "0 jobs" in English) during the transition.
    expect(dialog.getElement().textContent).toContain('⟦the fine-tuning job "⟧invoice-extraction-v1⟦"⟧');
  });

  it('falls back to a catalog sentence when a refused delete gives no reason', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const listed = [job('j1', 'invoice-extraction-v1', 'COMPLETED', { customModelDeploymentArn: ARN })];
    mockGraphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query.includes('DeleteFinetuningJob')) throw new Error('');
      if (query.includes('ListFinetuningJobs')) return { data: { listFinetuningJobs: { items: listed, nextToken: null, complete: true } } };
      return { data: {} };
    });
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('invoice-extraction-v1');
    act(() => table().findRows()[0].find('button[aria-label="⟦Delete job⟧"]')!.click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    expect(await screen.findByText('⟦Failed to delete fine-tuning job.⟧')).toBeInTheDocument();
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
    expect(textOutsideCatalog(createWrapper(document.body).findFlashbar()!.getElement())).toEqual([]);
  });

  it('shows only catalog text in the notification of a failed load, and follows a language switch', async () => {
    mockGraphql.mockRejectedValue(new Error('boom'));
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const view = renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText(/⟦Failed to fetch fine-tuning jobs. Please try again.⟧/);
    expect(textOutsideCatalog(createWrapper(document.body).findFlashbar()!.getElement())).toEqual([]);
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
    view.setLocale('en');
    // Raised by the mount-time fetch, with the English catalog still loading: it reads English now.
    await screen.findByText('Failed to fetch fine-tuning jobs. Please try again.');
    expect(screen.getByText('Error')).toBeInTheDocument();
  });
});

describe('the Status column', () => {
  it('sorts by the label it shows, in the UI language', async () => {
    respond([job('a', 'job-a', 'COMPLETED'), job('b', 'job-b', 'FAILED'), job('c', 'job-c', 'IN_PROGRESS')]);
    // In English the order is COMPLETED, FAILED, IN_PROGRESS; these labels reverse it.
    const messages = {
      ...markedCatalog(),
      'customModels.status.completed': 'Terminé',
      'customModels.status.failed': 'Annulé',
      'customModels.status.inProgress': 'En cours',
    };
    renderWithIntl(<CustomModelsLayout />, { ...FR_CA, messages });
    await screen.findByText('Terminé');
    const names = () =>
      table()
        .findRows()
        .map((row) => row.find('a')!.getElement().textContent);
    expect(names()).toEqual(['job-a', 'job-b', 'job-c']);
    // Columns: selection, Job Name, Status, ...
    act(() => table().findColumnSortingArea(3)!.click());
    expect(names()).toEqual(['job-b', 'job-c', 'job-a']);
  });

  it('shows a status the page does not know as stored', async () => {
    respond([job('a', 'job-a', 'SOMETHING_NEW')]);
    renderWithIntl(<CustomModelsLayout />, FR_CA);
    expect(await screen.findByText('SOMETHING_NEW')).toBeInTheDocument();
  });

  // The API's FinetuningJobStatus enum also sends PENDING (which the resolver reports for an empty, CREATING
  // or unknown stored status) and STOPPING: both are catalog labels, not the stored value.
  it.each(['PENDING', 'STOPPING'])('shows the API status %s as its catalog label in the Status column', async (status) => {
    respond([job('a', 'job-a', status)]);
    const { container } = renderWithIntl(<CustomModelsLayout />, FR_CA);
    await screen.findByText('job-a');
    expect(table().findRows()[0].getElement().textContent).toContain(`⟦${status}⟧`);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'job-a'], attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('plurals on the Custom Models page', () => {
  const FR_PLURALS = {
    ...markedCatalog(),
    'customModels.layout.deleteTitle': '{count, plural, one {Supprimer le travail} other {Supprimer les travaux}}',
    'customModels.layout.deleteConfirm': 'Voulez-vous supprimer {count, plural, one {le travail « {jobName} »} other {# travaux}} ?',
    'customModels.layout.testSetOptionDescription': '{count, plural, one {# document} other {# documents}}',
    'customModels.layout.partialListContent': '{count, plural, one {Le # premier travail.} other {Les # premiers travaux.}}',
  };

  const selectJobs = async (names: string[]) => {
    await screen.findByText(names[0]);
    names.forEach((_, i) =>
      act(() =>
        table()
          .findRowSelectionArea(i + 1)!
          .click(),
      ),
    );
    act(() =>
      createWrapper(document.body)
        .findAllButtons()
        .find(
          (b) =>
            /Delete Selected|Supprimer/.test(b.getElement().textContent ?? '') ||
            /⟦Delete Selected⟧/.test(b.getElement().textContent ?? ''),
        )!
        .click(),
    );
    return modalWith(/Delete Fine-tuning Job|Supprimer les travaux|Supprimer le travail/);
  };

  it.each([
    [1, 'Delete Fine-tuning Job', 'Are you sure you want to delete the fine-tuning job "job-1"?'],
    [2, 'Delete Fine-tuning Jobs', 'Are you sure you want to delete 2 fine-tuning jobs?'],
  ])('reads the delete dialog for %i selected in English', async (count, title, question) => {
    const items = Array.from({ length: count }, (_, i) => job(`j${i + 1}`, `job-${i + 1}`, 'COMPLETED'));
    respond(items);
    render(
      <IntlProvider locale="en">
        <CustomModelsLayout />
      </IntlProvider>,
    );
    const dialog = await selectJobs(items.map((i) => i.jobName));
    expect(dialog.findHeader().getElement().textContent).toBe(title);
    expect(dialog.findContent().getElement().textContent).toContain(question);
  });

  it.each([
    [1, 'Supprimer le travail', 'Voulez-vous supprimer le travail « job-1 » ?'],
    [2, 'Supprimer les travaux', 'Voulez-vous supprimer 2 travaux ?'],
  ])('reads the delete dialog for %i selected in French', async (count, title, question) => {
    const items = Array.from({ length: count }, (_, i) => job(`j${i + 1}`, `job-${i + 1}`, 'COMPLETED'));
    respond(items);
    renderWithIntl(<CustomModelsLayout />, { ...FR_CA, messages: FR_PLURALS });
    const dialog = await selectJobs(items.map((i) => i.jobName));
    expect(dialog.findHeader().getElement().textContent).toBe(title);
    expect(dialog.findContent().getElement().textContent).toContain(question);
  });

  const descriptions = async (testSets: unknown[], render_: () => void) => {
    respond([], testSets);
    render_();
    await screen.findByText(/No fine-tuning jobs|Aucun travail/);
    act(() =>
      createWrapper(document.body)
        .findAllButtons()
        .find((b) => /Create Fine-tuning Job|Créer/.test(b.getElement().textContent ?? ''))!
        .click(),
    );
    const dialog = await modalWith(/Create Fine-tuning Job|Créer/);
    const testSet = createWrapper(dialog.getElement()).findAllSelects()[1];
    await waitFor(() => expect(mockGraphql.mock.calls.some(([arg]) => String(arg.query).includes('GetTestSets'))).toBe(true));
    act(() => testSet.openDropdown());
    await waitFor(() => expect(testSet.findDropdown().findOptions().length).toBeGreaterThan(0));
    return testSet
      .findDropdown()
      .findOptions()
      .map((o) => o.getElement().textContent ?? '');
  };

  it.each([
    [0, '0 documents'],
    [1, '1 document'],
    [2, '2 documents'],
  ])('describes a test set of %i documents in English', async (fileCount, text) => {
    const options = await descriptions([{ id: 't', name: 'Set', fileCount }], () =>
      render(
        <IntlProvider locale="en">
          <CustomModelsLayout />
        </IntlProvider>,
      ),
    );
    // Anchored to the option's end, as the French case is: "1 document" must not be the start of "1 documents",
    // the option's English while its count had no plural form.
    expect(options[0]).toMatch(new RegExp(`(^|[^\\d])${text}$`));
  });

  it.each([
    [0, '0 document'],
    [1, '1 document'],
    [2, '2 documents'],
  ])('describes a test set of %i documents in French, with 0 and 1 singular', async (fileCount, text) => {
    const options = await descriptions([{ id: 't', name: 'Set', fileCount }], () =>
      renderWithIntl(<CustomModelsLayout />, { ...FR_CA, messages: FR_PLURALS }),
    );
    // The option's description is the last text of the option, so anchor the count and its noun to its end:
    // « 0 document » must not be the start of « 0 documents ».
    expect(options[0]).toMatch(new RegExp(`(^|[^\\d])${text}$`));
  });

  const partial = (total: number) => {
    // Every page answers "more to come", so the page stops at its ceiling with the notice up.
    mockGraphql.mockImplementation(async () => ({
      data: {
        listFinetuningJobs: {
          items:
            total > 0 && mockGraphql.mock.calls.length === 1
              ? Array.from({ length: total }, (_, i) => job(`j${i}`, `job-${i}`, 'FAILED'))
              : [],
          nextToken: 'more',
          complete: false,
        },
      },
    }));
  };

  it.each([
    [0, 'Showing the first 0 fine-tuning jobs. There are more than this page can load.'],
    [1, 'Showing the first 1 fine-tuning job. There are more than this page can load.'],
    [2, 'Showing the first 2 fine-tuning jobs. There are more than this page can load.'],
  ])('says in English how many of %i jobs it shows when the list is partial', async (total, text) => {
    partial(total);
    render(
      <IntlProvider locale="en">
        <CustomModelsLayout />
      </IntlProvider>,
    );
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByText('Partial list')).toBeInTheDocument();
  });

  it.each([
    [0, 'Le 0 premier travail.'],
    [1, 'Le 1 premier travail.'],
    [2, 'Les 2 premiers travaux.'],
  ])('says in French how many of %i jobs it shows when the list is partial', async (total, text) => {
    partial(total);
    renderWithIntl(<CustomModelsLayout />, { ...FR_CA, messages: FR_PLURALS });
    expect(await screen.findByText(text)).toBeInTheDocument();
  });
});

describe('Custom Models page under en', () => {
  it('reads the header, the information alert and the column names as before', async () => {
    const { container } = render(
      <IntlProvider locale="en">
        <CustomModelsLayout />
      </IntlProvider>,
    );
    await screen.findByText('receipts-v2');
    const text = container.textContent ?? '';
    expect(text).toContain('Custom Models Preview');
    expect(text).toContain('Fine-tune Amazon Nova models using your validated document data from Test Studio');
    expect(text).toContain('Custom Model Fine-tuning: Create fine-tuned versions of Amazon Nova models');
    expect(text).toContain('Fine-tuning Jobs (2)');
    expect(
      table()
        .findColumnHeaders()
        .slice(1)
        .map((h) => h.getElement().textContent),
    ).toEqual(['Job Name', 'Status', 'Base Model', 'On-Demand Deployment', 'Training Data', 'Created', 'Actions']);
    expect(text).toContain('COMPLETED');
    expect(text).toContain('Deployed');
    expect(text).toContain('Deploying...');
  });
});
