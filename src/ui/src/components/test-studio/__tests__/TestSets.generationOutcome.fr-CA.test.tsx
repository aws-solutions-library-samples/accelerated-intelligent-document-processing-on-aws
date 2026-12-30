// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Sets page's generation outcome text under `fr-CA`: the name a job the page
 * adopted without a set id or configuration version is listed under, the message shown
 * when a job completes, and the one shown when it fails without a reason, all read
 * French. The catalog is the committed `fr-CA.json`, so the assertions read the
 * translations that ship rather than a fixture written beside them.
 */

import { act, screen } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import type { JobStatus } from '../../../hooks/use-synthetic-data-generator';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
const generator = vi.hoisted(() => ({
  activeJobs: [] as JobStatus[],
  status: null as JobStatus | null,
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  deleteTestSets: 'deleteTestSets',
  getTestSets: 'getTestSets',
  estimateReviewEffort: 'estimateReviewEffort',
  getDraftLabelJob: 'getDraftLabelJob',
  updateTestSet: 'updateTestSet',
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: false }) }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => {
  const getJobStatus = async () => generator.status;
  const listActiveJobs = async () => generator.activeJobs;
  return { default: () => ({ available: true, getJobStatus, listActiveJobs }) };
});
vi.mock('../GenerateSyntheticDataModal', () => ({ default: () => null }));
vi.mock('../CreateTestSetWizard', () => ({ default: () => null }));
vi.mock('../AddDocumentsModals', () => ({ default: () => null }));
vi.mock('../TestSetDetail', () => ({
  labelAccuracyLegendTrigger: { id: 'testStudio.testSetDetail.legendTrigger', defaultMessage: 'Est. label accuracy' },
  LabelAccuracyLegend: () => null,
  renderLabelAccuracy: () => 'no tier',
}));

// Imported after the mocks, which vitest hoists.
import TestSets from '../TestSets';

/** The committed French catalog, as id → message. */
const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

/** How often the page polls a job's status, and how often it adopts jobs it did not start. */
const STATUS_POLL_MS = 5000;

/** A job started elsewhere (Quick Start), with neither a test set id nor a configuration version. */
const unnamedJob = (fields: Partial<JobStatus> = {}): JobStatus => ({ jobId: 'job-1', status: 'RUNNING', ...fields }) as JobStatus;

const mount = async (): Promise<void> => {
  renderWithIntl(
    <MemoryRouter>
      <TestSets />
    </MemoryRouter>,
    { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR },
  );
  // The catalog, the listing and the adoption of active jobs all resolve asynchronously.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
};

const pollStatus = async (): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(STATUS_POLL_MS);
  });
};

describe('the generation outcome text of the Test Sets page under fr-CA', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    graphql.mockReset();
    graphql.mockImplementation((args: { query: string }) =>
      Promise.resolve({ data: args.query === 'getTestSets' ? { getTestSets: [] } : {} }),
    );
    generator.activeJobs = [unnamedJob()];
    generator.status = null;
  });

  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
    document.documentElement.lang = '';
  });

  it('lists an adopted job with no set id under a French name', async () => {
    await mount();

    expect(screen.getByText('Documents synthétiques')).toBeTruthy();
    expect(screen.queryByText('Synthetic documents')).toBeNull();
  });

  it('says in French that the job completed', async () => {
    await mount();
    generator.status = unnamedJob({ status: 'COMPLETED' });
    await pollStatus();

    expect(screen.getByText(/^La génération de données synthétiques est terminée\s:\s«\sDocuments synthétiques\s»\.$/)).toBeTruthy();
  });

  it('says in French that the job failed, with a French reason when it reports none', async () => {
    await mount();
    generator.status = unnamedJob({ status: 'FAILED' });
    await pollStatus();

    // The page's alert, and the edit modal's copy of the same error.
    expect(
      screen.getAllByText(/^La génération de données synthétiques a échoué pour «\sDocuments synthétiques\s»\s:\serreur inconnue$/).length,
    ).toBeGreaterThan(0);
  });

  it('passes the reason the job reports through unchanged', async () => {
    await mount();
    generator.status = unnamedJob({ status: 'FAILED', errorMessage: 'Bedrock throttled the request' });
    await pollStatus();

    expect(screen.getAllByText(/a échoué pour «\sDocuments synthétiques\s»\s:\sBedrock throttled the request$/).length).toBeGreaterThan(0);
  });
});
