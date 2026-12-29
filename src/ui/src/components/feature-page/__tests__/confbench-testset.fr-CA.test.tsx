// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The ConfBench test set extension's page (feature-platform/confbench-testset) in French
 * (Canada): its text comes from its catalog, the tiers and notes its feature API sends are
 * worded by id when the English is the one the page knows and shown as sent otherwise, its
 * counts follow the language, and a language switch rewords an error on screen without a
 * remount (issue #2267).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

import App from '@feature-platform/confbench-testset/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';

type Values = Record<string, string | number>;
const fr = (id: string, values?: Values) => catalogText('fr-CA', `extensions.confbenchTestset.${id}`, values);
const english = (id: string, values?: Values) => catalogText('en', `extensions.confbenchTestset.${id}`, values);

const CATALOG = {
  source: 'huggingface:amazon/ConfBench',
  totalFiles: 1346,
  totalBytes: 32_710_000_000,
  variants: [
    { name: 'original', files: 75, bytes: 300_000_000, note: 'Clean source document — no augmentation' },
    { name: 'custom99', files: 75, bytes: 1_000_000_000, note: 'Custom noise configuration' },
  ],
  tiers: [
    {
      id: 'clean',
      label: 'Clean baseline',
      summary: 'The 75 source invoices with no degradation. Equivalent to RealKIE-FCC-Verified; useful as the control arm.',
      testSetId: 'confbench-clean',
      variants: ['original'],
      files: 75,
      bytes: 300_000_000,
    },
    {
      id: 'later',
      label: 'A tier a newer backend adds',
      summary: 'Its summary, as the backend sends it.',
      testSetId: 'confbench-later',
      variants: ['original', 'custom99'],
      files: 150,
      bytes: 1_300_000_000,
    },
  ],
  deployed: {},
};
const JOBS = [
  {
    jobId: 'j1',
    testSetId: 'confbench-clean',
    tier: 'clean',
    jobStatus: 'RUNNING',
    plannedFiles: 525,
    filesUploaded: 100,
    filesSkipped: 20,
    filesFailed: 0,
    createdAt: '2026-12-29T03:00:00Z',
  },
  {
    jobId: 'j2',
    testSetId: 'confbench',
    tier: 'full',
    jobStatus: 'COMPLETED',
    plannedFiles: 1346,
    filesUploaded: 1346,
    filesInBucket: 1346,
    createdAt: '2026-12-28T03:00:00Z',
  },
];

function serve() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const body = String(url).endsWith('/variants') ? CATALOG : { jobs: JOBS };
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
}

const context = (locale: string) =>
  extensionContext({ featureId: 'confbench-testset', featureApiEndpoint: 'https://api.example.test', locale: locale as 'fr-CA' });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('the ConfBench test set extension page in French (Canada)', () => {
  it('shows its headings, tiers, jobs and statuses from the catalog, the tagged sentences with no key warning', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    serve();
    render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(screen.getByText(fr('page.chooseSize'))).toBeTruthy());
    expect(screen.getByText(fr('tiers.cleanSummary'), { exact: false })).toBeTruthy();
    expect(screen.getByText(fr('tiers.customLabel'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.header'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.status.running'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.status.completed'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.docsInBucket', { count: 1346 }))).toBeTruthy();
    expect(screen.getByText(fr('jobs.skipped', { count: 20 }))).toBeTruthy();
    expect(screen.getByText(fr('run.header'))).toBeTruthy();
    expect(screen.getAllByRole('button', { name: fr('jobs.deleteTestSet') }).length).toBe(2);
    expect(errors).not.toHaveBeenCalled();
  });

  it('shows a tier the page does not know as the backend sent it', async () => {
    serve();
    render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(screen.getByText('Its summary, as the backend sends it.', { exact: false })).toBeTruthy());
    expect(screen.getByText(/A tier a newer backend adds/)).toBeTruthy();
  });

  it('writes the counts of 1,000 or more with the English thousands separator', async () => {
    serve();
    render(<App {...context('en')} />);
    await waitFor(() => expect(screen.getByText(english('jobs.docsInBucket', { count: 1346 }))).toBeTruthy());
    expect(screen.getByText(/1,346 documents, /)).toBeTruthy();
  });

  it('rewords an error on screen when the language switches, without a remount', () => {
    const { rerender } = render(<App {...extensionContext({ locale: 'fr-CA' })} />);
    expect(screen.getByText(fr('page.noEndpoint'))).toBeTruthy();
    rerender(<App {...extensionContext({ locale: 'en' })} />);
    expect(screen.getByText(english('page.noEndpoint'))).toBeTruthy();
    expect(screen.queryByText(fr('page.noEndpoint'))).toBeNull();
  });
});
