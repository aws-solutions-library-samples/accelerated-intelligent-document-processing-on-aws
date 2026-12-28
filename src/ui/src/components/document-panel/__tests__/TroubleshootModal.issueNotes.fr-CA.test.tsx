// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The French notes the Troubleshoot dialog passes to the GitHub issue builders: its "Report this
 * issue on GitHub" link and its "Copy full details" text carry the English note, then the French
 * one from the catalog.
 */

import React from 'react';
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { REDACTION_NOTE } from '../../../utils/github-feedback';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => ({}) }));
vi.mock('../../document-agents-layout/AgentResultDisplay', () => ({ default: () => null }));
vi.mock('../../document-agents-layout/AgentMessagesDisplay', () => ({ default: () => null }));

import TroubleshootModal from '../TroubleshootModal';

const FR_REDACTION = '> ⚠ Les tickets de ce dépôt sont publics. **Masquez toute donnée sensible de document** avant l’envoi.';
const FR_CATALOG = {
  'feedback.issueNote.redaction': FR_REDACTION,
  'documents.troubleshoot.copy': 'Copier tous les détails',
  'documents.troubleshoot.report': 'Signaler ce problème sur GitHub',
};
const DOC = { objectKey: 'in/a.pdf', objectStatus: 'FAILED' };

beforeEach(() => {
  graphql.mockReset().mockResolvedValue({ data: { getAgentJobStatus: { status: 'FAILED', agent_messages: null } } });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

const open = async (locale: 'en' | 'fr-CA'): Promise<void> => {
  vi.useFakeTimers();
  renderWithIntl(
    <TroubleshootModal visible onDismiss={vi.fn()} documentItem={DOC} existingJob={{ jobId: 'job-1', status: 'PROCESSING' }} />,
    {
      locale,
      enabledLocales: ['en', 'fr-CA'],
      ...(locale === 'en' ? {} : { messages: FR_CATALOG }),
    },
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
  });
  vi.useRealTimers();
};

const reportHref = async (name: string): Promise<URL> => {
  const link = await screen.findByRole('link', { name });
  return new URL(link.getAttribute('href') ?? '');
};

describe('Troubleshoot issue notes', () => {
  it('under fr-CA, the report link and the copied details carry the English note, then the French one', async () => {
    await open('fr-CA');
    const url = await reportHref('Signaler ce problème sur GitHub');
    expect(url.searchParams.get('troubleshoot')).toContain(`${REDACTION_NOTE}\n${FR_REDACTION}\n\n`);

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    fireEvent.click(await screen.findByRole('button', { name: 'Copier tous les détails' }));
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toContain(`${REDACTION_NOTE}\n${FR_REDACTION}`);
  });

  it('under en, the note is the English alone', async () => {
    await open('en');
    const url = await reportHref('Report this issue on GitHub');
    const value = url.searchParams.get('troubleshoot') ?? '';
    expect(value.startsWith(`${REDACTION_NOTE}\n\n`)).toBe(true);
    expect(value).not.toContain('Les tickets');
  });
});
