// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Capacity Planning page under `fr-CA`, with a fixture catalog that marks every catalog text
 * (`test-utils/markedCatalog.ts`): the page, the document picker dialog, the results sections
 * (summary cards, quota tables, the hourly token chart, the latency chart and its banners) and
 * the help panel show no text that is outside the catalog, apart from fixture data and
 * Cloudscape's own French built-ins. A language switch changes a result the page built itself.
 */
import React from 'react';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { formatDateTime } from '../../../i18n/format';

const ctx = vi.hoisted(() => ({ value: {} as Record<string, unknown>, graphql: vi.fn() }));
// Stable objects: the page re-runs effects on identity changes.
const stable = vi.hoisted(() => ({
  configuration: {
    mergedConfig: {
      ocr: { backend: 'bedrock', model_id: 'us.amazon.nova-lite-v1:0' },
      classification: { model: 'us.amazon.nova-lite-v1:0' },
      extraction: { model: 'us.amazon.nova-pro-v1:0' },
      classes: [{ name: 'Payslip' }],
    },
    fetchConfiguration: () => undefined,
  },
  versions: {
    versions: [{ versionName: 'default', isActive: true }],
    getVersionOptions: () => [{ label: 'default (Active)', value: 'default' }],
  },
  settings: { settings: { IDPPattern: 'Unified' } },
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../contexts/documents', () => ({ default: () => ctx.value }));
vi.mock('../../../hooks/use-configuration', () => ({ default: () => stable.configuration }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => stable.versions }));
vi.mock('../../../contexts/settings', () => ({ default: () => stable.settings }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: ctx.graphql }) }));

import CapacityPlanningLayout from '../CapacityPlanningLayout';
import ToolsPanel from '../tools-panel';

const FULL_RECORD = {
  ObjectKey: 'docs/payslip.pdf',
  ObjectStatus: 'COMPLETED',
  CompletionTime: '2026-10-24T12:00:00Z',
  InitialEventTime: '2026-10-24T11:00:00Z',
  PageCount: 2,
  Sections: [{ Id: '1', Class: 'Payslip', PageIds: ['1'] }],
  Metering: JSON.stringify({
    'OCR/bedrock/us.amazon.nova-lite-v1:0': { inputTokens: 800, outputTokens: 200, requests: 2 },
    'Extraction/bedrock/us.amazon.nova-pro-v1:0': { inputTokens: 1200, outputTokens: 300 },
  }),
};
const { Metering: _metering, Sections: _sections, ...LIST_ROW } = FULL_RECORD;

const CALCULATION = {
  success: true,
  metrics: [
    { label: 'Total Docs', value: '5' },
    { label: 'Total Pages', value: '10' },
    { label: 'Total Tokens', value: '0.01M' },
  ],
  quotaRequirements: [
    {
      service: 'Extraction (nova-pro-v1) - TPM',
      category: 'Bedrock Models TPM',
      currentQuota: '1,000',
      requiredQuota: '2,000',
      statusText: '⚠️ Increase Needed',
      modelId: 'us.amazon.nova-pro-v1:0',
      usedFor: 'Extraction',
    },
    {
      service: 'Extraction (nova-pro-v1) - RPM',
      category: 'Bedrock Models RPM',
      currentQuota: '100',
      requiredQuota: '20',
      statusText: '✅ Sufficient',
      modelId: 'us.amazon.nova-pro-v1:0',
      usedFor: 'Extraction',
    },
  ],
  latencyDistribution: {
    p50: '10.0s',
    p75: '20.0s',
    p90: '30.0s',
    p95: '40.0s',
    p99: '80.0s',
    maxAllowed: '60.0s',
    exceedsLimit: true,
    quotaOverloaded: true,
    dataSource: 'document_timestamps',
    queueLatency: '1.50s',
    actualProcessingTime: '8.0s',
  },
  recommendations: ['⚠ Quota not read: nova-micro (L-1234)'],
};

/** Fixture data the page shows as it is, and Cloudscape's own French text. */
const FIXTURE_TEXT = [
  'Payslip', // the document class of the configuration
  'default', // the configuration profile
  'default (Active)', // the profile's option label, from the configuration versions hook
  'docs/payslip.pdf', // a document identifier
  'us.amazon.nova-lite-v1:0', // model identifiers
  'us.amazon.nova-pro-v1:0',
  'nova-pro-v1',
  'L-1234',
  'nova-micro',
];

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

/**
 * Cloudscape's own French built-ins the `aria-label` reading meets: the status icons' labels, the
 * notification bar's (« En cours », « Toutes les notifications ») and the dialog's close button
 * (« Fermer le modal », which PR 1's close label replaces).
 */
const CLOUDSCAPE_FR = ['Réussi', 'Avertissement', 'Informations', 'Erreur', 'En cours', 'Toutes les notifications', 'Fermer le modal'];

beforeEach(() => {
  ctx.value = {
    documents: [LIST_ROW],
    hasListBeenLoaded: true,
    isDocumentsListLoading: false,
    setIsDocumentsListLoading: vi.fn(),
    getDocumentDetailsFromIds: vi.fn().mockResolvedValue([FULL_RECORD]),
    periodsToLoad: 6,
    setPeriodsToLoad: vi.fn(),
    customDateRange: null,
    setCustomDateRange: vi.fn(),
  };
  ctx.graphql.mockReset();
  ctx.graphql.mockResolvedValue({ data: { calculateCapacity: CALCULATION } });
});
afterEach(() => {
  window.localStorage.clear();
});

describe('Capacity Planning page in fr-CA', () => {
  it('shows the page, the document picker and the results from the catalog only', async () => {
    const { container, setLocale } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_TEXT, ...CLOUDSCAPE_FR], attributes: ['aria-label'] })).toEqual([]);

    // The document picker dialog.
    await userEvent.click(screen.getByRole('button', { name: /⟦Populate tokens from Documents⟧/ }));
    const dialog = (await screen.findByText(/⟦Select Documents to Populate Tokens⟧/)).closest<HTMLElement>('[role="dialog"]')!;
    await within(dialog).findByText(/docs\/payslip\.pdf/);
    // The submission time reads in the French date format, as on the Document List, not as stored.
    const submitted = formatDateTime(new Date(FULL_RECORD.InitialEventTime), 'fr-CA');
    expect(within(dialog).getByText(submitted)).toBeInTheDocument();
    expect(within(dialog).queryByText(FULL_RECORD.InitialEventTime)).toBeNull();
    expect(textOutsideCatalog(dialog, { allowed: [...FIXTURE_TEXT, ...CLOUDSCAPE_FR, submitted], attributes: ['aria-label'] })).toEqual([]);

    // Use the document: one row of the token table.
    await userEvent.click(within(dialog).getAllByRole('checkbox')[1]);
    await userEvent.click(within(dialog).getByRole('button', { name: /⟦Use Selected Documents/ }));
    await screen.findByText(/⟦Token usage populated for/);

    // A schedule row with a volume, then the calculation.
    await userEvent.click(screen.getByRole('button', { name: /⟦Add Time Slots⟧/ }));
    await userEvent.click(await screen.findByText(/⟦Add All Document Types at 9 AM⟧/));
    const volumes = screen.getAllByPlaceholderText(/⟦Enter docs per hour⟧/);
    await userEvent.type(volumes[volumes.length - 1], '5');
    await userEvent.click(screen.getByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ }));
    await screen.findByText(/⟦Capacity Results⟧/);
    expect(await screen.findAllByText(/⟦Processing Latency Distribution⟧/)).not.toHaveLength(0);

    expect(
      textOutsideCatalog(container, {
        allowed: [
          ...FIXTURE_TEXT,
          '5', // the volume typed above
          'Notifications', // the notification bar's own label: Cloudscape's French built-in, the same word as in English
          ...CLOUDSCAPE_FR,
        ],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);

    // The figures the calculator writes as English text ("0.01M", "1,000", "60.0s", "1.50s",
    // "8.0s") read in the French format, and exactly as written under en.
    expect(screen.getAllByText(/^0,01⟦M⟧$/)).not.toHaveLength(0);
    expect(screen.getAllByText(/^1\s000$/)).not.toHaveLength(0);
    expect(screen.getAllByText(/^60,0⟦s⟧$/)).not.toHaveLength(0);
    expect(screen.getAllByText(/^1,50⟦s⟧$/)).not.toHaveLength(0);
    expect(screen.getAllByText(/^8,0⟦s⟧$/)).not.toHaveLength(0);
    await act(async () => {
      await setLocale('en');
    });
    await waitFor(() => expect(screen.getAllByText('0.01M')).not.toHaveLength(0));
    for (const figure of ['1,000', '60.0s', '1.50s', '8.0s']) expect(screen.getAllByText(figure)).not.toHaveLength(0);
    // The whole page flow runs in one test, which jsdom makes slow on a busy runner.
  }, 30000);

  it('marks the active profile from the profile itself, and shows its option as the list words it now', async () => {
    // The option label is translated (« (actif) » in French), so it cannot tell the page whether
    // the profile is active; and the Select shows the option the list holds now, not the label
    // stored when the profile was first chosen.
    const englishOptions = stable.versions.getVersionOptions;
    let label = 'default (actif)';
    stable.versions.getVersionOptions = () => [{ label, value: 'default' }];
    try {
      const { rerender } = renderWithIntl(<CapacityPlanningLayout />, FR);
      expect(await screen.findByText('⟦Active⟧')).toBeInTheDocument();
      expect(screen.getByText('default (actif)')).toBeInTheDocument();

      // The list words the option differently from now on, as after a language switch.
      label = 'default (Active)';
      rerender(<CapacityPlanningLayout />);
      expect(await screen.findByText('default (Active)')).toBeInTheDocument();
      expect(screen.queryByText('default (actif)')).not.toBeInTheDocument();
      expect(screen.getByText('⟦Active⟧')).toBeInTheDocument();
    } finally {
      stable.versions.getVersionOptions = englishOptions;
    }
  });

  it('lets a step name wrap in the token table header, as French names run longer', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    for (const step of ['⟦OCR⟧', '⟦Classification⟧', '⟦Extraction⟧', '⟦Assessment⟧', '⟦Summarization⟧']) {
      const header = screen.getAllByText(step).find((element) => element.closest('th'));
      expect(header, step).toBeDefined();
      expect(header).toHaveStyle({ whiteSpace: 'normal' });
    }
  });

  it('reads its help panel from the catalog only', async () => {
    const { container } = renderWithIntl(<ToolsPanel />, FR);
    await screen.findByText(/⟦Learn more⟧/);
    expect(textOutsideCatalog(container, { allowed: CLOUDSCAPE_FR, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows a result the page built itself in the language chosen, and follows a switch', async () => {
    // Bedrock OCR with an empty token table: the calculation is refused before any request.
    const { setLocale } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await userEvent.click(await screen.findByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ }));
    expect(await screen.findAllByText(/⟦OCR tokens are required for all document types/)).not.toHaveLength(0);
    expect(ctx.graphql).not.toHaveBeenCalled();

    await act(async () => {
      await setLocale('en');
    });
    await waitFor(() =>
      expect(screen.getAllByText(/OCR tokens are required for all document types when Bedrock OCR is configured\./)).not.toHaveLength(0),
    );
    expect(screen.queryByText(/⟦OCR tokens are required for all document types/)).not.toBeInTheDocument();
  });
});
