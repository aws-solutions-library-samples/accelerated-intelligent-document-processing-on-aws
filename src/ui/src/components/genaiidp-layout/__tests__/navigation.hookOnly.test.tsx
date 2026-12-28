// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The side navigation while the active configuration profile is hook-only: the
 * Knowledge Base and Agent Companion Chat links (features with no hook path, which the
 * server refuses) and the Quick Start button are not offered, and the Assistants
 * section they make up goes with them. Otherwise the navigation is as it was.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import type { SideNavigationProps } from '@cloudscape-design/components';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({ nav: null as SideNavigationProps | null, hookOnly: false }));

vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ loading: false, isAdmin: true, isAuthor: false, isViewerOnly: false, isQueueWorker: false }),
}));
vi.mock('../../../hooks/use-active-profile-hook-only', () => ({ default: () => state.hookOnly }));
vi.mock('../../../hooks/use-installed-features', () => ({ default: () => ({ features: [] }) }));
vi.mock('../../../hooks/use-catalog-features', () => ({ default: () => ({ features: [] }) }));
vi.mock('../../../hooks/use-latest-version', () => ({
  default: () => ({ latestVersion: null, templateUrl: null, isUpdateAvailable: false }),
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: {} }) }));
vi.mock('../../../hooks/use-inbox', () => ({ default: () => ({ unreadCount: null }) }));
vi.mock('@cloudscape-design/components', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@cloudscape-design/components')>()),
  SideNavigation: (props: SideNavigationProps) => {
    state.nav = props;
    return null;
  },
}));

import Navigation from '../navigation';
import { AGENT_CHAT_PATH, DOCUMENTS_KB_QUERY_PATH, DOCUMENTS_PATH } from '../../../routes/constants';

const hrefs = (): string[] => {
  render(
    <IntlProvider locale="en">
      <MemoryRouter initialEntries={['/documents']}>
        <Navigation />
      </MemoryRouter>
    </IntlProvider>,
  );
  const walk = (items: ReadonlyArray<SideNavigationProps.Item>): string[] =>
    items.flatMap((item) => [
      ...((item as SideNavigationProps.Link).href ? [(item as SideNavigationProps.Link).href] : []),
      ...walk(((item as SideNavigationProps.Section).items ?? []) as SideNavigationProps.Item[]),
    ]);
  return walk(state.nav!.items ?? []);
};
const sectionTexts = (): string[] =>
  (state.nav!.items ?? []).filter((i) => i.type === 'section').map((i) => (i as SideNavigationProps.Section).text);

beforeEach(() => {
  state.nav = null;
  state.hookOnly = false;
  document.body.innerHTML = '';
  vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'true');
});
afterEach(() => {
  vi.unstubAllEnvs();
});

describe('the navigation while the active profile is hook-only', () => {
  it('does not offer the Knowledge Base, the agent chat or Quick Start', () => {
    state.hookOnly = true;
    const links = hrefs();

    expect(links).not.toContain(`#${DOCUMENTS_KB_QUERY_PATH}`);
    expect(links).not.toContain(`#${AGENT_CHAT_PATH}`);
    expect(links).toContain(`#${DOCUMENTS_PATH}`);
    expect(sectionTexts()).not.toContain('Assistants');
    expect(screen.queryByRole('button', { name: 'Quick Start' })).toBeNull();
  });

  it('offers them otherwise', () => {
    const links = hrefs();

    expect(links).toContain(`#${DOCUMENTS_KB_QUERY_PATH}`);
    expect(links).toContain(`#${AGENT_CHAT_PATH}`);
    expect(sectionTexts()).toContain('Assistants');
    expect(screen.getByRole('button', { name: 'Quick Start' })).toBeInTheDocument();
  });
});
