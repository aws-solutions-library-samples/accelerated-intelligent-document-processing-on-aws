// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The fine-tuning job page under `fr-CA` with a marked catalog: both tabs, the not-found page,
 * the delete dialog and its error notifications, the Create Configuration Profile dialog (its
 * fields, each validation message and the server's errors), the description it saves when the
 * field is left empty, the notification after a profile is created, and the two help panels
 * show only catalog text. Job names, ARNs, S3 URIs and hyperparameter names are data. Under `en`
 * the same renders read as before.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter, Route, Routes } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import type { ModalWrapper } from '@cloudscape-design/components/test-utils/dom';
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

import FinetuningJobDetail from '../FinetuningJobDetail';
import JobToolsPanel from '../job-tools-panel';
import ToolsPanel from '../tools-panel';

const ARN = 'arn:aws:bedrock:us-east-1:123456789012:custom-model-deployment/abc123';
const MODEL_ARN = 'arn:aws:bedrock:us-east-1:123456789012:custom-model/xyz789';
const CREATED_AT = '2026-12-01T10:00:00.000Z';

const JOB = {
  jobId: 'job-1',
  jobName: 'invoice-extraction-v1',
  status: 'COMPLETED',
  baseModelId: 'us.amazon.nova-2-lite-v1:0',
  customModelName: 'invoice-model',
  customModelArn: MODEL_ARN,
  customModelDeploymentArn: ARN,
  testSetId: 'ts-1',
  testSetName: 'Invoices 2026',
  createdAt: CREATED_AT,
  updatedAt: CREATED_AT,
  completedAt: CREATED_AT,
  hyperparameters: JSON.stringify({ epochCount: 3, learningRate: 0.0001 }),
  trainingDataConfig: 's3://bucket/train.jsonl',
  validationDataConfig: 's3://bucket/validation.jsonl',
  outputDataConfig: 's3://bucket/output/',
};

const respond = (job: Record<string, unknown> | null, extra: (query: string, variables: unknown) => unknown = () => undefined) => {
  mockGraphql.mockImplementation(async ({ query, variables }: { query: string; variables: unknown }) => {
    const custom = extra(query, variables);
    if (custom !== undefined) return custom;
    if (query.includes('GetFinetuningJob')) return { data: { getFinetuningJob: job } };
    if (query.includes('GetConfigVersions')) {
      return {
        data: {
          getConfigVersions: {
            success: true,
            versions: [
              { versionName: 'default', isActive: true, description: 'The default profile' },
              { versionName: 'invoices', isActive: false },
            ],
          },
        },
      };
    }
    if (query.includes('GetConfigVersion(')) {
      return { data: { getConfigVersion: { success: true, Default: '{"extraction":{"model":"x"}}', Custom: '{}' } } };
    }
    if (query.includes('UpdateConfiguration')) return { data: { updateConfiguration: { success: true } } };
    return { data: {} };
  });
};

beforeEach(() => {
  mockGraphql.mockReset();
  respond(JOB);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
  vi.restoreAllMocks();
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const FIXTURE_DATA = [
  JOB.jobName,
  JOB.jobId,
  JOB.customModelName,
  JOB.testSetName,
  ARN,
  MODEL_ARN,
  's3://bucket/train.jsonl',
  's3://bucket/validation.jsonl',
  's3://bucket/output/',
  'abc123',
  'epochCount',
  'learningRate',
  // The date as the French formatter writes it (digits and the h/min/s units).
  formatDateTime(new Date(CREATED_AT), 'fr-CA'),
  // The profile names the fixture lists; the active one is labelled by an existing message of another screen.
  'invoices',
  'The default profile',
  // Cloudscape's own French built-ins.
  'Informations',
  'S’ouvre dans un nouvel onglet',
  // The breadcrumb's collapsed-path control.
  'Afficher le chemin',
];

const Routed = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter initialEntries={['/documents/custom-models/job-1']}>
    <Routes>
      <Route path="/documents/custom-models/:jobId" element={children} />
    </Routes>
  </MemoryRouter>
);

const page = (options: Parameters<typeof renderWithIntl>[1] = FR_CA) =>
  renderWithIntl(<FinetuningJobDetail />, { ...options, wrapper: Routed });

const buttonByText = (re: RegExp) =>
  createWrapper(document.body)
    .findAllButtons()
    .find((b) => re.test(b.getElement().textContent ?? ''))!;
const modalWith = (re: RegExp) =>
  waitFor(() => {
    const found = createWrapper(document.body)
      .findAllModals()
      .find((m) => re.test(m.findHeader().getElement().textContent ?? ''));
    if (!found) throw new Error('no such dialog');
    return found;
  });

describe('the fine-tuning job page under fr-CA', () => {
  it('shows only catalog text on the Overview tab', async () => {
    const { container } = page();
    await screen.findByText(/⟦Job Details⟧/);
    // Since PR 1's take-in the LocaleProvider loads Cloudscape's French on its own, after the catalog: under a
    // loaded run the breadcrumb's path button can still read "Show path" when the page's text is in. Wait for it.
    await waitFor(() => expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]));
  });

  it.each([
    ['us.amazon.nova-2-lite-v1:0', '⟦Amazon Nova 2 Lite⟧'],
    ['us.amazon.nova-pro-v1:0', '⟦Amazon Nova Pro (v1)⟧'],
    ['us.amazon.nova-lite-v1:0', '⟦Amazon Nova Lite (v1)⟧'],
  ])('names the base model %s from the catalog', async (baseModelId, name) => {
    respond({ ...JOB, baseModelId });
    page();
    await screen.findByText(/⟦Job Details⟧/);
    // A product name, the same in every language, but catalog text: it was a string in an ALL-CAPS constant.
    expect(await screen.findByText(name)).toBeInTheDocument();
  });

  it('shows a base model the page does not know by its id', async () => {
    respond({ ...JOB, baseModelId: 'us.amazon.nova-premier-v1:0' });
    page();
    expect(await screen.findByText('us.amazon.nova-premier-v1:0')).toBeInTheDocument();
  });

  it('shows only catalog text on the Configuration tab', async () => {
    const { container } = page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => createWrapper(container).findTabs()!.findTabLinkById('config')!.click());
    await screen.findByText(/⟦Hyperparameters⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text with no hyperparameters and for a job still deploying', async () => {
    respond({ ...JOB, hyperparameters: undefined, status: 'DEPLOYING', customModelDeploymentArn: undefined });
    const { container } = page();
    await screen.findByText(/⟦Job In Progress⟧/);
    expect(screen.getAllByText('⟦DEPLOYING⟧').length).toBeGreaterThan(0);
    expect(screen.getByText('⟦Deploying⟧')).toBeInTheDocument();
    act(() => createWrapper(container).findTabs()!.findTabLinkById('config')!.click());
    await screen.findByText(/⟦No hyperparameters configured.⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it("shows a job's error message under a catalog header, and a pending deployment", async () => {
    respond({ ...JOB, status: 'COMPLETED', customModelDeploymentArn: undefined, errorMessage: 'The service said no.' });
    const { container } = page();
    await screen.findByText(/⟦Job Failed⟧/);
    expect(screen.getByText('⟦Pending⟧')).toBeInTheDocument();
    // The error text comes from the server as it is.
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'The service said no.'] })).toEqual([]);
  });

  it('shows only catalog text on the not-found page', async () => {
    respond(null);
    const { container } = page();
    await screen.findByText(/⟦Fine-tuning Job Not Found⟧/);
    expect(container.textContent).toContain(
      '⟦The fine-tuning job with ID "⟧job-1⟦" was not found. It may have been deleted or the ID is incorrect.⟧',
    );
    expect(textOutsideCatalog(container, { allowed: ['job-1', 'Informations'] })).toEqual([]);
  });

  it('shows only catalog text while loading', async () => {
    mockGraphql.mockImplementation(() => new Promise(() => undefined));
    const { container } = page();
    await screen.findByText('⟦Loading fine-tuning job details...⟧');
    expect(textOutsideCatalog(container, { allowed: [] })).toEqual([]);
  });

  it('shows only catalog text in the delete dialog', async () => {
    page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => buttonByText(/⟦Delete⟧/).click());
    const dialog = await modalWith(/Delete Fine-tuning Job/);
    expect(dialog.getElement().textContent).toContain('⟦Are you sure you want to delete the fine-tuning job "⟧invoice-extraction-v1⟦"?⟧');
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it("shows the server's reason for a refused delete as it is", async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) => (query.includes('DeleteFinetuningJob') ? Promise.reject(new Error('Not yours to delete.')) : undefined));
    page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => buttonByText(/⟦Delete⟧/).click());
    await modalWith(/Delete Fine-tuning Job/);
    const confirm = createWrapper(document.body).findAllModals()[0].findFooter()!.findAllButtons()[1];
    act(() => confirm.click());
    await screen.findByText('Not yours to delete.');
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
  });

  it("words the server's generic error from the catalog when a delete is refused with it", async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const sent = 'An unexpected server error occurred. Request ID: r-1';
    respond(JOB, (query) => (query.includes('DeleteFinetuningJob') ? Promise.reject(new Error(sent)) : undefined));
    page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => buttonByText(/⟦Delete⟧/).click());
    await modalWith(/Delete Fine-tuning Job/);
    const confirm = createWrapper(document.body).findAllModals()[0].findFooter()!.findAllButtons()[1];
    act(() => confirm.click());
    // PR 1's describeServerText words it from the catalog; the request id is a value, kept as sent.
    expect(await screen.findByText('⟦An unexpected server error occurred. Request ID: ⟧r-1')).toBeInTheDocument();
    expect(textOutsideCatalog(createWrapper(document.body).findFlashbar()!.getElement(), { allowed: ['r-1'] })).toEqual([]);
  });

  it('falls back to a catalog sentence when a refused delete gives no reason', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) => (query.includes('DeleteFinetuningJob') ? Promise.reject(new Error('')) : undefined));
    page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => buttonByText(/⟦Delete⟧/).click());
    await modalWith(/Delete Fine-tuning Job/);
    const confirm = createWrapper(document.body).findAllModals()[0].findFooter()!.findAllButtons()[1];
    act(() => confirm.click());
    expect(await screen.findByText('⟦Failed to delete fine-tuning job.⟧')).toBeInTheDocument();
    expect(screen.getByText('⟦Error⟧')).toBeInTheDocument();
    expect(textOutsideCatalog(createWrapper(document.body).findFlashbar()!.getElement())).toEqual([]);
  });
});

describe('the Create Configuration Profile dialog under fr-CA', () => {
  const open = async () => {
    const view = page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => buttonByText(/⟦Create Config Profile⟧/).click());
    const dialog = await modalWith(/Create Configuration Profile with Custom Model/);
    await waitFor(() => expect(mockGraphql.mock.calls.some(([arg]) => String(arg.query).includes('GetConfigVersions'))).toBe(true));
    return { view, dialog };
  };

  const pickSource = async (dialog: ModalWrapper, index = 2) => {
    const select = createWrapper(dialog.getElement()).findSelect()!;
    act(() => select.openDropdown());
    await waitFor(() => expect(select.findDropdown().findOptions().length).toBeGreaterThan(0));
    act(() => select.selectOption(index));
  };

  const setName = (dialog: ModalWrapper, name: string) => {
    const inputs = createWrapper(dialog.getElement()).findAllInputs();
    act(() => inputs[0].setInputValue(name));
  };

  const submit = (dialog: ModalWrapper) => act(() => dialog.findFooter()!.findAllButtons()[1].click());

  it('shows only catalog text in the dialog, with its drop-down open', async () => {
    const { dialog } = await open();
    // The active profile's label comes from an existing message of the profile picker.
    const allowed = [...FIXTURE_DATA, 'default'];
    expect(textOutsideCatalog(dialog.getElement(), { allowed })).toEqual([]);
    const select = createWrapper(dialog.getElement()).findSelect()!;
    act(() => select.openDropdown());
    await waitFor(() => expect(select.findDropdown().findOptions()).toHaveLength(2));
    expect(textOutsideCatalog(select.findDropdown().getElement()!, { allowed })).toEqual([]);
  });

  it.each([
    ['a name with a space', 2, 'bad name', /⟦Profile name can only contain letters, numbers, periods, hyphens, and underscores.⟧/],
    ['a long name', 2, 'a'.repeat(51), /⟦Profile name cannot exceed 50 characters.⟧/],
    ['the reserved name', 2, 'default', /⟦Cannot use "default" as a profile name — it is reserved.⟧/],
    ['a name already taken', 2, 'invoices', /⟦A configuration profile named "⟧invoices⟦" already exists. Please choose a different name.⟧/],
  ])('says in the catalog that %s is refused', async (_label, source, name, message) => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { dialog } = await open();
    await pickSource(dialog, source);
    setName(dialog, name);
    submit(dialog);
    await waitFor(() => expect(dialog.getElement().textContent).toMatch(message));
  });

  // The "select a source" and "enter a name" sentences of validateForm cannot show: the Create button
  // stays disabled until a source is picked and the name is not blank, so the form is never submitted.
  it('keeps Create disabled when no source profile is chosen', async () => {
    const { dialog } = await open();
    setName(dialog, 'my-config');
    expect(dialog.findFooter()!.findAllButtons()[1].getElement()).toBeDisabled();
  });

  it('keeps Create disabled when the name is blank', async () => {
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, ' ');
    expect(dialog.findFooter()!.findAllButtons()[1].getElement()).toBeDisabled();
  });

  it('warns in the catalog when no stage is ticked', async () => {
    const { dialog } = await open();
    const [extraction] = createWrapper(dialog.getElement()).findAllCheckboxes();
    act(() => extraction.findNativeInput().click());
    expect(await screen.findByText(/⟦Please select at least one pipeline stage \(Extraction or Classification\).⟧/)).toBeInTheDocument();
    expect(textOutsideCatalog(dialog.getElement(), { allowed: [...FIXTURE_DATA, 'default'] })).toEqual([]);
  });

  it("shows the server's validation problems after a catalog sentence", async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) =>
      query.includes('UpdateConfiguration')
        ? {
            data: {
              updateConfiguration: {
                success: false,
                error: {
                  message: 'm',
                  validationErrors: [
                    { field: 'extraction.model', message: 'bad' },
                    { field: 'x', message: 'y' },
                  ],
                },
              },
            },
          }
        : undefined,
    );
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    expect(await screen.findByText('⟦Configuration validation failed: ⟧extraction.model: bad; x: y')).toBeInTheDocument();
  });

  it("shows the server's reason for a refused create as it is", async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) =>
      query.includes('UpdateConfiguration')
        ? { data: { updateConfiguration: { success: false, error: { message: 'Quota reached.' } } } }
        : undefined,
    );
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    expect(await screen.findByText('Quota reached.')).toBeInTheDocument();
  });

  it.each([
    ['a refused create', 'UpdateConfiguration', { data: { updateConfiguration: { success: false, error: { message: 'SERVER' } } } }],
    ['an unreadable source', 'GetConfigVersion(', { data: { getConfigVersion: { success: false, error: { message: 'SERVER' } } } }],
    ['an unexpected failure', 'UpdateConfiguration', 'THROW'],
  ])("words the server's generic error from the catalog for %s", async (_label, call, answer) => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const sent = 'An unexpected server error occurred. Request ID: r-2';
    respond(JOB, (query) => {
      if (!query.includes(call)) return undefined;
      if (answer === 'THROW') return Promise.reject(new Error(sent));
      return JSON.parse(JSON.stringify(answer).replace('SERVER', sent));
    });
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    // PR 1's describeServerText words it from the catalog; the request id is a value, kept as sent.
    expect(await screen.findByText('⟦An unexpected server error occurred. Request ID: ⟧r-2')).toBeInTheDocument();
  });

  it("words the server's generic error from the catalog when the profile list cannot be read", async () => {
    const sent = 'An unexpected server error occurred. Request ID: r-3';
    respond(JOB, (query) =>
      query.includes('GetConfigVersions') ? { data: { getConfigVersions: { success: false, error: { message: sent } } } } : undefined,
    );
    await open();
    // Shown as sent before, the server's generic error read in English inside the French dialog.
    expect(await screen.findByText('⟦An unexpected server error occurred. Request ID: ⟧r-3')).toBeInTheDocument();
  });

  it('falls back to a catalog sentence when the server gives no reason', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) => (query.includes('UpdateConfiguration') ? { data: { updateConfiguration: { success: false } } } : undefined));
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    expect(await screen.findByText('⟦Failed to create configuration profile.⟧')).toBeInTheDocument();
  });

  it('falls back to a catalog sentence when the source cannot be read', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) => (query.includes('GetConfigVersion(') ? { data: { getConfigVersion: { success: false } } } : undefined));
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    expect(await screen.findByText('⟦Failed to fetch source configuration.⟧')).toBeInTheDocument();
  });

  it('falls back to a catalog sentence for an unexpected failure that is not an Error', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) => (query.includes('GetConfigVersion(') ? Promise.reject('boom') : undefined));
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    expect(await screen.findByText('⟦An unexpected error occurred.⟧')).toBeInTheDocument();
    expect(textOutsideCatalog(dialog.getElement(), { allowed: [...FIXTURE_DATA, 'default'] })).toEqual([]);
  });

  it('shows a catalog sentence when the profile list cannot be read, and follows a language switch', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    respond(JOB, (query) => (query.includes('GetConfigVersions') ? Promise.reject(new Error('boom')) : undefined));
    const view = page();
    await screen.findByText(/⟦Job Details⟧/);
    act(() => buttonByText(/⟦Create Config Profile⟧/).click());
    await screen.findByText('⟦Failed to fetch configuration profiles.⟧');
    view.setLocale('en');
    await screen.findByText('Failed to fetch configuration profiles.');
  });

  it('closes and shows the notification as catalog text, with the name in bold and the link to Configuration', async () => {
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    expect(dialog.isVisible()).toBe(true);
    submit(dialog);
    const notification = await screen.findByText(/⟦Config Profile Created⟧/);
    expect(notification).toBeInTheDocument();
    expect(dialog.isVisible()).toBe(false);
    const flash = createWrapper(document.body).findFlashbar()!.getElement();
    expect(screen.getByText('my-config').tagName).toBe('STRONG');
    expect(screen.getByText('⟦Configuration⟧', { selector: 'a' })).toHaveAttribute('href', '#/configuration');
    expect(textOutsideCatalog(flash, { allowed: ['my-config'] })).toEqual([]);
  });

  // The profile lists show the saved description later, so a French user reads it.
  it('saves catalog text as the description when the Description field is left empty', async () => {
    const { dialog } = await open();
    await pickSource(dialog);
    setName(dialog, 'my-config');
    submit(dialog);
    await screen.findByText(/⟦Config Profile Created⟧/);
    const [[update]] = mockGraphql.mock.calls.filter(([arg]) => String(arg.query).includes('UpdateConfiguration'));
    expect(update.variables.description).toBe('⟦Created from ⟧invoices⟦ with custom model deployment from job "⟧invoice-extraction-v1⟦"⟧');
  });
});

describe('the help panels under fr-CA', () => {
  it('shows only catalog text in the Custom Models panel', async () => {
    const { container } = renderWithIntl(<ToolsPanel />, FR_CA);
    await screen.findByText(/⟦Features⟧/);
    // Cloudscape's note on the external-link icon.
    expect(textOutsideCatalog(container, { allowed: ['S’ouvre dans un nouvel onglet'] })).toEqual([]);
  });

  it('shows only catalog text in the fine-tuning job panel', async () => {
    const { container } = renderWithIntl(<JobToolsPanel />, FR_CA);
    await screen.findByText(/⟦Details⟧/);
    expect(textOutsideCatalog(container, { allowed: ['S’ouvre dans un nouvel onglet'] })).toEqual([]);
  });
});

describe('the fine-tuning job page under en', () => {
  const renderEn = () =>
    render(
      <IntlProvider locale="en">
        <Routed>
          <FinetuningJobDetail />
        </Routed>
      </IntlProvider>,
    );

  it('reads the Overview tab as before', async () => {
    const { container } = renderEn();
    await screen.findByText('Job Details');
    const text = container.textContent ?? '';
    expect(text).toContain('invoice-extraction-v1 COMPLETED');
    expect(text).toContain('Deployment StatusDeployed');
    expect(text).toContain('On-Demand (pay-per-token)');
    expect(text).toContain(
      'Using this model: You can invoke this custom model using the deployment ARN above with the Bedrock InvokeModel API. The model is billed on-demand (pay-per-token) with no hourly charges.',
    );
    expect(screen.getByText('Overview')).toBeInTheDocument();
    expect(screen.getAllByText('Documents').length).toBeGreaterThan(0);
  });

  it('reads the not-found page as it always did', async () => {
    respond(null);
    renderEn();
    expect(
      await screen.findByText('The fine-tuning job with ID "job-1" was not found. It may have been deleted or the ID is incorrect.'),
    ).toBeInTheDocument();
  });

  it('reads the profile created notification as it always did', async () => {
    renderEn();
    await screen.findByText('Job Details');
    act(() => buttonByText(/Create Config Profile/).click());
    const dialog = await modalWith(/Create Configuration Profile with Custom Model/);
    await waitFor(() => expect(mockGraphql.mock.calls.some(([arg]) => String(arg.query).includes('GetConfigVersions'))).toBe(true));
    const select = createWrapper(dialog.getElement()).findSelect()!;
    act(() => select.openDropdown());
    await waitFor(() => expect(select.findDropdown().findOptions().length).toBeGreaterThan(0));
    act(() => select.selectOption(2));
    act(() => createWrapper(dialog.getElement()).findAllInputs()[0].setInputValue('my-config'));
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    await waitFor(() =>
      expect(document.body.textContent).toContain(
        'Config Profile CreatedConfiguration profile my-config created successfully with the custom model deployment ARN. You can view and edit it in the Configuration page.',
      ),
    );
  });

  it('saves the default description as it always did', async () => {
    renderEn();
    await screen.findByText('Job Details');
    act(() => buttonByText(/Create Config Profile/).click());
    const dialog = await modalWith(/Create Configuration Profile with Custom Model/);
    await waitFor(() => expect(mockGraphql.mock.calls.some(([arg]) => String(arg.query).includes('GetConfigVersions'))).toBe(true));
    const select = createWrapper(dialog.getElement()).findSelect()!;
    act(() => select.openDropdown());
    await waitFor(() => expect(select.findDropdown().findOptions().length).toBeGreaterThan(0));
    act(() => select.selectOption(2));
    act(() => createWrapper(dialog.getElement()).findAllInputs()[0].setInputValue('my-config'));
    act(() => dialog.findFooter()!.findAllButtons()[1].click());
    await screen.findByText('Config Profile Created');
    const [[update]] = mockGraphql.mock.calls.filter(([arg]) => String(arg.query).includes('UpdateConfiguration'));
    expect(update.variables.description).toBe('Created from invoices with custom model deployment from job "invoice-extraction-v1"');
  });

  it("reads the Create Configuration Profile dialog's name rule, stage options and placeholder as before", async () => {
    renderEn();
    await screen.findByText('Job Details');
    act(() => buttonByText(/Create Config Profile/).click());
    const dialog = await modalWith(/Create Configuration Profile with Custom Model/);
    const text = dialog.findContent().getElement().textContent ?? '';
    expect(text).toContain("Max 50 characters. Cannot be 'default'.");
    expect(text).toContain('Extraction — Set extraction.model to the custom model deployment ARN');
    expect(text).toContain(
      'Classification — Use the custom model deployment ARN for the call that assigns the class (Split and classify together, or Split first, then classify each section → Section classification)',
    );
    expect(createWrapper(dialog.getElement()).findAllInputs()[1].findNativeInput().getElement()).toHaveAttribute(
      'placeholder',
      'Created from source config with custom model from "invoice-extraction-v1"',
    );
  });
});
