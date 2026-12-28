// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Configuration › View/Edit Configuration is two routes: the Configuration Profiles
 * list at /documents/config and one profile's page at /documents/config/:profile.
 * A link from before the split names the profile as `?version=`; it must land on that
 * profile's page with its tab and highlight, because Inbox messages, bookmarks and
 * copied links still carry that shape. Every in-app link is built by one helper.
 */

import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useParams } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../components/configuration-layout/ConfigurationProfilesPage', () => ({
  default: () => <div>profile list</div>,
}));
vi.mock('../../components/configuration-layout/ConfigurationLayout', () => {
  const ConfigurationLayoutMock = () => {
    const { profile } = useParams();
    return <div>{`profile page: ${profile}`}</div>;
  };
  return { default: ConfigurationLayoutMock };
});

import { ConfigurationProfileRoute, ConfigurationProfilesRoute } from '../ConfigurationRoutes';
import { configurationProfileHref, configurationProfilePath, configurationProfilesHref, configurationRoutingHref } from '../constants';

const seen = { path: '' };
const Where = () => {
  const location = useLocation();
  seen.path = `${location.pathname}${location.search}`;
  return null;
};

/**
 * The configuration routes and the catch-all, at the paths GenAIIDPLayout mounts them
 * under /documents/*, without the RequireRole guard the layout wraps them in
 * (GenAIIDPLayout.pageGuards.test.tsx covers the guard).
 */
const at = (entry: string) =>
  render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/documents/*">
          <Route path="config" element={<ConfigurationProfilesRoute />} />
          <Route path="config/:profile" element={<ConfigurationProfileRoute />} />
          <Route path="*" element={<div>document page</div>} />
        </Route>
      </Routes>
      <Where />
    </MemoryRouter>,
  );

describe('configuration routes', () => {
  it('list at /documents/config', () => {
    at('/documents/config');

    expect(screen.getByText('profile list')).toBeInTheDocument();
    expect(seen.path).toBe('/documents/config');
  });

  it('detail at /documents/config/:profile', () => {
    at('/documents/config/lending-package');

    expect(screen.getByText('profile page: lending-package')).toBeInTheDocument();
  });

  it('old version link keeps tab and highlight', () => {
    at('/documents/config?version=lending&tab=extraction-schema&highlight=W2');

    expect(seen.path).toBe('/documents/config/lending?tab=extraction-schema&highlight=W2');
    expect(screen.getByText('profile page: lending')).toBeInTheDocument();
  });

  it('old version link with no other parameter opens the profile page plainly', () => {
    at('/documents/config?version=lending');

    expect(seen.path).toBe('/documents/config/lending');
  });

  it('a document whose key starts with "config" is still a document', () => {
    at(`/documents/${encodeURIComponent('config/scan.pdf')}`);

    expect(screen.getByText('document page')).toBeInTheDocument();
  });

  it('GenAIIDPLayout declares both routes above its catch-all', () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const layout = readFileSync(resolve(here, '../../components/genaiidp-layout/GenAIIDPLayout.tsx'), 'utf8');
    const list = layout.indexOf('path="config"');
    const detail = layout.indexOf('path="config/:profile"');
    const catchAll = layout.indexOf('<Route path="*"');

    expect(list).toBeGreaterThan(-1);
    expect(detail).toBeGreaterThan(-1);
    expect(list).toBeLessThan(catchAll);
    expect(detail).toBeLessThan(catchAll);
  });
});

describe('configuration links', () => {
  it('build the profile path with only the keys given, tab before highlight', () => {
    expect(configurationProfilePath('lending')).toBe('/documents/config/lending');
    expect(configurationProfilePath('lending', { highlight: 'W2', tab: 'rule-schema' })).toBe(
      '/documents/config/lending?tab=rule-schema&highlight=W2',
    );
    expect(configurationProfileHref('a b')).toBe('#/documents/config/a%20b');
  });

  it('open the Routing tab through the same helper', () => {
    expect(configurationRoutingHref('lending')).toBe('#/documents/config/lending?tab=routing');
  });

  it('link to the list, with a tab when the link does not know the profile', () => {
    expect(configurationProfilesHref()).toBe('#/documents/config');
    expect(configurationProfilesHref({ tab: 'extraction-schema', highlight: 'W2' })).toBe(
      '#/documents/config?tab=extraction-schema&highlight=W2',
    );
  });
});
