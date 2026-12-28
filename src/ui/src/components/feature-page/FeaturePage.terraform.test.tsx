// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * FeaturePage on a host deployed with Terraform: Install and Update open the
 * extension Terraform dialog instead of a CloudFormation tab, a CloudFormation host
 * keeps opening the quick-create URL, Uninstall is offered only to an Admin for an
 * extension Terraform installed, and a successful run reads the installed
 * extensions again. The page's own hooks are mocked as in FeaturePage.test.tsx; the
 * dialog runs its real hooks over a mocked API client.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import FeaturePage from './FeaturePage';
import type {
  CatalogFeature,
  FeatureDeploymentTool,
  FeatureEntitlement,
  FeatureLaunchUrl,
  InstalledFeature,
} from '../../types/feature-platform';
import LandingUpdateNotice from './LandingUpdateNotice';

vi.mock('../../hooks/use-installed-features');
vi.mock('../../hooks/use-catalog-features');
vi.mock('../../hooks/use-feature-entitlement');
vi.mock('../../hooks/use-feature-launch-url');
vi.mock('../../hooks/use-subscribe-feature');
vi.mock('../../hooks/use-unsubscribe-feature');
vi.mock('aws-amplify/auth', () => ({ fetchAuthSession: vi.fn() }));
vi.mock('./FeatureLoader', () => ({
  default: ({ featureId }: { featureId: string }) => <div data-testid="feature-loader">Feature bundle loaded: {featureId}</div>,
}));
const graphql = vi.fn();
vi.mock('../../api/client-shim', () => ({
  generateClient: () => ({ graphql }),
  default: () => ({ graphql }),
}));

import useInstalledFeatures from '../../hooks/use-installed-features';
import useCatalogFeatures from '../../hooks/use-catalog-features';
import useFeatureEntitlement from '../../hooks/use-feature-entitlement';
import useFeatureLaunchUrl from '../../hooks/use-feature-launch-url';
import useSubscribeFeature from '../../hooks/use-subscribe-feature';
import useUnsubscribeFeature from '../../hooks/use-unsubscribe-feature';

const FEATURE_ID = 'docs-by-status';

const installed = (overrides: Partial<InstalledFeature> = {}): InstalledFeature => ({
  featureId: FEATURE_ID,
  displayName: 'Docs By Status',
  installedVersion: '1.0.0',
  latestVersion: '1.0.0',
  updateAvailable: false,
  stackName: 'idp-feature-docs-by-status',
  stackRegion: 'us-east-1',
  stackId: null,
  uiBundlePath: 'features/docs-by-status/v1.0.0/',
  featureApiEndpoint: null,
  iconUrl: null,
  installedAt: '2026-01-01T00:00:00Z',
  installedBy: null,
  ...overrides,
});

const entitlement: FeatureEntitlement = {
  featureId: FEATURE_ID,
  state: 'ACTIVE',
  expiresAt: null,
  customerIdentifier: null,
  productCode: null,
  source: 'oss',
};

const launchUrl = (overrides: Partial<FeatureLaunchUrl> = {}): FeatureLaunchUrl => ({
  featureId: FEATURE_ID,
  version: '1.2.0',
  launchUrl: 'https://console.aws.amazon.com/cloudformation/home#/stacks/quickcreate',
  templateUrl: 'https://example.com/template.yaml',
  stackName: 'idp-feature-docs-by-status',
  parameters: '{}',
  deploymentTool: 'cloudformation',
  terraformRunnerEnabled: false,
  ...overrides,
});

const configuration = {
  featureId: FEATURE_ID,
  action: 'install',
  deploymentTool: 'terraform',
  runnerEnabled: true,
  version: '1.2.0',
  stackName: 'idp-feature-docs-by-status',
  moduleUrl: null,
  moduleSha256: null,
  files: [{ name: 'main.tf', content: 'module "extension" {}' }],
  commands: 'terraform init',
  backendNote: '',
  cliCommand: 'idp-feature-cli deploy --terraform docs-by-status',
  activeRun: null,
};

const mockPage = ({ feature, refresh = vi.fn() }: { feature?: InstalledFeature; refresh?: () => Promise<void> } = {}) => {
  vi.mocked(useInstalledFeatures).mockReturnValue({
    features: feature ? [feature] : [],
    loading: false,
    error: null,
    refresh,
    byId: () => feature,
  });
  vi.mocked(useFeatureEntitlement).mockReturnValue({ entitlement, loading: false, error: null, refresh: vi.fn() });
  return refresh;
};

const mockLaunchUrl = (value: FeatureLaunchUrl) => {
  const fetch = vi.fn().mockResolvedValue(value);
  vi.mocked(useFeatureLaunchUrl).mockReturnValue({ fetch, loading: false, error: null });
  return fetch;
};

const renderPage = (groups: string[]) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[`/features/${FEATURE_ID}`]}>
        <Routes>
          <Route path="/features/:featureId" element={<FeaturePage groups={groups} mainStackName="idp-main" />} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );

beforeEach(() => {
  vi.clearAllMocks();
  graphql.mockReset();
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query.includes('getExtensionTerraformConfiguration(')) return { data: { getExtensionTerraformConfiguration: configuration } };
    throw new Error(`unexpected operation: ${query.slice(0, 80)}`);
  });
  vi.mocked(useCatalogFeatures).mockReturnValue({ features: [], loading: false, error: null, refresh: vi.fn(), byId: () => undefined });
  vi.mocked(useSubscribeFeature).mockReturnValue({ subscribe: vi.fn(), loading: false, error: null });
  vi.mocked(useUnsubscribeFeature).mockReturnValue({ unsubscribe: vi.fn(), loading: false, error: null });
});

describe('FeaturePage install and update on a Terraform host', () => {
  it('opens the Terraform dialog for Install and never opens the empty launch URL', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    mockPage();
    mockLaunchUrl(launchUrl({ deploymentTool: 'terraform', launchUrl: '', terraformRunnerEnabled: true }));
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Install' }));

    // Not installed and no catalog entry: the page names the extension by its ID.
    expect(await screen.findByRole('heading', { name: 'Install docs-by-status with Terraform' })).toBeInTheDocument();
    expect(open).not.toHaveBeenCalled();
    expect(graphql).toHaveBeenCalledWith(expect.objectContaining({ variables: { featureId: FEATURE_ID, action: 'install' } }));
  });

  it('opens the Terraform dialog for Update', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    mockPage({ feature: installed({ latestVersion: '1.2.0', updateAvailable: true, deployer: 'terraform' }) });
    mockLaunchUrl(launchUrl({ deploymentTool: 'terraform', launchUrl: '' }));
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Update' }));

    expect(await screen.findByRole('heading', { name: 'Update Docs By Status with Terraform' })).toBeInTheDocument();
    expect(open).not.toHaveBeenCalled();
  });

  it('opens one dialog with the console link and the command on a CloudFormation host', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    mockPage();
    const command = 'idp-feature-cli deploy \\\n    --template-url https://b/t.yaml \\\n    --host-stack-name idp-main\n';
    const value = launchUrl({ cliCommand: command });
    mockLaunchUrl(value);
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Install' }));

    expect(await screen.findByRole('heading', { name: 'Install docs-by-status' })).toBeInTheDocument();
    expect(open).not.toHaveBeenCalled();
    expect(screen.getByTestId('cloudformation-cli-command').textContent).toContain('--host-stack-name idp-main');
    fireEvent.click(screen.getByRole('button', { name: 'Create the stack in the console' }));
    expect(open).toHaveBeenCalledWith(value.launchUrl, '_blank', 'noopener,noreferrer');
    expect(graphql).not.toHaveBeenCalled();
  });

  it('says the Install button opens a dialog', () => {
    mockPage();
    mockLaunchUrl(launchUrl());
    renderPage(['Admin']);

    expect(screen.getByRole('button', { name: 'Install' })).toHaveAttribute('aria-haspopup', 'dialog');
  });

  it('opens the dialog with the console only for a host that sends no command', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    mockPage();
    const value = launchUrl({ cliCommand: null });
    mockLaunchUrl(value);
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Install' }));

    expect(await screen.findByRole('heading', { name: 'Install docs-by-status' })).toBeInTheDocument();
    expect(open).not.toHaveBeenCalled();
    expect(screen.queryByTestId('cloudformation-cli-command')).not.toBeInTheDocument();
    // The intro offers only what the dialog shows.
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(/Do it in the CloudFormation console/)).toBeInTheDocument();
    expect(dialog.queryByText(/with a command from a terminal/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create the stack in the console' }));
    expect(open).toHaveBeenCalledWith(value.launchUrl, '_blank', 'noopener,noreferrer');
  });

  it('says a release with no Terraform module is not available, and opens no dialog', async () => {
    mockPage();
    mockLaunchUrl(
      launchUrl({
        deploymentTool: 'terraform',
        launchUrl: '',
        terraformUnavailable: 'docs-by-status is not yet available for Terraform deployments: x',
      }),
    );
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Install' }));

    expect(await screen.findByText('Not yet available for Terraform deployments')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(graphql).not.toHaveBeenCalled();
  });

  it('treats a launch URL from an older host, with no deploymentTool, as CloudFormation', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    mockPage();
    const value = launchUrl({ deploymentTool: undefined, terraformRunnerEnabled: undefined });
    mockLaunchUrl(value);
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Install' }));

    expect(await screen.findByRole('heading', { name: 'Install docs-by-status' })).toBeInTheDocument();
    expect(graphql).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Create the stack in the console' }));
    await waitFor(() => expect(open).toHaveBeenCalledWith(value.launchUrl, '_blank', 'noopener,noreferrer'));
  });
});

describe('FeaturePage Uninstall', () => {
  it('is offered to an Admin for an extension Terraform installed, and opens the uninstall dialog', async () => {
    mockPage({ feature: installed({ deployer: 'terraform' }) });
    mockCatalogInstallTool('terraform');
    mockLaunchUrl(launchUrl());
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Uninstall' }));

    expect(await screen.findByRole('heading', { name: 'Uninstall Docs By Status with Terraform' })).toBeInTheDocument();
    expect(graphql).toHaveBeenCalledWith(expect.objectContaining({ variables: { featureId: FEATURE_ID, action: 'uninstall' } }));
  });

  it('is not offered on a CloudFormation host, which serves no Terraform dialog', () => {
    mockPage({ feature: installed({ deployer: 'terraform' }) });
    mockCatalogInstallTool('cloudformation');
    mockLaunchUrl(launchUrl());
    renderPage(['Admin']);

    expect(screen.getByTestId('feature-loader')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Uninstall' })).not.toBeInTheDocument();
  });

  it('is not offered to a non-Admin', () => {
    mockPage({ feature: installed({ deployer: 'terraform' }) });
    mockCatalogInstallTool('terraform');
    mockLaunchUrl(launchUrl());
    renderPage(['Viewer']);

    expect(screen.getByTestId('feature-loader')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Uninstall' })).not.toBeInTheDocument();
  });

  it.each([
    ['cloudformation', 'cloudformation' as const],
    ['an older registration with no deployer', null],
  ])('is not offered for %s', (_label, deployer) => {
    mockPage({ feature: installed({ deployer }) });
    mockLaunchUrl(launchUrl());
    renderPage(['Admin']);

    expect(screen.getByTestId('feature-loader')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Uninstall' })).not.toBeInTheDocument();
  });
});

describe('FeaturePage after a Terraform run', () => {
  it('reads the installed extensions again when the run succeeds, and keeps the dialog open', async () => {
    const refresh = mockPage({ feature: installed({ latestVersion: '1.2.0', updateAvailable: true, deployer: 'terraform' }) });
    mockLaunchUrl(launchUrl({ deploymentTool: 'terraform', launchUrl: '', terraformRunnerEnabled: true }));
    let runReads = 0;
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query.includes('getExtensionTerraformConfiguration(')) {
        return { data: { getExtensionTerraformConfiguration: { ...configuration, action: 'update' } } };
      }
      if (query.includes('startExtensionTerraformRun(')) {
        return { data: { startExtensionTerraformRun: { featureId: FEATURE_ID, runId: 'run-1', action: 'update', status: 'PENDING' } } };
      }
      if (query.includes('getExtensionTerraformRun(')) {
        runReads += 1;
        return {
          data: {
            getExtensionTerraformRun: {
              featureId: FEATURE_ID,
              runId: 'run-1',
              action: 'update',
              status: 'SUCCEEDED',
              // The read after the first finds nothing new, which ends reading.
              logLines: runReads === 1 ? ['Apply complete!'] : [],
              nextLogToken: 't1',
            },
          },
        };
      }
      throw new Error(`unexpected operation: ${query.slice(0, 80)}`);
    });
    renderPage(['Admin']);

    fireEvent.click(screen.getByRole('button', { name: 'Update' }));
    fireEvent.click(await screen.findByRole('tab', { name: 'Run in this account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Update in this account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Start the update' }));

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(screen.getByText('Apply complete!')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Update Docs By Status with Terraform' })).toBeInTheDocument();
  });
});

const mockCatalogInstallTool = (installTool: FeatureDeploymentTool | null, terraformUnavailable: string | null = null) => {
  const entry: CatalogFeature = {
    featureId: FEATURE_ID,
    displayName: 'Docs By Status',
    latestVersion: '1.2.0',
    iconUrl: null,
    description: null,
    docsUrl: null,
    showInNav: true,
    source: 'oss',
    productCode: null,
    marketplaceListingUrl: null,
    availableInRegion: true,
    availableRegions: [],
    installTool,
    terraformUnavailable,
  };
  vi.mocked(useCatalogFeatures).mockReturnValue({ features: [entry], loading: false, error: null, refresh: vi.fn(), byId: () => entry });
};

/** The CloudFormation help text under Install. */
const CLOUDFORMATION_INSTALL_HELP =
  'The button opens a dialog with the ways to install the extension as a CloudFormation stack: in the CloudFormation console, ' +
  'pre-filled with its template and parameters, and with a command from a terminal when this host provides one. The extension ' +
  'registers itself with this UI once its stack is deployed, typically within a few minutes.';

describe('FeaturePage on a Terraform host, for a release with no Terraform module', () => {
  const reason = 'docs-by-status is not yet available for Terraform deployments: its current release reads exports';

  it('offers no install, and says why', () => {
    mockCatalogInstallTool('terraform', reason);
    mockPage();
    renderPage(['Admin']);

    expect(screen.getByText('Not yet available for Terraform deployments')).toBeInTheDocument();
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Install with Terraform' })).not.toBeInTheDocument();
  });

  it('offers no update of an installed extension, and says why', () => {
    mockCatalogInstallTool('terraform', reason);
    mockPage({ feature: installed({ latestVersion: '1.2.0', updateAvailable: true, deployer: 'terraform' }) });
    renderPage(['Admin']);

    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Update with Terraform' })).not.toBeInTheDocument();
  });
});

describe('FeaturePage install and update labels from the catalog installTool', () => {
  it('labels Install for Terraform, with no CloudFormation console wording, when installTool is terraform', () => {
    mockCatalogInstallTool('terraform');
    mockPage();
    mockLaunchUrl(launchUrl({ deploymentTool: 'terraform', launchUrl: '' }));
    renderPage(['Admin']);

    expect(screen.getByRole('button', { name: 'Install with Terraform' })).toBeInTheDocument();
    expect(screen.getByText(/shows the Terraform configuration that installs the extension/)).toBeInTheDocument();
    expect(screen.queryByText(/CloudFormation/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Create stack/)).not.toBeInTheDocument();
  });

  it.each([
    ['cloudformation', 'cloudformation' as const],
    ['absent (an older host)', null],
  ])('keeps the CloudFormation Install wording when installTool is %s', (_label, installTool) => {
    mockCatalogInstallTool(installTool);
    mockPage();
    mockLaunchUrl(launchUrl());
    renderPage(['Admin']);

    expect(screen.getByRole('button', { name: 'Install' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Install with Terraform' })).not.toBeInTheDocument();
    const help = screen.getByText(/The button opens a dialog with the ways to install the extension/);
    expect(help.textContent).toBe(CLOUDFORMATION_INSTALL_HELP);
  });

  it('labels Update for Terraform when installTool is terraform, and plainly otherwise', () => {
    mockCatalogInstallTool('terraform');
    mockPage({ feature: installed({ latestVersion: '1.2.0', updateAvailable: true, deployer: 'terraform' }) });
    mockLaunchUrl(launchUrl({ deploymentTool: 'terraform', launchUrl: '' }));
    const terraform = renderPage(['Admin']);
    expect(screen.getByRole('button', { name: 'Update with Terraform' })).toBeInTheDocument();
    terraform.unmount();

    mockCatalogInstallTool('cloudformation');
    renderPage(['Admin']);
    expect(screen.getByRole('button', { name: 'Update' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Update with Terraform' })).not.toBeInTheDocument();
  });

  it('labels the landing update notice for Terraform only when installTool is terraform', () => {
    const notice = (installTool: FeatureDeploymentTool | null) => (
      <IntlProvider locale="en" defaultLocale="en">
        <LandingUpdateNotice latestVersion="1.2.0" onUpdate={vi.fn()} installTool={installTool} />
      </IntlProvider>
    );
    const terraform = render(notice('terraform'));
    expect(screen.getByRole('button', { name: 'Update with Terraform' })).toBeInTheDocument();
    terraform.unmount();

    render(notice(null));
    expect(screen.getByRole('button', { name: 'Update' })).toBeInTheDocument();
  });
});
