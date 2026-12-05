// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The landing feature (`DefaultFeatureId`) is shown full-bleed: a version notice
 * only when an update exists, as one line, and the subscription notices for
 * Admins only. A feature that is not the landing feature keeps the full chrome,
 * which the last block pins so the landing rules cannot leak into it.
 */

import React from 'react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import FeaturePage from './FeaturePage';
import type { CatalogFeature, FeatureEntitlement, InstalledFeature } from '../../types/feature-platform';

vi.mock('../../hooks/use-installed-features');
vi.mock('../../hooks/use-catalog-features');
vi.mock('../../hooks/use-feature-entitlement');
vi.mock('../../hooks/use-feature-launch-url');
vi.mock('../../hooks/use-subscribe-feature');
vi.mock('../../hooks/use-unsubscribe-feature');
vi.mock('aws-amplify/auth', () => ({ fetchAuthSession: vi.fn() }));
vi.mock('./FeatureLoader', () => ({
  default: ({ featureId }: { featureId: string }) => <div data-testid="feature-loader">{featureId}</div>,
}));

import useInstalledFeatures from '../../hooks/use-installed-features';
import useCatalogFeatures from '../../hooks/use-catalog-features';
import useFeatureEntitlement from '../../hooks/use-feature-entitlement';
import useFeatureLaunchUrl from '../../hooks/use-feature-launch-url';
import useSubscribeFeature from '../../hooks/use-subscribe-feature';
import useUnsubscribeFeature from '../../hooks/use-unsubscribe-feature';

const FEATURE_ID = 'claims-home';
const UNVERIFIED = /Access allowed without a verified subscription/;

const installed = (overrides: Partial<InstalledFeature> = {}): InstalledFeature => ({
  featureId: FEATURE_ID,
  displayName: 'Claims',
  installedVersion: '1.0.0',
  latestVersion: '1.0.0',
  updateAvailable: false,
  stackName: 'idp-feature-claims-home',
  stackRegion: 'us-east-1',
  stackId: null,
  uiBundlePath: 'features/claims-home/v1.0.0/',
  featureApiEndpoint: null,
  iconUrl: null,
  installedAt: '2026-01-01T00:00:00Z',
  installedBy: null,
  ...overrides,
});

// A paid extension served on an advisory grant: the page's unverified-access warning.
const advisory: FeatureEntitlement = {
  featureId: FEATURE_ID,
  state: 'ACTIVE',
  expiresAt: null,
  customerIdentifier: null,
  productCode: 'prod',
  source: 'advisory',
};

const marketplaceCatalogEntry = {
  featureId: FEATURE_ID,
  displayName: 'Claims',
  latestVersion: '1.0.0',
  iconUrl: null,
  description: null,
  docsUrl: null,
  showInNav: true,
  source: 'marketplace',
  productCode: 'prod',
  marketplaceListingUrl: null,
  availableInRegion: true,
  availableRegions: [],
} as CatalogFeature;

const setInstalled = (row: InstalledFeature) =>
  vi.mocked(useInstalledFeatures).mockReturnValue({
    features: [row],
    loading: false,
    error: null,
    refresh: vi.fn(),
    byId: () => row,
  });

const renderPage = ({ groups, landing }: { groups: string[]; landing: boolean }) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[`/features/${FEATURE_ID}`]}>
        <Routes>
          <Route path="/features/:featureId/*" element={<FeaturePage groups={groups} mainStackName="idp-main" landing={landing} />} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );

beforeEach(() => {
  vi.clearAllMocks();
  setInstalled(installed());
  vi.mocked(useCatalogFeatures).mockReturnValue({
    features: [marketplaceCatalogEntry],
    loading: false,
    error: null,
    refresh: vi.fn(),
    byId: () => marketplaceCatalogEntry,
  });
  vi.mocked(useFeatureEntitlement).mockReturnValue({ entitlement: advisory, loading: false, error: null, refresh: vi.fn() });
  vi.mocked(useFeatureLaunchUrl).mockReturnValue({ fetch: vi.fn(), loading: false, error: null });
  vi.mocked(useSubscribeFeature).mockReturnValue({ subscribe: vi.fn(), loading: false, error: null });
  vi.mocked(useUnsubscribeFeature).mockReturnValue({ unsubscribe: vi.fn(), loading: false, error: null });
});

describe('the landing feature', () => {
  it('shows no version notice while the feature is up to date', () => {
    renderPage({ groups: ['Viewer'], landing: true });
    expect(screen.getByTestId('feature-loader')).toBeInTheDocument();
    expect(screen.queryByText(/up to date/)).not.toBeInTheDocument();
    expect(screen.queryByTestId('landing-update-notice')).not.toBeInTheDocument();
  });

  it('shows a one-line update notice when an update exists, with the action for an Admin only', () => {
    setInstalled(installed({ latestVersion: '1.1.0', updateAvailable: true }));
    const viewer = renderPage({ groups: ['Viewer'], landing: true });
    expect(screen.getByTestId('landing-update-notice')).toHaveTextContent('Update available: v1.1.0');
    expect(screen.queryByRole('button', { name: 'Update' })).not.toBeInTheDocument();
    // Not the full banner other features get.
    expect(screen.queryByText(/You are running/)).not.toBeInTheDocument();
    viewer.unmount();

    renderPage({ groups: ['Admin'], landing: true });
    expect(screen.getByRole('button', { name: 'Update' })).toBeInTheDocument();
  });

  it('hides the subscription notice from a user who is not an Admin', () => {
    renderPage({ groups: ['Viewer'], landing: true });
    expect(screen.getByTestId('feature-loader')).toBeInTheDocument();
    expect(screen.queryByText(UNVERIFIED)).not.toBeInTheDocument();
  });

  it('shows the subscription notice to an Admin', () => {
    renderPage({ groups: ['Admin'], landing: true });
    expect(screen.getByText(UNVERIFIED)).toBeInTheDocument();
  });
});

describe('a feature that is not the landing feature keeps its chrome', () => {
  it('shows the up-to-date banner and the subscription notice to every user', () => {
    renderPage({ groups: ['Viewer'], landing: false });
    expect(screen.getByText('v1.0.0 — up to date')).toBeInTheDocument();
    expect(screen.getByText(UNVERIFIED)).toBeInTheDocument();
    expect(screen.queryByTestId('landing-update-notice')).not.toBeInTheDocument();
  });

  it('shows the full update banner', () => {
    setInstalled(installed({ latestVersion: '1.1.0', updateAvailable: true }));
    renderPage({ groups: ['Viewer'], landing: false });
    expect(screen.getByText('Update available: v1.1.0')).toBeInTheDocument();
    expect(screen.getByText(/You are running/)).toBeInTheDocument();
    expect(screen.queryByTestId('landing-update-notice')).not.toBeInTheDocument();
  });
});
