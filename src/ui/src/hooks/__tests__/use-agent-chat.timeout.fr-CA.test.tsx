// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The error Agent Chat shows when the polled answer does not arrive in time (the polling
 * path, with no Function URL): worded from the catalog under `fr-CA`, and today's English
 * under `en`.
 */

import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';

const { graphql, poll } = vi.hoisted(() => ({ graphql: vi.fn(), poll: vi.fn() }));

vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../api/stream-client', () => ({ streamChat: vi.fn() }));
vi.mock('../../api/chat-poll', () => ({
  fetchAssistantKeys: vi.fn(async () => new Set<string>()),
  pollForAssistantReply: poll,
}));
vi.mock('../../aws-exports', () => ({ streamUrl: undefined }));
vi.mock('../use-current-session-creds', () => ({ default: () => ({ currentCredentials: undefined }) }));
vi.mock('../../graphql/generated', () => ({
  sendAgentChatMessage: 'sendAgentChatMessage',
  onAgentChatMessageUpdate: 'onAgentChatMessageUpdate',
  getChatMessages: 'getChatMessages',
}));

const TIMED_OUT_EN = 'Timed out waiting for the assistant response. The request may still be processing — try reloading the chat session.';
const TIMED_OUT_FR = 'Délai dépassé en attendant la réponse de l’assistant. Rechargez la session de clavardage.';

/** Sends one message whose poll finds no answer, and returns the error the chat shows. */
const errorAfterTimeout = async (locale: 'en' | 'fr-CA'): Promise<string | null | undefined> => {
  poll.mockResolvedValue(null);
  graphql.mockResolvedValue({ data: { sendAgentChatMessage: {} } });
  const { default: useAgentChat } = await import('../use-agent-chat');
  const { AgentChatProvider, useAgentChatContext } = await import('../../contexts/agentChat');
  const { IntlProvider } = await import('react-intl');
  const messages: Record<string, string> = locale === 'fr-CA' ? { 'agentChat.session.replyTimedOut': TIMED_OUT_FR } : {};
  const wrapper = ({ children }: { children: React.ReactNode }): React.JSX.Element => (
    <IntlProvider locale={locale} defaultLocale="en" messages={messages} onError={() => undefined}>
      <AgentChatProvider>{children}</AgentChatProvider>
    </IntlProvider>
  );
  const { result } = renderHook(() => ({ chat: useAgentChat(), ctx: useAgentChatContext() }), { wrapper });
  await act(async () => {
    await result.current.chat.sendMessage('how many documents failed?').catch(() => undefined);
  });
  return result.current.ctx.agentChatState.error;
};

beforeEach(() => {
  vi.resetModules();
  graphql.mockReset();
  poll.mockReset();
});

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

describe('Agent Chat when the answer does not arrive in time', () => {
  it('says so from the catalog under fr-CA', async () => {
    expect(await errorAfterTimeout('fr-CA')).toBe(TIMED_OUT_FR);
  });

  it("says so in today's English under en", async () => {
    expect(await errorAfterTimeout('en')).toBe(TIMED_OUT_EN);
  });
});
