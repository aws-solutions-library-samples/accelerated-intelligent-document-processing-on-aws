// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Side-navigation sections that extensions declare (`FeatureRegistration.nav`), and
 * the reduced navigation of a landing-group user (`LandingFeatureGroups`).
 *
 * Features register through the real bundle registry, the way a UMD bundle does:
 * `window.IdpFeatures.register`, then the script's load event. The registry outlives
 * a test, so every test uses its own feature ids.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import type { SideNavigationProps } from '@cloudscape-design/components';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { FeatureRegistration, InstalledFeature } from '../../../types/feature-platform';

const state = vi.hoisted(() => ({
  role: {} as Record<string, unknown>,
  settings: {} as Record<string, unknown>,
  installed: [] as unknown[],
  nav: null as SideNavigationProps | null,
}));

vi.mock('../../../hooks/use-user-role', () => ({ default: () => state.role }));
vi.mock('../../../hooks/use-installed-features', () => ({ default: () => ({ features: state.installed }) }));
vi.mock('../../../hooks/use-catalog-features', () => ({ default: () => ({ features: [] }) }));
vi.mock('../../../hooks/use-latest-version', () => ({
  default: () => ({ latestVersion: null, templateUrl: null, isUpdateAvailable: false }),
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: state.settings }) }));
vi.mock('../../../hooks/use-inbox', () => ({ default: () => ({ unreadCount: null }) }));
vi.mock('@cloudscape-design/components', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@cloudscape-design/components')>()),
  SideNavigation: (props: SideNavigationProps) => {
    state.nav = props;
    return null;
  },
}));

import Navigation from '../navigation';
import { loadFeatureBundle } from '../../feature-page/feature-bundle';

const ROLE = {
  loading: false,
  isAdmin: false,
  isAuthor: false,
  isReviewerOnly: false,
  isAnnotator: false,
  isAnnotatorOnly: false,
  isViewerOnly: false,
  isQueueWorker: false,
  canReview: false,
  allowedTestSets: null,
};
const VIEWER = { ...ROLE, groups: ['Viewer'], isViewerOnly: true };
const ADMIN = { ...ROLE, groups: ['Admin'], isAdmin: true };

const row = (featureId: string, displayName: string): InstalledFeature => ({
  featureId,
  displayName,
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

const registration = (nav?: FeatureRegistration['nav']): FeatureRegistration => ({
  Component: () => null,
  version: '1.0.0',
  displayName: 'from the bundle',
  ...(nav ? { nav } : {}),
});

const CASES_NAV = [
  { label: 'Overview', subPath: '' },
  { label: 'Cases', subPath: 'cases', icon: 'folder' },
  { label: 'Reports', subPath: '/reports/' },
];

/** Plays the bundle: its top-level `register` call, then its script's load event. */
const playBundle = async (featureId: string, reg: FeatureRegistration) => {
  await act(async () => {
    window.IdpFeatures!.register(featureId, reg);
    document.head.querySelector(`script[data-idp-feature-id="${featureId}"]`)?.dispatchEvent(new Event('load'));
    await Promise.resolve();
  });
};

/** Registers a feature as its page would have loaded it earlier in the session. */
const registerFeature = async (featureId: string, reg: FeatureRegistration) => {
  const loaded = loadFeatureBundle(featureId, `features/${featureId}/v1.0.0/`);
  await playBundle(featureId, reg);
  await loaded;
};

const renderAt = (path: string) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[path]}>
        <Navigation />
      </MemoryRouter>
    </IntlProvider>,
  );

const items = (): readonly SideNavigationProps.Item[] => state.nav!.items ?? [];
const sectionTexts = (list: readonly SideNavigationProps.Item[] = items()): string[] =>
  list.filter((i): i is SideNavigationProps.Section => i.type === 'section').map((s) => s.text);
const linkHrefs = (section: SideNavigationProps.Item): string[] =>
  (section as SideNavigationProps.Section).items.map((i) => (i as SideNavigationProps.Link).href);

beforeEach(() => {
  state.nav = null;
  state.role = VIEWER;
  state.settings = {};
  state.installed = [];
});

afterEach(() => {
  document.head.querySelectorAll('script[data-idp-feature-id]').forEach((s) => s.remove());
});

describe('a feature that declares nav', () => {
  it('gets a section titled with its display name, first and expanded, linking to its sub-paths', async () => {
    state.installed = [row('nav-a', 'Claims Desk')];
    await registerFeature('nav-a', registration(CASES_NAV));
    renderAt('/documents');
    const [first] = items();
    expect(first).toMatchObject({ type: 'section', text: 'Claims Desk', defaultExpanded: true });
    expect(linkHrefs(first)).toEqual(['#/features/nav-a', '#/features/nav-a/cases', '#/features/nav-a/reports']);
    expect((first as SideNavigationProps.Section).items.map((i) => (i as SideNavigationProps.Link).text)).toEqual([
      'Overview',
      'Cases',
      'Reports',
    ]);
    // The icon is an adornment of its link only.
    expect((first as SideNavigationProps.Section).items[1]).toHaveProperty('info');
    expect((first as SideNavigationProps.Section).items[0]).not.toHaveProperty('info');
    // The rest of the navigation follows, unchanged.
    expect(sectionTexts().slice(1, 3)).toEqual(['Home', 'Documents']);
  });

  it('highlights the entry for the current sub-path, the longest match winning', async () => {
    state.installed = [row('nav-b', 'Claims Desk')];
    await registerFeature('nav-b', registration(CASES_NAV));
    const page = renderAt('/features/nav-b/cases/42');
    expect(state.nav!.activeHref).toBe('#/features/nav-b/cases');
    page.unmount();
    renderAt('/features/nav-b/settings');
    expect(state.nav!.activeHref).toBe('#/features/nav-b');
  });

  it('appears when the bundle of the landing feature registers, which the navigation loads itself', async () => {
    state.settings = { DefaultFeatureId: 'nav-c' };
    state.installed = [row('nav-c', 'Claims Desk')];
    renderAt('/documents');
    expect(sectionTexts()).not.toContain('Claims Desk');
    // The navigation asked for the bundle without the feature's page being opened.
    expect(document.head.querySelector('script[data-idp-feature-id="nav-c"]')).not.toBeNull();
    await playBundle('nav-c', registration(CASES_NAV));
    expect(sectionTexts()[0]).toBe('Claims Desk');
  });
});

describe('a feature without nav', () => {
  it('adds no section, and the navigation is what it is with no extension registered', async () => {
    renderAt('/features/plain-d');
    const before = sectionTexts();
    const activeBefore = state.nav!.activeHref;
    state.installed = [row('plain-d', 'Plain Feature')];
    await registerFeature('plain-d', registration());
    renderAt('/features/plain-d');
    expect(sectionTexts()).toEqual(before);
    expect(sectionTexts()).not.toContain('Plain Feature');
    expect(state.nav!.activeHref).toBe(activeBefore);
    expect(state.nav!.activeHref).toBe('#/features/plain-d');
  });
});

describe('landing groups', () => {
  const LANDING = { DefaultFeatureId: 'land-e', LandingFeatureGroups: 'Viewer, ClaimsAgents' };

  it('gives a user all of whose groups are landing groups the landing section, then a collapsed Document processing group', async () => {
    state.settings = LANDING;
    state.role = { ...VIEWER, groups: ['Viewer', 'ClaimsAgents'] };
    state.installed = [row('land-e', 'Claims Desk')];
    await registerFeature('land-e', registration(CASES_NAV));
    renderAt('/features/land-e');
    expect(sectionTexts()).toEqual(['Claims Desk', 'Document processing']);
    const group = items()[1] as SideNavigationProps.Section;
    expect(group.defaultExpanded).toBe(false);
    // The host's usual sections, inside the group.
    expect(sectionTexts(group.items)).toEqual(expect.arrayContaining(['Home', 'Documents', 'Extensions']));
    expect(state.nav!.activeHref).toBe('#/features/land-e');
  });

  it('expands the group when the page shown is one of its entries', async () => {
    state.settings = { ...LANDING, DefaultFeatureId: 'land-f' };
    state.installed = [row('land-f', 'Claims Desk')];
    await registerFeature('land-f', registration(CASES_NAV));
    renderAt('/documents');
    expect(sectionTexts()).toEqual(['Claims Desk', 'Document processing']);
    expect((items()[1] as SideNavigationProps.Section).defaultExpanded).toBe(true);
  });

  it('gives an Admin in a landing group the full navigation', async () => {
    state.settings = { DefaultFeatureId: 'land-g', LandingFeatureGroups: 'Admin,Viewer' };
    state.role = ADMIN;
    state.installed = [row('land-g', 'Claims Desk')];
    await registerFeature('land-g', registration(CASES_NAV));
    renderAt('/features/land-g');
    expect(sectionTexts()).not.toContain('Document processing');
    expect(sectionTexts().slice(0, 3)).toEqual(['Claims Desk', 'Home', 'Documents']);
  });

  it('gives a user with a group outside the list the full navigation', async () => {
    state.settings = LANDING;
    state.role = { ...VIEWER, groups: ['Viewer', 'Auditors'] };
    renderAt('/documents');
    expect(sectionTexts()).not.toContain('Document processing');
    expect(sectionTexts()[0]).toBe('Home');
  });
});
