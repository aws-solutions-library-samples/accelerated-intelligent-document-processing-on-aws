// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The stack's landing feature (`DefaultFeatureId`) renders without the
 * "Document Processing > Extensions" breadcrumb; every other feature keeps it.
 * Rendered through the real FeaturesRoutes, GenAIIDPLayout and Breadcrumbs, with
 * only the data hooks and the unrelated chrome mocked.
 */

import React from 'react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import FeaturesRoutes from '../FeaturesRoutes';
import type { InstalledFeature } from '../../types/feature-platform';

const state = vi.hoisted(() => ({ settings: {} as Record<string, unknown> }));

vi.mock('../../hooks/use-installed-features');
vi.mock('../../hooks/use-catalog-features');
vi.mock('../../hooks/use-feature-entitlement');
vi.mock('../../hooks/use-feature-launch-url');
vi.mock('../../hooks/use-subscribe-feature');
vi.mock('../../hooks/use-unsubscribe-feature');
vi.mock('aws-amplify/auth', () => ({ fetchAuthSession: vi.fn() }));
vi.mock('../../hooks/use-user-role', () => ({ default: () => ({ groups: ['Viewer'] }) }));
vi.mock('../../contexts/settings', () => ({ default: () => ({ settings: state.settings }) }));
vi.mock('../../components/genai-idp-top-navigation', () => ({ default: () => null }));
vi.mock('../../components/genaiidp-layout/navigation', () => ({ default: () => null }));
vi.mock('../../contexts/app', () => ({ default: () => ({ navigationOpen: false, setNavigationOpen: vi.fn() }) }));
vi.mock('../../hooks/use-notifications', () => ({
  WELCOME_NOTIFICATION_ID: 'welcome-1',
  default: () => [
    { id: 'welcome-1', type: 'info', content: 'Welcome to GenAI IDP (GenAIIDP)', dismissible: true },
    { id: 7, type: 'error', content: 'Something failed', dismissible: true },
  ],
}));
vi.mock('../../hooks/use-graphql-api', () => ({ default: () => ({}) }));
// The page under the chrome is not what this file is about.
vi.mock('../../components/feature-page', () => ({ FeaturePage: () => <div data-testid="feature-page" /> }));
vi.mock('../../components/feature-page/FeaturesToolsPanel', () => ({ default: () => null }));

import useInstalledFeatures from '../../hooks/use-installed-features';

const row = (featureId: string): InstalledFeature => ({
  featureId,
  displayName: featureId,
  installedVersion: '1.0.0',
  latestVersion: '1.0.0',
  updateAvailable: false,
  stackName: `idp-feature-${featureId}`,
  stackRegion: 'us-east-1',
  stackId: null,
  uiBundlePath: `features/${featureId}/v1.0.0/`,
  featureApiEndpoint: null,
  iconUrl: null,
  installedAt: '2026-01-01T00:00:00Z',
  installedBy: null,
});

const renderAt = (path: string) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/features/*" element={<FeaturesRoutes />} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );

const breadcrumb = () => screen.queryByRole('navigation', { name: 'Breadcrumbs' });

beforeEach(() => {
  state.settings = { StackName: 'idp-main', DefaultFeatureId: 'claims-home' };
  vi.mocked(useInstalledFeatures).mockReturnValue({
    features: [],
    loading: false,
    error: null,
    refresh: vi.fn(),
    byId: (id: string) => row(id),
  });
});

describe('the breadcrumb on a feature page', () => {
  it('is not rendered on the landing feature, at its root or below it', () => {
    renderAt('/features/claims-home');
    expect(screen.getByTestId('feature-page')).toBeInTheDocument();
    expect(breadcrumb()).not.toBeInTheDocument();
    expect(screen.queryByText('Extensions')).not.toBeInTheDocument();
  });

  it('is not rendered below the landing feature either', () => {
    renderAt('/features/claims-home/cases/42');
    expect(screen.getByTestId('feature-page')).toBeInTheDocument();
    expect(breadcrumb()).not.toBeInTheDocument();
  });

  it('is rendered, as before, on a feature that is not the landing feature', () => {
    renderAt('/features/other-feature');
    expect(breadcrumb()).toHaveTextContent('Document Processing');
    expect(breadcrumb()).toHaveTextContent('Extensions');
  });

  it('is rendered on every feature when no landing feature is configured', () => {
    state.settings = { StackName: 'idp-main', DefaultFeatureId: '' };
    renderAt('/features/claims-home');
    expect(breadcrumb()).toBeInTheDocument();
  });
});

describe('the welcome banner on a feature page', () => {
  it('is not shown on the landing feature, while an error message still is', () => {
    renderAt('/features/claims-home');
    expect(screen.queryByText('Welcome to GenAI IDP (GenAIIDP)')).not.toBeInTheDocument();
    expect(screen.getByText('Something failed')).toBeInTheDocument();
  });

  it('is shown, as before, on a feature that is not the landing feature', () => {
    renderAt('/features/other-feature');
    expect(screen.getByText('Welcome to GenAI IDP (GenAIIDP)')).toBeInTheDocument();
    expect(screen.getByText('Something failed')).toBeInTheDocument();
  });
});
