// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The pages of the features refused while the active configuration profile is
 * hook-only, reached by URL: Agent Analysis (submitAgentQuery), the Knowledge Base
 * query and multi-document discovery each show the reason in place of the control that
 * would call the refused route, and are unchanged otherwise.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { AnalyticsProvider } from '../../../contexts/analytics';
import { SettingsContext, type SettingsContextValue } from '../../../contexts/settings';

const state = vi.hoisted(() => ({ hookOnly: false }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../hooks/use-active-profile-hook-only', () => ({ default: () => state.hookOnly }));
vi.mock('../../document-agents-layout/AgentQueryInput', () => ({ default: () => <div data-testid="agent-query-input" /> }));
vi.mock('../../discovery/DiscoveryPanel', () => ({ default: () => <div data-testid="single-doc-panel" /> }));
vi.mock('../../discovery/MultiDocDiscoveryPanel', () => ({ default: () => <div data-testid="multi-doc-panel" /> }));

import DocumentsAgentsLayout from '../../document-agents-layout/DocumentsAgentsLayout';
import DocumentsQueryLayout from '../../document-kb-query-layout/DocumentsQueryLayout';
import DiscoveryPage from '../../discovery/DiscoveryPage';

const KB_ON: SettingsContextValue = { settings: { ShouldUseDocumentKnowledgeBase: 'true' } };

const agentsPage = () =>
  renderWithIntl(
    <AnalyticsProvider>
      <DocumentsAgentsLayout />
    </AnalyticsProvider>,
  );
const kbPage = () =>
  renderWithIntl(
    <SettingsContext.Provider value={KB_ON}>
      <DocumentsQueryLayout />
    </SettingsContext.Provider>,
  );
const openMultiDocTab = () => {
  const tabs = createWrapper(document.body).findTabs()!;
  tabs.findTabLinkById('multi-doc')!.click();
};

beforeEach(() => {
  state.hookOnly = false;
});

describe('Agent Analysis', () => {
  it('shows the reason in place of the question box while the active profile is hook-only', () => {
    state.hookOnly = true;
    agentsPage();
    expect(screen.getByTestId('hook-only-agent_companion_chat')).toBeInTheDocument();
    expect(screen.queryByTestId('agent-query-input')).toBeNull();
  });

  it('offers the question box otherwise', () => {
    agentsPage();
    expect(screen.getByTestId('agent-query-input')).toBeInTheDocument();
    expect(screen.queryByTestId('hook-only-agent_companion_chat')).toBeNull();
  });
});

describe('the Knowledge Base query', () => {
  it('shows the reason in place of the question box while the active profile is hook-only', () => {
    state.hookOnly = true;
    kbPage();
    expect(screen.getByTestId('hook-only-knowledge_base_query').textContent).toContain('Knowledge base queries are turned off');
    expect(createWrapper(document.body).findInput()).toBeNull();
  });

  it('offers the question box otherwise', () => {
    kbPage();
    expect(createWrapper(document.body).findInput()).not.toBeNull();
    expect(screen.queryByTestId('hook-only-knowledge_base_query')).toBeNull();
  });
});

describe('multi-document discovery', () => {
  it('shows the reason in place of the upload form while the active profile is hook-only, and leaves the other tabs', () => {
    state.hookOnly = true;
    renderWithIntl(<DiscoveryPage />);
    expect(screen.getByTestId('single-doc-panel')).toBeInTheDocument();
    openMultiDocTab();
    expect(screen.getByTestId('hook-only-multi_document_discovery').textContent).toContain('Multi-document discovery is turned off');
    expect(screen.queryByTestId('multi-doc-panel')).toBeNull();
  });

  it('offers the upload form otherwise', () => {
    renderWithIntl(<DiscoveryPage />);
    openMultiDocTab();
    expect(screen.getByTestId('multi-doc-panel')).toBeInTheDocument();
  });
});
