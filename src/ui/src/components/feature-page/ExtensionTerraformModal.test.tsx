// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The extension Terraform dialog, with its real hook over a mocked API client: the
 * configuration it shows, its load error and Retry, and that it offers nothing that
 * runs Terraform in the account (the extension Terraform runner was removed in 0.7.1).
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

import type { ExtensionTerraformConfiguration } from '../../types/feature-platform';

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
  const onDismiss = vi.fn();
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <ExtensionTerraformModal
        featureId="docs-by-status"
        featureDisplayName="Docs By Status"
        action="install"
        onDismiss={onDismiss}
        {...props}
      />
    </IntlProvider>,
  );
  return { onDismiss };
};

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ExtensionTerraformModal configuration', () => {
  it('shows each file, the commands, the backend note and the CLI equivalent, and says nothing is applied', async () => {
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }) });
    renderModal();

    expect(await screen.findByText(/Nothing in this dialog changes your AWS account/)).toBeInTheDocument();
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

  it('offers no way to run Terraform in this account and calls no run operation', async () => {
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }) });
    renderModal({ action: 'uninstall' });

    await screen.findByTestId('terraform-file-main.tf');
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(screen.queryByText('Run in this account')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /this account/ })).not.toBeInTheDocument();
    const queries = graphql.mock.calls.map(([arg]) => String((arg as { query: string }).query));
    expect(queries).toHaveLength(1);
    expect(queries.some((q) => q.includes('startExtensionTerraformRun') || q.includes('getExtensionTerraformRun'))).toBe(false);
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

describe('ExtensionTerraformModal in fr-CA', () => {
  it('reads the shipped French for the title and the introduction', async () => {
    expect(FR['featurePage.terraform.configIntro']).toBeTruthy();
    routeApi({ getExtensionTerraformConfiguration: () => ({ data: { getExtensionTerraformConfiguration: configuration() } }) });
    renderWithIntl(
      <ExtensionTerraformModal featureId="docs-by-status" featureDisplayName="Docs By Status" action="update" onDismiss={vi.fn()} />,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR },
    );

    expect(await screen.findByRole('heading', { name: 'Mettre à jour Docs By Status avec Terraform' })).toBeInTheDocument();
    expect(await screen.findByText(/l’extension Docs By Status est donc mise à jour comme module Terraform/)).toBeInTheDocument();
    expect(screen.getByText(/Rien dans cette boîte de dialogue ne modifie votre compte AWS/)).toBeInTheDocument();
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
      <ExtensionTerraformModal featureId="docs-by-status" featureDisplayName="Docs By Status" action="install" onDismiss={vi.fn()} />,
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
      <ExtensionTerraformModal featureId="docs-by-status" featureDisplayName="Docs By Status" action="install" onDismiss={vi.fn()} />,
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
