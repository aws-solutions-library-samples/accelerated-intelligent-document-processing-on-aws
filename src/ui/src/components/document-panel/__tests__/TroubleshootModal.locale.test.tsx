// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Troubleshoot sends the UI's language with its job (`locale` in the `submitAgentQuery`
 * variables), so the Error Analyzer writes its analysis in it.
 */

import React from 'react';
import { render, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => ({}) }));
vi.mock('../../document-agents-layout/AgentResultDisplay', () => ({ default: () => null }));
vi.mock('../../document-agents-layout/AgentMessagesDisplay', () => ({ default: () => null }));

import TroubleshootModal from '../TroubleshootModal';

const DOC = { objectKey: 'in/a.pdf', objectStatus: 'FAILED' };

/** The variables of every submitAgentQuery the dialog sent. */
const submitted = (): Record<string, unknown>[] =>
  graphql.mock.calls
    .filter(([arg]) => String((arg as { query: unknown }).query).includes('submitAgentQuery'))
    .map(([arg]) => (arg as { variables: Record<string, unknown> }).variables);

beforeEach(() => {
  document.body.innerHTML = '';
  graphql.mockReset().mockImplementation(async ({ query }: { query: string }) => {
    if (String(query).includes('listAvailableAgents')) return { data: { listAvailableAgents: [{ agent_id: 'Error-Analyzer-Agent' }] } };
    if (String(query).includes('submitAgentQuery')) return { data: { submitAgentQuery: { jobId: 'job-2', status: 'PENDING' } } };
    return { data: {} };
  });
});

describe('Troubleshoot sends the UI language', () => {
  it.each(['fr-CA', 'ko', 'en'])('sends locale %s with the job', async (locale) => {
    render(<TroubleshootModal visible onDismiss={vi.fn()} documentItem={DOC} />, {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        // No catalog: the dialog's own text is not what is asserted here.
        <IntlProvider locale={locale} defaultLocale="en" onError={() => undefined}>
          {children}
        </IntlProvider>
      ),
    });

    await waitFor(() => expect(submitted()).toHaveLength(1));
    expect(submitted()[0]).toMatchObject({ agentIds: ['Error-Analyzer-Agent'], locale });
  });
});
