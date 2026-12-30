// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The agents page sends the UI's language with each question (`locale` in the
 * `submitAgentQuery` variables), so the Analytics and other agents answer in it. The
 * question input is replaced by a button that submits one question, so what is asserted
 * is only the variables the page itself builds.
 */
import React from 'react';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AnalyticsProvider } from '../../../contexts/analytics';
import { listAgentJobs, listAvailableAgents, onAgentJobComplete, submitAgentQuery } from '../../../graphql/generated';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import type { Locale } from '../../../i18n/locales';

const state = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('../AgentQueryInput', () => ({
  default: ({ onSubmit }: { onSubmit: (query: string, agents: string[]) => void }) => (
    <button type="button" onClick={() => onSubmit('How many documents failed?', ['Analytics-Agent'])}>
      ask
    </button>
  ),
}));

import DocumentsAgentsLayout from '../DocumentsAgentsLayout';

/** The variables of every submitAgentQuery the page sent. */
const submitted = (): Record<string, unknown>[] =>
  state.graphql.mock.calls
    .filter(([arg]) => (arg as { query: unknown }).query === submitAgentQuery)
    .map(([arg]) => (arg as { variables: Record<string, unknown> }).variables);

beforeEach(() => {
  state.graphql.mockReset();
  state.graphql.mockImplementation(({ query }: { query: string }) => {
    if (query === onAgentJobComplete) return { subscribe: () => ({ unsubscribe: () => undefined }) };
    if (query === listAvailableAgents) return Promise.resolve({ data: { listAvailableAgents: [] } });
    if (query === listAgentJobs) return Promise.resolve({ data: { listAgentJobs: { items: [] } } });
    if (query === submitAgentQuery) return Promise.resolve({ data: { submitAgentQuery: { jobId: 'job-1', status: 'PENDING' } } });
    return Promise.resolve({ data: {} });
  });
  vi.spyOn(console, 'log').mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the agents page sends the UI language with a question', () => {
  it.each<[Locale, readonly Locale[]]>([
    ['fr-CA', ['en', 'fr-CA']],
    ['ko', ['en', 'ko']],
    ['en', ['en']],
  ])('sends locale %s', async (expected, enabledLocales) => {
    const catalog = expected === 'en' ? {} : { messages: {} };
    renderWithIntl(<DocumentsAgentsLayout />, { locale: expected, enabledLocales, ...catalog, wrapper: AnalyticsProvider });

    fireEvent.click(await screen.findByRole('button', { name: 'ask' }));

    await waitFor(() => expect(submitted()).toHaveLength(1));
    expect(submitted()[0]).toEqual({
      query: 'How many documents failed?',
      agentIds: ['Analytics-Agent'],
      locale: expected,
    });
  });
});
