// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The extension Terraform dialog, with its real hooks over a mocked API client: the
 * configuration tab, the runner tab only when the runner is on, starting a run behind
 * a confirmation, following it to the end (log pages joined through nextLogToken),
 * attaching to a run already in progress, and a 409 attaching to the active run.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import type { ExtensionTerraformConfiguration, ExtensionTerraformRun } from '../../types/feature-platform';

const graphql = vi.fn();
vi.mock('../../api/client-shim', () => ({
  generateClient: () => ({ graphql }),
  default: () => ({ graphql }),
}));

// The fr-CA test reads the committed catalog through the provider the app mounts.
vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));

import frCA from '../../i18n/fr-CA.json';
import { renderWithIntl } from '../../test-utils/renderWithIntl';
import ExtensionTerraformModal from './ExtensionTerraformModal';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const configuration = (overrides: Partial<ExtensionTerraformConfiguration> = {}): ExtensionTerraformConfiguration => ({
  featureId: 'docs-by-status',
  action: 'install',
  deploymentTool: 'terraform',
  runnerEnabled: true,
  version: '1.2.0',
  stackName: 'idp-feature-docs-by-status',
  moduleUrl: 'https://example.com/docs-by-status-1.2.0.zip',
  moduleSha256: 'ab'.repeat(32),
  files: [
    { name: 'main.tf', content: 'module "extension" {\n  source = "x"\n}' },
    { name: 'backend.tf', content: 'terraform {\n  backend "s3" {}\n}' },
  ],
  commands: 'terraform init\nterraform apply',
  backendNote: 'State is kept in the bucket your host uses.',
  cliCommand: 'idp-feature-cli deploy --terraform docs-by-status',
  activeRun: null,
  ...overrides,
});

const run = (overrides: Partial<ExtensionTerraformRun> = {}): ExtensionTerraformRun => ({
  featureId: 'docs-by-status',
  runId: 'run-1',
  action: 'install',
  status: 'RUNNING',
  version: '1.2.0',
  startedAt: '2026-12-22T10:00:00Z',
  finishedAt: null,
  startedBy: 'admin@example.com',
  message: null,
  logLines: [],
  nextLogToken: null,
  ...overrides,
});

type Handler = (variables: Record<string, unknown>) => unknown;

/** Route each call to the handler for its operation; an operation with no handler fails the test. */
const routeApi = (handlers: Record<string, Handler>): void => {
  graphql.mockImplementation(async ({ query, variables }: { query: string; variables: Record<string, unknown> }) => {
    const op = Object.keys(handlers).find((name) => query.includes(`${name}(`));
    if (!op) throw new Error(`unexpected operation: ${query.slice(0, 80)}`);
    return handlers[op](variables);
  });
};

const renderModal = (props: Partial<React.ComponentProps<typeof ExtensionTerraformModal>> = {}) => {
  const onSucceeded = vi.fn();
  const onDismiss = vi.fn();
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <ExtensionTerraformModal
        featureId="docs-by-status"
        featureDisplayName="Docs By Status"
        action="install"
        onDismiss={onDismiss}
        onSucceeded={onSucceeded}
        pollIntervalMs={20}
        {...props}
      />
    </IntlProvider>,
  );
  return { onSucceeded, onDismiss };
};

const openRunTab = (): void => {
  fireEvent.click(screen.getByRole('tab', { name: 'Run in this account' }));
};

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ExtensionTerraformModal configuration tab', () => {
  it('shows each file, the commands, the backend note and the CLI equivalent, and says nothing is applied', async () => {
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }) });
    renderModal();

    expect(await screen.findByText(/Nothing on this tab changes your AWS account/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Install Docs By Status with Terraform' })).toBeInTheDocument();
    expect(within(screen.getByTestId('terraform-file-main.tf')).getByText(/module "extension"/)).toBeInTheDocument();
    expect(within(screen.getByTestId('terraform-file-backend.tf')).getByText(/backend "s3"/)).toBeInTheDocument();
    expect(within(screen.getByTestId('terraform-commands')).getByText(/terraform apply/)).toBeInTheDocument();
    expect(screen.getByText('State is kept in the bucket your host uses.')).toBeInTheDocument();
    expect(within(screen.getByTestId('terraform-cli-command')).getByText(/idp-feature-cli deploy --terraform/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy main.tf' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Download main.tf' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Download all files' })).toBeInTheDocument();
    expect(graphql).toHaveBeenCalledWith(expect.objectContaining({ variables: { featureId: 'docs-by-status', action: 'install' } }));
  });

  it('hides the runner tab, and says why, when the runner is off', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration({ runnerEnabled: false }) } }),
    });
    renderModal();

    expect(await screen.findByText(/runner is off on this host/)).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'Run in this account' })).not.toBeInTheDocument();
    expect(graphql).toHaveBeenCalledTimes(1);
  });

  it('shows the error with Retry when the configuration cannot be read', async () => {
    let calls = 0;
    routeApi({
      getExtensionTerraformConfiguration: () => {
        calls += 1;
        if (calls === 1) throw { errors: [{ message: 'Not a Terraform host', errorType: 'BadRequest' }] };
        return { data: { getExtensionTerraformConfiguration: configuration() } };
      },
    });
    renderModal();

    expect(await screen.findByText('Could not load the Terraform configuration')).toBeInTheDocument();
    expect(screen.getByText('Not a Terraform host')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByTestId('terraform-file-main.tf')).toBeInTheDocument();
  });
});

describe('ExtensionTerraformModal runner tab', () => {
  it('starts only after confirming, follows the run to SUCCEEDED joining log pages, then reports success once', async () => {
    const reads: Array<Record<string, unknown>> = [];
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }),
      startExtensionTerraformRun: () => ({ data: { startExtensionTerraformRun: run({ status: 'PENDING' }) } }),
      getExtensionTerraformRun: (variables) => {
        reads.push(variables);
        if (reads.length === 1) {
          return { data: { getExtensionTerraformRun: run({ logLines: ['Initializing...', 'Planning...'], nextLogToken: 't1' }) } };
        }
        return {
          data: {
            getExtensionTerraformRun: run({
              status: 'SUCCEEDED',
              finishedAt: '2026-12-22T10:05:00Z',
              // Later reads of the finished run find nothing new, which ends reading.
              logLines: reads.length === 2 ? ['Apply complete!'] : [],
              nextLogToken: 't2',
            }),
          },
        };
      },
    });
    const { onSucceeded } = renderModal();

    await screen.findByTestId('terraform-file-main.tf');
    openRunTab();
    fireEvent.click(screen.getByRole('button', { name: 'Install in this account' }));
    // The confirmation states the action, the extension and the version, and that it changes the account.
    const confirmation = screen.getByTestId('terraform-run-confirmation');
    expect(within(confirmation).getByText('Install Docs By Status in this account?')).toBeInTheDocument();
    expect(within(confirmation).getByText('1.2.0')).toBeInTheDocument();
    expect(within(confirmation).getByText(/applies changes to resources in this AWS account/)).toBeInTheDocument();
    expect(graphql.mock.calls.some(([arg]) => String(arg.query).includes('startExtensionTerraformRun('))).toBe(false);

    fireEvent.click(within(confirmation).getByRole('button', { name: 'Start the installation' }));

    await waitFor(() => expect(screen.getByText('Succeeded')).toBeInTheDocument());
    expect(screen.getByTestId('terraform-run-log').textContent).toBe('Initializing...\nPlanning...\nApply complete!');
    expect(reads[0]).toEqual({ featureId: 'docs-by-status', runId: 'run-1', logToken: null });
    expect(reads[1]).toEqual({ featureId: 'docs-by-status', runId: 'run-1', logToken: 't1' });
    expect(screen.getByText(/Docs By Status is installed\. The list of extensions has been refreshed\./)).toBeInTheDocument();
    expect(onSucceeded).toHaveBeenCalledTimes(1);

    // Four more reads of the finished run find nothing new, and reading stops.
    await waitFor(() => expect(reads.length).toBe(6));
    expect(reads[2]).toEqual({ featureId: 'docs-by-status', runId: 'run-1', logToken: 't2' });
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(reads.length).toBe(6);
    expect(screen.getByTestId('terraform-run-log').textContent).toBe('Initializing...\nPlanning...\nApply complete!');
    expect(onSucceeded).toHaveBeenCalledTimes(1);
  });

  it('keeps reading a run that failed before its log arrived, shows the late lines, then stops', async () => {
    const reads: Array<Record<string, unknown>> = [];
    const failed = { status: 'FAILED', finishedAt: '2026-12-22T10:00:05Z', message: 'terraform apply failed' };
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }),
      startExtensionTerraformRun: () => ({ data: { startExtensionTerraformRun: run({ status: 'PENDING' }) } }),
      getExtensionTerraformRun: (variables) => {
        reads.push(variables);
        // 1: finished, log not ingested yet. 2: the log arrives. 3 and later: nothing new.
        if (reads.length === 1) return { data: { getExtensionTerraformRun: run({ ...failed, logLines: [], nextLogToken: null }) } };
        if (reads.length === 2) {
          return {
            data: { getExtensionTerraformRun: run({ ...failed, logLines: ['Error: AccessDenied', 'exit 1'], nextLogToken: 't1' }) },
          };
        }
        return { data: { getExtensionTerraformRun: run({ ...failed, logLines: [], nextLogToken: 't1' }) } };
      },
    });
    renderModal();

    await screen.findByTestId('terraform-file-main.tf');
    openRunTab();
    fireEvent.click(screen.getByRole('button', { name: 'Install in this account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Start the installation' }));

    expect(await screen.findByText('The run failed')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('terraform-run-log').textContent).toBe('Error: AccessDenied\nexit 1'));
    await waitFor(() => expect(reads.length).toBe(6));
    expect(reads[2]).toEqual({ featureId: 'docs-by-status', runId: 'run-1', logToken: 't1' });
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(reads.length).toBe(6);
    // Finished means finished: the not-yet-finished note never shows during the trailing reads.
    expect(screen.queryByText(/Closing this window does not stop the run/)).not.toBeInTheDocument();
  });

  it('shows the last lines of a run whose error reached the log after the run finished', async () => {
    const reads: Array<Record<string, unknown>> = [];
    const failed = { status: 'FAILED', finishedAt: '2026-12-22T10:00:05Z', message: 'terraform apply failed' };
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }),
      startExtensionTerraformRun: () => ({ data: { startExtensionTerraformRun: run({ status: 'PENDING' }) } }),
      getExtensionTerraformRun: (variables) => {
        reads.push(variables);
        // 1: running, with lines. 2 and 3: finished, its last lines not taken in yet.
        // 4: the error arrives. Later: nothing new.
        if (reads.length === 1) {
          return { data: { getExtensionTerraformRun: run({ logLines: ['Creating...'], nextLogToken: 't1' }) } };
        }
        if (reads.length === 4) {
          return { data: { getExtensionTerraformRun: run({ ...failed, logLines: ['Error: AccessDenied'], nextLogToken: 't2' }) } };
        }
        return { data: { getExtensionTerraformRun: run({ ...failed, logLines: [], nextLogToken: reads.length < 4 ? 't1' : 't2' }) } };
      },
    });
    renderModal();

    await screen.findByTestId('terraform-file-main.tf');
    openRunTab();
    fireEvent.click(screen.getByRole('button', { name: 'Install in this account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Start the installation' }));

    await waitFor(() => expect(screen.getByTestId('terraform-run-log').textContent).toBe('Creating...\nError: AccessDenied'));
    await waitFor(() => expect(reads.length).toBe(8));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(reads.length).toBe(8);
  });

  it('stops reading a finished run whose log never arrives after the quiet reads', async () => {
    let reads = 0;
    routeApi({
      getExtensionTerraformConfiguration: () => ({
        data: { getExtensionTerraformConfiguration: configuration({ activeRun: run({ runId: 'run-5' }) }) },
      }),
      getExtensionTerraformRun: () => {
        reads += 1;
        return { data: { getExtensionTerraformRun: run({ runId: 'run-5', status: 'FAILED', logLines: [] }) } };
      },
    });
    renderModal();

    expect(await screen.findByText('The run failed')).toBeInTheDocument();
    // Four reads in a row that say FAILED and add nothing.
    await waitFor(() => expect(reads).toBe(4));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(reads).toBe(4);
    expect(screen.getByText('No log output yet.')).toBeInTheDocument();
  });

  it('reports a success once, even when the page passes a new callback afterwards', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => ({
        data: { getExtensionTerraformConfiguration: configuration({ activeRun: run({ runId: 'run-3' }) }) },
      }),
      getExtensionTerraformRun: () => ({ data: { getExtensionTerraformRun: run({ runId: 'run-3', status: 'SUCCEEDED' }) } }),
    });
    const first = vi.fn();
    const second = vi.fn();
    const tree = (onSucceeded: () => void) => (
      <IntlProvider locale="en" defaultLocale="en">
        <ExtensionTerraformModal
          featureId="docs-by-status"
          featureDisplayName="Docs By Status"
          action="install"
          onDismiss={vi.fn()}
          onSucceeded={onSucceeded}
          pollIntervalMs={20}
        />
      </IntlProvider>
    );
    const { rerender } = render(tree(first));

    await waitFor(() => expect(first).toHaveBeenCalledTimes(1));
    rerender(tree(second));
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(second).not.toHaveBeenCalled();
  });

  it('attaches to a run already in progress instead of offering Start', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => ({
        data: { getExtensionTerraformConfiguration: configuration({ activeRun: run({ runId: 'run-7', action: 'update' }) }) },
      }),
      getExtensionTerraformRun: () => ({
        data: { getExtensionTerraformRun: run({ runId: 'run-7', action: 'update', logLines: ['still going'] }) },
      }),
    });
    renderModal();

    expect(await screen.findByText('still going')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Run in this account', selected: true })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Install in this account' })).not.toBeInTheDocument();
    expect(screen.getByText('Running')).toBeInTheDocument();
    expect(screen.getByText(/Closing this window does not stop the run/)).toBeInTheDocument();
    expect(graphql).toHaveBeenCalledWith(
      expect.objectContaining({ variables: { featureId: 'docs-by-status', runId: 'run-7', logToken: null } }),
    );
  });

  it('on a 409 says a run is in progress and attaches to the latest run', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }),
      startExtensionTerraformRun: () => {
        throw { errors: [{ message: 'A run for docs-by-status is already in progress', errorType: 'Conflict' }] };
      },
      getExtensionTerraformRun: () => ({ data: { getExtensionTerraformRun: run({ runId: 'run-9', logLines: ['other run'] }) } }),
    });
    renderModal();

    await screen.findByTestId('terraform-file-main.tf');
    openRunTab();
    fireEvent.click(screen.getByRole('button', { name: 'Install in this account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Start the installation' }));

    expect(await screen.findByText('A run is already in progress')).toBeInTheDocument();
    expect(await screen.findByText('other run')).toBeInTheDocument();
    expect(screen.queryByText('Could not start the run')).not.toBeInTheDocument();
    // The first read names no run: the server answers with the extension's latest.
    expect(graphql).toHaveBeenCalledWith(
      expect.objectContaining({ variables: { featureId: 'docs-by-status', runId: null, logToken: null } }),
    );
  });

  it('shows a refusal that is not a conflict as an error and stays on the confirmation', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }),
      startExtensionTerraformRun: () => {
        throw { errors: [{ message: 'The extension Terraform runner is off', errorType: 'BadRequest' }] };
      },
    });
    renderModal();

    await screen.findByTestId('terraform-file-main.tf');
    openRunTab();
    fireEvent.click(screen.getByRole('button', { name: 'Install in this account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Start the installation' }));

    expect(await screen.findByText('Could not start the run')).toBeInTheDocument();
    expect(screen.getByText('The extension Terraform runner is off')).toBeInTheDocument();
    expect(screen.getByTestId('terraform-run-confirmation')).toBeInTheDocument();
  });

  it('makes an uninstall a destructive confirmation that needs the extension ID typed', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration({ action: 'uninstall' }) } }),
      startExtensionTerraformRun: (variables) => ({
        data: { startExtensionTerraformRun: run({ action: String(variables.action), status: 'PENDING' }) },
      }),
      getExtensionTerraformRun: () => ({ data: { getExtensionTerraformRun: run({ action: 'uninstall' }) } }),
    });
    renderModal({ action: 'uninstall' });

    await screen.findByTestId('terraform-file-main.tf');
    openRunTab();
    fireEvent.click(screen.getByRole('button', { name: 'Uninstall from this account' }));
    const confirmation = screen.getByTestId('terraform-run-confirmation');
    expect(within(confirmation).getByText(/destroys the resources of this extension/)).toBeInTheDocument();
    const confirm = within(confirmation).getByRole('button', { name: 'Uninstall' });
    expect(confirm).toBeDisabled();

    const input = within(confirmation).getByRole('textbox');
    fireEvent.change(input, { target: { value: 'docs' } });
    expect(confirm).toBeDisabled();
    fireEvent.change(input, { target: { value: 'docs-by-status' } });
    expect(confirm).not.toBeDisabled();
    fireEvent.click(confirm);

    await waitFor(() =>
      expect(graphql).toHaveBeenCalledWith(expect.objectContaining({ variables: { featureId: 'docs-by-status', action: 'uninstall' } })),
    );
  });
});

describe('ExtensionTerraformModal in fr-CA', () => {
  it('reads the shipped French for the title, the tabs and the introduction', async () => {
    expect(FR['featurePage.terraform.configTab']).toBeTruthy();
    expect(FR['featurePage.terraform.runTab']).toBeTruthy();
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }) });
    renderWithIntl(
      <ExtensionTerraformModal
        featureId="docs-by-status"
        featureDisplayName="Docs By Status"
        action="update"
        onDismiss={vi.fn()}
        onSucceeded={vi.fn()}
      />,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR },
    );

    expect(await screen.findByRole('heading', { name: 'Mettre à jour Docs By Status avec Terraform' })).toBeInTheDocument();
    expect(await screen.findByRole('tab', { name: FR['featurePage.terraform.configTab'] })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: FR['featurePage.terraform.runTab'] })).toBeInTheDocument();
    expect(screen.getByText(/l’extension Docs By Status est donc mise à jour comme module Terraform/)).toBeInTheDocument();
  });
});

describe('ExtensionTerraformModal when the release publishes no module', () => {
  // The sentence load_verified_module in lib/idp_sdk/idp_sdk/_core/extension_terraform_host.py
  // writes for a missing module pointer in the host's own bucket, which the resolver sends as is.
  const where = 's3://artifacts-bucket/idp/extensions/docs-by-status/terraform/module.json';
  const reason = `docs-by-status is not yet available for Terraform deployments: its current release publishes no Terraform module (S3 answered that ${where} does not exist). It can be installed here once a release of it is published with idp-feature-cli publish --terraform.`;

  it('shows the reason in French (Canada)', async () => {
    routeApi({
      getExtensionTerraformConfiguration: () => {
        throw { errors: [{ message: reason, errorType: 'BadRequest' }] };
      },
    });
    renderWithIntl(
      <ExtensionTerraformModal
        featureId="docs-by-status"
        featureDisplayName="Docs By Status"
        action="install"
        onDismiss={vi.fn()}
        onSucceeded={vi.fn()}
      />,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR },
    );

    expect(await screen.findByText(/docs-by-status n’est pas encore offert pour les déploiements Terraform/)).toBeInTheDocument();
    expect(document.body.textContent).toContain(where);
    expect(screen.queryByText(/is not yet available for Terraform deployments/)).not.toBeInTheDocument();
  });
});

describe('ExtensionTerraformModal when the server returns no configuration', () => {
  it('shows the error it raised itself in French (Canada)', async () => {
    expect(FR['featurePage.terraform.noConfiguration']).toBeTruthy();
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: null } }) });
    renderWithIntl(
      <ExtensionTerraformModal
        featureId="docs-by-status"
        featureDisplayName="Docs By Status"
        action="install"
        onDismiss={vi.fn()}
        onSucceeded={vi.fn()}
      />,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR },
    );

    expect(await screen.findByText(FR['featurePage.terraform.noConfiguration'])).toBeInTheDocument();
    expect(screen.queryByText('No Terraform configuration returned from the server')).not.toBeInTheDocument();
  });

  it('shows it in English under en', async () => {
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: null } }) });
    renderModal();
    expect(await screen.findByText('No Terraform configuration returned from the server')).toBeInTheDocument();
  });
});
