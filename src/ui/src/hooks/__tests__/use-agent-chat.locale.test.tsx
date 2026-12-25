// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The UI's language goes with every agent chat request, on each transport, so the
 * agents answer in it and name screens by the labels this user sees. These tests
 * drive the real hook under an IntlProvider in each language, with the stream and
 * the GraphQL client mocked, and read what was sent.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';

const { graphql, streamChat, transport } = vi.hoisted(() => ({
  graphql: vi.fn(),
  streamChat: vi.fn(),
  transport: { streamUrl: 'https://stream.example/' as string | undefined },
}));

vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../api/stream-client', () => ({ streamChat }));
vi.mock('../../api/chat-poll', () => ({
  fetchAssistantKeys: vi.fn(async () => new Set<string>()),
  pollForAssistantReply: vi.fn(async ({ sessionId }: { sessionId: string }) => ({
    content: `reply in ${sessionId}`,
    timestamp: 1,
  })),
}));
vi.mock('../../aws-exports', () => ({
  get streamUrl() {
    return transport.streamUrl;
  },
}));
vi.mock('../use-current-session-creds', () => ({
  default: () => ({ currentCredentials: { accessKeyId: 'ASIASCOPEDKEYEXAMPLE', secretAccessKey: 'x' } }),
}));
vi.mock('../../graphql/generated', () => ({
  sendAgentChatMessage: 'sendAgentChatMessage',
  onAgentChatMessageUpdate: 'onAgentChatMessageUpdate',
  getChatMessages: 'getChatMessages',
}));

const renderChat = async (locale: string) => {
  const { default: useAgentChat } = await import('../use-agent-chat');
  const { AgentChatProvider } = await import('../../contexts/agentChat');
  const { IntlProvider } = await import('react-intl');
  const wrapper = ({ children }: { children: React.ReactNode }): React.JSX.Element => (
    <IntlProvider locale={locale} defaultLocale="en" messages={{}} onError={() => undefined}>
      <AgentChatProvider>{children}</AgentChatProvider>
    </IntlProvider>
  );
  return renderHook(() => useAgentChat(), { wrapper });
};

beforeEach(() => {
  vi.resetModules();
  graphql.mockReset();
  streamChat.mockReset();
  transport.streamUrl = 'https://stream.example/';
});

afterEach(() => cleanup());

describe('the UI language on agent chat requests', () => {
  it.each(['fr-CA', 'ko', 'en'])('sends %s on the streaming path', async (locale) => {
    streamChat.mockResolvedValue(undefined);
    const { result } = await renderChat(locale);
    await act(async () => {
      await result.current.sendMessage('bonjour');
    });
    expect(streamChat.mock.calls[0][0].body).toMatchObject({ prompt: 'bonjour', locale });
  });

  it('sends it on the polling path', async () => {
    transport.streamUrl = undefined;
    graphql.mockResolvedValue({ data: { sendAgentChatMessage: {} } });
    const { result } = await renderChat('fr-CA');
    await act(async () => {
      await result.current.sendMessage('bonjour');
    });
    expect(graphql.mock.calls[0][0].variables).toMatchObject({ prompt: 'bonjour', locale: 'fr-CA' });
  });
});
