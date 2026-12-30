// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The browser dialogs of the Capacity Planning page under `fr-CA`, with a fixture catalog that marks
 * every catalog text (`test-utils/markedCatalog.ts`): the alerts of the two CSV imports (too few
 * rows, OCR column missing, OCR tokens required, rows imported, a file that cannot be read), the file
 * name prompts of the two exports, and the alert of "Request Quota Increases" when no quota needs
 * an increase. Each text `window.alert` or `window.prompt` receives is catalog text only.
 */
import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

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

const quotaRow = (statusText: string) => ({
  service: 'Extraction (nova-pro-v1) - TPM',
  category: 'Bedrock Models TPM',
  currentQuota: '1,000',
  requiredQuota: '2,000',
  statusText,
  modelId: 'us.amazon.nova-pro-v1:0',
  usedFor: 'Extraction',
});
const calculation = (statusText: string) => ({
  success: true,
  metrics: [{ label: 'Total Docs', value: '5' }],
  quotaRequirements: [quotaRow(statusText)],
  latencyDistribution: null,
  recommendations: [],
});

const FR = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

/** A text is catalog text when it has a marked run and, without marked runs and numbers, no letter. */
const expectCatalogText = (text: unknown) => {
  expect(typeof text).toBe('string');
  expect(text as string).toContain('⟦');
  const box = document.createElement('div');
  box.textContent = text as string;
  expect(textOutsideCatalog(box, { allowed: [] })).toEqual([]);
};

let alertSpy: ReturnType<typeof vi.spyOn>;
let promptSpy: ReturnType<typeof vi.spyOn>;
let inputs: HTMLInputElement[];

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
  ctx.graphql.mockResolvedValue({ data: { calculateCapacity: calculation('⚠ Increase Needed') } });
  alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
  promptSpy = vi.spyOn(window, 'prompt').mockReturnValue(null);
  // Capture the file input an Import button builds, and keep the browser from opening a picker.
  inputs = [];
  const realCreate = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation(((tag: string, options?: ElementCreationOptions) => {
    const element = realCreate(tag, options);
    if (tag === 'input') {
      vi.spyOn(element, 'click').mockImplementation(() => undefined);
      inputs.push(element as HTMLInputElement);
    }
    return element;
  }) as typeof document.createElement);
});
afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

/** Click an Import button, then give the input it built a file with this content. */
const importFile = async (buttonName: RegExp, content: string | null) => {
  inputs.length = 0;
  await userEvent.click(await screen.findByRole('button', { name: buttonName }));
  const input = inputs[inputs.length - 1];
  expect(input).toBeDefined();
  Object.defineProperty(input, 'files', { value: [new File([content ?? ''], 'in.csv', { type: 'text/csv' })] });
  if (content === null) {
    // A read that hands the page no text: the page cannot parse it.
    vi.spyOn(FileReader.prototype, 'readAsText').mockImplementation(function (this: FileReader) {
      this.onload?.({ target: { result: null } } as unknown as ProgressEvent<FileReader>);
    });
  }
  await act(async () => {
    (input.onchange as (e: unknown) => void)({ target: input });
  });
};

const lastAlert = async (times = 1) => {
  await waitFor(() => expect(alertSpy).toHaveBeenCalledTimes(times));
  const text = alertSpy.mock.calls[times - 1][0];
  expectCatalogText(text);
  return text as string;
};

const IMPORT_TYPES = /⟦Import CSV⟧/;
const IMPORT_SCHEDULE = /⟦Import Schedule CSV⟧/;

describe('Capacity Planning browser dialogs in fr-CA', () => {
  it('alerts in French when the document type CSV has too few rows', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await importFile(IMPORT_TYPES, 'Document Type,Avg Pages\n');
    expect(await lastAlert()).toContain('⟦Error: CSV file must have at least a header row and one data row.⟧');
  });

  it('alerts in French when the CSV has no OCR column and Bedrock OCR is configured', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await importFile(IMPORT_TYPES, 'Document Type,Avg Pages,Classification Tokens\nPayslip,2,800\n');
    expect(await lastAlert()).toContain('⟦Error: OCR tokens column is missing from CSV file.');
  });

  it('alerts in French when an OCR token value is missing', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await importFile(IMPORT_TYPES, 'Document Type,Avg Pages,OCR Tokens,Classification Tokens\nPayslip,2,,800\n');
    expect(await lastAlert()).toContain('⟦Error: OCR tokens are required in CSV when Bedrock OCR is configured.');
  });

  it('alerts in French how many document types were imported', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await importFile(IMPORT_TYPES, 'Document Type,Avg Pages,OCR Tokens,Classification Tokens\nPayslip,2,1500,800\n');
    // The whole sentence: its count, and the singular at one.
    expect(await lastAlert()).toBe('⟦Imported ⟧1⟦ document configuration⟧');
  });

  it('alerts in French when the document type CSV cannot be read', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await importFile(IMPORT_TYPES, null);
    expect(await lastAlert()).toContain('⟦Error parsing CSV file. Please check format.');
  });

  it('alerts in French for the schedule CSV: too few rows, imported entries, unreadable file', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await importFile(IMPORT_SCHEDULE, 'Hour,Document Type,Docs Per Hour\n');
    expect(await lastAlert(1)).toContain('⟦Error: CSV file must have at least a header row and one data row.⟧');

    await importFile(IMPORT_SCHEDULE, 'Hour,Document Type,Docs Per Hour\n09:00,Payslip,5\n');
    expect(await lastAlert(2)).toBe('⟦Imported ⟧1⟦ schedule entry⟧');

    await importFile(IMPORT_SCHEDULE, null);
    // The expected header goes on a line of its own, in every language: a {br} in the message.
    expect(await lastAlert(3)).toContain(
      '⟦Error parsing CSV file. Please check format.⟧\n⟦Expected format: Hour,Document Type,Docs Per Hour⟧',
    );
  });

  it('asks for the export file name in French', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await userEvent.click(await screen.findByRole('button', { name: /⟦Export Capacity Plan⟧/ }));
    expect(promptSpy).toHaveBeenCalledTimes(1);
    expect(promptSpy.mock.calls[0][0]).toContain('⟦Enter filename for export:⟧');
    expectCatalogText(promptSpy.mock.calls[0][0]);
  });

  /** Populate the token table from the document, add a schedule row and calculate. */
  const calculate = async () => {
    await userEvent.click(await screen.findByRole('button', { name: /⟦Populate tokens from Documents⟧/ }));
    const dialog = (await screen.findByText(/⟦Select Documents to Populate Tokens⟧/)).closest<HTMLElement>('[role="dialog"]')!;
    await userEvent.click(dialog.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')[1]);
    await userEvent.click(screen.getByRole('button', { name: /⟦Use Selected Documents/ }));
    await screen.findByText(/⟦Token usage populated for/);
    await userEvent.click(screen.getByRole('button', { name: /⟦Add Time Slots⟧/ }));
    await userEvent.click(await screen.findByText(/⟦Add All Document Types at 9 AM⟧/));
    const volumes = screen.getAllByPlaceholderText(/⟦Enter docs per hour⟧/);
    await userEvent.type(volumes[volumes.length - 1], '5');
    await userEvent.click(screen.getByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ }));
    await screen.findByText(/⟦Capacity Results⟧/);
  };

  it('asks for the quota file name in French, and tells in French when no quota needs an increase', async () => {
    renderWithIntl(<CapacityPlanningLayout />, FR);
    await calculate();

    await userEvent.click(await screen.findByRole('button', { name: /⟦Export Quota Requirements⟧/ }));
    expect(promptSpy).toHaveBeenCalledTimes(1);
    expect(promptSpy.mock.calls[0][0]).toContain('⟦Enter filename for export:⟧');
    expectCatalogText(promptSpy.mock.calls[0][0]);

    // A second calculation where every quota is sufficient.
    ctx.graphql.mockResolvedValue({ data: { calculateCapacity: calculation('✅ Sufficient') } });
    await userEvent.click(screen.getByRole('button', { name: /⟦Calculate Capacity Requirements⟧/ }));
    await userEvent.click(await screen.findByRole('button', { name: /⟦Request Quota Increases⟧/ }));
    await waitFor(() => expect(alertSpy).toHaveBeenCalledTimes(1));
    expect(alertSpy.mock.calls[0][0]).toContain('⟦All quotas are currently sufficient for your capacity requirements.⟧');
    expectCatalogText(alertSpy.mock.calls[0][0]);
  }, 30000);
});
