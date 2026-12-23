// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The note the agents page shows before a query is partly refused. In a query where the
 * Analytics or Error Analyzer agent has returned results, the Code Intelligence and External
 * MCP agents answer that they are not available (`SessionAgentGate` in
 * `idp_common/chat_session_agents.py`), so the page says so while the selection holds a data
 * agent and another agent, which is what Select All does whenever the deployment has both.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import React from 'react';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { AnalyticsProvider } from '../../../contexts/analytics';
import { listAgentJobs, listAvailableAgents, onAgentJobComplete } from '../../../graphql/generated';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { DATA_AGENT_IDS, selectionMayRefuse } from '../agent-selection';

const state = vi.hoisted(() => ({ graphql: vi.fn(), agents: [] as unknown[] }));
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));

import DocumentsAgentsLayout from '../DocumentsAgentsLayout';

const CHAT_SESSION_AGENTS_PY = join(__dirname, '../../../../../../lib/idp_common_pkg/idp_common/chat_session_agents.py');

const HINT_EN =
  'Code Intelligence and External MCP agents stop answering in a query once Analytics or Error Analyzer has returned results. To use them, ask them in a separate query.';
const HINT_FR = 'Les agents Code Intelligence et MCP externes cessent de répondre…';

const agent = (agent_id: string, agent_name: string) => ({
  agent_id,
  agent_name,
  agent_description: `${agent_name} description`,
  sample_queries: [],
});
const ANALYTICS = agent('Analytics-Agent', 'Analytics Agent');
const ERROR_ANALYZER = agent('Error-Analyzer-Agent', 'Error Analyzer Agent');
const CODE_INTELLIGENCE = agent('Code-Intelligence-Agent', 'Code Intelligence Agent');
// External MCP agents take their id from the name in the operator's secret.
const EXTERNAL_MCP = agent('ticket_system', 'Ticket System');

let consoleLog: MockInstance<typeof console.log>;

beforeEach(() => {
  state.graphql.mockReset();
  state.graphql.mockImplementation(({ query }: { query: string }) => {
    if (query === onAgentJobComplete) return { subscribe: () => ({ unsubscribe: () => undefined }) };
    if (query === listAvailableAgents) return Promise.resolve({ data: { listAvailableAgents: state.agents } });
    if (query === listAgentJobs) return Promise.resolve({ data: { listAgentJobs: { items: [] } } });
    return Promise.reject(new Error('unexpected operation'));
  });
  consoleLog = vi.spyOn(console, 'log').mockImplementation(() => undefined);
});

afterEach(() => {
  consoleLog.mockRestore();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

/** Renders the page with `agents` listed and waits for the list. */
const renderPage = async (agents: unknown[], options = {}): Promise<void> => {
  state.agents = agents;
  renderWithIntl(<DocumentsAgentsLayout />, { wrapper: AnalyticsProvider, ...options });
  await screen.findByText((agents[0] as { agent_name: string }).agent_name);
};

/** Ticks the checkbox of the agent named `name`. */
const tick = (name: string): void => {
  const checkbox = createWrapper(document.body)
    .findAllCheckboxes()
    .find((c) => c.getElement().textContent?.includes(name));
  checkbox!.findNativeInput().click();
};

describe('the data agents the page knows', () => {
  it('are the ones the server gates on', () => {
    const source = readFileSync(CHAT_SESSION_AGENTS_PY, 'utf8');
    const declaration = /^DATA_AGENT_IDS = frozenset\(\{([^}]*)\}\)/m.exec(source);
    expect(declaration, 'DATA_AGENT_IDS declaration in chat_session_agents.py').not.toBeNull();
    const ids = [...declaration![1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
    expect(ids.length).toBeGreaterThan(0);
    expect(new Set(ids)).toEqual(DATA_AGENT_IDS);
  });
});

describe('selectionMayRefuse', () => {
  it.each([
    [[], false],
    [['Analytics-Agent'], false],
    [['Analytics-Agent', 'Error-Analyzer-Agent'], false],
    [['Code-Intelligence-Agent', 'ticket_system'], false],
    [['Analytics-Agent', 'Code-Intelligence-Agent'], true],
    [['ticket_system', 'Error-Analyzer-Agent'], true],
  ])('%j -> %s', (ids, expected) => {
    expect(selectionMayRefuse(ids)).toBe(expected);
  });
});

describe('the agents page', () => {
  it('shows the note after Select All picks a data agent and an opt-in agent, and drops it on Deselect All', async () => {
    await renderPage([ANALYTICS, ERROR_ANALYZER, CODE_INTELLIGENCE, EXTERNAL_MCP]);
    expect(screen.queryByText(HINT_EN)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Select All Agents' }));
    expect(screen.getByText(HINT_EN)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Deselect All Agents' }));
    expect(screen.queryByText(HINT_EN)).toBeNull();
  });

  it('shows the note for a data agent and an External MCP agent ticked one by one', async () => {
    await renderPage([ERROR_ANALYZER, EXTERNAL_MCP]);

    tick('Error Analyzer Agent');
    expect(screen.queryByText(HINT_EN)).toBeNull();
    tick('Ticket System');
    expect(screen.getByText(HINT_EN)).toBeInTheDocument();
  });

  it('shows no note when Select All picks only data agents', async () => {
    await renderPage([ANALYTICS, ERROR_ANALYZER]);
    fireEvent.click(screen.getByRole('button', { name: 'Select All Agents' }));
    expect(screen.getByRole('button', { name: 'Deselect All Agents' })).toBeInTheDocument();
    expect(screen.queryByText(HINT_EN)).toBeNull();
  });

  it('shows no note when only opt-in agents are selected', async () => {
    await renderPage([CODE_INTELLIGENCE, EXTERNAL_MCP]);
    fireEvent.click(screen.getByRole('button', { name: 'Select All Agents' }));
    expect(screen.getByRole('button', { name: 'Deselect All Agents' })).toBeInTheDocument();
    expect(screen.queryByText(HINT_EN)).toBeNull();
  });

  it('reads the note in French under fr-CA', async () => {
    const FR_CA = {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { 'agents.queryInput.optInAgentsHint': HINT_FR },
    } as const;
    await renderPage([ANALYTICS, CODE_INTELLIGENCE], FR_CA);

    fireEvent.click(screen.getByRole('button', { name: 'Select All Agents' }));
    await waitFor(() => expect(screen.getByText(HINT_FR)).toBeInTheDocument());
    expect(screen.queryByText(HINT_EN)).toBeNull();
  });
});
