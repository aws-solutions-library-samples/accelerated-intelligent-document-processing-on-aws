// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Multiple Documents tab under `fr-CA` with a marked catalog: every text the start form,
 * its alerts, its drop-downs, the jobs table (statuses, pipeline steps, durations, results)
 * and its preferences dialog show comes from the catalog. Bucket names, folder prefixes, file
 * names, class names and the texts the server sends for a job are data and stay as stored.
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { formatDateTime } from '../../../i18n/format';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../api/discovery-zip-upload', () => ({ uploadDiscoveryZip: vi.fn() }));
vi.mock('../../../graphql/generated', () => ({
  startMultiDocDiscovery: 'startMultiDocDiscovery',
  listDiscoveryJobs: 'listDiscoveryJobs',
  deleteDiscoveryJob: 'deleteDiscoveryJob',
}));
vi.mock('../../../contexts/settings', () => ({
  default: () => ({ settings: { DiscoveryBucket: 'discovery-bucket', TestSetBucket: 'test-set-bucket', InputBucket: 'input-bucket' } }),
}));

const { versions } = vi.hoisted(() => ({
  versions: [
    { versionName: 'default', isActive: false, adminOnlyWrite: true },
    { versionName: 'production', isActive: true, adminOnlyWrite: false },
    { versionName: 'staging', isActive: false, adminOnlyWrite: false },
  ],
}));
// The real hook words a profile's option label (" (Active)") from the catalog: here the label is marked under fr-CA, as
// read from the UI's intl each time the options are built, so an option kept in state would keep the old language.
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
  default: () => ({ isAdmin: true, canWrite: true, loading: false, sessionError: false, subject: 'sub-1' }),
}));

import MultiDocDiscoveryPanel from '../MultiDocDiscoveryPanel';

// Half an hour ago, inside the default time range of the jobs table.
const CREATED_AT = new Date(Date.now() - 30 * 60 * 1000).toISOString();
const UPDATED_AT = new Date(Date.parse(CREATED_AT) + 135 * 1000).toISOString();
const dateOptions = { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' } as const;

const CLASSES = JSON.stringify([
  ...['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf'].map((name, i) => ({
    cluster_id: i,
    classification: `${name}_class`,
    json_schema: {},
    document_count: 3,
  })),
  { cluster_id: 9, classification: 'broken_class', json_schema: {}, document_count: 2, error: 'no schema' },
]);

const job = (jobId: string, status: string, over: Record<string, unknown> = {}) => ({
  jobId,
  status,
  jobType: 'multi-document',
  version: 'production',
  createdAt: CREATED_AT,
  updatedAt: UPDATED_AT,
  ...over,
});

const JOBS = [
  job('done', 'COMPLETED', { documentKey: 'prefix/docs/', discoveredClasses: CLASSES, totalDocuments: 40, clustersFound: 8 }),
  job('failed', 'FAILED', { errorMessage: 'Embedding model unavailable', totalDocuments: 1 }),
  job('queued', 'QUEUED'),
  job('embedding', 'EMBEDDING', { currentStep: 'EMBEDDING', totalDocuments: 12 }),
  job('clustering', 'CLUSTERING', { currentStep: 'CLUSTERING' }),
  job('mystery', 'MYSTERY_STATE', { currentStep: 'MYSTERY_STEP' }),
];

const FIXTURE_DATA = [
  'done',
  'failed',
  'queued',
  'embedding',
  'clustering',
  'mystery',
  'prefix/docs/',
  'alpha_class',
  'bravo_class',
  'charlie_class',
  'delta_class',
  'echo_class',
  'production',
  'staging',
  'default',
  'Embedding model unavailable',
  // A status or step the page has no label for is shown as stored.
  'MYSTERY_STATE',
  'MYSTERY_STEP',
  // The first twelve characters of a job identifier, shown with an ellipsis.
  '...',
  // The creation time as the French formatter writes it.
  formatDateTime(new Date(CREATED_AT), 'fr-CA', dateOptions),
  // Fixture bucket names, shown under the bucket options.
  'discovery-bucket',
  'test-set-bucket',
  'input-bucket',
  'docs.zip',
  // The signed-in user's own upload folder, named by the hint under the S3 Prefix field.
  'discovery-uploads/sub-1/',
  // The example folder path in the S3 Prefix placeholder: a path, not text to translate.
  'documents/my-collection/',
  // Cloudscape's own French built-ins.
  'Informations',
  'Avertissement',
  'Erreur',
  'Effacer',
  'Page précédente',
  'Page\u00a01 de toutes les pages',
  'Page suivante',
  "Ignorer l'alerte",
];

// The jobs are in the table once its loading text is gone.
const jobsLoaded = async () => {
  await screen.findByText('MYSTERY_STATE');
  await waitFor(() => expect(document.body.textContent).not.toContain('⟦Loading discovery jobs...⟧'));
};

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

beforeEach(() => {
  graphql.mockReset();
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: JOBS } } };
    return { data: {} };
  });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const renderPanel = () =>
  renderWithIntl(
    <MemoryRouter>
      <MultiDocDiscoveryPanel />
    </MemoryRouter>,
    FR_CA,
  );

const check = (root: Element) => expect(textOutsideCatalog(root, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);

describe('MultiDocDiscoveryPanel under fr-CA', () => {
  it('shows only catalog text on the form and the jobs table', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    check(container);
    expect(container.textContent).toContain('⟦Generating Embeddings⟧');
    expect(container.textContent).toContain('⟦Complete⟧');
  });

  it('shows the S3 path form with its bucket drop-down, and the zip form', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    const bucket = createWrapper(container)
      .findAllSelects()
      .find((s) => /⟦Select a bucket⟧/.test(s.getElement().textContent ?? ''))!;
    act(() => bucket.openDropdown());
    const labels = bucket
      .findDropdown()
      .findOptions()
      .map((o) => o.getElement().textContent ?? '');
    expect(labels.map((l) => l.replace(/discovery-bucket|test-set-bucket|input-bucket/, ''))).toEqual([
      '⟦Discovery Bucket⟧',
      '⟦Test Set Bucket⟧',
      '⟦Input Bucket⟧',
    ]);
    check(container);
    act(() => bucket.selectOptionByValue('discovery-bucket'));
    check(container);

    fireEvent.click(screen.getByText('⟦Zip Upload⟧'));
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: [new File(['PK'], 'docs.zip', { type: 'application/zip' })] } });
    await screen.findByText(/MB\)/);
    check(container);
  });

  it('shows catalog text for the default profile, the save modes and the replace guard', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    const profile = createWrapper(container).findSelect()!;
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('default'));
    await screen.findByText(/read-only and cannot be overwritten/);
    check(container);

    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('production'));
    fireEvent.click(screen.getByLabelText(/Replace existing schema/));
    await screen.findByText(/⟦Replace can't be used on the active configuration profile/);
    check(container);

    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    await screen.findByText(/immediately, before discovery runs/);
    check(container);
  });

  it('shows catalog text for a refused start, and when the start button is working', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    const profile = createWrapper(container).findSelect()!;
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    const prefix = container.querySelector('input[placeholder="documents/my-collection/"]') as HTMLInputElement;
    fireEvent.change(prefix, { target: { value: 'docs/' } });
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'startMultiDocDiscovery') throw new Error('');
      if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: JOBS } } };
      return { data: {} };
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
    });
    await screen.findByText(/⟦Failed to start discovery⟧/);
    check(container);
  });

  it('words a refused start in the new language on a language switch, and requests nothing again', async () => {
    const view = renderPanel();
    await jobsLoaded();
    const profile = createWrapper(view.container).findSelect()!;
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    fireEvent.change(view.container.querySelector('input[placeholder="documents/my-collection/"]') as HTMLInputElement, {
      target: { value: 'docs/' },
    });
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'startMultiDocDiscovery') throw new Error('');
      if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: JOBS } } };
      return { data: {} };
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
    });
    await screen.findByText(/⟦Failed to start discovery⟧/);
    const before = graphql.mock.calls.length;
    view.setLocale('en');
    await screen.findByText('Failed to start discovery');
    expect(graphql.mock.calls.length).toBe(before);
  });

  it('words the chosen bucket and profile in the new language on a language switch, and resets and requests nothing', async () => {
    const view = renderPanel();
    await jobsLoaded();
    const wrapper = createWrapper(view.container);
    const bucket = wrapper.findAllSelects().find((s) => /⟦Select a bucket⟧/.test(s.getElement().textContent ?? ''))!;
    act(() => bucket.openDropdown());
    act(() => bucket.selectOptionByValue('discovery-bucket'));
    const profile = wrapper.findSelect()!;
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    const prefix = () => (view.container.querySelector('input[placeholder="documents/my-collection/"]') as HTMLInputElement).value;
    const triggers = () => ({
      bucket: bucket.findTrigger().getElement().textContent,
      profile: profile.findTrigger().getElement().textContent,
    });
    expect(triggers().bucket).toContain('⟦Discovery Bucket⟧');
    expect(triggers().profile).toContain('⟦staging⟧');
    expect(prefix()).toBe('discovery-uploads/sub-1/');
    const requests = graphql.mock.calls.length;

    view.setLocale('en');
    await waitFor(() => expect(triggers().bucket).toContain('Discovery Bucket'));
    expect(triggers().bucket).not.toContain('⟦');
    expect(triggers().profile).toContain('staging');
    expect(triggers().profile).not.toContain('⟦');
    expect(prefix()).toBe('discovery-uploads/sub-1/');
    expect(graphql.mock.calls.length).toBe(requests);

    view.setLocale('fr-CA');
    await waitFor(() => expect(triggers().bucket).toContain('⟦Discovery Bucket⟧'));
    expect(triggers().profile).toContain('⟦staging⟧');
  });

  it('shows catalog text in the table preferences dialog and the time range drop-down', async () => {
    renderPanel();
    await jobsLoaded();
    act(() => createWrapper(document.body).findCollectionPreferences()!.findTriggerButton().click());
    const dialog = createWrapper(document.body).findCollectionPreferences()!.findModal()!;
    check(dialog.getElement());
    expect(dialog.getElement().textContent).toContain('⟦Visible columns⟧');
    act(() => dialog.findCancelButton()!.click());

    const select = createWrapper(document.body)
      .findAllSelects()
      .find((s) => /⟦Last 2 days⟧/.test(s.getElement().textContent ?? ''))!;
    act(() => select.openDropdown());
    expect(
      select
        .findDropdown()
        .findOptions()
        .map((o) => o.getElement().textContent),
    ).toEqual(['⟦Last hour⟧', '⟦Last 24 hours⟧', '⟦Last 2 days⟧', '⟦Last 7 days⟧', '⟦All time⟧']);
  });

  it('finds a job by the step label the Current Step column shows, and still by the stored key', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    const table = createWrapper(container).findTable()!;
    const filter = table.findTextFilter()!;
    const search = (text: string) => {
      act(() => filter.findInput().setInputValue(text));
      return table.findRows().map((row) => row.getElement().textContent ?? '');
    };
    // The label shown ("Generating Embeddings", marked) finds the one job in that step.
    expect(search('generating emb')).toHaveLength(1);
    expect(search('generating emb')[0]).toContain('12');
    expect(search('clustering doc')).toHaveLength(1);
    // The stored key still finds it (and the failed job whose error text names embeddings).
    expect(search('embedding').some((text) => text.includes('12'))).toBe(true);
    expect(search('no such step')).toHaveLength(0);
  });

  it('shows catalog text in both empty states', async () => {
    graphql.mockImplementation(async () => ({ data: { listDiscoveryJobs: { DiscoveryJobs: [] } } }));
    const { container } = renderPanel();
    await screen.findByText(/⟦Start a discovery above to automatically find document classes in your collection.⟧/);
    check(container);
    act(() => createWrapper(container).findTable()!.findTextFilter()!.findInput().setInputValue('zzz'));
    await screen.findByText(/⟦No jobs match the current filter.⟧/);
    check(container);
  });

  it('sorts the Status column by the label it shows, not by the stored value', async () => {
    const { container } = renderPanel();
    await jobsLoaded();
    const table = createWrapper(container).findTable()!;
    // Columns: selection, Source, Status.
    act(() => table.findColumnSortingArea(3)!.click());
    const order = table
      .findRows()
      .map((_, index) => (table.findBodyCell(index + 1, 3)!.getElement().textContent ?? '').replace(/[⟦⟧]/g, ''));
    // The labels shown sort first (a marked label starts with a bracket); a status with no label, shown as stored,
    // comes after them. Sorted by the stored values, MYSTERY_STATE would come before QUEUED.
    expect(order).toEqual(['CLUSTERING', 'Completed', 'EMBEDDING', 'Failed', 'Queued', 'MYSTERY_STATE']);
  });
});

describe("the server's text and a caught error on the Multiple Documents tab, worded when drawn", () => {
  // The French of the backend's codes and generic error, as PR 1's catalog has them.
  const WITH_CODES = {
    locale: 'fr-CA',
    enabledLocales: ['en', 'fr-CA'],
    messages: {
      ...markedCatalog(),
      'common.apiError.code.staleEdit': 'Modification périmée : {detail}',
      'common.apiError.internal': 'Une erreur serveur inattendue s’est produite. ID de requête : {requestId}',
    },
  } as const;

  const renderCoded = () =>
    renderWithIntl(
      <MemoryRouter>
        <MultiDocDiscoveryPanel />
      </MemoryRouter>,
      WITH_CODES,
    );

  it("words a code and the generic error in a failed job's error, and finds the job by the text shown", async () => {
    const failed = { ...JOBS[0], jobId: 'coded-job', status: 'FAILED', errorMessage: 'STALE_EDIT: stale detail' };
    const generic = {
      ...JOBS[0],
      jobId: 'generic-job',
      status: 'FAILED',
      errorMessage: 'An unexpected server error occurred. Request ID: req-2',
    };
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [failed, generic] } } };
      return { data: {} };
    });
    const { container } = renderCoded();
    await screen.findByText('Modification périmée : stale detail');
    expect(container.textContent).toContain('Une erreur serveur inattendue s’est produite. ID de requête : req-2');
    expect(container.textContent).not.toContain('STALE_EDIT');
    const table = createWrapper(container).findTable()!;
    act(() => table.findTextFilter()!.findInput().setInputValue('périmée'));
    await waitFor(() => expect(table.findRows()).toHaveLength(1));
  });

  it('shows the message of an Amplify { errors } rejection of a start, and rewords it on a switch', async () => {
    const view = renderCoded();
    await jobsLoaded();
    const profile = createWrapper(view.container).findSelect()!;
    act(() => profile.openDropdown());
    act(() => profile.selectOptionByValue('staging'));
    fireEvent.change(view.container.querySelector('input[placeholder="documents/my-collection/"]') as HTMLInputElement, {
      target: { value: 'docs/' },
    });
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'startMultiDocDiscovery') throw { errors: [{ message: 'STALE_EDIT: start detail' }] };
      if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: JOBS } } };
      return { data: {} };
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Start Discovery/ }));
    });
    await screen.findByText('Modification périmée : start detail');
    const before = graphql.mock.calls.length;
    view.setLocale('en');
    await screen.findByText('STALE_EDIT: start detail');
    expect(graphql.mock.calls.length).toBe(before);
  });
});

describe('MultiDocDiscoveryPanel in English', () => {
  it('finds a job by the step label the Current Step column shows, and by the stored key', async () => {
    const view = render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <MultiDocDiscoveryPanel />
        </MemoryRouter>
      </IntlProvider>,
    );
    await screen.findByText('MYSTERY_STATE');
    await waitFor(() => expect(document.body.textContent).not.toContain('Loading discovery jobs...'));
    const table = createWrapper(view.container).findTable()!;
    const filter = table.findTextFilter()!;
    const search = (text: string) => {
      act(() => filter.findInput().setInputValue(text));
      return table.findRows().map((row) => row.getElement().textContent ?? '');
    };
    expect(search('generating embeddings')).toHaveLength(1);
    expect(search('generating embeddings')[0]).toContain('12 documents');
    expect(search('analyzing')).toHaveLength(0);
    expect(search('EMBEDDING').some((text) => text.includes('12 documents'))).toBe(true);
  });
});
