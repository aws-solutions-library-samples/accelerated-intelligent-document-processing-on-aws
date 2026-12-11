// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The parts of FeatureContext that reach outside the feature's own component:
 * the host's tools (help) panel (`setToolsContent`, `openTools`) and its URL
 * (`subPath`, `navigate`).
 *
 * Rendered through the real FeaturesRoutes, GenAIIDPLayout, FeaturePage and
 * FeatureLoader — only the data hooks and the unrelated chrome are mocked — and
 * the feature is registered the way a real UMD bundle registers, through
 * `window.IdpFeatures.register` and its script's load event, so the wiring under
 * test is the wiring a feature gets.
 */

import React, { useEffect } from 'react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import FeaturesRoutes from '../FeaturesRoutes';
import type { FeatureContext, FeatureEntitlement, FeatureRegistration, InstalledFeature } from '../../types/feature-platform';

vi.mock('../../hooks/use-installed-features');
vi.mock('../../hooks/use-catalog-features');
vi.mock('../../hooks/use-feature-entitlement');
vi.mock('../../hooks/use-feature-launch-url');
vi.mock('../../hooks/use-subscribe-feature');
vi.mock('../../hooks/use-unsubscribe-feature');
vi.mock('aws-amplify/auth', () => ({ fetchAuthSession: vi.fn() }));
vi.mock('../../hooks/use-user-role', () => ({ default: () => ({ groups: ['Viewer'] }) }));
vi.mock('../../contexts/settings', () => ({ default: () => ({ settings: { StackName: 'idp-main' } }) }));
vi.mock('../../components/genai-idp-top-navigation', () => ({ default: () => null }));
vi.mock('../../components/genaiidp-layout/navigation', () => ({ default: () => null }));
vi.mock('../../components/genaiidp-layout/breadcrumbs', () => ({ default: () => null }));
vi.mock('../../contexts/app', () => ({ default: () => ({ navigationOpen: false, setNavigationOpen: vi.fn() }) }));
vi.mock('../../hooks/use-notifications', () => ({ default: () => [] }));
vi.mock('../../hooks/use-graphql-api', () => ({ default: () => ({}) }));

import useInstalledFeatures from '../../hooks/use-installed-features';
import useCatalogFeatures from '../../hooks/use-catalog-features';
import useFeatureEntitlement from '../../hooks/use-feature-entitlement';
import useFeatureLaunchUrl from '../../hooks/use-feature-launch-url';
import useSubscribeFeature from '../../hooks/use-subscribe-feature';
import useUnsubscribeFeature from '../../hooks/use-unsubscribe-feature';

const installedRow = (featureId: string): InstalledFeature => ({
  featureId,
  displayName: `Feature ${featureId}`,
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

const activeEntitlement = (featureId: string): FeatureEntitlement => ({
  featureId,
  state: 'ACTIVE',
  expiresAt: null,
  customerIdentifier: null,
  productCode: null,
  source: 'oss',
});

beforeEach(() => {
  vi.mocked(useInstalledFeatures).mockReturnValue({
    features: [],
    loading: false,
    error: null,
    refresh: vi.fn(),
    byId: (id: string) => installedRow(id),
  });
  vi.mocked(useCatalogFeatures).mockReturnValue({
    features: [],
    loading: false,
    error: null,
    refresh: vi.fn(),
    byId: () => undefined,
  });
  vi.mocked(useFeatureEntitlement).mockImplementation((id: string | null | undefined) => ({
    entitlement: activeEntitlement(id ?? ''),
    loading: false,
    error: null,
    refresh: vi.fn(),
  }));
  vi.mocked(useFeatureLaunchUrl).mockReturnValue({ fetch: vi.fn(), loading: false, error: null });
  vi.mocked(useSubscribeFeature).mockReturnValue({ subscribe: vi.fn(), loading: false, error: null });
  vi.mocked(useUnsubscribeFeature).mockReturnValue({ unsubscribe: vi.fn(), loading: false, error: null });
});

afterEach(() => {
  document.head.querySelectorAll('script[data-idp-feature-id]').forEach((s) => s.remove());
});

/**
 * What the router's location is, so a test can see where `navigate` went, and a
 * host-side link to another feature, the way the side navigation leaves one.
 */
const LocationProbe = (): React.JSX.Element => {
  const location = useLocation();
  const routerNavigate = useNavigate();
  return (
    <>
      <output data-testid="location">{location.pathname + location.search}</output>
      <button type="button" onClick={() => routerNavigate('/features/plain-other')}>
        host link to another feature
      </button>
    </>
  );
};

const renderAt = (path: string, { strict = false } = {}) => {
  const tree = (
    <MemoryRouter initialEntries={[path]}>
      <LocationProbe />
      <Routes>
        <Route path="/features/*" element={<FeaturesRoutes />} />
      </Routes>
    </MemoryRouter>
  );
  const English = ({ children }: { children: React.ReactNode }) => (
    <IntlProvider locale="en" defaultLocale="en">
      {children}
    </IntlProvider>
  );
  return render(strict ? <React.StrictMode>{tree}</React.StrictMode> : tree, { wrapper: English });
};

/**
 * Completes the bundle load FeatureLoader started: the bundle's top-level code
 * calls register(), then the script's load event fires. Registrations are cached
 * per page load, so every test uses its own feature id.
 */
const completeBundleLoad = async (featureId: string, registration: FeatureRegistration): Promise<void> => {
  const script = await waitFor(() => {
    const el = document.head.querySelector<HTMLScriptElement>(`script[data-idp-feature-id="${featureId}"]`);
    expect(el).not.toBeNull();
    return el as HTMLScriptElement;
  });
  await act(async () => {
    window.IdpFeatures?.register(featureId, registration);
    fireEvent.load(script);
  });
};

/** The AppLayout tools toggle's expanded state: Cloudscape keeps the panel mounted while closed. */
const toolsExpanded = (): string | null => {
  const toggle = createWrapper(document.body).findAppLayout()?.findToolsToggle();
  expect(toggle).toBeTruthy();
  return toggle!.getElement().getAttribute('aria-expanded');
};

/** A feature that uses every part of the contract under test. */
const captured: { ctx?: FeatureContext } = {};
const HelpfulFeature = (ctx: FeatureContext): React.JSX.Element => {
  const { setToolsContent, openTools, subPath, navigate } = ctx;
  captured.ctx = ctx;
  useEffect(() => {
    setToolsContent(<div data-testid="feature-help">Help for {subPath || 'home'}</div>);
  }, [setToolsContent, subPath]);
  return (
    <div>
      <p data-testid="sub-path">{subPath}</p>
      <button type="button" onClick={openTools}>
        open help
      </button>
      <button type="button" onClick={() => navigate('claims/case-7')}>
        open case
      </button>
      <button type="button" onClick={() => navigate('')}>
        go home
      </button>
    </div>
  );
};

/** A feature written before this contract: it ignores every new field. */
const PlainFeature = ({ featureId, subPath }: FeatureContext): React.JSX.Element => (
  <p data-testid="plain-feature">
    plain {featureId} at [{subPath}]
  </p>
);

const registration = (Component: React.ComponentType<FeatureContext>): FeatureRegistration => ({
  Component,
  version: '1.0.0',
  displayName: 'Test feature',
});

describe('FeatureContext tools panel', () => {
  it('renders the feature-supplied content in the tools slot instead of the Extensions panel', async () => {
    renderAt('/features/tools-a');
    // Before the feature has loaded, the host's own panel is in the slot.
    expect(screen.getByRole('heading', { name: 'Extensions', hidden: true })).toBeInTheDocument();

    await completeBundleLoad('tools-a', registration(HelpfulFeature));

    expect(await screen.findByTestId('feature-help', {}, { timeout: 2000 })).toHaveTextContent('Help for home');
    expect(screen.queryByRole('heading', { name: 'Extensions', hidden: true })).not.toBeInTheDocument();
  });

  it('opens the tools panel when the feature calls openTools', async () => {
    renderAt('/features/tools-b');
    await completeBundleLoad('tools-b', registration(HelpfulFeature));
    await screen.findByTestId('feature-help');
    expect(toolsExpanded()).toBe('false');

    fireEvent.click(screen.getByRole('button', { name: 'open help' }));

    await waitFor(() => expect(toolsExpanded()).toBe('true'));
    expect(screen.getByTestId('feature-help')).toBeInTheDocument();
  });

  it('keeps the content under StrictMode, which tears every effect down and re-runs it', async () => {
    renderAt('/features/tools-strict', { strict: true });
    await completeBundleLoad('tools-strict', registration(HelpfulFeature));
    expect(await screen.findByTestId('feature-help')).toBeInTheDocument();
  });

  it('gives the panel back to the host when the user moves to another feature, and ignores late calls', async () => {
    renderAt('/features/tools-c');
    await completeBundleLoad('tools-c', registration(HelpfulFeature));
    await screen.findByTestId('feature-help');
    const stale = captured.ctx as FeatureContext;

    fireEvent.click(screen.getByRole('button', { name: 'host link to another feature' }));
    await completeBundleLoad('plain-other', registration(PlainFeature));
    await screen.findByTestId('plain-feature');

    expect(screen.queryByTestId('feature-help')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Extensions', hidden: true })).toBeInTheDocument();

    // A call from the feature that has gone (a late promise, a timer) changes nothing.
    act(() => {
      stale.setToolsContent(<div data-testid="late-help">late</div>);
      stale.openTools();
    });
    expect(screen.queryByTestId('late-help')).not.toBeInTheDocument();
    expect(toolsExpanded()).toBe('false');
  });
});

describe('FeatureContext sub-paths', () => {
  it('routes a deep link to the feature with the sub-path in its context', async () => {
    renderAt('/features/claims-a/claims/case-42');
    await completeBundleLoad('claims-a', registration(HelpfulFeature));

    expect(await screen.findByTestId('sub-path')).toHaveTextContent(/^claims\/case-42$/);
    expect(screen.getByTestId('feature-help')).toHaveTextContent('Help for claims/case-42');
  });

  it('navigate changes the URL and the sub-path without remounting the feature', async () => {
    renderAt('/features/claims-b');
    await completeBundleLoad('claims-b', registration(HelpfulFeature));
    const before = await screen.findByTestId('sub-path');
    expect(before).toHaveTextContent(/^$/);

    fireEvent.click(screen.getByRole('button', { name: 'open case' }));

    expect(screen.getByTestId('location')).toHaveTextContent('/features/claims-b/claims/case-7');
    expect(screen.getByTestId('sub-path')).toHaveTextContent(/^claims\/case-7$/);
    // Same DOM node: the component re-rendered with a new prop rather than remounting.
    expect(screen.getByTestId('sub-path')).toBe(before);
    expect(screen.getByTestId('feature-help')).toHaveTextContent('Help for claims/case-7');

    fireEvent.click(screen.getByRole('button', { name: 'go home' }));
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/features\/claims-b$/);
    expect(screen.getByTestId('sub-path')).toHaveTextContent(/^$/);
  });
});

describe('a feature that uses none of this', () => {
  it('keeps the Extensions panel and still loads at /features/:featureId', async () => {
    renderAt('/features/plain-a');
    await completeBundleLoad('plain-a', registration(PlainFeature));

    expect(await screen.findByTestId('plain-feature')).toHaveTextContent('plain plain-a at []');
    expect(screen.getByRole('heading', { name: 'Extensions', hidden: true })).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/features\/plain-a$/);
  });
});
