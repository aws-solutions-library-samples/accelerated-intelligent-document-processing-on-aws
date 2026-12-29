// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Discovery job page under `fr-CA` with a marked catalog: every text of the summary, the
 * pipeline progress, the discovered classes, the several-records suggestion (with its apply
 * button and its errors), the optimization result and the error states comes from the catalog.
 * Job names, class names, file names and the texts the server sends for a job are data and stay
 * as stored. Durations and counts follow the language, and English words them as before.
 */

import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { MemoryRouter, Route, Routes } from 'react-router';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { formatDateTime } from '../../../i18n/format';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../graphql/generated', () => ({
  listDiscoveryJobs: 'listDiscoveryJobs',
  onDiscoveryJobStatusChange: 'onDiscoveryJobStatusChange',
  getConfigVersion: 'getConfigVersion',
  updateConfiguration: 'updateConfiguration',
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true }) }));

import DiscoveryJobDetails from '../DiscoveryJobDetails';
import JobToolsPanel from '../job-tools-panel';

const CREATED_AT = '2026-12-01T10:00:00.000Z';
const UPDATED_AT = '2026-12-01T10:02:15.000Z';

const HINT = JSON.stringify({ class_name: 'invoice_class', instance_count: 3, already_multi_instance: false });

const CLASSES = JSON.stringify([
  { cluster_id: 1, classification: 'alpha_class', json_schema: { type: 'object' }, document_count: 4 },
  { cluster_id: 2, classification: '', json_schema: {}, document_count: 1, error: 'no schema produced' },
]);

const baseJob = { jobId: 'job-1234', version: 'staging', createdAt: CREATED_AT, updatedAt: UPDATED_AT };

const FIXTURE_DATA = [
  'job-1234',
  'invoice.pdf',
  'invoice_class',
  'alpha_class',
  'staging',
  'prefix/docs/',
  'Extracted 3 fields',
  'Embedding documents',
  'Model refused the request',
  'no schema produced',
  'Review report text',
  // The JSON Schema of a discovered class, shown as stored.
  JSON.stringify({ type: 'object' }, null, 2),
  'The uploaded document looks like a sample.',
  // The creation time as the French formatter writes it.
  formatDateTime(new Date(CREATED_AT), 'fr-CA', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }),
  // Cloudscape's own French built-ins.
  'Informations',
  'Afficher le chemin',
  'Avertissement',
  'Erreur',
  'Succès',
  'Chargement',
  "Ignorer l'alerte",
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const respond = (job: Record<string, unknown> | null, extra: Record<string, unknown> = {}) => {
  graphql.mockImplementation(({ query }: { query: string }) => {
    // The page subscribes to a running job's updates: an observable, not a promise.
    if (query === 'onDiscoveryJobStatusChange') return { subscribe: () => ({ unsubscribe: () => undefined }) };
    if (query === 'listDiscoveryJobs') {
      return Promise.resolve({ data: { listDiscoveryJobs: { DiscoveryJobs: job ? [{ ...baseJob, ...job }] : [] } } });
    }
    return Promise.resolve(query in extra ? extra[query] : { data: {} });
  });
};

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const renderJob = (options: Record<string, unknown> = FR_CA) =>
  renderWithIntl(
    <MemoryRouter initialEntries={['/job/job-1234']}>
      <Routes>
        <Route path="/job/:jobId" element={<DiscoveryJobDetails />} />
      </Routes>
    </MemoryRouter>,
    options,
  );

// The LocaleProvider loads Cloudscape's French on its own, after the catalog: under a loaded run the breadcrumb's path
// button can still read "Show path" when the page's text is in, for longer than waitFor's default second (two
// workers, every file). Each check of the labels waits up to 5 s for it, as TestSetDetail.fr-CA.test.tsx does.
const CLOUDSCAPE_FRENCH_WAIT = { timeout: 5000 };
const check = (root: Element) =>
  waitFor(
    () => expect(textOutsideCatalog(root, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]),
    CLOUDSCAPE_FRENCH_WAIT,
  );

describe('DiscoveryJobDetails under fr-CA', () => {
  it('shows only catalog text for a completed single-document job with its suggestion and warnings', async () => {
    respond({
      status: 'COMPLETED',
      documentKey: 'document/20261201_100000_invoice.pdf',
      pageRange: '1-3',
      discoveredClassName: 'invoice_class',
      statusMessage: 'Extracted 3 fields',
      multiInstanceHint: HINT,
      warnings: JSON.stringify([{ code: 'SAMPLE_INPUT', message: 'The uploaded document looks like a sample.' }]),
    });
    const { container } = renderJob();
    await screen.findByText('Extracted 3 fields');
    await check(container);
    expect(container.textContent).toContain('⟦Single Document Job⟧');
    expect(container.textContent).toContain('⟦Enable several records per section⟧');
    // The duration's units come from the catalog: 2 minutes 15 seconds.
    expect(container.textContent).toContain('2⟦m ⟧15⟦s⟧');
  });

  it('shows catalog text after the suggestion is applied, and for its errors', async () => {
    respond(
      {
        status: 'COMPLETED',
        documentKey: 'document/invoice.pdf',
        discoveredClassName: 'invoice_class',
        statusMessage: 'Extracted 3 fields',
        multiInstanceHint: HINT,
      },
      {
        getConfigVersion: {
          data: { getConfigVersion: { success: true, Custom: JSON.stringify({ classes: [{ $id: 'invoice_class' }] }) } },
        },
        updateConfiguration: { data: { updateConfiguration: { success: true } } },
      },
    );
    const { container } = renderJob();
    await screen.findByText('Extracted 3 fields');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Enable several records per section/ }));
    });
    await screen.findByText(/Existing evaluation baselines/);
    await check(container);
    // The description saved with the revision is worded in the language of the user who made the change.
    const update = graphql.mock.calls.find(([arg]) => arg.query === 'updateConfiguration')![0];
    expect(update.variables.description).toBe("⟦Discovery suggestion: several records per section on '⟧invoice_class⟦'⟧");
  });

  it('shows catalog text when the class is missing from the profile, and when the profile cannot be read', async () => {
    respond(
      {
        status: 'COMPLETED',
        documentKey: 'document/invoice.pdf',
        discoveredClassName: 'invoice_class',
        statusMessage: 'Extracted 3 fields',
        multiInstanceHint: HINT,
      },
      { getConfigVersion: { data: { getConfigVersion: { success: true, Custom: JSON.stringify({ classes: [{ $id: 'other' }] }) } } } },
    );
    const first = renderJob();
    await screen.findByText('Extracted 3 fields');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Enable several records per section/ }));
    });
    await screen.findByText(/was not found in version/);
    expect(first.container.textContent).toContain("⟦Class '⟧invoice_class⟦' was not found in version '⟧staging⟦'⟧");
    first.unmount();

    respond(
      {
        status: 'COMPLETED',
        documentKey: 'document/invoice.pdf',
        discoveredClassName: 'invoice_class',
        statusMessage: 'Extracted 3 fields',
        multiInstanceHint: HINT,
      },
      { getConfigVersion: { data: { getConfigVersion: { success: false } } } },
    );
    const second = renderJob();
    await screen.findByText('Extracted 3 fields');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Enable several records per section/ }));
    });
    await screen.findByText(/⟦Could not load the configuration version⟧/);
    await check(second.container);
  });

  it('shows only catalog text for a running multi-document job, with its pipeline and classes', async () => {
    respond({
      status: 'EMBEDDING',
      jobType: 'multi-document',
      currentStep: 'EMBEDDING',
      statusMessage: 'Embedding documents',
      documentKey: 'prefix/docs/',
      clustersFound: 2,
      discoveredClasses: CLASSES,
      reflectionReport: 'Review report text',
    });
    const { container } = renderJob();
    await screen.findAllByText('Embedding documents');
    await check(container);
    for (const step of ['Queued', 'Listing Documents', 'Generating Embeddings', 'Clustering Documents', 'Analyzing Clusters', 'Complete']) {
      expect(container.textContent).toContain(`⟦${step}⟧`);
    }
    expect(container.textContent).toContain('⟦Multi-Document Job⟧');
  });

  it('shows the pipeline step label, not the raw key, as the status of a running job with no status message', async () => {
    respond({ status: 'EMBEDDING', jobType: 'multi-document', currentStep: 'EMBEDDING', documentKey: 'prefix/docs/' });
    const { container } = renderJob();
    await screen.findAllByText(/⟦Generating Embeddings⟧/);
    const summaryStatus = createWrapper(container).findAllStatusIndicators()[0].getElement().textContent;
    expect(summaryStatus).toBe('⟦Generating Embeddings⟧');
    await check(container);
  });

  it('shows a step the page has no label for as stored, and the in-progress label when there is no step', async () => {
    respond({ status: 'MYSTERY', jobType: 'multi-document', currentStep: 'MYSTERY_STEP', documentKey: 'prefix/docs/' });
    const first = renderJob();
    await screen.findAllByText('MYSTERY_STEP');
    expect(createWrapper(first.container).findAllStatusIndicators()[0].getElement().textContent).toBe('MYSTERY_STEP');
    first.unmount();

    respond({ status: 'MYSTERY', jobType: 'multi-document', documentKey: 'prefix/docs/' });
    const second = renderJob();
    await screen.findAllByText(/⟦In Progress⟧/);
    expect(createWrapper(second.container).findAllStatusIndicators()[0].getElement().textContent).toBe('⟦In Progress⟧');
  });

  it('shows catalog text for a failed job and for an optimization result', async () => {
    respond({ status: 'FAILED', jobType: 'multi-document', errorMessage: 'Model refused the request', totalDocuments: 7 });
    const failed = renderJob();
    await screen.findByText('Model refused the request');
    await check(failed.container);
    expect(failed.container.textContent).toContain('⟦Failed⟧');
    failed.unmount();

    respond({ status: 'OPTIMIZATION_FAILED', documentKey: 'document/invoice.pdf', discoveredClassName: 'invoice_class' });
    const optimization = renderJob();
    await screen.findByText(/⟦Optimization failed⟧/);
    await check(optimization.container);
  });

  it('shows catalog text for a policy job, an unknown job, a failed load and while loading', async () => {
    respond({ status: 'PENDING', jobType: 'rules', documentKey: 'document/invoice.pdf' });
    const policy = renderJob();
    await screen.findAllByText(/⟦Policy Discovery Job⟧/);
    await check(policy.container);
    expect(policy.container.textContent).toContain('⟦Pending⟧');
    policy.unmount();

    respond(null);
    const missing = renderJob();
    await screen.findByText(/job-1234⟦ not found⟧/);
    await check(missing.container);
    expect(missing.container.textContent).toContain('⟦Back to Discovery⟧');
    missing.unmount();

    graphql.mockRejectedValue(new Error('network down'));
    const broken = renderJob();
    await waitFor(() => expect(broken.container.textContent).toContain('network down'));
    expect(broken.container.textContent).toContain('⟦Failed to load job: ⟧network down');
    expect(textOutsideCatalog(broken.container, { allowed: [...FIXTURE_DATA, 'network down'] })).toEqual([]);
    broken.unmount();

    graphql.mockImplementation(() => new Promise(() => undefined));
    const loading = renderJob();
    await screen.findByText(/⟦Loading job details...⟧/);
    expect(textOutsideCatalog(loading.container, { allowed: FIXTURE_DATA })).toEqual([]);
  });
});

describe('a language switch on the Discovery job page', () => {
  it('words an error stored in state in the new language, and requests nothing again', async () => {
    respond(null);
    const view = renderJob();
    await screen.findByText(/job-1234⟦ not found⟧/);
    const loads = () => graphql.mock.calls.filter(([arg]) => arg.query === 'listDiscoveryJobs').length;
    expect(loads()).toBe(1);
    view.setLocale('en');
    await screen.findByText('Job job-1234 not found');
    expect(loads()).toBe(1);
    view.setLocale('fr-CA');
    await screen.findByText(/job-1234⟦ not found⟧/);
    expect(loads()).toBe(1);
  });

  it('words the apply error in the new language', async () => {
    respond(
      {
        status: 'COMPLETED',
        documentKey: 'document/invoice.pdf',
        discoveredClassName: 'invoice_class',
        statusMessage: 'Extracted 3 fields',
        multiInstanceHint: HINT,
      },
      { getConfigVersion: { data: { getConfigVersion: { success: false } } } },
    );
    const view = renderJob();
    await screen.findByText('Extracted 3 fields');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Enable several records per section/ }));
    });
    await screen.findByText(/⟦Could not load the configuration version⟧/);
    view.setLocale('en');
    await screen.findByText('Could not load the configuration version');
  });
});

describe("the server's text and a caught error on the Discovery job page, worded when drawn", () => {
  // The French of the backend's codes and generic error, as the catalog has them.
  const WITH_CODES = {
    locale: 'fr-CA',
    enabledLocales: ['en', 'fr-CA'],
    messages: {
      ...markedCatalog(),
      'common.apiError.code.staleEdit': 'Modification périmée : {detail}',
      'common.apiError.internal': 'Une erreur serveur inattendue s’est produite. ID de requête : {requestId}',
    },
  } as const;

  it("words a code in the job's error, status message and optimization result, and the generic error", async () => {
    respond({ status: 'FAILED', errorMessage: 'STALE_EDIT: failed detail', statusMessage: 'STALE_EDIT: status detail' });
    const failed = renderJob(WITH_CODES);
    await screen.findByText('Modification périmée : failed detail');
    expect(failed.container.textContent).not.toContain('STALE_EDIT');
    failed.unmount();

    respond({ status: 'IN_PROGRESS', statusMessage: 'An unexpected server error occurred. Request ID: req-9' });
    const running = renderJob(WITH_CODES);
    await screen.findAllByText('Une erreur serveur inattendue s’est produite. ID de requête : req-9');
    running.unmount();

    respond({
      status: 'OPTIMIZATION_COMPLETED',
      documentKey: 'document/invoice.pdf',
      discoveredClassName: 'invoice_class',
      statusMessage: 'STALE_EDIT: optimized detail',
    });
    const optimized = renderJob(WITH_CODES);
    await screen.findAllByText('Modification périmée : optimized detail');
    optimized.unmount();

    respond({ status: 'COMPLETED', discoveredClassName: 'invoice_class', statusMessage: 'STALE_EDIT: done detail' });
    const done = renderJob(WITH_CODES);
    await screen.findByText('Modification périmée : done detail');
    const loads = () => graphql.mock.calls.filter(([arg]) => arg.query === 'listDiscoveryJobs').length;
    const before = loads();
    done.setLocale('en');
    await screen.findByText('STALE_EDIT: done detail');
    expect(loads()).toBe(before);
  });

  it('shows the message of an Amplify { errors } rejection on a failed load, and rewords it on a switch', async () => {
    graphql.mockRejectedValue({ errors: [{ message: 'STALE_EDIT: load detail' }] });
    const view = renderJob(WITH_CODES);
    await screen.findByText(/Modification périmée : load detail/);
    expect(view.container.textContent).not.toContain('undefined');
    view.setLocale('en');
    await screen.findByText('Failed to load job: STALE_EDIT: load detail');
  });

  it("words the server's own reason for a refused apply", async () => {
    respond(
      {
        status: 'COMPLETED',
        documentKey: 'document/invoice.pdf',
        discoveredClassName: 'invoice_class',
        statusMessage: 'Extracted 3 fields',
        multiInstanceHint: HINT,
      },
      { getConfigVersion: { data: { getConfigVersion: { success: false, error: { message: 'STALE_EDIT: apply detail' } } } } },
    );
    const view = renderJob(WITH_CODES);
    await screen.findByText('Extracted 3 fields');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Enable several records per section/ }));
    });
    await screen.findByText('Modification périmée : apply detail');
    view.setLocale('en');
    await screen.findByText('STALE_EDIT: apply detail');
  });
});

describe('Policy Discovery warnings on the Discovery job page', () => {
  const SAMPLE =
    'The uploaded document looks like a sample, not a policy. The rules were inferred for its document type; review them in the Policy Schema tab.';
  const MORE = '…and 3 more rules may hold values from one document.';
  const WARNINGS = [
    { code: 'SAMPLE_INPUT', message: SAMPLE },
    {
      code: 'DOCUMENT_SPECIFIC_RULE',
      rule: 'max_amount',
      text: '$5.47, 10/31/2024',
      message: "Rule 'max_amount' may hold values from one document: $5.47, 10/31/2024",
    },
    { code: 'DOCUMENT_SPECIFIC_RULE', message: MORE },
  ];
  const policyJob = { status: 'COMPLETED', jobType: 'rules', discoveredClassName: 'invoice_class', statusMessage: 'Extracted 3 fields' };

  it('shows only catalog text in fr-CA apart from the rule name, its trigger text and the "and more" entry', async () => {
    respond({ ...policyJob, warnings: JSON.stringify(WARNINGS) });
    const { container } = renderJob();
    await screen.findByText('Extracted 3 fields');
    // Cloudscape's French comes after the catalog: wait for the breadcrumb's path button, as `check` does.
    await waitFor(
      () =>
        expect(
          textOutsideCatalog(container, {
            allowed: [...FIXTURE_DATA, 'max_amount', '$5.47, 10/31/2024', MORE],
            attributes: ['aria-label'],
          }),
        ).toEqual([]),
      CLOUDSCAPE_FRENCH_WAIT,
    );
    expect(container.textContent).toContain("⟦Rule '⟧max_amount⟦' may hold values from one document: ⟧$5.47, 10/31/2024");
    expect(container.textContent).toContain('⟦' + SAMPLE + '⟧');
    expect(container.textContent).toContain(MORE);
  });

  it('shows the backend sentences byte for byte in English, and the entry with no rule or no text as sent', async () => {
    const { IntlProvider } = await import('react-intl');
    const { render } = await import('@testing-library/react');
    respond({
      ...policyJob,
      warnings: JSON.stringify([...WARNINGS, { code: 'DOCUMENT_SPECIFIC_RULE', rule: 'r', message: "Rule 'r' may hold values: as sent" }]),
    });
    const view = render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter initialEntries={['/job/job-1234']}>
          <Routes>
            <Route path="/job/:jobId" element={<DiscoveryJobDetails />} />
          </Routes>
        </MemoryRouter>
      </IntlProvider>,
    );
    await screen.findByText('Extracted 3 fields');
    const items = Array.from(view.container.querySelectorAll('ul li'))
      .filter((li) => !li.closest('nav'))
      .map((li) => li.textContent);
    expect(items).toEqual([
      SAMPLE,
      "Rule 'max_amount' may hold values from one document: $5.47, 10/31/2024",
      MORE,
      "Rule 'r' may hold values: as sent",
    ]);
  });
});

describe('a discovered class error on the Discovery job page', () => {
  it('words a coded error in French and as sent in English', async () => {
    respond({
      status: 'COMPLETED',
      jobType: 'multi-document',
      totalDocuments: 1,
      discoveredClasses: JSON.stringify([
        { cluster_id: 2, classification: '', json_schema: {}, document_count: 1, error: 'STALE_EDIT: class detail' },
      ]),
    });
    const view = renderJob({
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { ...markedCatalog(), 'common.apiError.code.staleEdit': 'Modification périmée : {detail}' },
    });
    await screen.findByText('Modification périmée : class detail');
    expect(view.container.textContent).not.toContain('STALE_EDIT');
    view.setLocale('en');
    await screen.findByText('STALE_EDIT: class detail');
  });
});

describe('Discovery job help panel under fr-CA', () => {
  it('shows only catalog text', async () => {
    const { container } = renderWithIntl(<JobToolsPanel />, FR_CA);
    await screen.findByText(/⟦Learn more⟧/);
    expect(textOutsideCatalog(container, { allowed: ['Informations'] })).toEqual([]);
    expect(container.textContent).toContain('⟦Discovery Job Details⟧');
  });
});

describe('DiscoveryJobDetails in English', () => {
  it('shows the step label as the status of a running job with no status message', async () => {
    const { IntlProvider } = await import('react-intl');
    const { render } = await import('@testing-library/react');
    respond({ status: 'CLUSTERING', jobType: 'multi-document', currentStep: 'CLUSTERING', documentKey: 'prefix/docs/' });
    const view = render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter initialEntries={['/job/job-1234']}>
          <Routes>
            <Route path="/job/:jobId" element={<DiscoveryJobDetails />} />
          </Routes>
        </MemoryRouter>
      </IntlProvider>,
    );
    await screen.findByText('Discovery Job Details');
    expect(createWrapper(view.container).findAllStatusIndicators()[0].getElement().textContent).toBe('Clustering Documents');
  });

  it('words the page as before', async () => {
    const { IntlProvider } = await import('react-intl');
    const { render } = await import('@testing-library/react');
    respond({ status: 'COMPLETED', jobType: 'multi-document', totalDocuments: 1, discoveredClasses: CLASSES });
    const view = render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter initialEntries={['/job/job-1234']}>
          <Routes>
            <Route path="/job/:jobId" element={<DiscoveryJobDetails />} />
          </Routes>
        </MemoryRouter>
      </IntlProvider>,
    );
    await screen.findByText('Discovery Job Details');
    // The source of a job with no folder path: the plural reads right at one document.
    expect(view.container.textContent).toContain('1 document');
    expect(view.container.textContent).toContain('Cluster 1 — 4 documents');
    expect(view.container.textContent).toContain('Cluster 2 — 1 document');
    expect(view.container.textContent).toContain('Cluster 2');
    expect(view.container.textContent).toContain('2m 15s');
  });
});
