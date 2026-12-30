// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Discovery panels' job lists sort text in the UI's language, times by time and counts
 * by number. French (Canada) orders accents from the end of the word, so "côte" comes before
 * "coté"; the browser's English collation, which these lists used, puts them the other way.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';

import { sortJobs } from '../sortJobs';

interface Job {
  jobId: string;
  name?: string;
  createdAt?: string;
  totalDocuments?: number;
}

const JOBS: Job[] = [
  { jobId: 'j1', name: 'coté', createdAt: '2026-12-05T10:00:00.000Z', totalDocuments: 10 },
  { jobId: 'j2', name: 'côte', createdAt: '2026-12-05T09:00:00.000Z', totalDocuments: 9 },
  { jobId: 'j3', createdAt: '2025-01-01T00:00:00.000Z', totalDocuments: 100 },
];
const ids = (jobs: Job[]) => jobs.map((job) => job.jobId);

describe('sortJobs', () => {
  afterEach(() => vi.restoreAllMocks());

  it('sorts a text field in the UI language, a missing value first, both ways', () => {
    expect(ids(sortJobs(JOBS, 'name', false, 'fr-CA'))).toEqual(['j3', 'j2', 'j1']);
    expect(ids(sortJobs(JOBS, 'name', true, 'fr-CA'))).toEqual(['j1', 'j2', 'j3']);
  });

  it('sorts a date field by time', () => {
    expect(ids(sortJobs(JOBS, 'createdAt', false, 'fr-CA'))).toEqual(['j3', 'j2', 'j1']);
  });

  it('sorts a number field numerically when the panel names it', () => {
    expect(ids(sortJobs(JOBS, 'totalDocuments', false, 'fr-CA', ['totalDocuments']))).toEqual(['j2', 'j1', 'j3']);
  });

  it('sorts a field named in shownText by the text shown, ties by the stored value', () => {
    const jobs = [
      { jobId: 'a', status: 'COMPLETED' },
      { jobId: 'b', status: 'FAILED' },
      { jobId: 'c', status: 'PENDING' },
      { jobId: 'd', status: 'OTHER' },
    ];
    // In French: Échoué < En attente < OTHER (no label, shown as stored) < Terminé.
    const shown = {
      status: (job: { status: string }) =>
        ({ COMPLETED: 'Terminé', FAILED: 'Échoué', PENDING: 'En attente' })[job.status as 'COMPLETED'] ?? job.status,
    };
    expect(sortJobs(jobs, 'status', false, 'fr-CA', [], shown).map((j) => j.jobId)).toEqual(['b', 'c', 'd', 'a']);
    // Without it the stored values decide.
    expect(sortJobs(jobs, 'status', false, 'fr-CA').map((j) => j.jobId)).toEqual(['a', 'b', 'd', 'c']);
    // Two jobs with one label keep the stored value's order.
    const same = { status: () => 'Même' };
    expect(sortJobs(jobs, 'status', false, 'fr-CA', [], same).map((j) => j.jobId)).toEqual(['a', 'b', 'd', 'c']);
  });

  it('builds a bounded number of collators for a sort by shown text, not one per pair', () => {
    const jobs = Array.from({ length: 50 }, (_, i) => ({ jobId: `j${i}`, status: i % 2 ? 'FAILED' : 'COMPLETED' }));
    const Real = Intl.Collator;
    const built = vi.fn();
    vi.spyOn(Intl, 'Collator').mockImplementation(function (this: unknown, ...args: ConstructorParameters<typeof Real>) {
      built();
      return new Real(...args);
    } as never);
    sortJobs(jobs, 'status', false, 'fr-CA', [], { status: (job) => job.status });
    expect(built.mock.calls.length).toBeLessThanOrEqual(3);
  });

  it('leaves the input untouched', () => {
    sortJobs(JOBS, 'name', false, 'fr-CA');
    expect(ids(JOBS)).toEqual(['j1', 'j2', 'j3']);
  });
});
