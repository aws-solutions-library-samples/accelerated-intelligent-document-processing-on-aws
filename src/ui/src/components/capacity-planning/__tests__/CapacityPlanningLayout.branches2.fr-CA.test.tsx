// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * More Capacity Planning texts under `fr-CA`, with a fixture catalog that marks every catalog text: the escalation
 * rate field (drawn when extraction validation escalates), the Evaluation and Escalation step names in the quota
 * tables, and the Select Documents dialog's Load menu.
 */
import React from 'react';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

const ctx = vi.hoisted(() => ({ value: {} as Record<string, unknown>, graphql: vi.fn() }));
// Stable objects: the page re-runs effects on identity changes.
const stable = vi.hoisted(() => ({
  configuration: {
    mergedConfig: null as Record<string, unknown> | null,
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

const MODEL = 'us.amazon.nova-lite-v1:0';
const PRO_MODEL = 'us.amazon.nova-pro-v1:0';
const CONFIGURATION = {
  ocr: { backend: 'bedrock', model_id: MODEL },
  classification: { model: MODEL },
  extraction: { model: PRO_MODEL },
  classes: [{ name: 'Payslip' }],
};
/** Extraction validation that re-extracts after a failure: the page then asks for the escalation rate. */
const ESCALATING = { ...CONFIGURATION, extraction: { model: PRO_MODEL, validation: { enabled: true, fail_action: 'escalate' } } };

const METERING = JSON.stringify({
  [`OCR/bedrock/${MODEL}`]: { inputTokens: 800, outputTokens: 200, requests: 2 },
  [`Extraction/bedrock/${PRO_MODEL}`]: { inputTokens: 1200, outputTokens: 300 },
});
const RECORD = {
  ObjectKey: 'docs/ok.pdf',
  ObjectStatus: 'COMPLETED',
  CompletionTime: '2026-10-24T12:00:00Z',
  InitialEventTime: '2026-10-24T12:00:00Z',
  PageCount: 2,
  Sections: [{ Id: '1', Class: 'Payslip', PageIds: ['1'] }],
  Metering: METERING,
};
const LIST_ROW = { ...RECORD, Sections: undefined, Metering: undefined };

const quota = (service: string, category: string, modelId: string, usedFor: string) => ({
  service,
  category,
  currentQuota: '10,000',
  requiredQuota: '2,000',
  statusText: '✅ Sufficient',
  modelId,
  usedFor,
});
const CALCULATION = {
  success: true,
  metrics: [{ label: 'Total Docs', value: '5' }],
  quotaRequirements: [
    quota('Evaluation (nova-lite-v1) - TPM', 'Bedrock Models TPM', MODEL, 'Evaluation'),
    quota('Evaluation (nova-lite-v1) - RPM', 'Bedrock Models RPM', MODEL, 'Evaluation'),
    quota('Escalation (nova-pro-v1) - TPM', 'Bedrock Models TPM', PRO_MODEL, 'Escalation'),
    quota('Escalation (nova-pro-v1) - RPM', 'Bedrock Models RPM', PRO_MODEL, 'Escalation'),
  ],
  latencyDistribution: {
    p50: '10.0s',
    p75: '20.0s',
    p90: '30.0s',
    p95: '40.0s',
    p99: '50.0s',
    maxAllowed: '60.0s',
    exceedsLimit: false,
    quotaOverloaded: false,
    dataSource: 'lambda',
    queueLatency: '0',
    actualProcessingTime: '8.0s',
  },
  recommendations: [],
};

/** Fixture data the page shows as it is, and Cloudscape's own French text. */
const FIXTURE_TEXT = [
  'Payslip',
  'default',
  'default (Active)',
  'docs/ok.pdf',
  MODEL,
  PRO_MODEL,
  'nova-lite-v1',
  'nova-pro-v1',
  'Notifications',
  'Avertissement',
  'Réussi',
  'Erreur',
  'Informations',
  'En cours',
  'Toutes les notifications',
];

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

beforeEach(() => {
  stable.configuration.mergedConfig = { ...CONFIGURATION };
  ctx.value = {
    documents: [LIST_ROW],
    hasListBeenLoaded: true,
    isDocumentsListLoading: false,
    setIsDocumentsListLoading: vi.fn(),
    getDocumentDetailsFromIds: vi.fn(async () => [RECORD]),
    periodsToLoad: 6,
    setPeriodsToLoad: vi.fn(),
    customDateRange: null,
    setCustomDateRange: vi.fn(),
  };
  ctx.graphql.mockReset();
  ctx.graphql.mockResolvedValue({ data: { calculateCapacity: CALCULATION } });
  vi.spyOn(console, 'log').mockImplementation(() => {});
});
afterEach(() => {
  window.localStorage.clear();
  vi.restoreAllMocks();
});

const openPicker = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(screen.getByRole('button', { name: /⟦Populate tokens from Documents⟧/ }));
  const title = await screen.findByText(/⟦Select Documents to Populate Tokens⟧/);
  return title.closest<HTMLElement>('[role="dialog"]')!;
};

describe('Capacity Planning escalation rate field in fr-CA', () => {
  it('shows the escalation rate label, description and placeholder from the catalog when validation escalates', async () => {
    stable.configuration.mergedConfig = { ...ESCALATING };
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    expect(await screen.findByText(/^⟦Escalation rate when not measured \(%\)⟧$/)).toBeInTheDocument();
    expect(
      screen.getByText(/^⟦Share of documents assumed to fail validation and be re-extracted with the escalation model\./),
    ).toBeInTheDocument();
    expect(screen.getByPlaceholderText('⟦Default: 15⟧')).toHaveAttribute('type', 'number');
    expect(textOutsideCatalog(container, { allowed: FIXTURE_TEXT, attributes: ['aria-label'] })).toEqual([]);
  });

  it('draws no escalation rate field when validation does not escalate', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    expect(screen.queryByText(/⟦Escalation rate when not measured/)).toBeNull();
    expect(screen.queryByPlaceholderText('⟦Default: 15⟧')).toBeNull();
  });
});

describe('Capacity Planning step names in fr-CA', () => {
  it('names the Evaluation and Escalation steps from the catalog in the quota tables', async () => {
    stable.configuration.mergedConfig = { ...ESCALATING };
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    await within(dialog).findByText(/docs\/ok\.pdf/);
    await user.click(within(dialog).getAllByRole('checkbox')[1]);
    await user.click(within(dialog).getByRole('button', { name: /⟦Use Selected Documents/ }));
    await screen.findAllByText(/⟦Token usage populated for/);
    await user.click(screen.getByRole('button', { name: /⟦Add Time Slots⟧/ }));
    await user.click(await screen.findByText(/⟦Add All Document Types at 9 AM⟧/));
    const volumes = screen.getAllByPlaceholderText(/⟦Enter docs per hour⟧/);
    await user.type(volumes[volumes.length - 1], '5');
    await user.click(screen.getByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ }));
    await screen.findAllByText(/⟦Capacity Results⟧/);

    // The detailed table names the step in bold; the by-model table lists it after « Used for: ».
    const bold = (name: string) => screen.getAllByText(name).filter((element) => element.tagName === 'STRONG');
    expect(bold('⟦Evaluation⟧')).not.toHaveLength(0);
    expect(bold('⟦Escalation⟧')).not.toHaveLength(0);
    expect(screen.getAllByText(/⟦Used for: ⟧⟦Evaluation⟧/)).not.toHaveLength(0);
    expect(screen.getAllByText(/⟦Used for: ⟧⟦Escalation⟧/)).not.toHaveLength(0);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_TEXT, '5'], attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('Capacity Planning document picker Load menu in fr-CA', () => {
  it('words each of the nine periods of the Load menu from the catalog', async () => {
    const user = userEvent.setup();
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    await user.click(within(dialog).getByRole('button', { name: /⟦Load: / }));
    const items = (await screen.findAllByRole('menuitem')).map((item) => item.textContent);
    expect(items).toEqual([
      '⟦2 hrs⟧',
      '⟦4 hrs⟧',
      '⟦8 hrs⟧',
      '⟦1 day⟧',
      '⟦2 days⟧',
      '⟦1 week⟧',
      '⟦2 weeks⟧',
      '⟦30 days⟧',
      '⟦Custom range...⟧',
    ]);
  });
});
