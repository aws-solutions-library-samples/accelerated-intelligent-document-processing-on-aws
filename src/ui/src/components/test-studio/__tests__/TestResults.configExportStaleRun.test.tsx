// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The results page, rendered, when the selected run changes. The component is not
 * remounted, and until the new run's results arrive it still shows the previous
 * run's, with that run's Config button. Clicking it in that window fetches the
 * previous run's configuration; the button must not be left spinning when that
 * fetch finishes, and the export must not open once the page shows another run.
 * The GraphQL client is the one mock.
 */

import { act, fireEvent, screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun: () => {} }) }));

import { getTestRun, getTestRunConfig } from '../../../graphql/generated';
import TestResults from '../TestResults';

const run = (testRunId: string) => ({ testRunId, testSetName: 'set', status: 'COMPLETE', completedFiles: 1, filesCount: 1 });

interface Pending {
  resolve: (value: unknown) => void;
}

/** Serve run-1 at once; hold run-2's results and every configuration fetch until released. */
const serve = () => {
  const run2: Pending[] = [];
  const configs: Array<Pending & { testRunId: string }> = [];
  graphql.mockImplementation(({ query, variables }: { query: string; variables: { testRunId: string } }) => {
    if (query === getTestRunConfig) {
      return new Promise((resolve) => configs.push({ resolve, testRunId: variables.testRunId }));
    }
    if (query === getTestRun) {
      if (variables.testRunId === 'run-1') return Promise.resolve({ data: { getTestRun: run('run-1') } });
      return new Promise((resolve) => run2.push({ resolve }));
    }
    return Promise.resolve({ data: {} });
  });
  return { run2, configs };
};

const CONFIG = { data: { getTestRun: { config: { Config: { a: 1 } } } } };

/** Resolve a held fetch and let every continuation it starts run to the end. */
const release = async (pending: Pending, value: unknown) => {
  await act(async () => {
    pending.resolve(value);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};

const isSpinning = (button: HTMLElement) => button.getAttribute('aria-disabled') === 'true';

// Cloudscape keeps a closed modal in the DOM and marks its root hidden.
const isExportOpen = () => {
  const dialog = screen.getByText('Export Configuration').closest('[role="dialog"]');
  expect(dialog).not.toBeNull();
  return !/awsui_hidden/.test(dialog?.className ?? '');
};

afterEach(() => {
  graphql.mockReset();
  vi.restoreAllMocks();
});

describe('TestResults Config button while the page still shows the previous run', () => {
  it('stops spinning once the previous run’s configuration arrives', async () => {
    const { configs } = serve();
    const { rerender } = renderWithIntl(<TestResults testRunId="run-1" />);
    await screen.findByText(/Test Results: run-1/);
    rerender(<TestResults testRunId="run-2" />);
    // run-2's results are still pending, so run-1's page and its Config button remain.
    expect(screen.getByText(/Test Results: run-1/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Config' }));
    await vi.waitFor(() => expect(configs).toHaveLength(1));
    expect(configs[0].testRunId).toBe('run-1');
    expect(isSpinning(screen.getByRole('button', { name: 'Config' }))).toBe(true);
    await release(configs[0], CONFIG);
    await vi.waitFor(() => expect(isSpinning(screen.getByRole('button', { name: 'Config' }))).toBe(false));
  });

  it('stops spinning, and does not open the export, when the new run’s results arrive first', async () => {
    const { run2, configs } = serve();
    const { rerender } = renderWithIntl(<TestResults testRunId="run-1" />);
    await screen.findByText(/Test Results: run-1/);
    rerender(<TestResults testRunId="run-2" />);
    fireEvent.click(screen.getByRole('button', { name: 'Config' }));
    await vi.waitFor(() => expect(configs).toHaveLength(1));
    await release(run2[0], { data: { getTestRun: run('run-2') } });
    await screen.findByText(/Test Results: run-2/);
    await release(configs[0], CONFIG);
    await vi.waitFor(() => expect(isSpinning(screen.getByRole('button', { name: 'Config' }))).toBe(false));
    expect(isExportOpen()).toBe(false);
  });

  it('opens the export of the run the page shows when nothing changes during the fetch', async () => {
    const { configs } = serve();
    renderWithIntl(<TestResults testRunId="run-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Config' }));
    await vi.waitFor(() => expect(configs).toHaveLength(1));
    await release(configs[0], CONFIG);
    await vi.waitFor(() => expect(isExportOpen()).toBe(true));
    expect(isSpinning(screen.getByRole('button', { name: 'Config' }))).toBe(false);
  });

  it('closes an open export when another run is selected, and again when that run’s results arrive', async () => {
    const { run2, configs } = serve();
    const { rerender } = renderWithIntl(<TestResults testRunId="run-1" />);
    await screen.findByText(/Test Results: run-1/);
    rerender(<TestResults testRunId="run-2" />);
    // Opened in the stale window: run-1's export, which is what the page shows.
    fireEvent.click(screen.getByRole('button', { name: 'Config' }));
    await vi.waitFor(() => expect(configs).toHaveLength(1));
    await release(configs[0], CONFIG);
    await vi.waitFor(() => expect(isExportOpen()).toBe(true));
    await release(run2[0], { data: { getTestRun: run('run-2') } });
    await screen.findByText(/Test Results: run-2/);
    expect(isExportOpen()).toBe(false);
  });
});
