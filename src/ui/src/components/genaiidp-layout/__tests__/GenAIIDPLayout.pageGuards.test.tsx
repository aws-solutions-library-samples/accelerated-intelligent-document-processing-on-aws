// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The pages under /documents, rendered through GenAIIDPLayout's real routes and the real
 * RequireRole (the pages, and the layout's navigation, breadcrumbs, tools and data, are
 * stand-ins). What has to hold: a guarded page opens for each group
 * PAGE_ACCESS names and shows every other group the access notice instead, so its reads
 * are never made; a user holding several groups opens it when any one of them does; and
 * the pages every group may open stay open to all of them.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const roleRef = vi.hoisted(() => ({ current: { groups: [] as string[], loading: false } }));
vi.mock('../../../hooks/use-user-role', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../hooks/use-user-role')>()),
  default: () => roleRef.current,
}));

const { probe } = vi.hoisted(() => ({
  probe: (name: string) => ({ default: () => React.createElement('div', { 'data-testid': name }) }),
}));
vi.mock('../../document-list', () => probe('document-list'));
vi.mock('../../document-details', () => probe('document-details'));
vi.mock('../../document-kb-query-layout', () => probe('kb-query'));
vi.mock('../../document-agents-layout/DocumentsAgentsLayout', () => probe('document-agents'));
vi.mock('../../upload-document', () => probe('upload'));
vi.mock('../../discovery/DiscoveryPage', () => probe('discovery'));
vi.mock('../../discovery/DiscoveryJobDetails', () => probe('discovery-job'));
vi.mock('../../user-management/UserManagementLayout', () => probe('users'));
vi.mock('../../config-prefix-mappings/ConfigPrefixMappingsLayout', () => probe('prefix-mappings'));
vi.mock('../../mcp-configuration/McpConfigurationLayout', () => probe('mcp'));
vi.mock('../../pricing-layout', () => probe('pricing'));
vi.mock('../../model-config-limits-layout', () => probe('model-limits'));
vi.mock('../../capacity-planning/CapacityPlanningLayout', () => probe('capacity-planning'));
vi.mock('../../custom-models/CustomModelsLayout', () => probe('custom-models'));
vi.mock('../../custom-models', () => ({ FinetuningJobDetail: () => <div data-testid="custom-model-job" /> }));
vi.mock('../navigation', () => ({ default: () => null }));
vi.mock('../breadcrumbs', () => ({ default: () => null }));
vi.mock('../tools-panel', () => ({ default: () => null }));
vi.mock('../../../hooks/use-notifications', () => ({ default: () => [] }));
vi.mock('../../../hooks/use-graphql-api', () => ({ default: () => ({}) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ navigationOpen: false, setNavigationOpen: () => undefined }) }));
vi.mock('../../../routes/ConfigurationRoutes', () => ({
  ConfigurationProfilesRoute: () => <div data-testid="configuration" />,
  ConfigurationProfileRoute: () => <div data-testid="configuration-profile" />,
}));

import GenAIIDPLayout from '../GenAIIDPLayout';
import { APP_GROUPS } from '../../../hooks/use-user-role';
import { PAGE_ACCESS, type GuardedPage } from '../../../routes/page-roles';

const NOTICE = "You don't have access to this page";

/** Each guarded page: its path under /documents, and the stand-in it renders. */
const GUARDED: Array<[GuardedPage, string, string]> = [
  ['upload', 'upload', 'upload'],
  ['discovery', 'discovery', 'discovery'],
  ['discoveryJob', 'discovery/job/j-1', 'discovery-job'],
  ['customModels', 'custom-models', 'custom-models'],
  ['customModelJob', 'custom-models/j-1', 'custom-model-job'],
  ['documentAgents', 'agents', 'document-agents'],
  ['configuration', 'config', 'configuration'],
  ['pricing', 'pricing', 'pricing'],
  ['modelLimits', 'model-limits', 'model-limits'],
  ['capacityPlanning', 'capacity-planning', 'capacity-planning'],
  ['userManagement', 'users', 'users'],
  ['prefixMappings', 'prefix-mappings', 'prefix-mappings'],
  ['mcp', 'mcp', 'mcp'],
];

/** A guarded page reached at a second path, beside the GUARDED one. */
const ALSO_GUARDED: Array<[GuardedPage, string, string]> = [['configuration', 'config/my-profile', 'configuration-profile']];

/** The pages every group opens. */
const OPEN: Array<[string, string]> = [
  ['', 'document-list'],
  ['in%2Fa.pdf', 'document-details'],
  ['query', 'kb-query'],
];

const renderAt = (path: string) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[`/documents/${path}`]}>
        <Routes>
          <Route path="/documents/*" element={<GenAIIDPLayout />} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );

beforeEach(() => {
  document.body.innerHTML = '';
});

describe('a guarded page under /documents', () => {
  it('lists every guarded page in this test', () => {
    // Agent Chat is routed outside /documents (AuthRoutes.pageGuards.test.tsx).
    const routedElsewhere = ['agentChat'];
    expect(GUARDED.map(([page]) => page).sort()).toEqual(
      Object.keys(PAGE_ACCESS)
        .filter((p) => !routedElsewhere.includes(p))
        .sort(),
    );
  });

  const cells = [...GUARDED, ...ALSO_GUARDED].flatMap(([page, path, testId]) =>
    APP_GROUPS.map((group) => [page, path, testId, group] as const),
  );
  it.each(cells)('%s (/documents/%s, %s) for a user in %s alone', (page, path, testId, group) => {
    roleRef.current = { groups: [group], loading: false };
    renderAt(path);
    if ((PAGE_ACCESS[page].roles as readonly string[]).includes(group)) {
      expect(screen.getByTestId(testId)).toBeTruthy();
      expect(screen.queryByText(NOTICE)).toBeNull();
    } else {
      expect(screen.queryByTestId(testId)).toBeNull();
      expect(screen.getByText(NOTICE)).toBeTruthy();
    }
  });

  it.each(GUARDED)('%s opens for a user holding one of its roles among others', (page, path, testId) => {
    roleRef.current = { groups: ['Reviewer', 'Annotator', PAGE_ACCESS[page].roles[0]], loading: false };
    renderAt(path);
    expect(screen.getByTestId(testId)).toBeTruthy();
  });
});

describe('the pages every group opens', () => {
  const cells = OPEN.flatMap(([path, testId]) => APP_GROUPS.map((group) => [path, testId, group] as const));
  it.each(cells)('/documents/%s (%s) for a user in %s alone', (path, testId, group) => {
    roleRef.current = { groups: [group], loading: false };
    renderAt(path);
    expect(screen.getByTestId(testId)).toBeTruthy();
  });
});
