// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The configuration page's tab is in its URL (`?tab=`, config-tabs.ts), under the app's
 * real HashRouter. A profile opens on the Workflow tab. A tab change, including the ones
 * the Workflow tab asks for, is a new history entry, and browser Back and Forward move
 * between tabs with the unsaved edits kept and no question asked. A deep link opens its
 * tab. Opening the page, or putting right a tab the page does not have, adds no entry.
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import { HashRouter, Route, Routes, useLocation } from 'react-router';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

type BuilderProps = Record<string, unknown> & {
  activeTabId: string;
  activeSectionId: string | null;
  onTabChange: (tabId: string, options?: { section?: string | null }) => void;
  onRoutingChange: (routing: unknown) => void;
  formValues: Record<string, unknown>;
};

const state = vi.hoisted(() => ({ graphql: vi.fn(), builder: [] as Record<string, unknown>[] }));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'invoices', isActive: true }],
    loaded: true,
    loading: false,
    error: null,
    fetchVersions: vi.fn(),
    fetchVersion: vi.fn(),
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
    getVersionOptions: () => [],
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, canWrite: true, allowedConfigVersions: null, loading: false }),
}));
vi.mock('../../../hooks/use-configuration-library', () => ({ default: () => ({ listConfigurations: vi.fn(), getFile: vi.fn() }) }));
vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: {} }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: vi.fn() }),
}));
vi.mock('../ConfigBuilder', () => ({
  default: (props: Record<string, unknown>) => {
    state.builder.push(props);
    return null;
  },
}));
vi.mock('../PromptPreview', () => ({ default: () => <div data-testid="prompt-preview" /> }));
vi.mock('../ConfigurationVersionsTable', () => ({ default: () => null }));
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import ConfigurationLayout from '../ConfigurationLayout';

const PROFILE = '/documents/config/invoices';
const ROUTING = {
  tables: [{ id: 'review-routing', rules: [], default_outcome: { actions: [], reason: '' } }],
  max_consecutive_placements: 3,
};
const EDITED = { ...ROUTING, max_consecutive_placements: 5 };

const Where = (): React.JSX.Element => {
  const location = useLocation();
  return <div data-testid="where">{location.pathname + location.search}</div>;
};

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderPage = async (url = PROFILE): Promise<void> => {
  window.history.replaceState(null, '', `#${url}`);
  renderWithIntl(
    <HashRouter>
      <Where />
      <Routes>
        <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
      </Routes>
    </HashRouter>,
  );
  await settle();
  await settle();
};

const builder = (): BuilderProps => state.builder.at(-1) as BuilderProps;
const where = (): string | null => screen.getByTestId('where').textContent;

/** Browser Back or Forward, waited for: jsdom moves through history asynchronously. */
const traverse = async (delta: number, settled: () => void): Promise<void> => {
  await act(async () => {
    window.history.go(delta);
  });
  await waitFor(settled);
  await settle();
};

beforeEach(() => {
  state.builder = [];
  state.graphql.mockReset().mockResolvedValue({
    data: {
      getConfigVersion: {
        success: true,
        Schema: JSON.stringify({ type: 'object', properties: {} }),
        Default: JSON.stringify({ routing: ROUTING, hitl: { enabled: true } }),
        Custom: JSON.stringify({}),
      },
    },
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, '', '#/');
});

describe('the configuration page tab in the URL', () => {
  it('opens a profile on the Workflow tab, and adds no history entry for it', async () => {
    const before = window.history.length;
    await renderPage();

    expect(builder().activeTabId).toBe('workflow');
    expect(builder().showWorkflowTab).toBe(true);
    expect(where()).toBe(PROFILE);
    expect(window.history.length).toBe(before);
  });

  it.each([
    ['configuration', 'configuration'],
    ['extraction-schema', 'extraction-schema'],
    ['rule-schema', 'rule-schema'],
    ['routing', 'routing'],
    ['workflow', 'workflow'],
  ])('opens a deep link with tab=%s on that tab', async (tab, shown) => {
    await renderPage(`${PROFILE}?tab=${tab}&highlight=Invoice`);

    expect(builder().activeTabId).toBe(shown);
    expect(builder().highlightClassName).toBe('Invoice');
  });

  it('shows the Workflow tab for a tab it does not have, putting the URL right without a new entry', async () => {
    const before = window.history.length;
    await renderPage(`${PROFILE}?tab=nonsense&highlight=Invoice`);

    expect(builder().activeTabId).toBe('workflow');
    expect(where()).toBe(`${PROFILE}?highlight=Invoice`);
    expect(window.history.length).toBe(before);
  });

  it('opens the Preview prompts dialog over Processing Settings for the former tab, without a new entry', async () => {
    const before = window.history.length;
    await renderPage(`${PROFILE}?tab=prompt-preview`);

    expect(screen.getByTestId('prompt-preview')).toBeTruthy();
    expect(builder().activeTabId).toBe('configuration');
    expect(where()).toBe(`${PROFILE}?tab=configuration`);
    expect(window.history.length).toBe(before);
  });

  it('pushes a history entry for a tab change, with the section the Workflow tab opens', async () => {
    await renderPage();
    const before = window.history.length;

    act(() => builder().onTabChange('configuration', { section: 'classification' }));

    expect(where()).toBe(`${PROFILE}?tab=configuration&section=classification`);
    expect(window.history.length).toBe(before + 1);
    expect(builder().activeTabId).toBe('configuration');
    expect(builder().activeSectionId).toBe('classification');

    act(() => builder().onTabChange('routing'));

    expect(where()).toBe(`${PROFILE}?tab=routing`);
    expect(window.history.length).toBe(before + 2);
    expect(builder().activeSectionId).toBeNull();
  });

  it('adds no entry for the tab already shown', async () => {
    await renderPage(`${PROFILE}?tab=routing`);
    const before = window.history.length;

    act(() => builder().onTabChange('routing'));
    act(() => builder().onTabChange('no-such-tab'));

    expect(window.history.length).toBe(before);
  });

  it('goes Back and Forward between tabs, keeping unsaved edits and asking nothing', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await renderPage();
    act(() => builder().onRoutingChange(EDITED));
    expect(screen.getByText(/unsaved changes/)).toBeTruthy();

    act(() => builder().onTabChange('configuration', { section: 'classification' }));
    act(() => builder().onTabChange('routing'));

    await traverse(-1, () => expect(where()).toBe(`${PROFILE}?tab=configuration&section=classification`));
    expect(builder().activeTabId).toBe('configuration');
    expect(builder().activeSectionId).toBe('classification');
    expect(builder().formValues.routing).toEqual(EDITED);

    await traverse(-1, () => expect(where()).toBe(PROFILE));
    expect(builder().activeTabId).toBe('workflow');
    expect(builder().formValues.routing).toEqual(EDITED);

    await traverse(2, () => expect(where()).toBe(`${PROFILE}?tab=routing`));
    expect(builder().activeTabId).toBe('routing');
    expect(builder().formValues.routing).toEqual(EDITED);
    expect(screen.getByText(/unsaved changes/)).toBeTruthy();
    expect(confirm).not.toHaveBeenCalled();
  });
});
