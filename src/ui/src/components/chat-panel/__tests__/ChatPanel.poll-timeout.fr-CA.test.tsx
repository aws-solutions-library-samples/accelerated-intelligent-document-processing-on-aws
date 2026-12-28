// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The chat panel on the REST polling path (no streaming URL) when the poll finds no reply in
 * time: the error above the chat comes from the catalog under `fr-CA` and reads today's English
 * under `en`.
 */
import React from 'react';
import { act, fireEvent, screen } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  poll: vi.fn(),
  config: {
    schema: { properties: { chat: { properties: { model: { enum: ['model-a', 'model-b'] } } } } },
    mergedConfig: { chat: { model: 'model-a' } },
  },
  creds: { currentCredentials: null },
}));
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('../../../hooks/use-configuration', () => ({ default: () => state.config }));
vi.mock('../../../hooks/use-current-session-creds', () => ({ default: () => state.creds }));
// No stream URL: the panel sends over the REST API and polls for the stored reply.
vi.mock('../../../aws-exports', () => ({ default: {}, apiBaseUrl: '', streamUrl: '', awsRegion: 'us-gov-west-1' }));
vi.mock('../../../api/stream-client', () => ({ streamChat: vi.fn() }));
vi.mock('../../../api/chat-poll', () => ({
  fetchAssistantKeys: vi.fn(async () => new Set<string>()),
  pollForAssistantReply: (...a: unknown[]) => state.poll(...a),
}));

import ChatPanel from '../ChatPanel';

const TIMED_OUT_EN = 'Timed out waiting for the response. The request may still be processing — reopen the document to see the answer.';
const TIMED_OUT_FR = 'Délai dépassé en attendant la réponse. Rouvrez le document pour la voir.';
const FR = {
  'documents.chat.send': 'Envoyer',
  'documents.chat.replyTimedOut': TIMED_OUT_FR,
};
const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR } as const;

const sendMessage = async (send: string): Promise<void> => {
  fireEvent.change(document.getElementById('chatTextarea')!, { target: { value: 'What is the total?' } });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: send }));
  });
};

beforeEach(() => {
  state.graphql.mockReset();
  state.graphql.mockResolvedValue({ data: {} });
  state.poll.mockReset();
  // The poll gave up: no reply was stored in time.
  state.poll.mockResolvedValue(null);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the chat panel when no reply arrives in time', () => {
  it('says so in French under fr-CA', async () => {
    renderWithIntl(<ChatPanel objectKey="in/a.pdf" configVersion="v2" />, FR_CA);
    await screen.findByRole('button', { name: 'Envoyer' });

    await sendMessage('Envoyer');

    expect(await screen.findByText(TIMED_OUT_FR)).toBeInTheDocument();
    expect(screen.queryByText(TIMED_OUT_EN)).toBeNull();
  });

  it("says so in today's English under en", async () => {
    renderWithIntl(<ChatPanel objectKey="in/a.pdf" configVersion="v2" />);

    await sendMessage('Send');

    expect(await screen.findByText(TIMED_OUT_EN)).toBeInTheDocument();
  });
});
