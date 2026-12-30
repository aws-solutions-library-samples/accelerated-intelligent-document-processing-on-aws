// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Sets page's synthetic-data generation notices under `fr-CA`, rendered from the marked catalog with the
 * generator available: the notice and the row caption when a job starts, the caption of a job that reports no
 * progress, and the outcome when the job completes or fails (with the generator's reason, with a code the page
 * words, and without a reason). Every text comes from the catalog apart from the set's name and the generator's
 * own reason, which are data. The page has no Generate item in its Actions menu: the generate form opens from
 * the create wizard and from the `?generate=1` deep link, which `TestSets.generateDeepLink.test.tsx` covers.
 */

import { act, fireEvent, screen } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { JobStatus } from '../../../hooks/use-synthetic-data-generator';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.hoisted(() => vi.fn());
const generator = vi.hoisted(() => ({ activeJobs: [] as unknown[], status: null as unknown }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  deleteTestSets: 'deleteTestSets',
  getTestSets: 'getTestSets',
  estimateReviewEffort: 'estimateReviewEffort',
  getDraftLabelJob: 'getDraftLabelJob',
  updateTestSet: 'updateTestSet',
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: false, canWrite: true, loading: false }) }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => {
  const getJobStatus = async () => generator.status;
  const listActiveJobs = async () => generator.activeJobs;
  return { default: () => ({ available: true, getJobStatus, listActiveJobs }) };
});
vi.mock('../GenerateSyntheticDataModal', () => ({ default: () => null }));
// The wizard starts a generation through the same callback the generate form uses.
vi.mock('../CreateTestSetWizard', () => ({
  default: ({ onGenerationStarted }: { onGenerationStarted: (jobId: string, label: string, testSetId?: string) => void }) => (
    <button data-testid="start" onClick={() => onGenerationStarted('job-1', 'My set', 'my-set')} />
  ),
}));
vi.mock('../AddDocumentsModals', () => ({ default: () => null }));
vi.mock('../TestSetDetail', () => ({
  labelAccuracyLegendTrigger: { id: 'testStudio.testSetDetail.legendTrigger', defaultMessage: 'Est. label accuracy' },
  LabelAccuracyLegend: () => null,
  renderLabelAccuracy: () => null,
}));
vi.mock('../ReviewEffortModal', () => ({ default: () => null }));

import TestSets from '../TestSets';

const STATUS_POLL_MS = 5000;
const REASON = 'Bedrock throttled the request';
/** Fixture data and Cloudscape's own French built-ins. */
const ALLOWED = [
  'My set',
  'my-set',
  'gen:job-1',
  REASON,
  'Set is copying',
  'Informations',
  'Avertissement',
  'Erreur',
  'Réussi',
  'En cours',
  "Ignorer l'alerte",
];

const job = (fields: Partial<JobStatus> = {}): JobStatus => ({ jobId: 'job-1', status: 'RUNNING', ...fields }) as JobStatus;
const outside = (): string[] => textOutsideCatalog(document.body, { allowed: ALLOWED, attributes: ['aria-label'] });

const mount = async (): Promise<void> => {
  renderWithIntl(
    <MemoryRouter>
      <TestSets />
    </MemoryRouter>,
    { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(0);
  });
};

const startFromWizard = async (): Promise<void> => {
  await act(async () => fireEvent.click(screen.getByTestId('start')));
};

const pollStatus = async (): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(STATUS_POLL_MS);
  });
};

const failedFor = (reason: RegExp): RegExp => new RegExp(`⟦Synthetic data generation failed for "⟧My set⟦": ⟧${reason.source}`);

describe('the generation notices of the Test Sets page under fr-CA', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    graphql.mockReset();
    graphql.mockImplementation((args: { query: string }) =>
      Promise.resolve({ data: args.query === 'getTestSets' ? { getTestSets: [] } : {} }),
    );
    generator.activeJobs = [];
    generator.status = null;
  });

  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
    document.documentElement.lang = '';
  });

  it('words the started notice and the first caption of the row', async () => {
    await mount();
    await startFromWizard();
    expect(screen.getByText(/⟦Synthetic data generation started for "⟧My set⟦"\./)).toBeTruthy();
    expect(screen.getByText(/⟦Starting generation⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);
  });

  it('words the caption of a running job that reports no progress', async () => {
    generator.activeJobs = [job({ testSetId: 'my-set' })];
    await mount();
    expect(screen.getByText(/⟦Generating…⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);
  });

  it('words the completed notice', async () => {
    await mount();
    await startFromWizard();
    generator.status = job({ status: 'COMPLETED' });
    await pollStatus();
    expect(screen.getByText(/⟦Synthetic data generation complete: "⟧My set⟦"\.⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);
  });

  it("words the failed notice around the generator's own reason", async () => {
    await mount();
    await startFromWizard();
    generator.status = job({ status: 'FAILED', errorMessage: REASON });
    await pollStatus();
    expect(screen.getAllByText(failedFor(/Bedrock throttled the request/)).length).toBeGreaterThan(0);
    expect(outside()).toEqual([]);
  });

  it('words a code that starts the generator reason', async () => {
    await mount();
    await startFromWizard();
    generator.status = job({ status: 'FAILED', errorMessage: 'INVALID_STATE: Set is copying' });
    await pollStatus();
    expect(screen.getAllByText(failedFor(/⟦INVALID_STATE: ⟧Set is copying/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/: INVALID_STATE: Set is copying/)).toBeNull();
    expect(outside()).toEqual([]);
  });

  it('words the failed notice with the unknown error when the generator gives no reason', async () => {
    await mount();
    await startFromWizard();
    generator.status = job({ status: 'FAILED' });
    await pollStatus();
    expect(screen.getAllByText(failedFor(/⟦unknown error⟧/)).length).toBeGreaterThan(0);
    expect(outside()).toEqual([]);
  });
});
