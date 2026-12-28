// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Single Document and Policy Discovery tabs under `fr-CA` with a marked catalog: every text
 * the upload form, its alerts, its upload results, the jobs table, its drop-downs and its
 * preferences dialog show comes from the catalog. File names, class names, profile names and
 * the texts the server sends for a job are data and stay as stored. In English the plurals read
 * at 0, 1 and 2, and the Status column sorts by the label it shows.
 */

import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { formatDateTime } from '../../../i18n/format';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';

const { graphql, settingsState } = vi.hoisted(() => ({
  graphql: vi.fn(),
  settingsState: { settings: { DiscoveryBucket: 'discovery-bucket' } as Record<string, string> },
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../graphql/generated', () => ({
  uploadDiscoveryDocument: 'uploadDiscoveryDocument',
  listDiscoveryJobs: 'listDiscoveryJobs',
  deleteDiscoveryJob: 'deleteDiscoveryJob',
  autoDetectSections: 'autoDetectSections',
  getConfigVersion: 'getConfigVersion',
}));
vi.mock('../../../contexts/settings', () => ({ default: () => settingsState }));

const { versions } = vi.hoisted(() => ({
  versions: [
    { versionName: 'default', isActive: false, adminOnlyWrite: true },
    { versionName: 'production', isActive: true, adminOnlyWrite: false },
    { versionName: 'staging', isActive: false, adminOnlyWrite: false },
  ],
}));
// The real hook words the active profile's option label ("production (Active)") from the catalog: here the label is
// marked under fr-CA, read from the UI's intl each time the options are built, so an option kept in state would keep
// the old language.
vi.mock('../../../hooks/use-configuration-versions', async () => {
  const { useIntl } = await import('react-intl');
  const useConfigurationVersions = () => {
    const intl = useIntl();
    const getVersionOptions = () =>
      versions.map((v) => ({ value: v.versionName, label: intl.locale === 'fr-CA' ? `⟦${v.versionName}⟧` : v.versionName }));
    return { versions, loading: false, getVersionOptions, fetchVersions: () => undefined };
  };
  return { default: useConfigurationVersions };
});
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, canWrite: true, loading: false, sessionError: false }),
}));

import DiscoveryPanel from '../DiscoveryPanel';

// Half an hour ago, inside the default time range of the jobs table.
const CREATED_AT = new Date(Date.now() - 30 * 60 * 1000).toISOString();
const UPDATED_AT = new Date(Date.parse(CREATED_AT) + 45 * 1000).toISOString();
const dateOptions = { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' } as const;

const job = (jobId: string, status: string, over: Record<string, unknown> = {}) => ({
  jobId,
  documentKey: `document/20261201_100000_${jobId}.pdf`,
  version: 'production',
  status,
  createdAt: CREATED_AT,
  updatedAt: UPDATED_AT,
  ...over,
});

const JOBS = [
  job('invoice', 'COMPLETED', {
    discoveredClassName: 'invoice_class',
    multiInstanceHint: JSON.stringify({ class_name: 'invoice_class', instance_count: 3, already_multi_instance: false }),
    pageRange: '1-3',
  }),
  job('failed', 'FAILED', { errorMessage: 'Model refused the request' }),
  job('running', 'IN_PROGRESS', { statusMessage: 'Analyzing page 2' }),
  job('queued', 'PENDING'),
  job('optimizing', 'OPTIMIZATION_IN_PROGRESS'),
  job('optimized', 'OPTIMIZATION_COMPLETED', { discoveredClassName: 'receipt_class' }),
  job('optfailed', 'OPTIMIZATION_FAILED'),
  job('mystery', 'MYSTERY_STATE'),
];

// Texts that are data, not catalog: file names, class names, profile names, what the server sent.
const FIXTURE_DATA = [
  'invoice.pdf',
  'failed.pdf',
  'running.pdf',
  'queued.pdf',
  'optimizing.pdf',
  'optimized.pdf',
  'optfailed.pdf',
  'mystery.pdf',
  'failed',
  'running',
  'queued',
  'optimizing',
  'optimized',
  'optfailed',
  'mystery',
  'document/20261201_100000_',
  'invoice_class',
  'receipt_class',
  'production',
  'staging',
  'default',
  'Model refused the request',
  'Analyzing page 2',
  // A status the page has no label for is shown as stored.
  'MYSTERY_STATE',
  // The first twelve characters of a job identifier, shown with an ellipsis.
  '...',
  // The creation time as the French formatter writes it.
  formatDateTime(new Date(CREATED_AT), 'fr-CA', dateOptions),
  // The file names the tests choose.
  'rider.pdf',
  'truth.json',
  // Cloudscape's own French built-ins (the information alert's icon label, the external link note, the page size words).
  'Informations',
  'Avertissement',
  'Erreur',
  'Page précédente',
  'Page\u00a01 de toutes les pages',
  "Ignorer l'alerte",
  'Effacer',
  'Page suivante',
];

// The jobs are in the table once its loading text is gone.
const jobsLoaded = async () => {
  await screen.findByText('MYSTERY_STATE');
  await waitFor(() => expect(document.body.textContent).not.toContain('⟦Loading discovery jobs...⟧'));
};

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const respond = (jobs: unknown[] = JOBS) => {
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: jobs } } };
    if (query === 'getConfigVersion')
      return { data: { getConfigVersion: { success: true, Custom: JSON.stringify({ policy_classes: [] }) } } };
    if (query === 'uploadDiscoveryDocument') {
      return {
        data: {
          uploadDiscoveryDocument: {
            presignedUrl: JSON.stringify({ url: 'https://upload.example/', fields: { key: 'k' } }),
            objectKey: 'document/rider.pdf',
            usePostMethod: 'true',
          },
        },
      };
    }
    return { data: {} };
  });
};

beforeEach(() => {
  graphql.mockReset();
  settingsState.settings = { DiscoveryBucket: 'discovery-bucket' };
  respond();
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, status: 204, text: async () => '' })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const renderPanel = (discoveryType: 'classes' | 'rules' = 'classes', options: Record<string, unknown> = FR_CA) =>
  renderWithIntl(
    <MemoryRouter>
      <DiscoveryPanel discoveryType={discoveryType} />
    </MemoryRouter>,
    options,
  );

const choosePdf = (container: HTMLElement) => {
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(['%PDF-1.4'], 'rider.pdf', { type: 'application/pdf' })] } });
};

describe('DiscoveryPanel under fr-CA', () => {
  it('shows only catalog text on the form and the jobs table', async () => {
    const { container } = renderPanel();
    await screen.findByText(/⟦Important Notice⟧/, { selector: 'div,span,h2' }).catch(() => screen.findByText('MYSTERY_STATE'));
    await jobsLoaded();
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the status labels and sorts the Status column by the label it shows, not by the stored value', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    for (const label of ['Completed', 'Failed', 'In Progress', 'Pending', 'Optimizing', 'Optimized', 'Optimization Failed']) {
      expect(container.textContent).toContain(`⟦${label}⟧`);
    }
    const table = createWrapper(container).findTable()!;
    act(() => table.findColumnSortingArea(3 + 1)!.click());
    const order = table.findRows().map((_, index) => (table.findBodyCell(index + 1, 2)!.getElement().textContent ?? '').split('.pdf')[0]);
    // By the labels shown: Completed, Failed, In Progress, Optimization Failed, Optimized, Optimizing, Pending; a status
    // with no label (shown as stored) after them. By the stored values the order would be different.
    expect(order).toEqual(['invoice', 'failed', 'running', 'optfailed', 'optimized', 'optimizing', 'queued', 'mystery']);
  });

  it('shows only catalog text for a chosen PDF with its mode tiles, and for a chosen ground truth file', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    choosePdf(container);
    await screen.findByText(/⟦Discovery Mode⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    const truth = container.querySelectorAll('input[type="file"]')[1] as HTMLInputElement;
    fireEvent.change(truth, { target: { files: [new File(['{}'], 'truth.json', { type: 'application/json' })] } });
    await screen.findByText(/Valid JSON/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows catalog text for the read-only default profile and for the save modes', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    const wrapper = createWrapper(container);
    const profile = wrapper.findSelect()!;
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('default'));
    await screen.findByText(/read-only and cannot be overwritten/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);

    // Replace on the active profile (production) is refused before anything is uploaded.
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('production'));
    fireEvent.click(screen.getByLabelText(/Replace existing schema/));
    await screen.findByText(/⟦Replace can't be used on the active configuration profile/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);

    // Replace on another profile warns, with the profile name in bold.
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    await screen.findByText(/immediately, before discovery runs/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('words the chosen profile in the new language on a language switch, and resets and requests nothing', async () => {
    const view = renderPanel();
    await jobsLoaded();
    const profile = createWrapper(view.container).findSelect()!;
    const trigger = () => profile.findTrigger().getElement().textContent;
    // The active profile is chosen by default.
    await waitFor(() => expect(trigger()).toContain('⟦production⟧'));
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    fireEvent.click(screen.getByLabelText(/Replace existing schema/));
    await screen.findByText(/immediately, before discovery runs/);
    expect(trigger()).toContain('⟦staging⟧');
    const requests = graphql.mock.calls.length;

    view.setLocale('en');
    await waitFor(() => expect(trigger()).toContain('staging'));
    expect(trigger()).not.toContain('⟦');
    // The save mode and the profile are kept: the replace warning still names the profile.
    await screen.findByText(/Replace mode removes all existing document classes in profile/);
    expect(view.container.textContent).toContain('staging');
    expect(graphql.mock.calls.length).toBe(requests);

    view.setLocale('fr-CA');
    await waitFor(() => expect(trigger()).toContain('⟦staging⟧'));
  });

  it('shows catalog text in the table preferences dialog and the time range drop-down', async () => {
    renderPanel();
    await jobsLoaded();
    const table = createWrapper(document.body).findTable()!;
    act(() => createWrapper(document.body).findCollectionPreferences()!.findTriggerButton().click());
    const dialog = createWrapper(document.body).findCollectionPreferences()!.findModal()!;
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(dialog.getElement().textContent).toContain('⟦Page size⟧');
    act(() => dialog.findCancelButton()!.click());

    const select = createWrapper(document.body)
      .findAllSelects()
      .find((s) => /⟦Last 2 days⟧/.test(s.getElement().textContent ?? ''))!;
    act(() => select.openDropdown());
    const options = select
      .findDropdown()
      .findOptions()
      .map((o) => o.getElement().textContent);
    expect(options).toEqual(['⟦Last hour⟧', '⟦Last 24 hours⟧', '⟦Last 2 days⟧', '⟦Last 7 days⟧', '⟦All time⟧']);
    expect(table).toBeTruthy();
  });

  it('shows catalog text in both empty states', async () => {
    respond([]);
    const { container } = renderPanel();
    await screen.findByText(/⟦Upload documents above to start discovery analysis.⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    const filter = createWrapper(container).findTable()!.findTextFilter()!;
    act(() => filter.findInput().setInputValue('zzz'));
    await screen.findByText(/⟦No jobs match the current filter.⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows catalog text for the upload phase, a refused upload and the Upload Results', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    choosePdf(container);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 500, text: async () => 'boom' })),
    );
    const profile = createWrapper(container).findSelect()!;
    await waitFor(() => expect(profile.findTrigger().getElement().textContent).toContain('production'));
    const start = screen.getByRole('button', { name: /Start Discovery/ }) as HTMLButtonElement;
    await act(async () => {
      fireEvent.click(start);
    });
    await screen.findByText(/HTTP error! status: ⟧500/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows catalog text when the server asks for a PUT upload and when the Discovery bucket is missing', async () => {
    const { container, unmount } = renderPanel();
    await jobsLoaded();
    choosePdf(container);
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'uploadDiscoveryDocument')
        return { data: { uploadDiscoveryDocument: { presignedUrl: '{}', objectKey: 'k', usePostMethod: 'false' } } };
      if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
      return { data: {} };
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
    });
    await screen.findByText(/Server returned PUT method which is not supported/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    unmount();

    settingsState.settings = {};
    const missing = renderPanel();
    await screen.findByText(/⟦Discovery bucket not configured⟧/);
    expect(textOutsideCatalog(missing.container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('words the errors and the upload results in the new language on a language switch, and requests nothing again', async () => {
    const view = renderPanel();
    await jobsLoaded();
    choosePdf(view.container);
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'uploadDiscoveryDocument')
        return { data: { uploadDiscoveryDocument: { presignedUrl: '{}', objectKey: 'k', usePostMethod: 'false' } } };
      if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
      return { data: {} };
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
    });
    await screen.findByText(/⟦Server returned PUT method which is not supported/);
    const calls = () => graphql.mock.calls.length;
    const before = calls();
    view.setLocale('en');
    await screen.findByText('Upload process failed: Server returned PUT method which is not supported. Please update your backend code.');
    expect(calls()).toBe(before);
  });

  it('formats the size of the file being uploaded when drawn, so a language switch reformats it', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise(() => undefined)),
    );
    const view = renderPanel('classes', { locale: 'en', enabledLocales: ['en', 'fr-CA'] });
    await jobsLoaded();
    const input = view.container.querySelector('input[type="file"]') as HTMLInputElement;
    const big = new File([new Uint8Array(1.5 * 1024 * 1024)], 'rider.pdf', { type: 'application/pdf' });
    fireEvent.change(input, { target: { files: [big] } });
    const profile = createWrapper(view.container).findSelect()!;
    await waitFor(() => expect(profile.findTrigger().getElement().textContent).toContain('production'));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
    });
    await screen.findByText('Uploading document to S3 (1.5 MB)...');
    // English has no catalog of its own: register the marked French one before the switch.
    setFixtureCatalog('fr-CA', markedCatalog());
    view.setLocale('fr-CA');
    await screen.findByText('⟦Uploading document to S3 (⟧1,5⟦ MB)...⟧');
    view.setLocale('en');
    await screen.findByText('Uploading document to S3 (1.5 MB)...');
  });

  describe("the server's text and a caught error, worded when drawn", () => {
    // The French of the backend's codes and generic error, as PR 1's catalog has them.
    const WITH_CODES = {
      ...markedCatalog(),
      'common.apiError.code.staleEdit': 'Modification périmée : {detail}',
      'common.apiError.internal': 'Une erreur serveur inattendue s’est produite. ID de requête : {requestId}',
    };
    const FR_CODES = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: WITH_CODES } as const;

    it("words a code and the generic error in a job's error and status message, and finds them by the text shown", async () => {
      respond([
        job('coded', 'FAILED', { errorMessage: 'STALE_EDIT: stale detail' }),
        job('generic', 'FAILED', { errorMessage: 'An unexpected server error occurred. Request ID: req-1' }),
        job('running', 'IN_PROGRESS', { statusMessage: 'STALE_EDIT: running detail' }),
      ]);
      const view = renderPanel('classes', FR_CODES);
      await screen.findByText(/Modification périmée : running detail/);
      expect(view.container.textContent).toContain('Modification périmée : stale detail');
      expect(view.container.textContent).toContain('Une erreur serveur inattendue s’est produite. ID de requête : req-1');
      expect(view.container.textContent).not.toContain('STALE_EDIT');
      const filter = createWrapper(view.container).findTable()!.findTextFilter()!;
      act(() => filter.findInput().setInputValue('périmée'));
      await waitFor(() => expect(createWrapper(view.container).findTable()!.findRows()).toHaveLength(1));
      act(() => filter.findInput().setInputValue(''));
      const requests = graphql.mock.calls.length;
      view.setLocale('en');
      await screen.findByText('STALE_EDIT: running detail');
      expect(graphql.mock.calls.length).toBe(requests);
    });

    it('shows the message of an Amplify { errors } rejection in an upload result, not [object Object], and rewords it on a switch', async () => {
      const view = renderPanel('classes', FR_CODES);
      await jobsLoaded();
      choosePdf(view.container);
      graphql.mockImplementation(async ({ query }: { query: string }) => {
        if (query === 'uploadDiscoveryDocument') throw { errors: [{ message: 'STALE_EDIT: upload detail' }] };
        if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
        return { data: {} };
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
      });
      await screen.findByText(/Modification périmée : upload detail/);
      expect(view.container.textContent).not.toContain('[object Object]');
      view.setLocale('en');
      await screen.findByText('Upload process failed: STALE_EDIT: upload detail');
    });

    it('rewords a ground truth file that is not valid JSON on a language switch', async () => {
      const view = renderPanel();
      await jobsLoaded();
      choosePdf(view.container);
      await screen.findByText(/⟦Discovery Mode⟧/);
      const truth = view.container.querySelectorAll('input[type="file"]')[1] as HTMLInputElement;
      fireEvent.change(truth, { target: { files: [new File(['{'], 'truth.json', { type: 'application/json' })] } });
      await screen.findByText(/⟦Invalid JSON format in ground truth file: ⟧/);
      expect(view.container.textContent).toMatch(/ground truth file: ⟧⟦/);
      view.setLocale('en');
      await screen.findByText(/^Invalid JSON format in ground truth file: (?!.*⟦)/);
    });
  });

  it('shows only catalog text on the Policy Discovery tab', async () => {
    const { container } = renderPanel('rules');
    await jobsLoaded();
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });
});
