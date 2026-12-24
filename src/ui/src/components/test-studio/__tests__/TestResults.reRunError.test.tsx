// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The results page's Re-Run dialog, rendered, when starting the new run fails. A
 * failure must show in the dialog instead of only in the browser console, where
 * the user saw a button stop spinning and nothing else. The GraphQL client is the
 * one mock: `getTestRun` answers with a run of a test set, `getTestSets` with that
 * set, and `startTestRun` fails or answers with no run. The French is read from the
 * committed `fr-CA.json`, so that assertion reads the translation that ships.
 */

import { fireEvent, screen, within } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
const addTestRun = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun }) }));

import { getTestRun, getTestSets, startTestRun } from '../../../graphql/generated';
import TestResults from '../TestResults';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const RUN = { testRunId: 'run-1', testSetId: 'set-1', testSetName: 'set', status: 'COMPLETE', completedFiles: 1, filesCount: 1 };
const SET = { id: 'set-1', name: 'set', status: 'COMPLETED', fileCount: 3, filePattern: '*.pdf' };

const serve = (start: () => Promise<unknown>) => {
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === startTestRun) return start();
    if (query === getTestSets) return { data: { getTestSets: [SET] } };
    if (query === getTestRun) return { data: { getTestRun: RUN } };
    return { data: {} };
  });
};

const HEADER = 'The test run could not be started';

const reRunDialog = (header = 'Re-Run Test') =>
  screen.getByText(header, { selector: 'h2 *, h2' }).closest('[role="dialog"]') as HTMLElement;

afterEach(() => {
  graphql.mockReset();
  addTestRun.mockReset();
  vi.restoreAllMocks();
});

const openAndSubmit = async (options?: Parameters<typeof renderWithIntl>[1]) => {
  renderWithIntl(<TestResults testRunId="run-1" />, options);
  // Under a translated locale the page's own labels are translated too (#3061).
  const text = (id: string, english: string): string => (options?.messages as Record<string, string> | undefined)?.[id] ?? english;
  const reRun = await screen.findByRole('button', { name: text('testStudio.results.reRun.button', 'Re-Run') });
  await vi.waitFor(() => expect(reRun.getAttribute('aria-disabled')).not.toBe('true'));
  fireEvent.click(reRun);
  const dialog = reRunDialog(text('testStudio.results.reRun.header', 'Re-Run Test'));
  fireEvent.click(within(dialog).getByRole('button', { name: text('testStudio.results.reRun.submit', 'Re-Run Test') }));
  return dialog;
};

describe('TestResults Re-Run dialog', () => {
  it('shows the service’s message in the dialog when starting the run fails', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve(async () => {
      throw { errors: [{ message: 'Another test run of this test set is in progress' }] };
    });
    const dialog = await openAndSubmit();
    expect(await within(dialog).findByText(HEADER)).toBeInTheDocument();
    expect(within(dialog).getByText('Another test run of this test set is in progress')).toBeInTheDocument();
    expect(addTestRun).not.toHaveBeenCalled();
  });

  it('says so in the dialog when the service answers without a run', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve(async () => ({ data: { startTestRun: null } }));
    const dialog = await openAndSubmit();
    expect(await within(dialog).findByText(HEADER)).toBeInTheDocument();
    expect(within(dialog).getByText(/answered without a new test run/)).toBeInTheDocument();
  });

  it('clears the error when the dialog is cancelled and opened again', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve(async () => {
      throw new Error('network');
    });
    const dialog = await openAndSubmit();
    await within(dialog).findByText(HEADER);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Re-Run' }));
    expect(within(reRunDialog()).queryByText(HEADER)).not.toBeInTheDocument();
  });

  it('clears the error while a new attempt is in flight', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let calls = 0;
    serve(() => {
      calls += 1;
      return calls === 1 ? Promise.reject(new Error('network')) : new Promise(() => {});
    });
    const dialog = await openAndSubmit();
    await within(dialog).findByText(HEADER);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Re-Run Test' }));
    await vi.waitFor(() => expect(calls).toBe(2));
    expect(within(dialog).queryByText(HEADER)).not.toBeInTheDocument();
  });

  it('can dismiss the error', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve(async () => {
      throw new Error('network');
    });
    const dialog = await openAndSubmit();
    const alert = (await within(dialog).findByText(HEADER)).closest('[class*="type-error"]') as HTMLElement;
    fireEvent.click(within(alert).getByRole('button'));
    await vi.waitFor(() => expect(within(dialog).queryByText(HEADER)).not.toBeInTheDocument());
  });

  it('shows no error when the run starts', async () => {
    serve(async () => ({ data: { startTestRun: { testRunId: 'run-2', testSetName: 'set', filesCount: 3, configVersion: 'v1' } } }));
    const dialog = await openAndSubmit();
    await vi.waitFor(() => expect(addTestRun).toHaveBeenCalledTimes(1));
    expect(within(dialog).queryByText(HEADER)).not.toBeInTheDocument();
  });

  it('reads French under fr-CA', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(FR['testStudio.results.reRun.failed.header']).toBeTruthy();
    expect(FR['testStudio.results.reRun.noRun']).toBeTruthy();
    serve(async () => ({ data: { startTestRun: null } }));
    const dialog = await openAndSubmit({ locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    expect(await within(dialog).findByText(FR['testStudio.results.reRun.failed.header'])).toBeInTheDocument();
    expect(within(dialog).getByText(FR['testStudio.results.reRun.noRun'])).toBeInTheDocument();
  });
});
