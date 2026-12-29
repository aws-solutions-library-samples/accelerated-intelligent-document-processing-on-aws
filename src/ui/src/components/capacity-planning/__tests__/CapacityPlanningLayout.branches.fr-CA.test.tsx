// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The branches of the Capacity Planning page that its main fr-CA test (`CapacityPlanningLayout.fr-CA.test.tsx`)
 * never reaches, under `fr-CA` with a fixture catalog that marks every catalog text: the Populate notifications
 * (empty list, no metering, skipped and unclassified documents, processing failure, multi-section documents), the
 * document picker's empty, no-match, multi-section and sampling states, the schedule buttons' notifications, the
 * calculation errors, the configuration alerts and the latency summary of a result measured from Lambda durations.
 */
import React from 'react';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { formatDateTime } from '../../../i18n/format';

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

const METERING = JSON.stringify({
  [`OCR/bedrock/${MODEL}`]: { inputTokens: 800, outputTokens: 200, requests: 2 },
  [`Extraction/bedrock/${PRO_MODEL}`]: { inputTokens: 1200, outputTokens: 300 },
});

interface FixtureRecord {
  ObjectKey: string;
  ObjectStatus: string;
  CompletionTime: string;
  InitialEventTime: string;
  PageCount: number;
  Sections: { Id: string; Class: string; PageIds: string[] }[];
  Metering?: string;
}

/** A completed document with one section per class, and metering unless `withMetering` is false. */
const record = (key: string, classes: string[], { withMetering = true, minute = 0 } = {}): FixtureRecord => {
  const time = `2026-10-24T12:${String(minute % 60).padStart(2, '0')}:00Z`;
  return {
    ObjectKey: key,
    ObjectStatus: 'COMPLETED',
    CompletionTime: time,
    InitialEventTime: time,
    PageCount: 2,
    Sections: classes.map((name, index) => ({ Id: String(index + 1), Class: name, PageIds: [String(index + 1)] })),
    ...(withMetering ? { Metering: METERING } : {}),
  };
};
const listRow = ({ Metering: _metering, Sections: _sections, ...row }: FixtureRecord) => row;

/** The page's document list holds `records`' rows, and reading a document in full returns its record. */
const documentsAre = (records: FixtureRecord[], extra: Record<string, unknown> = {}) => {
  ctx.value = {
    documents: records.map(listRow),
    hasListBeenLoaded: true,
    isDocumentsListLoading: false,
    setIsDocumentsListLoading: vi.fn(),
    getDocumentDetailsFromIds: vi.fn(async (keys: string[]) => records.filter((entry) => keys.includes(entry.ObjectKey))),
    periodsToLoad: 6,
    setPeriodsToLoad: vi.fn(),
    customDateRange: null,
    setCustomDateRange: vi.fn(),
    ...extra,
  };
};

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
      currentQuota: '10,000',
      requiredQuota: '2,000',
      statusText: '✅ Sufficient',
      modelId: PRO_MODEL,
      usedFor: 'Extraction',
    },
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

/** Fixture data the page shows as it is. */
const FIXTURE_TEXT = [
  'Payslip',
  'Invoice',
  'default',
  'default (Active)',
  MODEL,
  PRO_MODEL,
  'nova-pro-v1',
  'docs/ok.pdf',
  'docs/multi.pdf',
  'docs/blank-1.pdf',
  'docs/blank-2.pdf',
  'docs/blank-3.pdf',
  'docs/blank-4.pdf',
  'docs/blank-5.pdf',
  'docs/blank-6.pdf',
  // Cloudscape's own French text: the notification bar and its icons.
  'Notifications',
  'Avertissement',
  'Réussi',
  'Erreur',
  'Informations',
  'En cours',
  'Toutes les notifications',
  // The dates of the fixture documents, as the picker words them in the machine's time zone.
  ...Array.from({ length: 60 }, (_, minute) => formatDateTime(new Date(`2026-10-24T12:${String(minute).padStart(2, '0')}:00Z`), 'fr-CA')),
];

/** Values the empty-quota banner's debug lines print as they are. */
const DEBUG_VALUES = ['true', 'false', '0'];

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

/** Text outside the catalog on the page (its notification bar included) and in the picker dialog while it is open. */
const outsideCatalog = (container: HTMLElement, allowed: readonly string[] = []) => {
  const options = { allowed: [...FIXTURE_TEXT, ...allowed], attributes: ['aria-label'] };
  // The "Full response" block of the empty quota alert prints the result object as JSON: data, not text.
  const page = container.cloneNode(true) as HTMLElement;
  page.querySelectorAll('pre').forEach((element) => element.remove());
  const picker = screen.queryByText(/⟦Select Documents to Populate Tokens⟧/)?.closest<HTMLElement>('[role="dialog"]');
  return [...textOutsideCatalog(page, options), ...(picker ? textOutsideCatalog(picker, options) : [])];
};

/**
 * Matches the element holding the text itself, ignoring the marks that wrap catalog text and the splits a plural leaves.
 * Where the text starts or ends with a letter or a digit, it is held there as whole words and numbers, so a count is
 * anchored: '... and 1 more error' does not match "... and 1 more errors", nor '6 documents were' "16 documents were".
 */
const said = (text: string) => {
  const own = (element: Element) =>
    Array.from(element.childNodes)
      .filter((node) => node.nodeType === Node.TEXT_NODE)
      .map((node) => node.textContent ?? '')
      .join('')
      .replace(/[⟦⟧]/g, '');
  const edge = (char: string) => /[\p{L}\d]/u.test(char);
  const escaped = text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const before = edge(text.charAt(0)) ? '(?<![\\p{L}\\d])' : '';
  const after = edge(text.charAt(text.length - 1)) ? '(?![\\p{L}\\d])' : '';
  const held = new RegExp(`${before}${escaped}${after}`, 'u');
  const matcher = (_content: string, element: Element | null) => !!element && held.test(own(element));
  matcher.toString = () => `an element holding "${text}"`;
  return matcher;
};

/** The page stacks its notifications: only the first shows until the bar's own toggle opens the rest. */
const openNotificationStack = async (user: ReturnType<typeof userEvent.setup>) => {
  const toggle = screen.queryByRole('button', { name: 'Toutes les notifications' });
  if (toggle && toggle.getAttribute('aria-expanded') !== 'true') await user.click(toggle);
};

const populateButton = () => screen.getByRole('button', { name: /⟦Populate tokens from Documents⟧/ });

const openPicker = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(populateButton());
  const title = await screen.findByText(/⟦Select Documents to Populate Tokens⟧/);
  return title.closest<HTMLElement>('[role="dialog"]')!;
};

/** Reads `docs/ok.pdf` into the token table through the picker. */
const populateFromPicker = async (user: ReturnType<typeof userEvent.setup>) => {
  const dialog = await openPicker(user);
  await within(dialog).findByText(/docs\/ok\.pdf/);
  await user.click(within(dialog).getAllByRole('checkbox')[1]);
  await user.click(within(dialog).getByRole('button', { name: /⟦Use Selected Documents/ }));
  await screen.findAllByText(said('Token usage populated for'));
};

const addSlotsMenu = async (user: ReturnType<typeof userEvent.setup>, item: RegExp) => {
  await user.click(screen.getByRole('button', { name: /⟦Add Time Slots⟧/ }));
  await user.click(await screen.findByText(item));
};

/** Populates the table, adds a slot for every type at 9 AM and types `volume` documents per hour. */
const populateAndSchedule = async (user: ReturnType<typeof userEvent.setup>, volume: string) => {
  await populateFromPicker(user);
  await addSlotsMenu(user, /⟦Add All Document Types at 9 AM⟧/);
  const volumes = screen.getAllByPlaceholderText(/⟦Enter docs per hour⟧/);
  await user.clear(volumes[volumes.length - 1]);
  await user.type(volumes[volumes.length - 1], volume);
};

const calculate = (user: ReturnType<typeof userEvent.setup>) =>
  user.click(screen.getByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ }));

beforeEach(() => {
  stable.configuration.mergedConfig = { ...CONFIGURATION };
  documentsAre([record('docs/ok.pdf', ['Payslip'])]);
  ctx.graphql.mockReset();
  ctx.graphql.mockResolvedValue({ data: { calculateCapacity: CALCULATION } });
  vi.spyOn(console, 'log').mockImplementation(() => {});
});
afterEach(() => {
  window.localStorage.clear();
  vi.restoreAllMocks();
});

describe('Capacity Planning Populate notifications in fr-CA', () => {
  it('says documents are still loading when the list has not loaded, from the catalog only', async () => {
    documentsAre([], { hasListBeenLoaded: false });
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await user.click(populateButton());
    expect(await screen.findAllByText(said('Documents are still loading. Try again in a moment.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('No documents available'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('says no document is in the period when the list is loaded and empty, from the catalog only', async () => {
    documentsAre([]);
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await user.click(populateButton());
    expect(await screen.findAllByText(said('No processed documents were found in the Document List period.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('No documents available'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('shows the no-metering error with its status breakdown from the catalog only', async () => {
    documentsAre([record('docs/ok.pdf', ['Payslip'], { withMetering: false })]);
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await user.click(populateButton());
    expect(await screen.findAllByText(said('No documents with metering data found.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Document status breakdown:'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Documents may be missing metering information.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('No Metering Data Found'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('shows the processing error when reading the documents throws, from the catalog only', async () => {
    documentsAre([record('docs/ok.pdf', ['Payslip'])], { getDocumentDetailsFromIds: vi.fn().mockRejectedValue(new Error('boom')) });
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await user.click(populateButton());
    expect(await screen.findAllByText(said('Failed to process document data. Please try again.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Processing Error'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('lists the unclassified documents skipped, with the "and more errors" line and the multi-section badge', async () => {
    const blank = [1, 2, 3, 4, 5, 6].map((n) => record(`docs/blank-${n}.pdf`, [], { minute: n }));
    documentsAre([
      record('docs/ok.pdf', ['Payslip'], { minute: 10 }),
      record('docs/multi.pdf', ['Payslip', 'Invoice'], { minute: 11 }),
      ...blank,
    ]);
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    expect(await screen.findAllByText(said('6 documents were skipped due to validation errors:'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('has no classification.'))).toHaveLength(5);
    expect(screen.getAllByText(said('... and 1 more error'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Note: Capacity planning only supports single-class documents'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Capacity Planning Validation'))).not.toHaveLength(0);
    // The multi-section document carries the badge in the picker's table.
    const multiRow = (await within(dialog).findByText(/docs\/multi\.pdf/)).closest('tr')!;
    expect(within(multiRow).getAllByText(said('Multi-section'))).toHaveLength(1);
    const singleRow = within(dialog)
      .getByText(/docs\/ok\.pdf/)
      .closest('tr')!;
    expect(within(singleRow).queryByText(said('Multi-section'))).toBeNull();
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('shows the multi-section update notification with its note when a multi-section document is used', async () => {
    documentsAre([record('docs/ok.pdf', ['Payslip'], { minute: 10 }), record('docs/multi.pdf', ['Payslip', 'Invoice'], { minute: 11 })]);
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    const row = (await within(dialog).findByText(/docs\/multi\.pdf/)).closest('tr')!;
    await user.click(within(row).getByRole('checkbox'));
    await user.click(within(dialog).getByRole('button', { name: /⟦Use Selected Documents/ }));
    expect(await screen.findAllByText(said('Documents Updated'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Populated token usage for'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('1 multi-section document was included.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Note: Multi-section token estimates may vary from actual per-class usage.'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });
});

describe('Capacity Planning document picker states in fr-CA', () => {
  it('shows the empty state when no document passed validation, from the catalog only', async () => {
    documentsAre([record('docs/blank-1.pdf', [])]);
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    expect(await within(dialog).findAllByText(said('No documents found'))).not.toHaveLength(0);
    expect(within(dialog).getAllByText(said('No processed documents with metering data available.'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('shows the no-match state when the filter matches nothing, from the catalog only', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    await within(dialog).findByText(/docs\/ok\.pdf/);
    await user.type(within(dialog).getByRole('searchbox'), 'zzzz');
    expect(await within(dialog).findAllByText(said('No matches'))).not.toHaveLength(0);
    expect(within(dialog).getAllByText(said('No documents match the filter criteria.'))).not.toHaveLength(0);
    expect(outsideCatalog(container, ['zzzz', 'Effacer'])).toEqual([]); // « Effacer »: the filter's clear button, Cloudscape's French
  });

  it('tells that only the most recent documents were read when more than 25 are waiting, from the catalog only', async () => {
    documentsAre(Array.from({ length: 27 }, (_, n) => record(`docs/ok-${n}.pdf`, ['Payslip'], { minute: n })));
    const user = userEvent.setup();
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    const dialog = await openPicker(user);
    expect(await within(dialog).findAllByText(said('Read 25 completed documents; 2 older ones have not been read yet.'))).not.toHaveLength(
      0,
    );
    expect(textOutsideCatalog(dialog, { allowed: [...FIXTURE_TEXT, ...Array.from({ length: 27 }, (_, n) => `docs/ok-${n}.pdf`)] })).toEqual(
      [],
    );
  });
});

describe('Capacity Planning schedule buttons in fr-CA', () => {
  it('warns that no document type is configured when a slot menu item or Auto-fill is chosen first', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    for (const item of [/⟦Add All Document Types at 9 AM⟧/, /⟦Auto-fill Business Hours/, /⟦Auto-fill Full Day/]) {
      await addSlotsMenu(user, item);
    }
    // One warning for each of the three menu items.
    await openNotificationStack(user);
    expect(await screen.findAllByText(said('Please configure document types in the Expected Token Usage section first.'))).toHaveLength(3);
    expect(screen.getAllByText(said('No Document Types'))).toHaveLength(3);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('reports the slots added and the schedule cleared, from the catalog only', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateFromPicker(user);

    await addSlotsMenu(user, /⟦Add All Document Types at 9 AM⟧/);
    await openNotificationStack(user);
    expect(await screen.findAllByText(said('Added 1 time slot at'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Schedule Updated'))).not.toHaveLength(0);

    await addSlotsMenu(user, /⟦Auto-fill Business Hours/);
    await openNotificationStack(user);
    expect(await screen.findAllByText(said('Added 11 time slots for business hours'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Schedule Auto-filled')).length).toBeGreaterThan(0);

    await addSlotsMenu(user, /⟦Auto-fill Full Day/);
    await openNotificationStack(user);
    expect(await screen.findAllByText(said('Added 24 time slots for full day'))).not.toHaveLength(0);

    await user.click(screen.getByRole('button', { name: /⟦Clear All⟧/ }));
    await openNotificationStack(user);
    expect(await screen.findAllByText(said('All time slots cleared'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Schedule Reset'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });
});

describe('Capacity Planning calculation errors in fr-CA', () => {
  const expectBanners = () => {
    expect(screen.getAllByText(said('API Unavailable - Using Local Calculations:')).length).toBeGreaterThan(0);
    expect(screen.getAllByText(said('The capacity calculation service is temporarily unavailable.'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Calculation Incomplete:'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('No Quota Requirements Found'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Backend calculation returned empty quota requirements'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Debug info:'))).not.toHaveLength(0);
  };

  it('shows the service text when the calculation fails with one', async () => {
    ctx.graphql.mockResolvedValue({ data: { calculateCapacity: { success: false, errorMessage: 'Quota lookup denied' } } });
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateAndSchedule(user, '5');
    await calculate(user);
    expect((await screen.findAllByText(/Quota lookup denied/)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(said('Calculation Failed'))).not.toHaveLength(0);
    expectBanners();
    expect(outsideCatalog(container, ['5', 'Quota lookup denied', ...DEBUG_VALUES])).toEqual([]);
  });

  it("words the service's generic error from the catalog when the calculation fails with it", async () => {
    ctx.graphql.mockResolvedValue({
      data: { calculateCapacity: { success: false, errorMessage: 'An unexpected server error occurred. Request ID: r-4' } },
    });
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateAndSchedule(user, '5');
    await calculate(user);
    // PR 1's describeServerText words it from the catalog; the request id is a value, kept as sent.
    expect((await screen.findAllByText(/⟦An unexpected server error occurred\. Request ID: ⟧r-4/)).length).toBeGreaterThan(0);
    expectBanners();
    expect(outsideCatalog(container, ['5', 'r-4', ...DEBUG_VALUES])).toEqual([]);
  });

  it('shows the catalog texts when the calculation fails without a message', async () => {
    ctx.graphql.mockResolvedValue({ data: { calculateCapacity: { success: false } } });
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateAndSchedule(user, '5');
    await calculate(user);
    expect((await screen.findAllByText(said('API calculation failed'))).length).toBeGreaterThan(0);
    expect(screen.getAllByText(said('Calculation Failed'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Unknown error'))).not.toHaveLength(0);
    expectBanners();
    expect(outsideCatalog(container, ['5', ...DEBUG_VALUES])).toEqual([]);
  });

  it('shows the service-unavailable texts when the calculation returns null', async () => {
    ctx.graphql.mockResolvedValue({ data: { calculateCapacity: null } });
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateAndSchedule(user, '5');
    await calculate(user);
    expect((await screen.findAllByText(said('Capacity calculation service is unavailable.'))).length).toBeGreaterThan(0);
    expect(screen.getAllByText(said('Service Unavailable'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('Lambda function returned null'))).not.toHaveLength(0);
    expectBanners();
    expect(outsideCatalog(container, ['5', ...DEBUG_VALUES])).toEqual([]);
  });

  it('shows the service-error texts when the request rejects', async () => {
    ctx.graphql.mockRejectedValue(new Error('network down'));
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateAndSchedule(user, '5');
    await calculate(user);
    expect((await screen.findAllByText(said('Capacity calculation service is temporarily unavailable.'))).length).toBeGreaterThan(0);
    expect(screen.getAllByText(said('Service Error'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('The calculation service encountered an error'))).not.toHaveLength(0);
    expectBanners();
    expect(outsideCatalog(container, ['5', ...DEBUG_VALUES])).toEqual([]);
  });

  it('shows the missing-configuration texts when no schedule slot names a document type', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateFromPicker(user);
    await calculate(user);
    expect((await screen.findAllByText(said('No valid document configurations found. Please ensure:'))).length).toBeGreaterThan(0);
    expect(screen.getAllByText(said('Missing Configuration'))).not.toHaveLength(0);
    expect(ctx.graphql).not.toHaveBeenCalled();
    expect(outsideCatalog(container, DEBUG_VALUES)).toEqual([]);
  });

  it('shows the zero-volume text when every slot has no documents per hour', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateFromPicker(user);
    await addSlotsMenu(user, /⟦Add All Document Types at 9 AM⟧/);
    await calculate(user);
    expect(
      (await screen.findAllByText(said('Total documents per hour is 0. Please specify processing volume in the schedule.'))).length,
    ).toBeGreaterThan(0);
    expect(ctx.graphql).not.toHaveBeenCalled();
    expect(outsideCatalog(container, DEBUG_VALUES)).toEqual([]);
  });
});

describe('Capacity Planning configuration alerts in fr-CA', () => {
  it('asks to load the configuration first when none is loaded', async () => {
    stable.configuration.mergedConfig = null;
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    expect(await screen.findAllByText(said('Configuration not loaded.'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('warns that no classification model is configured', async () => {
    stable.configuration.mergedConfig = { ...CONFIGURATION, classification: {} };
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    expect(await screen.findAllByText(said('No classification model configured.'))).not.toHaveLength(0);
    expect(outsideCatalog(container)).toEqual([]);
  });

  it('says Blueprint mode is not supported and disables the calculation', async () => {
    stable.configuration.mergedConfig = { ...CONFIGURATION, use_aws_blueprints: true };
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    expect(await screen.findAllByText(said('Blueprint mode is not supported.'))).not.toHaveLength(0);
    expect(screen.getByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ })).toBeDisabled();
    expect(outsideCatalog(container)).toEqual([]);
  });
});

describe('Capacity Planning latency summary in fr-CA', () => {
  it('shows a result measured from Lambda durations, with no queue delay and every quota sufficient', async () => {
    const user = userEvent.setup();
    const { container } = renderWithIntl(<CapacityPlanningLayout />, FR);
    await screen.findByText(/⟦Capacity Planning⟧/);
    await populateAndSchedule(user, '5');
    await calculate(user);
    await screen.findAllByText(said('Capacity Results'));
    expect(await screen.findAllByText(said('Measured from Lambda durations'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('No queue delay measured ('))).not.toHaveLength(0);
    expect(screen.getAllByText(said('✅ Within Quota'))).not.toHaveLength(0);
    expect(screen.getAllByText(said('All model quotas sufficient'))).not.toHaveLength(0);
    expect(outsideCatalog(container, ['5'])).toEqual([]);
  });
});
