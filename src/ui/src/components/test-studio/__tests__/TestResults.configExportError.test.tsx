// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The results page, rendered, when its Config export finds nothing to open. The
 * page fetches the run's configuration when the export is opened (#2701); a failed
 * fetch, or a run with none, must say so on the page instead of only in the
 * browser console. The GraphQL client is the one mock: `getTestRun` answers with a
 * run, and the configuration fetch fails or answers with no configuration.
 */

import { fireEvent, screen, within } from '@testing-library/react';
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

const RUN = { testRunId: 'run-1', testSetName: 'set', status: 'COMPLETE', completedFiles: 1, filesCount: 1 };

const serve = (config: () => Promise<unknown>) => {
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === getTestRunConfig) return config();
    if (query === getTestRun) return { data: { getTestRun: RUN } };
    return { data: {} };
  });
};

afterEach(() => {
  graphql.mockReset();
  vi.restoreAllMocks();
});

const openExport = async () => {
  renderWithIntl(<TestResults testRunId="run-1" />);
  fireEvent.click(await screen.findByRole('button', { name: 'Config' }));
};

describe('TestResults Config export', () => {
  it('shows an error on the page when loading the configuration fails', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve(async () => {
      throw new Error('network');
    });
    await openExport();
    expect(await screen.findByText('The configuration could not be loaded')).toBeInTheDocument();
  });

  it.each([null, {}])('says on the page that the run has no configuration to export (%j)', async (config) => {
    serve(async () => ({ data: { getTestRun: { config } } }));
    await openExport();
    expect(await screen.findByText('No configuration to export')).toBeInTheDocument();
  });

  it('clears the alert when a new attempt loads the configuration', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let fail = true;
    serve(async () => {
      if (fail) throw new Error('network');
      return { data: { getTestRun: { config: { Config: { a: 1 } } } } };
    });
    await openExport();
    expect(await screen.findByText('The configuration could not be loaded')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Config' }));
    await vi.waitFor(() => expect(screen.queryByText('The configuration could not be loaded')).not.toBeInTheDocument());
  });

  it('clears the alert when the page moves to another run', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve(async () => {
      throw new Error('network');
    });
    const { rerender } = renderWithIntl(<TestResults testRunId="run-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Config' }));
    expect(await screen.findByText('The configuration could not be loaded')).toBeInTheDocument();
    rerender(<TestResults testRunId="run-2" />);
    await vi.waitFor(() => expect(screen.queryByText('The configuration could not be loaded')).not.toBeInTheDocument());
  });

  it('shows no alert when the configuration loads', async () => {
    serve(async () => ({ data: { getTestRun: { config: { Config: { a: 1 } } } } }));
    await openExport();
    await screen.findByRole('button', { name: 'Config' });
    await vi.waitFor(() => expect(graphql).toHaveBeenCalledWith(expect.objectContaining({ query: getTestRunConfig })));
    expect(screen.queryByText('The configuration could not be loaded')).not.toBeInTheDocument();
    expect(screen.queryByText('No configuration to export')).not.toBeInTheDocument();
  });
});

// Cloudscape keeps a closed modal in the DOM and marks its root hidden.
const exportDialog = () => screen.getByText('Export Configuration').closest('[role="dialog"]') as HTMLElement;
const isExportOpen = () => !/awsui_hidden/.test(exportDialog().className);

describe('TestResults Config export dialog, when the file cannot be written', () => {
  const openDialog = async () => {
    serve(async () => ({ data: { getTestRun: { config: { Config: { a: 1 } } } } }));
    await openExport();
    await vi.waitFor(() => expect(isExportOpen()).toBe(true));
  };

  it('shows an error in the dialog and keeps it open', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    await openDialog();
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      throw new Error('blob');
    });
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    const header = await screen.findByText('The configuration could not be exported');
    expect(exportDialog()).toContainElement(header);
    expect(isExportOpen()).toBe(true);
  });

  it('clears the error when the dialog is closed and opened again', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    await openDialog();
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      throw new Error('blob');
    });
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    await screen.findByText('The configuration could not be exported');
    fireEvent.click(within(exportDialog()).getByRole('button', { name: 'Cancel' }));
    await vi.waitFor(() => expect(isExportOpen()).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Config' }));
    await vi.waitFor(() => expect(isExportOpen()).toBe(true));
    expect(screen.queryByText('The configuration could not be exported')).not.toBeInTheDocument();
  });

  it('can dismiss the error', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    await openDialog();
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      throw new Error('blob');
    });
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    const header = await screen.findByText('The configuration could not be exported');
    const alert = header.closest('[class*="type-error"]') as HTMLElement;
    fireEvent.click(within(alert).getByRole('button'));
    await vi.waitFor(() => expect(screen.queryByText('The configuration could not be exported')).not.toBeInTheDocument());
    expect(isExportOpen()).toBe(true);
  });

  it('downloads and closes with no error when the file is written', async () => {
    await openDialog();
    const create = vi.spyOn(URL, 'createObjectURL').mockImplementation(() => 'blob:config');
    // jsdom has no revokeObjectURL either, so it is supplied rather than spied on.
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: () => {} });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    await vi.waitFor(() => expect(isExportOpen()).toBe(false));
    expect(create).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('The configuration could not be exported')).not.toBeInTheDocument();
  });
});
