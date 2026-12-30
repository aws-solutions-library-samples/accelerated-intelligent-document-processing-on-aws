// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The extension pages under French (Canada) and Korean, with the real catalogs: the
 * install prompt, the subscription notice, the Learn more link, the Extensions catalog
 * page and the help panel all show the chosen language. They showed English in every
 * language, as their text was not declared with react-intl.
 */

import React from 'react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { IntlProvider } from 'react-intl';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import frCA from '../../i18n/fr-CA.json';
import ko from '../../i18n/ko.json';
import { InstallPrompt, LearnMore, SubscriptionRequired, TerraformUnavailableReason } from './FeatureStateMessages';
import FeatureCatalogBrowser from './FeatureCatalogBrowser';
import FeaturesToolsPanel from './FeaturesToolsPanel';
import { unverifiedReason } from './entitlement-source';

vi.mock('../../hooks/use-catalog-features', () => ({
  default: () => ({ features: [], loading: false, error: null, refresh: vi.fn(), byId: () => undefined }),
}));
vi.mock('../../hooks/use-installed-features', () => ({
  default: () => ({ features: [], loading: false, error: null, refresh: vi.fn(), byId: () => undefined }),
}));

const flatten = (catalog: Record<string, { message: string }>): Record<string, string> =>
  Object.fromEntries(Object.entries(catalog).map(([id, entry]) => [id, entry.message]));

const CATALOGS = { 'fr-CA': flatten(frCA), ko: flatten(ko) };

const inLocale = (locale: keyof typeof CATALOGS, node: React.ReactNode) =>
  render(
    <IntlProvider locale={locale} defaultLocale="en" messages={CATALOGS[locale]}>
      <MemoryRouter initialEntries={['/features']}>
        <Routes>
          <Route path="/features" element={node} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );

describe.each(['fr-CA', 'ko'] as const)('extension pages in %s', (locale) => {
  const m = CATALOGS[locale];

  it('translates the install prompt and its Learn more link', () => {
    inLocale(
      locale,
      <InstallPrompt
        featureDisplayName="Docs By Status"
        docsUrl="https://example.com/docs"
        isOss
        loading={false}
        onInstall={vi.fn()}
        errorMessage={null}
      />,
    );
    expect(screen.getByText(m['featurePage.state.readyToInstall'])).toBeInTheDocument();
    expect(screen.getByText(m['featurePage.state.learnMore'])).toBeInTheDocument();
    expect(screen.queryByText('Ready to install')).not.toBeInTheDocument();
    expect(screen.queryByText('Learn more')).not.toBeInTheDocument();
  });

  it('translates the subscription notice', () => {
    inLocale(locale, <SubscriptionRequired featureDisplayName="Auto Optimizer" marketplaceUrl="https://example.com/listing" />);
    expect(screen.getByText(m['featurePage.state.subscriptionRequiredHeader'])).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: new RegExp(m['featurePage.state.viewOnMarketplace']) })).toHaveLength(1);
    expect(screen.queryByText('Subscription required')).not.toBeInTheDocument();
  });

  it('translates the catalog page and the help panel', () => {
    inLocale(locale, <FeatureCatalogBrowser />);
    expect(screen.getByText(m['featurePage.catalog.title'])).toBeInTheDocument();
    expect(screen.getByText(m['featurePage.catalog.empty'])).toBeInTheDocument();
    inLocale(locale, <FeaturesToolsPanel />);
    expect(screen.getByText(m['featurePage.help.lifecycle'])).toBeInTheDocument();
    expect(screen.queryByText('Lifecycle')).not.toBeInTheDocument();
  });

  it('labels a missing docs link nowhere', () => {
    inLocale(locale, <LearnMore docsUrl={null} />);
    expect(screen.queryByText(m['featurePage.state.learnMore'])).not.toBeInTheDocument();
  });
});

describe('entitlement-source without intl', () => {
  it('keeps the English text for callers that pass none', () => {
    expect(unverifiedReason('auto')).toContain('FeaturePlatformSubscriptionMode=auto');
  });
});

describe('the reason a Terraform host cannot install a release', () => {
  // The sentence terraform_unavailable_reason in lib/idp_sdk/idp_sdk/_core/extension_terraform_host.py writes.
  const serverReason = (featureId: string) =>
    `${featureId} is not yet available for Terraform deployments: its current release reads the host's CloudFormation exports, and publishes no Terraform module (its catalog entry does not list ssm in hostValueSources). It can be installed on this host once a release of it reads host values from Parameter Store.`;

  const prompt = (reason: string, messages: Record<string, string>) =>
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={messages}>
        <InstallPrompt
          featureDisplayName="PII Anonymization"
          loading={false}
          onInstall={vi.fn()}
          errorMessage={null}
          installTool="terraform"
          terraformUnavailable={reason}
        />
      </IntlProvider>,
    );

  it('renders the known server sentence through its message, with the extension ID', () => {
    prompt(serverReason('pii-anonymizer'), {
      ...CATALOGS['fr-CA'],
      'featurePage.terraform.unavailableNoModule': 'TRADUIT {featureId}',
    });
    expect(screen.getByTestId('terraform-unavailable')).toHaveTextContent('TRADUIT pii-anonymizer');
    expect(screen.queryByText(/is not yet available for Terraform deployments/)).not.toBeInTheDocument();
  });

  it('keeps the English of the known sentence when the catalog has no translation', () => {
    prompt(serverReason('pii-anonymizer'), {});
    expect(screen.getByTestId('terraform-unavailable')).toHaveTextContent(serverReason('pii-anonymizer'));
  });

  it('shows any other reason as the server sent it', () => {
    prompt('Some other reason from a newer server.', {
      'featurePage.terraform.unavailableNoModule': 'TRADUIT {featureId}',
    });
    expect(screen.getByTestId('terraform-unavailable')).toHaveTextContent('Some other reason from a newer server.');
    expect(screen.queryByText(/TRADUIT/)).not.toBeInTheDocument();
  });
});

describe('the reason a release publishes no Terraform module pointer', () => {
  // The two sentences load_verified_module in lib/idp_sdk/idp_sdk/_core/extension_terraform_host.py
  // writes when the module pointer is missing: from the host's own bucket, and from a seller's,
  // which the host reads without being able to list it.
  const where = 's3://seller-bucket/idp/extensions/pii-anonymizer/terraform/module.json';
  const serverReason = (featureId: string, unlistable: boolean) =>
    `${featureId} is not yet available for Terraform deployments: its current release publishes no Terraform module (S3 answered that ${where} does not exist${unlistable ? ' or cannot be read, which is what it answers for a missing object in a bucket the reader cannot list' : ''}). It can be installed here once a release of it is published with idp-feature-cli publish --terraform.`;

  const reason = (text: string, messages: Record<string, string>) =>
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={messages}>
        <div data-testid="reason">
          <TerraformUnavailableReason reason={text} />
        </div>
      </IntlProvider>,
    );

  it.each([false, true])('reads in French (Canada), with the extension ID and the location (seller bucket: %s)', (unlistable) => {
    reason(serverReason('pii-anonymizer', unlistable), CATALOGS['fr-CA']);
    const id = unlistable ? 'featurePage.terraform.unavailableNoPointerUnlistable' : 'featurePage.terraform.unavailableNoPointer';
    const expected = CATALOGS['fr-CA'][id].replace('{featureId}', 'pii-anonymizer').replace('{location}', where);
    expect(screen.getByTestId('reason').textContent).toBe(expected);
    expect(screen.getByTestId('reason')).not.toHaveTextContent(/is not yet available/);
  });

  it('words a code the server puts before any other reason, and keeps its detail as sent', () => {
    reason('BAD_CONFIGURATION: the runner role is missing', {
      'common.apiError.code.badConfiguration': 'Déploiement mal configuré : {detail}',
    });
    expect(screen.getByTestId('reason').textContent).toBe('Déploiement mal configuré : the runner role is missing');
  });

  it('keeps the English when the catalog has no translation', () => {
    reason(serverReason('pii-anonymizer', false), {});
    expect(screen.getByTestId('reason').textContent).toBe(serverReason('pii-anonymizer', false));
  });

  it('is what the install error under the Install with Terraform button shows', () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={CATALOGS['fr-CA']}>
        <InstallPrompt
          featureDisplayName="PII Anonymization"
          loading={false}
          onInstall={vi.fn()}
          errorMessage={serverReason('pii-anonymizer', true)}
          installTool="terraform"
        />
      </IntlProvider>,
    );
    expect(screen.queryByText(/is not yet available for Terraform deployments/)).not.toBeInTheDocument();
    expect(screen.getByText(/n’est pas encore offert pour les déploiements Terraform/)).toBeInTheDocument();
  });
});
