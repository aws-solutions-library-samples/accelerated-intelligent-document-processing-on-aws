// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What Troubleshoot shows of values the server stores or the UI sends: the job status, the result
 * type, the query after "Results for:", and the error, in French (Canada) and in English. The query
 * sent to the agent and the error written into the GitHub issue stay English.
 */

import React from 'react';
import { act, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => ({}) }));
vi.mock('../../document-agents-layout/AgentMessagesDisplay', () => ({ default: () => null }));
vi.mock('../../document-agents-layout/TextDisplay', () => ({ default: () => null }));

import TroubleshootModal from '../TroubleshootModal';

const DOC = { objectKey: 'in/a.pdf', objectStatus: 'FAILED' };
const ENGLISH_QUERY = 'Troubleshoot in/a.pdf for failures or performance issues.';
const RESULT = JSON.stringify({ responseType: 'text', textData: { content: 'x' } });
const FR = {
  'documents.troubleshoot.status': 'Statut : {status}',
  'documents.troubleshoot.jobStatus.completed': 'Terminé',
  'agents.result.responseTypeName.text': 'texte',
  'agents.result.resultsFor': 'Résultats pour : <i>{query}</i>',
  'agents.result.responseType': 'Type de réponse : <strong>{type}</strong>',
  'documents.troubleshoot.queryShown': 'Diagnostiquer {document} pour les échecs ou les problèmes de performance.',
  'documents.troubleshoot.agentUnavailable': 'L’agent est absent. Agents : {agents}',
  'common.apiError.code.badArgument': 'Argument invalide : {detail}',
};

const reportedError = (): string => {
  const link = screen.getByRole('link', { name: /Report this issue|Signaler/ });
  return new URL(link.getAttribute('href') ?? '').searchParams.get('troubleshoot') ?? '';
};

const open = async (locale: 'en' | 'fr-CA', existingJob: Record<string, unknown>): Promise<void> => {
  renderWithIntl(<TroubleshootModal visible onDismiss={vi.fn()} documentItem={DOC} existingJob={existingJob as never} />, {
    locale,
    enabledLocales: ['en', 'fr-CA'],
    ...(locale === 'en' ? {} : { messages: { ...FR, 'documents.troubleshoot.report': 'Signaler' } }),
  });
  await act(async () => {});
};

beforeEach(() => graphql.mockReset());
afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('Troubleshoot labels', () => {
  it('words the status, the result type and the results line in French', async () => {
    await open('fr-CA', { jobId: 'j', status: 'COMPLETED', result: RESULT });
    expect(await screen.findByText('Statut : Terminé')).toBeInTheDocument();
    expect(screen.getByText('texte', { selector: 'strong' }).parentElement).toHaveTextContent('Type de réponse : texte');
    expect(
      screen.getByRole('heading', { name: 'Résultats pour : Diagnostiquer in/a.pdf pour les échecs ou les problèmes de performance.' }),
    ).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(ENGLISH_QUERY))).toBeNull();
  });

  it('keeps the English screen as it was', async () => {
    await open('en', { jobId: 'j', status: 'COMPLETED', result: RESULT });
    expect(await screen.findByText('Status: COMPLETED')).toBeInTheDocument();
    expect(screen.getByText('text', { selector: 'strong' }).parentElement).toHaveTextContent('Response type: text');
    expect(screen.getByRole('heading', { name: `Results for: ${ENGLISH_QUERY}` })).toBeInTheDocument();
  });

  it('still sends the English query to the agent under fr-CA', async () => {
    graphql.mockResolvedValue({
      data: { listAvailableAgents: [{ agent_id: 'Error-Analyzer-Agent' }], submitAgentQuery: { jobId: 'j', status: 'PENDING' } },
    });
    renderWithIntl(<TroubleshootModal visible onDismiss={vi.fn()} documentItem={DOC} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: FR,
    });
    await vi.waitFor(() => expect(graphql.mock.calls.some((c) => c[0].variables?.query)).toBe(true));
    const submit = graphql.mock.calls.find((c) => c[0].variables?.query)?.[0];
    expect(submit.variables.query).toBe(ENGLISH_QUERY);
  });
});

describe('Troubleshoot errors', () => {
  it('shows the error in French and writes the English into the GitHub issue', async () => {
    graphql.mockResolvedValue({ data: { listAvailableAgents: [{ agent_id: 'Analytics-Agent' }] } });
    renderWithIntl(<TroubleshootModal visible onDismiss={vi.fn()} documentItem={DOC} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { ...FR, 'documents.troubleshoot.report': 'Signaler' },
    });
    expect(await screen.findByText('L’agent est absent. Agents : Analytics-Agent')).toBeInTheDocument();
    const body = reportedError();
    expect(body).toContain('Error-Analyzer-Agent agent is not available. Available agents: Analytics-Agent');
    expect(body).not.toContain('L’agent est absent');
  });

  it('words the code of an Amplify { errors } rejection', async () => {
    // The agents are listed first, then the submit is rejected.
    graphql
      .mockResolvedValueOnce({ data: { listAvailableAgents: [{ agent_id: 'Error-Analyzer-Agent' }] } })
      .mockRejectedValueOnce({ errors: [{ message: 'BAD_ARGUMENT: x' }] });
    renderWithIntl(<TroubleshootModal visible onDismiss={vi.fn()} documentItem={DOC} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: FR,
    });
    expect(await screen.findByText('Argument invalide : x')).toBeInTheDocument();
  });

  it('words a coded error text of the job itself', async () => {
    await open('fr-CA', { jobId: 'j', status: 'FAILED', error: 'BAD_ARGUMENT: y' });
    expect(await screen.findByText('Argument invalide : y')).toBeInTheDocument();
  });
});
