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
import { InstallPrompt, LearnMore, SubscriptionRequired } from './FeatureStateMessages';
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
